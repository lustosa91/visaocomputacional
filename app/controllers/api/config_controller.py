"""Controller de configurações dinâmicas e teste do Telegram (§10.2)."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException, Request
from sqlmodel import Session

from app.alerts.telegram import TelegramNotifier
from app.db.session import get_session
from app.models.entities import Usuario
from app.security.csrf import verify_csrf
from app.security.deps import require_admin
from app.services.config_service import (
    ConfigValidationError,
    get_effective_config,
    update_dynamic_config,
)
from app.sources.sync import recalculate_night_embeddings

router = APIRouter(prefix="/api/config", tags=["config"])


@router.get("")
def api_get_config(
    request: Request,
    _: Usuario = Depends(require_admin),
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    return get_effective_config(session, request.app.state.settings)


@router.patch("")
def api_patch_config(
    request: Request,
    updates: dict[str, Any] = Body(...),
    _: None = Depends(verify_csrf),
    admin: Usuario = Depends(require_admin),
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    try:
        return update_dynamic_config(
            session=session,
            settings=request.app.state.settings,
            updates=updates,
            admin_id=admin.id,
        )
    except ConfigValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/telegram/teste")
async def api_test_telegram(
    request: Request,
    _: None = Depends(verify_csrf),
    __: Usuario = Depends(require_admin),
) -> dict[str, str]:
    notifier = TelegramNotifier(request.app.state.settings)
    ok, err = await notifier.send_message("✅ Teste de alerta do Sistema de Reconhecimento Facial.")
    if not ok:
        raise HTTPException(status_code=400, detail=err or "Falha ao enviar mensagem de teste.")
    return {"status": "ok"}


@router.post("/recalcular-noturnos", status_code=202)
async def api_recalculate_night_embeddings(
    request: Request,
    _: None = Depends(verify_csrf),
    __: Usuario = Depends(require_admin),
) -> dict[str, str]:
    settings = request.app.state.settings
    engine = request.app.state.engine
    asyncio.create_task(asyncio.to_thread(recalculate_night_embeddings, settings, engine))
    return {"status": "agendado"}
