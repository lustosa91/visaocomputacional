"""Controller de autenticação e Minha Conta (/api/auth/*, /api/conta/*)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request, Response
from sqlmodel import Session

from app.db.session import get_session
from app.models.entities import Sessao, Usuario
from app.models.schemas import AccountUpdateRequest, ChangePasswordRequest, LoginRequest, UserOut
from app.security.csrf import verify_csrf, verify_login_csrf
from app.security.deps import (
    get_client_ip,
    get_current_auth,
    require_user,
    require_user_allow_password_change,
)
from app.security.sessions import clear_session_cookie, set_session_cookie
from app.services.auth_service import (
    authenticate_and_create_session,
    change_own_password,
    logout_session,
)
from app.services.users_service import (
    list_own_sessions,
    revoke_other_own_sessions,
    revoke_own_session,
)
from app.timeutil import utc_now

router = APIRouter(tags=["auth"])


@router.post("/api/auth/login")
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    _: None = Depends(verify_login_csrf),
    session: Session = Depends(get_session),
) -> dict:
    settings = request.app.state.settings
    user, sess, raw_token = authenticate_and_create_session(
        db=session,
        email=payload.email,
        password=payload.senha,
        lembrar=payload.lembrar,
        ip=get_client_ip(request),
        user_agent=request.headers.get("User-Agent"),
        settings=settings,
    )
    set_session_cookie(response, raw_token, payload.lembrar, settings, request=request)
    return {
        "usuario": UserOut(
            id=user.id,
            email=user.email,
            nome=user.nome,
            papel=user.papel,
            ativo=user.ativo,
            trocar_senha=user.trocar_senha,
            acesso_todas_cameras=user.acesso_todas_cameras,
            criado_em=user.criado_em,
            ultimo_login_em=user.ultimo_login_em,
        ),
        "trocar_senha": user.trocar_senha,
        "csrf_token": sess.csrf_token,
    }


@router.post("/api/auth/logout")
def logout(
    response: Response,
    _: None = Depends(verify_csrf),
    auth: tuple[Sessao, Usuario] = Depends(get_current_auth),
    session: Session = Depends(get_session),
) -> dict[str, str]:
    sess, user = auth
    logout_session(session, sess, user)
    clear_session_cookie(response)
    return {"status": "ok"}


@router.get("/api/auth/me", response_model=UserOut)
def me(user: Usuario = Depends(require_user)) -> UserOut:
    return UserOut(
        id=user.id,
        email=user.email,
        nome=user.nome,
        papel=user.papel,
        ativo=user.ativo,
        trocar_senha=user.trocar_senha,
        acesso_todas_cameras=user.acesso_todas_cameras,
        criado_em=user.criado_em,
        ultimo_login_em=user.ultimo_login_em,
    )


@router.post("/api/conta/trocar-senha")
def api_change_password(
    payload: ChangePasswordRequest,
    _: None = Depends(verify_csrf),
    user: Usuario = Depends(require_user_allow_password_change),
    auth: tuple[Sessao, Usuario] = Depends(get_current_auth),
    session: Session = Depends(get_session),
) -> dict[str, str]:
    sess, _ = auth
    change_own_password(
        db=session,
        user=user,
        current_session=sess,
        senha_atual=payload.senha_atual,
        senha_nova=payload.senha_nova,
    )
    return {"status": "ok"}


@router.patch("/api/conta")
def api_update_account(
    payload: AccountUpdateRequest,
    _: None = Depends(verify_csrf),
    user: Usuario = Depends(require_user),
    session: Session = Depends(get_session),
) -> dict[str, str]:
    user.nome = payload.nome.strip()
    user.atualizado_em = utc_now()
    session.add(user)
    session.commit()
    return {"status": "ok", "nome": user.nome}


@router.get("/api/conta/sessoes")
def api_list_own_sessions(
    user: Usuario = Depends(require_user),
    auth: tuple[Sessao, Usuario] = Depends(get_current_auth),
    session: Session = Depends(get_session),
) -> list[dict]:
    sess, _ = auth
    return list_own_sessions(session, user, sess)


@router.delete("/api/conta/sessoes/{sessao_id}")
def api_revoke_own_session(
    sessao_id: int,
    _: None = Depends(verify_csrf),
    user: Usuario = Depends(require_user),
    session: Session = Depends(get_session),
) -> dict[str, str]:
    revoke_own_session(session, user, sessao_id)
    return {"status": "ok"}


@router.post("/api/conta/sessoes/encerrar-outras")
def api_revoke_other_sessions(
    _: None = Depends(verify_csrf),
    user: Usuario = Depends(require_user),
    auth: tuple[Sessao, Usuario] = Depends(get_current_auth),
    session: Session = Depends(get_session),
) -> dict[str, int]:
    sess, _ = auth
    count = revoke_other_own_sessions(session, user, sess)
    return {"encerradas": count}
