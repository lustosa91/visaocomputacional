"""Fábrica da aplicação FastAPI, lifespan (migrações, CameraManager, scheduler) e rotas MVC."""

from __future__ import annotations

import asyncio
import logging
import os
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Optional

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles
from sqlmodel import Session, select

from app.alerts.hub import EventHub
from app.cameras.discovery import DiscoveryManager
from app.cameras.manager import CameraManager
from app.config import Settings, get_settings
from app.controllers import admin_pages_controller
from app.controllers.api import (
    auth_controller,
    browser_camera_controller,
    cameras_controller,
    config_controller,
    enrollment_controller,
    evaluation_controller,
    events_controller,
    faces_controller,
    health_controller,
    people_controller,
    sources_controller,
    system_controller,
    users_controller,
    ws_controller,
)
from app.controllers.pages_controller import router as pages_router
from app.controllers.ui import ui_controller
from app.db.maintenance import run_daily_backup, run_daily_retention
from app.db.session import get_engine, run_migrations
from app.evaluation.evaluator import EvaluationService
from app.logging_config import setup_logging
from app.models.entities import Camera, FonteFotos
from app.services.cameras_service import bootstrap_camera_if_empty
from app.services.config_service import get_effective_config
from app.sources.sync import PhotoSyncService, SyncInProgressError
from app.timeutil import to_local, utc_now
from app.views import STATIC_DIR

logger = logging.getLogger(__name__)


async def _periodic_sync_loop(app: FastAPI, stop_event: asyncio.Event) -> None:
    last_drive = 0.0
    last_local = 0.0
    loop = asyncio.get_running_loop()

    while not stop_event.is_set():
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=60.0)
            break
        except asyncio.TimeoutError:
            pass

        now = loop.time()
        with Session(app.state.engine) as session:
            cfg = get_effective_config(session, app.state.settings)
        drive_interval = int(cfg["drive_sync_minutes"]) * 60
        local_interval = int(cfg["local_scan_minutes"]) * 60

        if (now - last_local) >= local_interval:
            last_local = now
            await _run_scheduled_sync_by_type(app, "local")

        if (now - last_drive) >= drive_interval:
            last_drive = now
            if app.state.settings.gdrive_service_account_file.exists():
                await _run_scheduled_sync_by_type(app, "drive")


async def _run_scheduled_sync_by_type(app: FastAPI, tipo: str) -> None:
    with Session(app.state.engine) as session:
        fontes = session.exec(
            select(FonteFotos).where(FonteFotos.tipo == tipo, FonteFotos.ativo.is_(True))
        ).all()
        fonte_ids = [f.id for f in fontes]

    sync_svc: PhotoSyncService = app.state.sync_service
    for fid in fonte_ids:
        try:
            exec_row = sync_svc.create_execution(fonte_id=fid, disparo="agendado")
            await asyncio.to_thread(sync_svc.run_sync, fid, "agendado", None, exec_row.id)
        except SyncInProgressError:
            break
        except Exception as exc:
            logger.warning("Erro na sincronização agendada (%s): %s", tipo, exc)


async def _daily_maintenance_loop(app: FastAPI, stop_event: asyncio.Event) -> None:
    last_backup_date: Optional[str] = None
    last_retention_date: Optional[str] = None

    while not stop_event.is_set():
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=60.0)
            break
        except asyncio.TimeoutError:
            pass

        local_now: datetime = to_local(utc_now(), app.state.settings.timezone)
        date_str = local_now.strftime("%Y-%m-%d")

        if local_now.hour == 3 and local_now.minute < 30 and last_backup_date != date_str:
            last_backup_date = date_str
            try:
                await asyncio.to_thread(run_daily_backup, app.state.settings)
            except Exception as exc:
                logger.exception("Erro no backup diário: %s", exc)

        if local_now.hour == 3 and local_now.minute >= 30 and last_retention_date != date_str:
            last_retention_date = date_str
            try:
                with Session(app.state.engine) as session:
                    cfg = get_effective_config(session, app.state.settings)
                await asyncio.to_thread(
                    run_daily_retention,
                    app.state.settings,
                    app.state.engine,
                    int(cfg["retencao_dias"]),
                )
            except Exception as exc:
                logger.exception("Erro na retenção diária: %s", exc)


def create_app(custom_settings: Optional[Settings] = None) -> FastAPI:
    """Cria instância FastAPI configurada com MVC, sessões no servidor e multi-câmera."""
    settings = custom_settings or get_settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        settings.validate_secret_key()
        settings.ensure_data_dirs()
        setup_logging(settings.logs_dir, settings.log_level)

        web_conc = int(os.environ.get("WEB_CONCURRENCY", "1") or "1")
        if web_conc > 1:
            logger.warning(
                "WEB_CONCURRENCY=%d detectado! A aplicação exige 1 worker (--workers 1).",
                web_conc,
            )

        run_migrations(settings)
        engine = get_engine(settings)
        app.state.settings = settings
        app.state.engine = engine

        with Session(engine) as session:
            bootstrap_camera_if_empty(session, settings)

        loop = asyncio.get_running_loop()
        event_hub = EventHub(settings=settings, engine=engine)
        event_hub.bind_loop(loop)
        app.state.event_hub = event_hub

        eval_service = EvaluationService(settings=settings, engine=engine)
        app.state.eval_service = eval_service

        sync_service = PhotoSyncService(
            settings=settings,
            engine=engine,
            on_sync_finished=event_hub.publish_from_thread,
            on_schedule_eval=eval_service.schedule_debounced,
        )
        app.state.sync_service = sync_service

        discovery_manager = DiscoveryManager(engine=engine)
        app.state.discovery_manager = discovery_manager

        def _on_camera_offline_long(cam_id: int, cam_name: str) -> None:
            event_hub.publish_from_thread(
                {"type": "camera_offline_long", "camera_id": cam_id, "camera_nome": cam_name}
            )
            # Checar se câmera ONVIF mudou de IP (§4.10.5)
            with Session(engine) as s:
                cam = s.get(Camera, cam_id)
                ep = cam.onvif_endpoint if cam else None
                host = cam.host if cam else None
            if ep:
                new_ip = discovery_manager.check_ip_change_for_endpoint(ep, host)
                if new_ip:
                    camera_manager.set_suggested_ip(cam_id, new_ip)

        camera_manager = CameraManager(
            settings=settings,
            engine=engine,
            on_event_created=event_hub.publish_from_thread,
            on_camera_status=event_hub.publish_from_thread,
            on_camera_offline_long=_on_camera_offline_long,
            start_inference=settings.enable_vision_worker,
        )
        app.state.camera_manager = camera_manager
        if settings.enable_vision_worker:
            camera_manager.start_all()

        scheduler_stop = asyncio.Event()
        scheduler_tasks: list[asyncio.Task] = []
        if settings.enable_scheduler:
            scheduler_tasks.append(asyncio.create_task(_periodic_sync_loop(app, scheduler_stop)))
            scheduler_tasks.append(asyncio.create_task(_daily_maintenance_loop(app, scheduler_stop)))

        try:
            yield
        finally:
            scheduler_stop.set()
            for t in scheduler_tasks:
                t.cancel()
            eval_service.cancel_pending()
            camera_manager.stop_all(timeout=5.0)
            await event_hub.stop()

    application = FastAPI(
        title="Visão Casa — Reconhecimento Facial",
        lifespan=lifespan,
        docs_url="/docs" if settings.debug else None,
        redoc_url="/redoc" if settings.debug else None,
        openapi_url="/openapi.json" if settings.debug else None,
    )

    @application.middleware("http")
    async def _security_headers_middleware(request: Request, call_next):
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        response.headers.setdefault(
            "Permissions-Policy",
            "camera=(self), microphone=(), geolocation=()",
        )
        response.headers.setdefault(
            "Content-Security-Policy",
            (
                "default-src 'self'; "
                "script-src 'self' 'unsafe-inline'; "
                "style-src 'self' 'unsafe-inline'; "
                "img-src 'self' data: blob:; "
                "connect-src 'self' ws: wss:; "
                "font-src 'self' data:; "
                "frame-ancestors 'none'; "
                "base-uri 'self'; "
                "form-action 'self'"
            ),
        )
        if settings.effective_cookie_secure or request.url.scheme == "https":
            response.headers.setdefault(
                "Strict-Transport-Security",
                "max-age=31536000; includeSubDomains",
            )
        return response

    # Estáticos da interface apenas (NUNCA montar DATA_DIR!)
    application.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    # Controllers API
    application.include_router(health_controller.router)
    application.include_router(auth_controller.router)
    application.include_router(cameras_controller.router)
    application.include_router(events_controller.router)
    application.include_router(people_controller.router)
    application.include_router(sources_controller.router)
    application.include_router(faces_controller.router)
    application.include_router(evaluation_controller.router)
    application.include_router(config_controller.router)
    application.include_router(users_controller.router)
    application.include_router(system_controller.router)
    application.include_router(ws_controller.router)
    application.include_router(browser_camera_controller.router)
    application.include_router(enrollment_controller.router)

    # Controllers UI (HTMX) e Páginas
    application.include_router(ui_controller.router)
    application.include_router(admin_pages_controller.router)
    application.include_router(pages_router)

    return application


app = create_app()
