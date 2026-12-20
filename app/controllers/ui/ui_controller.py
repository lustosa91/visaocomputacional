"""Controller de parciais HTMX (/ui/*)."""

from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse
from sqlmodel import Session

from app.db.session import get_session
from app.models.entities import Sessao, SyncExecucao, Usuario
from app.security.deps import (
    cameras_permitidas,
    get_current_auth,
    require_admin,
    require_user,
)
from app.services.events_service import list_events
from app.services.faces_service import list_faces
from app.services.people_service import list_people_with_counts
from app.services.sources_service import list_sources, list_sync_history
from app.services.system_service import get_admin_dashboard_data
from app.sources.local import LocalPathForbiddenError, LocalPathNotFoundError, list_subfolders
from app.views import templates

router = APIRouter(prefix="/ui", tags=["ui"])


@router.get("/admin/painel", response_class=HTMLResponse)
def ui_admin_dashboard(
    request: Request,
    _: Usuario = Depends(require_admin),
    session: Session = Depends(get_session),
):
    mgr = getattr(request.app.state, "camera_manager", None)
    data = get_admin_dashboard_data(session, request.app.state.settings, mgr)
    return templates.TemplateResponse(
        request,
        "partials/admin_dashboard_cards.html",
        {"painel": data, "tz": request.app.state.settings.timezone},
    )


@router.get("/eventos/recentes", response_class=HTMLResponse)
def ui_recent_events(
    request: Request,
    camera_id: Optional[int] = None,
    user: Usuario = Depends(require_user),
    session: Session = Depends(get_session),
):
    allowed = cameras_permitidas(user, session)
    data = list_events(
        session,
        camera_id=camera_id,
        allowed_camera_ids=allowed,
        page=1,
        page_size=5,
    )
    alerts = list_events(
        session, camera_id=camera_id, allowed_camera_ids=allowed, alerta_enviado=True, page_size=1
    )
    return templates.TemplateResponse(
        request,
        "partials/live_recent_events.html",
        {
            "events": data["items"],
            "ultimo_alerta": next(iter(alerts["items"]), None),
            "tz": request.app.state.settings.timezone,
        },
    )


@router.get("/sync/{execucao_id}/progresso", response_class=HTMLResponse)
def ui_sync_progress(
    execucao_id: int,
    request: Request,
    _: Usuario = Depends(require_admin),
    session: Session = Depends(get_session),
):
    row = session.get(SyncExecucao, execucao_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Execução não encontrada.")
    return templates.TemplateResponse(
        request,
        "partials/sync_progress.html",
        {"sync": row},
    )


@router.get("/local/pastas", response_class=HTMLResponse)
def ui_local_folder_browser(
    request: Request,
    caminho: Optional[str] = None,
    _: Usuario = Depends(require_admin),
):
    roots = request.app.state.settings.allowed_local_roots
    try:
        listing = list_subfolders(caminho, roots)
        err = None
    except (LocalPathForbiddenError, LocalPathNotFoundError) as exc:
        listing = {"atual": caminho, "pai": None, "pastas": []}
        err = str(exc)
    return templates.TemplateResponse(
        request,
        "partials/local_folder_browser.html",
        {"listing": listing, "erro": err},
    )


@router.get("/rotular/grade", response_class=HTMLResponse)
def ui_label_grid(
    request: Request,
    origem: Optional[str] = None,
    modo: Optional[str] = None,
    status: Optional[str] = None,
    com_sugestao: Optional[str] = None,
    fonte_id: Optional[str] = None,
    page: int = Query(default=1, ge=1),
    _: Usuario = Depends(require_admin),
    auth: tuple[Sessao, Usuario] = Depends(get_current_auth),
    session: Session = Depends(get_session),
):
    sug_bool: Optional[bool] = None
    if com_sugestao == "true":
        sug_bool = True
    elif com_sugestao == "false":
        sug_bool = False

    fid: Optional[int] = int(fonte_id) if fonte_id and fonte_id.isdigit() else None
    data = list_faces(
        session=session,
        status=status or None,
        origem=origem or None,
        modo=modo or None,
        com_sugestao=sug_bool,
        fonte_id=fid,
        page=page,
        page_size=200,
    )
    clusters: dict[int | None, list[dict]] = {}
    for item in data["items"]:
        clusters.setdefault(item["cluster_id"], []).append(item)

    people = list_people_with_counts(session)
    sess, _ = auth
    return templates.TemplateResponse(
        request,
        "partials/label_grid.html",
        {
            "clusters": clusters,
            "total": data["total"],
            "page": data["page"],
            "page_size": data["page_size"],
            "people": people,
            "csrf_token": sess.csrf_token,
        },
    )


@router.get("/fontes/lista", response_class=HTMLResponse)
def ui_sources_list(
    request: Request,
    _: Usuario = Depends(require_admin),
    auth: tuple[Sessao, Usuario] = Depends(get_current_auth),
    session: Session = Depends(get_session),
):
    sources = list_sources(session)
    history = list_sync_history(session, page=1, page_size=10)
    sess, _ = auth
    return templates.TemplateResponse(
        request,
        "partials/sources_list.html",
        {
            "sources": sources,
            "history": history["items"],
            "csrf_token": sess.csrf_token,
            "tz": request.app.state.settings.timezone,
        },
    )
