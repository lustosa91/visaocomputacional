"""Controller de câmeras, streams MJPEG, snapshots, teste de conexão e descoberta (§7)."""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
from sqlmodel import Session

from app.cameras.drivers import get_driver, list_visible_drivers
from app.cameras.drivers.base import CameraConfig
from app.cameras.tester import test_camera_connection
from app.db.session import get_session
from app.models.entities import Camera, Usuario
from app.models.schemas import (
    CameraOrderPayload,
    CameraPayload,
    CameraTestPayload,
    CameraUpdatePayload,
    DiscoveryRequest,
)
from app.security.csrf import verify_csrf
from app.security.deps import cameras_permitidas, require_admin, require_camera_access, require_user
from app.security.sessions import SESSION_COOKIE_NAME, validate_session_token
from app.services.audit_service import log_audit
from app.services.cameras_service import (
    archive_camera,
    build_camera_config,
    create_camera,
    delete_camera,
    list_cameras,
    reorder_cameras,
    restore_camera,
    serialize_camera,
    update_camera,
)
from app.timeutil import utc_now

router = APIRouter(tags=["cameras"])


@router.get("/api/cameras/drivers")
def api_list_drivers(
    request: Request,
    _: Usuario = Depends(require_admin),
) -> list[dict]:
    return list_visible_drivers(debug=request.app.state.settings.debug)


@router.get("/api/cameras")
def api_list_cameras(
    request: Request,
    incluir_arquivadas: bool = False,
    user: Usuario = Depends(require_user),
    session: Session = Depends(get_session),
) -> list[dict]:
    allowed = cameras_permitidas(user, session)
    show_arch = incluir_arquivadas and user.papel == "admin"
    cams = list_cameras(session, include_archived=show_arch, allowed_ids=allowed)
    mgr = getattr(request.app.state, "camera_manager", None)
    settings = request.app.state.settings
    is_admin = user.papel == "admin"
    return [
        serialize_camera(
            c,
            settings,
            mgr.get_camera_status(c.id) if mgr else None,
            include_network=is_admin,
        )
        for c in cams
    ]


@router.get("/api/cameras/{camera_id}")
def api_get_camera(
    camera_id: int,
    request: Request,
    user: Usuario = Depends(require_user),
    session: Session = Depends(get_session),
) -> dict:
    cam = require_camera_access(camera_id, user, session, include_archived=(user.papel == "admin"))
    mgr = getattr(request.app.state, "camera_manager", None)
    return serialize_camera(
        cam,
        request.app.state.settings,
        mgr.get_camera_status(cam.id) if mgr else None,
        include_network=(user.papel == "admin"),
    )


@router.post("/api/cameras", status_code=201)
def api_create_camera(
    payload: CameraPayload,
    request: Request,
    _: None = Depends(verify_csrf),
    admin: Usuario = Depends(require_admin),
    session: Session = Depends(get_session),
) -> dict:
    cam = create_camera(session, request.app.state.settings, payload, admin_id=admin.id)
    mgr = getattr(request.app.state, "camera_manager", None)
    if mgr is not None:
        mgr.recarregar(cam.id, reconnect=True)
    return serialize_camera(
        cam,
        request.app.state.settings,
        mgr.get_camera_status(cam.id) if mgr else None,
    )


@router.patch("/api/cameras/{camera_id}")
def api_update_camera(
    camera_id: int,
    payload: CameraUpdatePayload,
    request: Request,
    _: None = Depends(verify_csrf),
    admin: Usuario = Depends(require_admin),
    session: Session = Depends(get_session),
) -> dict:
    cam, needs_reconnect = update_camera(
        session, request.app.state.settings, camera_id, payload, admin_id=admin.id
    )
    mgr = getattr(request.app.state, "camera_manager", None)
    if mgr is not None:
        mgr.recarregar(cam.id, reconnect=needs_reconnect)
    return serialize_camera(
        cam,
        request.app.state.settings,
        mgr.get_camera_status(cam.id) if mgr else None,
    )


@router.post("/api/cameras/{camera_id}/arquivar")
def api_archive_camera(
    camera_id: int,
    request: Request,
    _: None = Depends(verify_csrf),
    admin: Usuario = Depends(require_admin),
    session: Session = Depends(get_session),
) -> dict:
    cam = archive_camera(session, camera_id, admin.id)
    mgr = getattr(request.app.state, "camera_manager", None)
    if mgr is not None:
        mgr.recarregar(cam.id, reconnect=True)
    return serialize_camera(cam, request.app.state.settings)


@router.post("/api/cameras/{camera_id}/restaurar")
def api_restore_camera(
    camera_id: int,
    request: Request,
    _: None = Depends(verify_csrf),
    admin: Usuario = Depends(require_admin),
    session: Session = Depends(get_session),
) -> dict:
    cam = restore_camera(session, camera_id, admin.id)
    mgr = getattr(request.app.state, "camera_manager", None)
    if mgr is not None and cam.habilitada:
        mgr.recarregar(cam.id, reconnect=True)
    return serialize_camera(cam, request.app.state.settings)


@router.delete("/api/cameras/{camera_id}")
def api_delete_camera(
    camera_id: int,
    request: Request,
    _: None = Depends(verify_csrf),
    admin: Usuario = Depends(require_admin),
    session: Session = Depends(get_session),
) -> dict[str, str]:
    mgr = getattr(request.app.state, "camera_manager", None)
    delete_camera(session, camera_id, admin.id)
    if mgr is not None:
        mgr.recarregar(camera_id, reconnect=True)
    return {"status": "ok"}


@router.post("/api/cameras/testar")
async def api_test_unsaved_camera(
    payload: CameraTestPayload,
    request: Request,
    _: None = Depends(verify_csrf),
    admin: Usuario = Depends(require_admin),
    session: Session = Depends(get_session),
) -> dict:
    try:
        get_driver(payload.driver)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    cfg = CameraConfig(
        driver=payload.driver,
        host=payload.host,
        porta_rtsp=payload.porta_rtsp,
        porta_onvif=payload.porta_onvif,
        usuario=payload.usuario,
        senha=payload.senha,
        canal=payload.canal,
        caminho_personalizado=payload.caminho_personalizado,
        caminho_principal_override=payload.caminho_principal_override,
        caminho_secundario_override=payload.caminho_secundario_override,
    )
    settings = request.app.state.settings
    try:
        result = await asyncio.wait_for(
            test_camera_connection(cfg, settings, transporte=payload.transporte),
            timeout=settings.camera_test_timeout_seconds,
        )
    except asyncio.TimeoutError:
        result = {
            "ok": False,
            "etapas": [
                {
                    "etapa": "timeout",
                    "ok": False,
                    "mensagem": "Tempo limite esgotado ao testar a câmera.",
                }
            ],
        }
    log_audit(
        session,
        acao="testar_camera",
        usuario_id=admin.id,
        detalhe={"driver": payload.driver, "host": payload.host, "ok": result.get("ok")},
    )
    session.commit()
    return result


@router.post("/api/cameras/{camera_id}/testar")
async def api_test_saved_camera(
    camera_id: int,
    request: Request,
    _: None = Depends(verify_csrf),
    admin: Usuario = Depends(require_admin),
    session: Session = Depends(get_session),
) -> dict:
    cam = session.get(Camera, camera_id)
    if cam is None:
        raise HTTPException(status_code=404, detail="Câmera não encontrada.")
    settings = request.app.state.settings
    cfg, cred_err = build_camera_config(cam, settings.secrets_dir)
    if cred_err:
        return {
            "ok": False,
            "etapas": [
                {
                    "etapa": "credencial",
                    "ok": False,
                    "mensagem": "Não foi possível decifrar a senha da câmera. Digite a senha novamente.",
                }
            ],
        }

    try:
        result = await asyncio.wait_for(
            test_camera_connection(cfg, settings, transporte=cam.transporte),
            timeout=settings.camera_test_timeout_seconds,
        )
    except asyncio.TimeoutError:
        result = {
            "ok": False,
            "etapas": [
                {
                    "etapa": "timeout",
                    "ok": False,
                    "mensagem": "Tempo limite esgotado ao testar a câmera.",
                }
            ],
        }
    cam.ultimo_teste_em = utc_now()
    cam.ultimo_teste_ok = bool(result.get("ok"))
    if result.get("ok"):
        cam.transporte_detectado = result.get("transporte_detectado")
        cam.resolucao_principal = result.get("resolucao_principal")
        cam.resolucao_secundaria = result.get("resolucao_secundaria")
        cam.stream_analise_efetivo = result.get("stream_recomendado")
        if result.get("urls_resolvidas"):
            cam.urls_resolvidas = json.dumps(result["urls_resolvidas"])
    session.add(cam)
    log_audit(
        session,
        acao="testar_camera",
        usuario_id=admin.id,
        detalhe={"camera_id": cam.id, "ok": result.get("ok")},
    )
    session.commit()
    return result


@router.post("/api/cameras/{camera_id}/reiniciar")
def api_restart_camera(
    camera_id: int,
    request: Request,
    _: None = Depends(verify_csrf),
    admin: Usuario = Depends(require_admin),
    session: Session = Depends(get_session),
) -> dict[str, str]:
    cam = session.get(Camera, camera_id)
    if cam is None:
        raise HTTPException(status_code=404, detail="Câmera não encontrada.")
    mgr = getattr(request.app.state, "camera_manager", None)
    if mgr is not None:
        mgr.recarregar(cam.id, reconnect=True)
    return {"status": "ok"}


@router.put("/api/cameras/ordem")
def api_reorder_cameras(
    payload: CameraOrderPayload,
    _: None = Depends(verify_csrf),
    admin: Usuario = Depends(require_admin),
    session: Session = Depends(get_session),
) -> dict[str, str]:
    reorder_cameras(session, payload.camera_ids, admin.id)
    return {"status": "ok"}


@router.get("/api/cameras/{camera_id}/snapshot")
def api_camera_snapshot(
    camera_id: int,
    request: Request,
    user: Usuario = Depends(require_user),
    session: Session = Depends(get_session),
) -> Response:
    cam = require_camera_access(camera_id, user, session)
    mgr = getattr(request.app.state, "camera_manager", None)
    jpeg = mgr.get_live_jpeg(cam.id) if mgr is not None else None
    if jpeg is None:
        raise HTTPException(status_code=503, detail="Câmera offline ou sem quadro disponível.")
    return Response(content=jpeg, media_type="image/jpeg")


def _check_stream_access(
    engine: Any, raw_token: Optional[str], settings: Any, cam_id: int
) -> bool:
    with Session(engine) as sess_check:
        auth_check = validate_session_token(sess_check, raw_token, settings)
        if auth_check is None or auth_check[1].trocar_senha:
            return False
        allowed = cameras_permitidas(auth_check[1], sess_check)
        return allowed is None or cam_id in allowed


def _open_stream_access(
    engine: Any, raw_token: Optional[str], settings: Any, camera_id: int
) -> int:
    with Session(engine) as session:
        auth = validate_session_token(session, raw_token, settings)
        if auth is None:
            raise HTTPException(status_code=401, detail="Autenticação necessária.")
        _, user = auth
        if user.trocar_senha:
            raise HTTPException(status_code=403, detail="É necessário trocar a senha.")
        cam = require_camera_access(camera_id, user, session)
        return cam.id


@router.get("/stream/{camera_id}.mjpeg")
async def stream_camera_mjpeg(
    camera_id: int,
    request: Request,
) -> StreamingResponse:
    engine = request.app.state.engine
    settings = request.app.state.settings
    raw_token = request.cookies.get(SESSION_COOKIE_NAME)

    cam_id = await asyncio.to_thread(_open_stream_access, engine, raw_token, settings, camera_id)
    interval = 1.0 / max(1.0, float(settings.live_fps))

    async def frame_generator():
        last_check = time.monotonic()
        while True:
            if await request.is_disconnected():
                break
            now = time.monotonic()
            if (now - last_check) >= 5.0:
                last_check = now
                still_ok = await asyncio.to_thread(
                    _check_stream_access, engine, raw_token, settings, cam_id
                )
                if not still_ok:
                    break
            mgr = getattr(request.app.state, "camera_manager", None)
            jpeg = mgr.get_live_jpeg(cam_id) if mgr is not None else None
            if jpeg is not None:
                yield (
                    b"--frame\r\n"
                    b"Content-Type: image/jpeg\r\n\r\n" + jpeg + b"\r\n"
                )
            await asyncio.sleep(interval)

    return StreamingResponse(
        frame_generator(),
        media_type="multipart/x-mixed-replace; boundary=frame",
    )


@router.post("/api/cameras/descobrir", status_code=202)
async def api_start_discovery(
    payload: Optional[DiscoveryRequest] = None,
    request: Request = None,  # type: ignore[assignment]
    _: None = Depends(verify_csrf),
    admin: Usuario = Depends(require_admin),
    session: Session = Depends(get_session),
) -> dict[str, str]:
    tipo = payload.tipo if payload else "onvif"
    disc = request.app.state.discovery_manager
    try:
        task_id = disc.start_discovery(tipo)
    except RuntimeError as exc:
        raise HTTPException(
            status_code=409,
            detail=f"Descoberta já em andamento (tarefa_id={exc}).",
        ) from exc

    acao = "descobrir_cameras" if tipo == "onvif" else "varredura_rtsp"
    try:
        log_audit(session, acao=acao, usuario_id=admin.id, detalhe={"tarefa_id": task_id})
        session.commit()
        asyncio.create_task(disc.run_task(task_id, tipo))
    except Exception:
        disc.cancel_discovery(task_id)
        raise
    return {"tarefa_id": task_id}


@router.get("/api/cameras/descobrir/{tarefa_id}")
def api_get_discovery(
    tarefa_id: str,
    request: Request,
    _: Usuario = Depends(require_admin),
) -> dict:
    task = request.app.state.discovery_manager.get_task(tarefa_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Tarefa de descoberta não encontrada.")
    return task
