"""Controller administrativo de usuários (§3.1, §7)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlmodel import Session

from app.db.session import get_session
from app.models.entities import Usuario
from app.models.schemas import UserCreate, UserOut, UserUpdate
from app.security.csrf import verify_csrf
from app.security.deps import require_admin
from app.services.users_service import (
    create_user,
    list_users_detailed,
    reset_user_password,
    revoke_all_sessions_admin,
    unlock_user_account,
    update_user,
)

router = APIRouter(prefix="/api/usuarios", tags=["usuarios"])


@router.get("")
def api_list_users(
    request: Request,
    _: Usuario = Depends(require_admin),
    session: Session = Depends(get_session),
) -> list[dict]:
    return list_users_detailed(session, request.app.state.settings)


@router.post("", status_code=201)
def api_create_user(
    payload: UserCreate,
    _: None = Depends(verify_csrf),
    admin: Usuario = Depends(require_admin),
    session: Session = Depends(get_session),
) -> dict:
    u, temp_pwd = create_user(
        db=session,
        email=payload.email,
        nome=payload.nome,
        papel=payload.papel,
        admin_id=admin.id,
        senha=payload.senha,
        gerar_temporaria=payload.gerar_temporaria,
        exigir_troca=payload.exigir_troca,
        acesso_todas_cameras=payload.acesso_todas_cameras,
        camera_ids=payload.camera_ids,
    )
    return {
        "usuario": UserOut(
            id=u.id,
            email=u.email,
            nome=u.nome,
            papel=u.papel,
            ativo=u.ativo,
            trocar_senha=u.trocar_senha,
            acesso_todas_cameras=u.acesso_todas_cameras,
            criado_em=u.criado_em,
            ultimo_login_em=u.ultimo_login_em,
        ),
        "senha_temporaria": temp_pwd,
    }


@router.patch("/{usuario_id}", response_model=UserOut)
def api_update_user(
    usuario_id: int,
    payload: UserUpdate,
    _: None = Depends(verify_csrf),
    admin: Usuario = Depends(require_admin),
    session: Session = Depends(get_session),
) -> UserOut:
    u = update_user(
        db=session,
        target_user_id=usuario_id,
        admin_id=admin.id,
        nome=payload.nome,
        email=payload.email,
        papel=payload.papel,
        ativo=payload.ativo,
        acesso_todas_cameras=payload.acesso_todas_cameras,
        camera_ids=payload.camera_ids,
    )
    return UserOut(
        id=u.id,
        email=u.email,
        nome=u.nome,
        papel=u.papel,
        ativo=u.ativo,
        trocar_senha=u.trocar_senha,
        acesso_todas_cameras=u.acesso_todas_cameras,
        criado_em=u.criado_em,
        ultimo_login_em=u.ultimo_login_em,
    )


@router.post("/{usuario_id}/redefinir-senha")
def api_reset_user_password(
    usuario_id: int,
    _: None = Depends(verify_csrf),
    admin: Usuario = Depends(require_admin),
    session: Session = Depends(get_session),
) -> dict[str, str]:
    temp_pwd = reset_user_password(session, usuario_id, admin.id)
    return {"senha_temporaria": temp_pwd}


@router.post("/{usuario_id}/encerrar-sessoes")
def api_revoke_user_sessions(
    usuario_id: int,
    _: None = Depends(verify_csrf),
    admin: Usuario = Depends(require_admin),
    session: Session = Depends(get_session),
) -> dict[str, int]:
    count = revoke_all_sessions_admin(session, usuario_id, admin.id)
    return {"encerradas": count}


@router.post("/{usuario_id}/desbloquear")
def api_unlock_user(
    usuario_id: int,
    _: None = Depends(verify_csrf),
    admin: Usuario = Depends(require_admin),
    session: Session = Depends(get_session),
) -> dict[str, str]:
    unlock_user_account(session, usuario_id, admin.id)
    return {"status": "ok"}
