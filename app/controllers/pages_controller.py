"""Controller de páginas comuns: login, conta, ao vivo (grade), eventos e redirecionamentos 301."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Optional
from urllib.parse import urlencode, urlsplit
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlmodel import Session, select

from app.db.session import get_session
from app.models.entities import Camera, Sessao, Usuario
from app.security.csrf import (
    generate_login_csrf,
    set_login_csrf_cookie,
    verify_csrf,
    verify_login_csrf,
)
from app.security.deps import (
    cameras_permitidas,
    get_client_ip,
    get_current_auth,
    validate_next_url,
)
from app.security.sessions import clear_session_cookie, set_session_cookie
from app.services.auth_service import (
    authenticate_and_create_session,
    change_own_password,
    logout_session,
)
from app.services.cameras_service import list_cameras, serialize_camera
from app.services.config_service import alert_status, get_effective_config
from app.services.events_service import get_event_detail, list_events
from app.services.people_service import list_people_with_counts
from app.services.users_service import list_own_sessions
from app.views import templates

router = APIRouter(tags=["paginas"])


def build_page_base_ctx(
    request: Request,
    sess: Sessao,
    user: Usuario,
    session: Session,
    active_page: str,
) -> dict:
    settings = request.app.state.settings
    cfg = get_effective_config(session, settings)
    mgr = getattr(request.app.state, "camera_manager", None)
    allowed = cameras_permitidas(user, session)
    cam_counts = (
        mgr.get_summary_counts(allowed)
        if mgr is not None
        else {"total": 0, "online": 0, "offline": 0, "desabilitadas": 0}
    )
    return {
        "user": user,
        "active_page": active_page,
        "csrf_token": sess.csrf_token,
        "cam_counts": cam_counts,
        "nome_sistema": cfg.get("nome_sistema") or "Visão Casa",
        "tz": settings.timezone,
    }


def _guard_page_auth(
    request: Request,
    auth: Optional[tuple[Sessao, Usuario]],
) -> tuple[Sessao, Usuario] | RedirectResponse:
    if auth is None:
        next_path = validate_next_url(request.url.path)
        return RedirectResponse(url=f"/login?next={next_path}", status_code=303)
    sess, user = auth
    if user.trocar_senha and request.url.path != "/conta/trocar-senha":
        return RedirectResponse(url="/conta/trocar-senha", status_code=303)
    return sess, user


@router.get("/login", response_class=HTMLResponse)
def page_login(
    request: Request,
    next: Optional[str] = None,
    auth: Optional[tuple[Sessao, Usuario]] = Depends(get_current_auth),
    session: Session = Depends(get_session),
):
    if auth is not None:
        _, user = auth
        if user.trocar_senha:
            return RedirectResponse(url="/conta/trocar-senha", status_code=303)
        return RedirectResponse(url="/", status_code=303)

    settings = request.app.state.settings
    cfg = get_effective_config(session, settings)
    has_users = session.exec(select(Usuario.id)).first() is not None
    csrf_login = generate_login_csrf()
    resp = templates.TemplateResponse(
        request,
        "auth/login.html",
        {
            "csrf_token": csrf_login,
            "erro": None,
            "email": "",
            "next_url": validate_next_url(next),
            "has_users": has_users,
            "nome_sistema": cfg.get("nome_sistema") or "Visão Casa",
            "user": None,
        },
    )
    set_login_csrf_cookie(resp, csrf_login, settings, request=request)
    return resp


@router.post("/login", response_class=HTMLResponse)
def page_login_submit(
    request: Request,
    email: str = Form(...),
    senha: str = Form(...),
    lembrar: Optional[str] = Form(default=None),
    next_url: Optional[str] = Form(default="/"),
    _: None = Depends(verify_login_csrf),
    session: Session = Depends(get_session),
):
    settings = request.app.state.settings
    remember_bool = bool(lembrar)
    safe_next = validate_next_url(next_url)

    try:
        user, sess, raw_token = authenticate_and_create_session(
            db=session,
            email=email,
            password=senha,
            lembrar=remember_bool,
            ip=get_client_ip(request),
            user_agent=request.headers.get("User-Agent"),
            settings=settings,
        )
    except HTTPException as exc:
        cfg = get_effective_config(session, settings)
        has_users = session.exec(select(Usuario.id)).first() is not None
        csrf_login = generate_login_csrf()
        resp = templates.TemplateResponse(
            request,
            "auth/login.html",
            {
                "csrf_token": csrf_login,
                "erro": exc.detail,
                "email": email,
                "next_url": safe_next,
                "has_users": has_users,
                "nome_sistema": cfg.get("nome_sistema") or "Visão Casa",
                "user": None,
            },
            status_code=exc.status_code,
        )
        set_login_csrf_cookie(resp, csrf_login, settings, request=request)
        return resp

    if user.trocar_senha:
        target = "/conta/trocar-senha"
    elif user.papel == "admin" and session.exec(select(Camera.id)).first() is None:
        target = "/primeiro-acesso"
    else:
        target = safe_next

    resp = RedirectResponse(url=target, status_code=303)
    set_session_cookie(resp, raw_token, remember_bool, settings, request=request)
    return resp


@router.post("/logout")
def page_logout(
    _: None = Depends(verify_csrf),
    auth: Optional[tuple[Sessao, Usuario]] = Depends(get_current_auth),
    session: Session = Depends(get_session),
):
    resp = RedirectResponse(url="/login", status_code=303)
    if auth is not None:
        sess, user = auth
        logout_session(session, sess, user)
    clear_session_cookie(resp)
    return resp


@router.get("/conta/trocar-senha", response_class=HTMLResponse)
def page_change_password(
    request: Request,
    auth: Optional[tuple[Sessao, Usuario]] = Depends(get_current_auth),
    session: Session = Depends(get_session),
):
    if auth is None:
        return RedirectResponse(url="/login", status_code=303)
    sess, user = auth
    ctx = build_page_base_ctx(request, sess, user, session, "account")
    ctx.update({"erro": None, "obrigatoria": user.trocar_senha})
    return templates.TemplateResponse(request, "auth/change_password.html", ctx)


@router.post("/conta/trocar-senha", response_class=HTMLResponse)
def page_change_password_submit(
    request: Request,
    senha_atual: str = Form(...),
    senha_nova: str = Form(...),
    senha_confirm: str = Form(...),
    _: None = Depends(verify_csrf),
    auth: Optional[tuple[Sessao, Usuario]] = Depends(get_current_auth),
    session: Session = Depends(get_session),
):
    if auth is None:
        return RedirectResponse(url="/login", status_code=303)
    sess, user = auth
    if senha_nova != senha_confirm:
        ctx = build_page_base_ctx(request, sess, user, session, "account")
        ctx.update({"erro": "A nova senha e a confirmação não conferem.", "obrigatoria": user.trocar_senha})
        return templates.TemplateResponse(request, "auth/change_password.html", ctx, status_code=400)

    try:
        change_own_password(session, user, sess, senha_atual, senha_nova)
    except HTTPException as exc:
        ctx = build_page_base_ctx(request, sess, user, session, "account")
        ctx.update({"erro": exc.detail, "obrigatoria": user.trocar_senha})
        return templates.TemplateResponse(request, "auth/change_password.html", ctx, status_code=exc.status_code)

    return RedirectResponse(url="/", status_code=303)


@router.get("/conta", response_class=HTMLResponse)
def page_account(
    request: Request,
    auth: Optional[tuple[Sessao, Usuario]] = Depends(get_current_auth),
    session: Session = Depends(get_session),
):
    guard = _guard_page_auth(request, auth)
    if isinstance(guard, RedirectResponse):
        return guard
    sess, user = guard
    sessions_list = list_own_sessions(session, user, sess)
    ctx = build_page_base_ctx(request, sess, user, session, "account")
    ctx.update({"sessoes": sessions_list})
    return templates.TemplateResponse(request, "account/profile.html", ctx)


@router.get("/", response_class=HTMLResponse)
def page_live(
    request: Request,
    auth: Optional[tuple[Sessao, Usuario]] = Depends(get_current_auth),
    session: Session = Depends(get_session),
):
    guard = _guard_page_auth(request, auth)
    if isinstance(guard, RedirectResponse):
        return guard
    sess, user = guard

    allowed = cameras_permitidas(user, session)
    cams = list_cameras(session, include_archived=False, allowed_ids=allowed)
    mgr = getattr(request.app.state, "camera_manager", None)
    settings = request.app.state.settings
    cam_items = [
        serialize_camera(c, settings, mgr.get_camera_status(c.id) if mgr else None)
        for c in cams
    ]

    people = list_people_with_counts(session)
    has_min_gallery = any(
        p["ativo"] and max(p["rostos_dia"], p["rostos_noite"]) >= 3 for p in people
    )
    recent = list_events(session, allowed_camera_ids=allowed, page=1, page_size=5)
    alerts = list_events(session, allowed_camera_ids=allowed, alerta_enviado=True, page_size=1)
    cfg = get_effective_config(session, settings)

    ctx = build_page_base_ctx(request, sess, user, session, "live")
    ctx.update(
        {
            "cameras": cam_items,
            "events": recent["items"],
            "ultimo_alerta": next(iter(alerts["items"]), None),
            "alert_status": alert_status(cfg, settings.timezone),
            "has_min_gallery": has_min_gallery,
        }
    )
    return templates.TemplateResponse(request, "pages/live.html", ctx)


@router.get("/eventos", response_class=HTMLResponse)
def page_events(
    request: Request,
    tipo: Optional[str] = None,
    modo: Optional[str] = None,
    revisado: Optional[str] = None,
    pessoa_id: Optional[str] = None,
    camera_id: Optional[str] = None,
    de: Optional[str] = None,
    ate: Optional[str] = None,
    dia: Optional[str] = None,
    alerta: Optional[str] = None,
    page: int = Query(default=1, ge=1),
    auth: Optional[tuple[Sessao, Usuario]] = Depends(get_current_auth),
    session: Session = Depends(get_session),
):
    guard = _guard_page_auth(request, auth)
    if isinstance(guard, RedirectResponse):
        return guard
    sess, user = guard

    rev_bool: Optional[bool] = None
    if revisado == "true":
        rev_bool = True
    elif revisado == "false":
        rev_bool = False
    pid_int = int(pessoa_id) if pessoa_id and pessoa_id.isdigit() else None
    cid_int = int(camera_id) if camera_id and camera_id.isdigit() else None
    alert_filter = {"true": True, "false": False}.get(alerta)
    try:
        de_dt = datetime.fromisoformat(de) if de else None
        ate_dt = datetime.fromisoformat(ate) if ate else None
        day_end = None
        if dia:
            local_day = date.fromisoformat(dia)
            tz = ZoneInfo(request.app.state.settings.timezone)
            de_dt = datetime.combine(local_day, time.min, tz)
            day_end = datetime.combine(local_day + timedelta(days=1), time.min, tz)
            dia = local_day.isoformat()
            ate_dt = None
    except (ValueError, OverflowError) as exc:
        raise HTTPException(status_code=400, detail="Informe uma data válida.") from exc

    allowed = cameras_permitidas(user, session)
    data = list_events(
        session=session,
        tipo=tipo or None,
        modo=modo or None,
        revisado=rev_bool,
        pessoa_id=pid_int,
        camera_id=cid_int,
        allowed_camera_ids=allowed,
        de=de_dt,
        ate=ate_dt,
        antes_de=day_end,
        alerta_enviado=alert_filter,
        page=page,
        page_size=30,
    )
    people = list_people_with_counts(session)
    cams = list_cameras(session, include_archived=True, allowed_ids=allowed)
    ctx = build_page_base_ctx(request, sess, user, session, "events")
    filters = {
        "tipo": tipo or "",
        "modo": modo or "",
        "revisado": revisado or "",
        "pessoa_id": pessoa_id or "",
        "camera_id": camera_id or "",
        "de": de or "",
        "ate": ate or "",
        "dia": dia or "",
        "alerta": alerta if alert_filter is not None else "",
    }
    active_filters = {key: value for key, value in filters.items() if value}
    last_page = max(1, (data["total"] + data["page_size"] - 1) // data["page_size"])
    if page > last_page:
        query = urlencode(dict(active_filters, page=last_page))
        return RedirectResponse(f"/eventos?{query}", status_code=303)
    current_list = f"/eventos?{urlencode(dict(active_filters, page=page))}"
    ctx.update(
        {
            "data": data,
            "people": people,
            "cameras": cams,
            "filters": filters,
            "return_query": urlencode({"voltar": current_list}),
            "last_page": last_page,
            "previous_url": f"/eventos?{urlencode(dict(active_filters, page=page - 1))}",
            "next_url": f"/eventos?{urlencode(dict(active_filters, page=page + 1))}",
        }
    )
    return templates.TemplateResponse(request, "pages/events.html", ctx)


@router.get("/eventos/{evento_id}", response_class=HTMLResponse)
def page_event_detail(
    evento_id: int,
    request: Request,
    voltar: str = "/eventos",
    auth: Optional[tuple[Sessao, Usuario]] = Depends(get_current_auth),
    session: Session = Depends(get_session),
):
    guard = _guard_page_auth(request, auth)
    if isinstance(guard, RedirectResponse):
        return guard
    sess, user = guard

    allowed = cameras_permitidas(user, session)
    evento = get_event_detail(session, evento_id, allowed_camera_ids=allowed)
    people = list_people_with_counts(session)
    ctx = build_page_base_ctx(request, sess, user, session, "events")
    safe_path = validate_next_url(voltar)
    back_url = safe_path if urlsplit(safe_path).path in {"/eventos", "/"} else "/eventos"
    ctx.update({
        "evento": evento,
        "people": [person for person in people if person["ativo"]],
        "back_url": back_url,
    })
    return templates.TemplateResponse(request, "pages/event_detail.html", ctx)


# Redirecionamentos 301 das rotas administrativas antigas para /admin/*
@router.get("/rotular")
def redirect_old_rotular():
    return RedirectResponse(url="/admin/rotular", status_code=301)


@router.get("/pessoas")
def redirect_old_pessoas():
    return RedirectResponse(url="/admin/pessoas", status_code=301)


@router.get("/pessoas/{pessoa_id}")
def redirect_old_pessoa_detail(pessoa_id: int):
    return RedirectResponse(url=f"/admin/pessoas/{pessoa_id}", status_code=301)


@router.get("/enviar")
def redirect_old_enviar():
    return RedirectResponse(url="/admin/enviar", status_code=301)


@router.get("/desempenho")
def redirect_old_desempenho():
    return RedirectResponse(url="/admin/desempenho", status_code=301)


@router.get("/config")
def redirect_old_config():
    return RedirectResponse(url="/admin/config", status_code=301)
