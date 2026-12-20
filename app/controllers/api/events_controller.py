"""Controller de eventos e revisão com filtro por câmera permitida (§7)."""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse
from sqlmodel import Session

from app.db.session import get_session
from app.models.entities import Evento, Usuario
from app.models.schemas import EventBatchDeleteRequest, EventBatchReviewRequest, EventReviewRequest
from app.security.csrf import verify_csrf
from app.security.deps import (
    cameras_permitidas,
    require_admin,
    require_user,
    safe_resolve_under_data_dir,
)
from app.services.config_service import get_effective_config
from app.services.events_service import (
    delete_events,
    find_similar_events,
    get_event_detail,
    list_events,
    review_event,
    review_events_batch,
)
from app.services.people_service import create_person

router = APIRouter(prefix="/api/eventos", tags=["eventos"])


@router.get("")
def api_list_events(
    tipo: Optional[str] = None,
    modo: Optional[str] = None,
    de: Optional[datetime] = None,
    ate: Optional[datetime] = None,
    revisado: Optional[bool] = None,
    pessoa_id: Optional[int] = None,
    camera_id: Optional[int] = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
    user: Usuario = Depends(require_user),
    session: Session = Depends(get_session),
) -> dict:
    allowed = cameras_permitidas(user, session)
    return list_events(
        session=session,
        tipo=tipo,
        modo=modo,
        de=de,
        ate=ate,
        revisado=revisado,
        pessoa_id=pessoa_id,
        camera_id=camera_id,
        allowed_camera_ids=allowed,
        page=page,
        page_size=page_size,
    )


@router.post("/revisar-lote")
def api_review_events_batch(
    payload: EventBatchReviewRequest,
    request: Request,
    _: None = Depends(verify_csrf),
    admin: Usuario = Depends(require_admin),
    session: Session = Depends(get_session),
) -> dict:
    count = review_events_batch(
        session=session,
        evento_ids=payload.evento_ids,
        pessoa_id=payload.pessoa_id,
        admin_id=admin.id,
    )
    eval_svc = getattr(request.app.state, "eval_service", None)
    if eval_svc is not None:
        eval_svc.schedule_debounced()
    return {"status": "ok", "atualizados": count}


@router.post("/excluir-lote")
def api_delete_events_batch(
    payload: EventBatchDeleteRequest,
    request: Request,
    _: None = Depends(verify_csrf),
    admin: Usuario = Depends(require_admin),
    session: Session = Depends(get_session),
) -> dict:
    """Apaga eventos (admin). Com ``simular`` só devolve o que seria apagado."""
    result = delete_events(session, payload.evento_ids, admin.id, simular=payload.simular)
    if not payload.simular and result["rostos_rotulados"]:
        eval_svc = getattr(request.app.state, "eval_service", None)
        if eval_svc is not None:
            eval_svc.schedule_debounced()
    return result


@router.get("/{evento_id}")
def api_get_event(
    evento_id: int,
    user: Usuario = Depends(require_user),
    session: Session = Depends(get_session),
) -> dict:
    allowed = cameras_permitidas(user, session)
    return get_event_detail(session, evento_id, allowed_camera_ids=allowed)


@router.get("/{evento_id}/semelhantes")
def api_similar_events(
    evento_id: int,
    request: Request,
    _: Usuario = Depends(require_admin),
    session: Session = Depends(get_session),
) -> dict:
    """Eventos não revisados com rosto parecido com o deste evento (para vincular em lote)."""
    cfg = get_effective_config(session, request.app.state.settings)
    limiar = min(float(cfg["recognition_threshold"]), float(cfg["recognition_threshold_night"]))
    return find_similar_events(session, evento_id, limiar=limiar)


@router.get("/{evento_id}/snapshot")
def api_event_snapshot(
    evento_id: int,
    request: Request,
    user: Usuario = Depends(require_user),
    session: Session = Depends(get_session),
) -> FileResponse:
    ev = session.get(Evento, evento_id)
    if ev is None:
        raise HTTPException(status_code=404, detail="Evento não encontrado.")
    allowed = cameras_permitidas(user, session)
    if allowed is not None and ev.camera_id not in allowed:
        raise HTTPException(status_code=404, detail="Evento não encontrado.")
    path = safe_resolve_under_data_dir(ev.snapshot_path, request.app.state.settings.data_dir)
    return FileResponse(path, media_type="image/jpeg")


@router.post("/{evento_id}/revisar")
def api_review_event(
    evento_id: int,
    payload: EventReviewRequest,
    request: Request,
    _: None = Depends(verify_csrf),
    admin: Usuario = Depends(require_admin),
    session: Session = Depends(get_session),
) -> dict:
    pessoa_id = payload.pessoa_id
    if payload.nova_pessoa is not None:
        if pessoa_id is not None:
            raise HTTPException(status_code=422, detail="Escolha uma pessoa ou cadastre uma nova.")
        if session.get(Evento, evento_id) is None:
            raise HTTPException(status_code=404, detail="Evento não encontrado.")
        person = create_person(
            session,
            payload.nova_pessoa.nome,
            payload.nova_pessoa.tipo,
            admin_id=admin.id,
            commit=False,
        )
        pessoa_id = person.id
    ev = review_event(session, evento_id=evento_id, pessoa_id=pessoa_id, admin_id=admin.id)
    eval_svc = getattr(request.app.state, "eval_service", None)
    if eval_svc is not None:
        eval_svc.schedule_debounced()
    result = {"status": "ok", "evento_id": ev.id, "revisado": ev.revisado, "pessoa_id": ev.pessoa_id}
    if payload.nova_pessoa is not None:
        detail = get_event_detail(session, ev.id)
        result["pessoa_nome"] = detail["pessoa_nome"]
        result["recorte_vinculado"] = detail["rosto_id"] is not None
    return result
