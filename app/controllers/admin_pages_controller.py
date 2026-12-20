"""Controller de páginas administrativas (/admin/* e /primeiro-acesso, §5.1)."""

from __future__ import annotations

import json
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlmodel import Session, select

from app.cameras.drivers import list_visible_drivers
from app.controllers.pages_controller import build_page_base_ctx
from app.db.session import get_session
from app.evaluation.production import compute_production_metrics
from app.models.entities import Avaliacao, Camera, Pessoa, Sessao, Usuario
from app.security.deps import get_current_auth, validate_next_url
from app.services.cameras_service import list_cameras, serialize_camera
from app.services.config_service import get_effective_config
from app.services.faces_service import list_faces
from app.services.people_service import get_person_faces, list_people_with_counts
from app.services.sources_service import list_sources, list_sync_history
from app.services.system_service import (
    get_admin_dashboard_data,
    get_system_status,
    list_audit_entries,
    list_backups,
    read_system_logs,
)
from app.services.users_service import list_users_detailed
from app.sources.drive import get_service_account_info
from app.timeutil import ensure_utc, to_local
from app.views import templates

router = APIRouter(tags=["admin-paginas"])


def _guard_admin(
    request: Request,
    auth: Optional[tuple[Sessao, Usuario]],
) -> tuple[Sessao, Usuario] | RedirectResponse:
    if auth is None:
        next_path = validate_next_url(request.url.path)
        return RedirectResponse(url=f"/login?next={next_path}", status_code=303)
    sess, user = auth
    if user.trocar_senha:
        return RedirectResponse(url="/conta/trocar-senha", status_code=303)
    if user.papel != "admin":
        raise HTTPException(status_code=403, detail="Acesso restrito a administradores.")
    return sess, user


@router.get("/primeiro-acesso", response_class=HTMLResponse)
def page_first_setup(
    request: Request,
    auth: Optional[tuple[Sessao, Usuario]] = Depends(get_current_auth),
    session: Session = Depends(get_session),
):
    guard = _guard_admin(request, auth)
    if isinstance(guard, RedirectResponse):
        return guard
    sess, user = guard
    settings = request.app.state.settings
    ctx = build_page_base_ctx(request, sess, user, session, "admin")
    ctx.update(
        {
            "drivers": list_visible_drivers(debug=settings.debug),
            "local_roots": settings.local_photo_roots,
            "drive_info": get_service_account_info(settings.gdrive_service_account_file),
            "cfg": get_effective_config(session, settings),
        }
    )
    return templates.TemplateResponse(request, "admin/first_setup.html", ctx)


@router.get("/admin", response_class=HTMLResponse)
def page_admin_dashboard(
    request: Request,
    auth: Optional[tuple[Sessao, Usuario]] = Depends(get_current_auth),
    session: Session = Depends(get_session),
):
    guard = _guard_admin(request, auth)
    if isinstance(guard, RedirectResponse):
        return guard
    sess, user = guard
    mgr = getattr(request.app.state, "camera_manager", None)
    painel = get_admin_dashboard_data(session, request.app.state.settings, mgr)
    ctx = build_page_base_ctx(request, sess, user, session, "admin")
    ctx.update({"painel": painel})
    return templates.TemplateResponse(request, "admin/dashboard.html", ctx)


@router.get("/admin/cameras", response_class=HTMLResponse)
def page_admin_cameras(
    request: Request,
    arquivadas: bool = False,
    auth: Optional[tuple[Sessao, Usuario]] = Depends(get_current_auth),
    session: Session = Depends(get_session),
):
    guard = _guard_admin(request, auth)
    if isinstance(guard, RedirectResponse):
        return guard
    sess, user = guard
    cams = list_cameras(session, include_archived=arquivadas)
    mgr = getattr(request.app.state, "camera_manager", None)
    settings = request.app.state.settings
    items = [
        serialize_camera(c, settings, mgr.get_camera_status(c.id) if mgr else None)
        for c in cams
    ]
    ctx = build_page_base_ctx(request, sess, user, session, "cameras")
    ctx.update({"cameras": items, "mostrar_arquivadas": arquivadas})
    return templates.TemplateResponse(request, "admin/cameras_list.html", ctx)


@router.get("/admin/cameras/nova", response_class=HTMLResponse)
def page_admin_camera_wizard(
    request: Request,
    driver: str = "yoosee",
    host: str = "",
    porta_rtsp: Optional[int] = None,
    porta_onvif: Optional[int] = None,
    endpoint: str = "",
    auth: Optional[tuple[Sessao, Usuario]] = Depends(get_current_auth),
    session: Session = Depends(get_session),
):
    guard = _guard_admin(request, auth)
    if isinstance(guard, RedirectResponse):
        return guard
    sess, user = guard
    settings = request.app.state.settings
    drivers = list_visible_drivers(debug=settings.debug)
    ctx = build_page_base_ctx(request, sess, user, session, "cameras")
    ctx.update(
        {
            "drivers": drivers,
            "drivers_json": json.dumps(drivers, ensure_ascii=False),
            "prefill": {
                "driver": driver,
                "host": host,
                "porta_rtsp": porta_rtsp,
                "porta_onvif": porta_onvif,
                "endpoint": endpoint,
            },
        }
    )
    return templates.TemplateResponse(request, "admin/camera_wizard.html", ctx)


@router.get("/admin/cameras/descobrir", response_class=HTMLResponse)
def page_admin_camera_discover(
    request: Request,
    auth: Optional[tuple[Sessao, Usuario]] = Depends(get_current_auth),
    session: Session = Depends(get_session),
):
    guard = _guard_admin(request, auth)
    if isinstance(guard, RedirectResponse):
        return guard
    sess, user = guard
    ctx = build_page_base_ctx(request, sess, user, session, "cameras")
    return templates.TemplateResponse(request, "admin/camera_discover.html", ctx)


@router.get("/admin/cameras/{camera_id}", response_class=HTMLResponse)
def page_admin_camera_edit(
    camera_id: int,
    request: Request,
    auth: Optional[tuple[Sessao, Usuario]] = Depends(get_current_auth),
    session: Session = Depends(get_session),
):
    guard = _guard_admin(request, auth)
    if isinstance(guard, RedirectResponse):
        return guard
    sess, user = guard
    cam = session.get(Camera, camera_id)
    if cam is None:
        raise HTTPException(status_code=404, detail="Câmera não encontrada.")
    mgr = getattr(request.app.state, "camera_manager", None)
    settings = request.app.state.settings
    drivers = list_visible_drivers(debug=settings.debug)
    cam_data = serialize_camera(cam, settings, mgr.get_camera_status(cam.id) if mgr else None)
    ctx = build_page_base_ctx(request, sess, user, session, "cameras")
    ctx.update(
        {
            "cam": cam_data,
            "drivers": drivers,
            "drivers_json": json.dumps(drivers, ensure_ascii=False),
        }
    )
    return templates.TemplateResponse(request, "admin/camera_edit.html", ctx)


@router.get("/admin/usuarios", response_class=HTMLResponse)
def page_admin_users(
    request: Request,
    auth: Optional[tuple[Sessao, Usuario]] = Depends(get_current_auth),
    session: Session = Depends(get_session),
):
    guard = _guard_admin(request, auth)
    if isinstance(guard, RedirectResponse):
        return guard
    sess, user = guard
    users = list_users_detailed(session, request.app.state.settings)
    cams = list_cameras(session, include_archived=False)
    ctx = build_page_base_ctx(request, sess, user, session, "users")
    ctx.update({"users": users, "cameras": cams})
    return templates.TemplateResponse(request, "admin/users.html", ctx)


@router.get("/admin/rotular", response_class=HTMLResponse)
def page_admin_label(
    request: Request,
    origem: Optional[str] = None,
    modo: Optional[str] = None,
    status: Optional[str] = None,
    com_sugestao: Optional[str] = None,
    fonte_id: Optional[str] = None,
    page: int = Query(default=1, ge=1),
    auth: Optional[tuple[Sessao, Usuario]] = Depends(get_current_auth),
    session: Session = Depends(get_session),
):
    guard = _guard_admin(request, auth)
    if isinstance(guard, RedirectResponse):
        return guard
    sess, user = guard

    sug_bool: Optional[bool] = None
    if com_sugestao == "true":
        sug_bool = True
    elif com_sugestao == "false":
        sug_bool = False
    fid = int(fonte_id) if fonte_id and fonte_id.isdigit() else None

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

    ctx = build_page_base_ctx(request, sess, user, session, "label")
    ctx.update(
        {
            "clusters": clusters,
            "total": data["total"],
            "page": data["page"],
            "page_size": data["page_size"],
            "people": list_people_with_counts(session),
            "sources": list_sources(session),
            "filters": {
                "origem": origem or "",
                "modo": modo or "",
                "status": status or "",
                "com_sugestao": com_sugestao or "",
                "fonte_id": fonte_id or "",
            },
        }
    )
    return templates.TemplateResponse(request, "pages/label.html", ctx)


@router.get("/admin/pessoas", response_class=HTMLResponse)
def page_admin_people(
    request: Request,
    auth: Optional[tuple[Sessao, Usuario]] = Depends(get_current_auth),
    session: Session = Depends(get_session),
):
    guard = _guard_admin(request, auth)
    if isinstance(guard, RedirectResponse):
        return guard
    sess, user = guard
    ctx = build_page_base_ctx(request, sess, user, session, "people")
    ctx.update({"people": list_people_with_counts(session)})
    return templates.TemplateResponse(request, "pages/people.html", ctx)


@router.get("/admin/pessoas/{pessoa_id}", response_class=HTMLResponse)
def page_admin_person_detail(
    pessoa_id: int,
    request: Request,
    auth: Optional[tuple[Sessao, Usuario]] = Depends(get_current_auth),
    session: Session = Depends(get_session),
):
    guard = _guard_admin(request, auth)
    if isinstance(guard, RedirectResponse):
        return guard
    sess, user = guard
    person, faces = get_person_faces(session, pessoa_id)
    ctx = build_page_base_ctx(request, sess, user, session, "people")
    ctx.update({"person": person, "faces": faces})
    return templates.TemplateResponse(request, "pages/person_detail.html", ctx)


def _cameras_para_cadastro(session: Session) -> list[dict]:
    """Câmeras habilitadas que podem servir de fonte de imagem no cadastro guiado."""
    cams = session.exec(
        select(Camera)
        .where(Camera.habilitada == True, Camera.arquivada == False)  # noqa: E712
        .order_by(Camera.ordem, Camera.nome)
    ).all()
    return [{"id": c.id, "nome": c.nome} for c in cams]


@router.get("/admin/cadastrar-pessoa", response_class=HTMLResponse)
def page_admin_enroll_new_person(
    request: Request,
    auth: Optional[tuple[Sessao, Usuario]] = Depends(get_current_auth),
    session: Session = Depends(get_session),
):
    """Menu "Cadastrar pessoa": digita o nome e já abre a câmera para o cadastro guiado."""
    guard = _guard_admin(request, auth)
    if isinstance(guard, RedirectResponse):
        return guard
    sess, user = guard
    ctx = build_page_base_ctx(request, sess, user, session, "enroll")
    ativos = [p for p in list_people_with_counts(session) if p.get("ativo", True)]
    ctx.update({"person": None, "people": ativos, "cameras_cadastro": _cameras_para_cadastro(session)})
    return templates.TemplateResponse(request, "pages/enrollment.html", ctx)


@router.get("/admin/pessoas/{pessoa_id}/cadastro-guiado", response_class=HTMLResponse)
def page_admin_guided_enrollment(
    pessoa_id: int,
    request: Request,
    auth: Optional[tuple[Sessao, Usuario]] = Depends(get_current_auth),
    session: Session = Depends(get_session),
):
    guard = _guard_admin(request, auth)
    if isinstance(guard, RedirectResponse):
        return guard
    sess, user = guard
    person = session.get(Pessoa, pessoa_id)
    if person is None or not person.ativo:
        raise HTTPException(status_code=404, detail="Pessoa não encontrada.")
    ctx = build_page_base_ctx(request, sess, user, session, "people")
    ctx.update({"person": person, "cameras_cadastro": _cameras_para_cadastro(session)})
    return templates.TemplateResponse(request, "pages/enrollment.html", ctx)


@router.get("/admin/enviar", response_class=HTMLResponse)
def page_admin_upload(
    request: Request,
    auth: Optional[tuple[Sessao, Usuario]] = Depends(get_current_auth),
    session: Session = Depends(get_session),
):
    guard = _guard_admin(request, auth)
    if isinstance(guard, RedirectResponse):
        return guard
    sess, user = guard
    ctx = build_page_base_ctx(request, sess, user, session, "upload")
    ctx.update(
        {
            "people": list_people_with_counts(session),
            "max_mb": request.app.state.settings.upload_max_mb,
            "max_files": request.app.state.settings.upload_max_files,
        }
    )
    return templates.TemplateResponse(request, "pages/upload.html", ctx)


@router.get("/camera-navegador", response_class=HTMLResponse)
def page_browser_camera(
    request: Request,
    auth: Optional[tuple[Sessao, Usuario]] = Depends(get_current_auth),
    session: Session = Depends(get_session),
):
    guard = _guard_admin(request, auth)
    if isinstance(guard, RedirectResponse):
        return guard
    sess, user = guard
    ctx = build_page_base_ctx(request, sess, user, session, "browser_camera")
    return templates.TemplateResponse(request, "pages/browser_camera.html", ctx)


@router.get("/admin/desempenho", response_class=HTMLResponse)
def page_admin_performance(
    request: Request,
    auth: Optional[tuple[Sessao, Usuario]] = Depends(get_current_auth),
    session: Session = Depends(get_session),
):
    guard = _guard_admin(request, auth)
    if isinstance(guard, RedirectResponse):
        return guard
    sess, user = guard

    dia = session.exec(
        select(Avaliacao).where(Avaliacao.modo == "dia").order_by(Avaliacao.criado_em.desc())
    ).first()
    noite = session.exec(
        select(Avaliacao).where(Avaliacao.modo == "noite").order_by(Avaliacao.criado_em.desc())
    ).first()
    history = session.exec(select(Avaliacao).order_by(Avaliacao.criado_em.asc())).all()
    production = compute_production_metrics(session, dias=30)
    people = list_people_with_counts(session)
    low_night_people = [p for p in people if p["ativo"] and p["rostos_noite"] < 5]

    def _parse(ev: Avaliacao | None):
        if ev is None:
            return None
        return {"obj": ev, "detalhes": json.loads(ev.detalhes)}

    tz_name = request.app.state.settings.timezone
    ctx = build_page_base_ctx(request, sess, user, session, "performance")
    ctx.update(
        {
            "dia": _parse(dia),
            "noite": _parse(noite),
            "history_json": json.dumps(
                [
                    {
                        "data": to_local(ensure_utc(h.criado_em), tz_name).strftime("%d/%m %H:%M"),
                        "modo": h.modo,
                        "acuracia": round(h.acuracia * 100, 1) if h.acuracia is not None else None,
                    }
                    for h in history
                ]
            ),
            "production": production,
            "low_night_people": low_night_people,
        }
    )
    return templates.TemplateResponse(request, "pages/performance.html", ctx)


@router.get("/admin/fontes", response_class=HTMLResponse)
def page_admin_sources(
    request: Request,
    auth: Optional[tuple[Sessao, Usuario]] = Depends(get_current_auth),
    session: Session = Depends(get_session),
):
    guard = _guard_admin(request, auth)
    if isinstance(guard, RedirectResponse):
        return guard
    sess, user = guard
    settings = request.app.state.settings
    ctx = build_page_base_ctx(request, sess, user, session, "sources")
    ctx.update(
        {
            "sources": list_sources(session),
            "history": list_sync_history(session, page=1, page_size=10)["items"],
            "drive_info": get_service_account_info(settings.gdrive_service_account_file),
            "local_roots": settings.local_photo_roots,
        }
    )
    return templates.TemplateResponse(request, "admin/sources.html", ctx)


@router.get("/admin/config", response_class=HTMLResponse)
def page_admin_config(
    request: Request,
    tab: str = "reconhecimento",
    auth: Optional[tuple[Sessao, Usuario]] = Depends(get_current_auth),
    session: Session = Depends(get_session),
):
    guard = _guard_admin(request, auth)
    if isinstance(guard, RedirectResponse):
        return guard
    sess, user = guard
    settings = request.app.state.settings
    ctx = build_page_base_ctx(request, sess, user, session, "config")
    ctx.update(
        {
            "active_tab": tab,
            "cfg": get_effective_config(session, settings),
            "sources": list_sources(session),
            "sync_history": list_sync_history(session, page=1, page_size=10)["items"],
            "drive_info": get_service_account_info(settings.gdrive_service_account_file),
            "users": list_users_detailed(session, settings),
            "local_roots": settings.local_photo_roots,
        }
    )
    return templates.TemplateResponse(request, "pages/config.html", ctx)


@router.get("/admin/sistema", response_class=HTMLResponse)
def page_admin_system(
    request: Request,
    nivel: Optional[str] = None,
    texto: Optional[str] = None,
    linhas: int = Query(default=300, ge=1, le=2000),
    auth: Optional[tuple[Sessao, Usuario]] = Depends(get_current_auth),
    session: Session = Depends(get_session),
):
    guard = _guard_admin(request, auth)
    if isinstance(guard, RedirectResponse):
        return guard
    sess, user = guard
    settings = request.app.state.settings
    mgr = getattr(request.app.state, "camera_manager", None)
    ctx = build_page_base_ctx(request, sess, user, session, "system")
    ctx.update(
        {
            "status_info": get_system_status(settings, mgr),
            "logs": read_system_logs(settings, nivel=nivel, texto=texto, linhas=linhas),
            "backups": list_backups(settings),
            "log_filters": {"nivel": nivel or "", "texto": texto or "", "linhas": linhas},
        }
    )
    return templates.TemplateResponse(request, "admin/system.html", ctx)


@router.get("/admin/auditoria", response_class=HTMLResponse)
def page_admin_audit(
    request: Request,
    usuario_id: Optional[str] = None,
    acao: Optional[str] = None,
    page: int = Query(default=1, ge=1),
    auth: Optional[tuple[Sessao, Usuario]] = Depends(get_current_auth),
    session: Session = Depends(get_session),
):
    guard = _guard_admin(request, auth)
    if isinstance(guard, RedirectResponse):
        return guard
    sess, user = guard
    uid = int(usuario_id) if usuario_id and usuario_id.isdigit() else None
    data = list_audit_entries(session, usuario_id=uid, acao=acao or None, page=page, page_size=50)
    users = session.exec(select(Usuario).order_by(Usuario.nome)).all()
    ctx = build_page_base_ctx(request, sess, user, session, "audit")
    ctx.update(
        {
            "data": data,
            "users": users,
            "filters": {"usuario_id": usuario_id or "", "acao": acao or ""},
        }
    )
    return templates.TemplateResponse(request, "admin/audit.html", ctx)
