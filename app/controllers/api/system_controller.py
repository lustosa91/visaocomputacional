"""Controller de painel administrativo, sistema (logs/backups/status) e auditoria (§7)."""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import FileResponse
from sqlmodel import Session

from app.db.maintenance import run_daily_backup
from app.db.session import get_session
from app.models.entities import Usuario
from app.security.csrf import verify_csrf
from app.security.deps import require_admin
from app.services.audit_service import log_audit
from app.services.system_service import (
    get_admin_dashboard_data,
    get_backup_file_validated,
    get_system_status,
    list_audit_entries,
    list_backups,
    read_system_logs,
)
from app.sources.sync import recalculate_night_embeddings

router = APIRouter(tags=["sistema"])


@router.get("/api/admin/painel")
def api_admin_dashboard(
    request: Request,
    _: Usuario = Depends(require_admin),
    session: Session = Depends(get_session),
) -> dict:
    mgr = getattr(request.app.state, "camera_manager", None)
    return get_admin_dashboard_data(session, request.app.state.settings, mgr)


@router.get("/api/sistema/status")
def api_system_status(
    request: Request,
    _: Usuario = Depends(require_admin),
) -> dict:
    mgr = getattr(request.app.state, "camera_manager", None)
    return get_system_status(request.app.state.settings, mgr)


@router.get("/api/sistema/logs")
def api_system_logs(
    request: Request,
    nivel: Optional[str] = None,
    texto: Optional[str] = None,
    linhas: int = Query(default=300, ge=1, le=2000),
    _: Usuario = Depends(require_admin),
) -> dict:
    items = read_system_logs(request.app.state.settings, nivel=nivel, texto=texto, linhas=linhas)
    return {"linhas": items}


@router.get("/api/sistema/backups")
def api_list_backups(
    request: Request,
    _: Usuario = Depends(require_admin),
) -> list[dict]:
    return list_backups(request.app.state.settings)


@router.post("/api/sistema/backups")
async def api_create_backup(
    request: Request,
    _: None = Depends(verify_csrf),
    admin: Usuario = Depends(require_admin),
    session: Session = Depends(get_session),
) -> dict:
    dest = await asyncio.to_thread(run_daily_backup, request.app.state.settings)
    nome = dest.name if dest else None
    log_audit(session, acao="backup_manual", usuario_id=admin.id, detalhe={"arquivo": nome})
    session.commit()
    return {"status": "ok", "arquivo": nome}


@router.get("/api/sistema/backups/{nome}")
def api_download_backup(
    nome: str,
    request: Request,
    admin: Usuario = Depends(require_admin),
    session: Session = Depends(get_session),
) -> FileResponse:
    path = get_backup_file_validated(request.app.state.settings, nome)
    log_audit(session, acao="baixar_backup", usuario_id=admin.id, detalhe={"arquivo": nome})
    session.commit()
    return FileResponse(path, filename=nome, media_type="application/octet-stream")


@router.post("/api/sistema/recalcular-embeddings-noturnos", status_code=202)
async def api_recalculate_night(
    request: Request,
    _: None = Depends(verify_csrf),
    __: Usuario = Depends(require_admin),
) -> dict[str, str]:
    settings = request.app.state.settings
    engine = request.app.state.engine
    asyncio.create_task(asyncio.to_thread(recalculate_night_embeddings, settings, engine))
    return {"status": "agendado"}


@router.post("/api/sistema/reiniciar-cameras")
def api_restart_all_cameras(
    request: Request,
    _: None = Depends(verify_csrf),
    __: Usuario = Depends(require_admin),
) -> dict[str, str]:
    mgr = getattr(request.app.state, "camera_manager", None)
    if mgr is not None:
        mgr.restart_all()
    return {"status": "ok"}


@router.get("/api/auditoria")
def api_list_audit(
    usuario_id: Optional[int] = None,
    acao: Optional[str] = None,
    de: Optional[datetime] = None,
    ate: Optional[datetime] = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
    _: Usuario = Depends(require_admin),
    session: Session = Depends(get_session),
) -> dict:
    return list_audit_entries(
        session=session,
        usuario_id=usuario_id,
        acao=acao,
        de=de,
        ate=ate,
        page=page,
        page_size=page_size,
    )
