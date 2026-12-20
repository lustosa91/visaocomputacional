"""Controller de rostos e rotulagem em lote (§10.2)."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse
from sqlmodel import Session

from app.db.session import get_session
from app.models.entities import Evento, Rosto, Usuario
from app.models.schemas import FaceBatchRequest, FaceLabelRequest
from app.security.csrf import verify_csrf
from app.security.deps import (
    cameras_permitidas,
    require_admin,
    require_user,
    safe_resolve_under_data_dir,
)
from app.services.faces_service import (
    accept_face_suggestions,
    ignore_faces,
    label_faces_with_warnings,
    list_faces,
    undo_faces,
)
from app.sources.clustering import run_clustering_and_suggestions

router = APIRouter(prefix="/api/rostos", tags=["rostos"])


@router.get("")
def api_list_faces(
    status: Optional[str] = None,
    origem: Optional[str] = None,
    modo: Optional[str] = None,
    cluster_id: Optional[int] = None,
    com_sugestao: Optional[bool] = None,
    fonte_id: Optional[int] = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=200, ge=1, le=200),
    _: Usuario = Depends(require_admin),
    session: Session = Depends(get_session),
) -> dict:
    return list_faces(
        session=session,
        status=status,
        origem=origem,
        modo=modo,
        cluster_id=cluster_id,
        com_sugestao=com_sugestao,
        fonte_id=fonte_id,
        page=page,
        page_size=page_size,
    )


@router.get("/{rosto_id}/recorte")
def api_face_crop(
    rosto_id: int,
    request: Request,
    user: Usuario = Depends(require_user),
    session: Session = Depends(get_session),
) -> FileResponse:
    rosto = session.get(Rosto, rosto_id)
    if rosto is None:
        raise HTTPException(status_code=404, detail="Rosto não encontrado.")
    if user.papel != "admin":
        if rosto.origem != "evento" or rosto.evento_id is None:
            raise HTTPException(status_code=403, detail="Acesso restrito a administradores.")
        ev = session.get(Evento, rosto.evento_id)
        allowed = cameras_permitidas(user, session)
        if ev is None or (allowed is not None and ev.camera_id not in allowed):
            raise HTTPException(status_code=404, detail="Rosto não encontrado.")
    path = safe_resolve_under_data_dir(rosto.recorte_path, request.app.state.settings.data_dir)
    return FileResponse(path, media_type="image/jpeg")


def _schedule_post_label_tasks(
    request: Request,
    affected_count: int,
    background_tasks: BackgroundTasks,
) -> None:
    eval_svc = getattr(request.app.state, "eval_service", None)
    if eval_svc is not None:
        eval_svc.schedule_debounced()

    if affected_count > 20:
        engine = request.app.state.engine
        settings = request.app.state.settings

        def _recluster():
            with Session(engine) as sess:
                run_clustering_and_suggestions(sess, settings)

        background_tasks.add_task(_recluster)


@router.post("/rotular")
def api_label_faces(
    payload: FaceLabelRequest,
    request: Request,
    background_tasks: BackgroundTasks,
    _: None = Depends(verify_csrf),
    admin: Usuario = Depends(require_admin),
    session: Session = Depends(get_session),
) -> dict:
    count, avisos = label_faces_with_warnings(
        session=session,
        rosto_ids=payload.rosto_ids,
        pessoa_id=payload.pessoa_id,
        admin_id=admin.id,
    )
    _schedule_post_label_tasks(request, count, background_tasks)
    return {"status": "ok", "atualizados": count, "avisos": avisos}


@router.post("/aceitar-sugestao")
def api_accept_suggestions(
    payload: FaceBatchRequest,
    request: Request,
    background_tasks: BackgroundTasks,
    _: None = Depends(verify_csrf),
    admin: Usuario = Depends(require_admin),
    session: Session = Depends(get_session),
) -> dict:
    count = accept_face_suggestions(
        session=session,
        rosto_ids=payload.rosto_ids,
        admin_id=admin.id,
    )
    _schedule_post_label_tasks(request, count, background_tasks)
    return {"status": "ok", "atualizados": count}


@router.post("/ignorar")
def api_ignore_faces(
    payload: FaceBatchRequest,
    request: Request,
    background_tasks: BackgroundTasks,
    _: None = Depends(verify_csrf),
    admin: Usuario = Depends(require_admin),
    session: Session = Depends(get_session),
) -> dict:
    count = ignore_faces(
        session=session,
        rosto_ids=payload.rosto_ids,
        admin_id=admin.id,
    )
    _schedule_post_label_tasks(request, count, background_tasks)
    return {"status": "ok", "atualizados": count}


@router.post("/desfazer")
def api_undo_faces(
    payload: FaceBatchRequest,
    request: Request,
    background_tasks: BackgroundTasks,
    _: None = Depends(verify_csrf),
    admin: Usuario = Depends(require_admin),
    session: Session = Depends(get_session),
) -> dict:
    count = undo_faces(
        session=session,
        rosto_ids=payload.rosto_ids,
        admin_id=admin.id,
    )
    _schedule_post_label_tasks(request, count, background_tasks)
    return {"status": "ok", "atualizados": count}
