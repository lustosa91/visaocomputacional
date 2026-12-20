"""Serviço de gerenciamento de usuários, permissões por câmera e Minha Conta (§3)."""

from __future__ import annotations

from typing import Any, Optional

from fastapi import HTTPException, status
from sqlmodel import Session, select

from app.config import Settings
from app.models.entities import Camera, Sessao, Usuario, UsuarioCamera
from app.security.passwords import (
    generate_temp_password,
    hash_password,
    validate_password_policy,
)
from app.security.ratelimit import get_locked_emails_any_ip
from app.security.sessions import revoke_session, revoke_user_sessions, summarize_user_agent
from app.services.audit_service import log_audit
from app.timeutil import ensure_utc, utc_now


def _set_user_cameras(db: Session, usuario_id: int, camera_ids: list[int]) -> None:
    existing = db.exec(
        select(UsuarioCamera).where(UsuarioCamera.usuario_id == usuario_id)
    ).all()
    for row in existing:
        db.delete(row)
    db.flush()

    unique_ids = list(dict.fromkeys(camera_ids))
    if not unique_ids:
        return

    valid_cams = set(
        db.exec(select(Camera.id).where(Camera.id.in_(unique_ids), Camera.arquivada.is_(False))).all()
    )
    for cid in unique_ids:
        if cid in valid_cams:
            db.add(UsuarioCamera(usuario_id=usuario_id, camera_id=cid))


def list_users_detailed(db: Session, settings: Settings) -> list[dict[str, Any]]:
    users = list(db.exec(select(Usuario).order_by(Usuario.nome)).all())
    now = utc_now()
    active_sessions = db.exec(
        select(Sessao).where(Sessao.revogada.is_(False), Sessao.expira_em > now)
    ).all()
    sess_counts: dict[int, int] = {}
    for s in active_sessions:
        sess_counts[s.usuario_id] = sess_counts.get(s.usuario_id, 0) + 1

    cam_links = db.exec(select(UsuarioCamera)).all()
    cams_by_user: dict[int, list[int]] = {}
    for link in cam_links:
        cams_by_user.setdefault(link.usuario_id, []).append(link.camera_id)

    locked_emails = get_locked_emails_any_ip(db, users, settings)
    result: list[dict[str, Any]] = []
    for u in users:
        blocked = u.email in locked_emails
        result.append(
            {
                "id": u.id,
                "email": u.email,
                "nome": u.nome,
                "papel": u.papel,
                "ativo": u.ativo,
                "trocar_senha": u.trocar_senha,
                "acesso_todas_cameras": u.acesso_todas_cameras,
                "camera_ids": cams_by_user.get(u.id, []),
                "criado_em": u.criado_em,
                "ultimo_login_em": u.ultimo_login_em,
                "sessoes_ativas": sess_counts.get(u.id, 0),
                "bloqueado": blocked,
            }
        )
    return result


def create_user(
    db: Session,
    email: str,
    nome: str,
    papel: str,
    admin_id: int,
    senha: str | None = None,
    gerar_temporaria: bool = False,
    exigir_troca: bool = True,
    acesso_todas_cameras: bool = True,
    camera_ids: list[int] | None = None,
) -> tuple[Usuario, Optional[str]]:
    norm_email = (email or "").strip().lower().replace(" ", "")
    if not norm_email or "@" not in norm_email:
        raise HTTPException(status_code=400, detail="Informe um e-mail válido.")
    if not nome.strip():
        raise HTTPException(status_code=400, detail="Informe o nome do usuário.")

    existing = db.exec(select(Usuario).where(Usuario.email == norm_email)).first()
    if existing is not None:
        raise HTTPException(status_code=400, detail="Já existe um usuário com este e-mail.")

    temp_pwd: Optional[str] = None
    if gerar_temporaria or not senha:
        temp_pwd = generate_temp_password(14)
        plain_pwd = temp_pwd
        exigir_troca = True
    else:
        plain_pwd = senha
        try:
            validate_password_policy(plain_pwd, norm_email)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    now = utc_now()
    user = Usuario(
        email=norm_email,
        nome=nome.strip(),
        senha_hash=hash_password(plain_pwd),
        papel=papel,
        ativo=True,
        trocar_senha=exigir_troca,
        acesso_todas_cameras=True if papel == "admin" else acesso_todas_cameras,
        criado_em=now,
        atualizado_em=now,
        senha_alterada_em=now,
    )
    db.add(user)
    db.flush()

    if papel == "visualizador" and not acesso_todas_cameras:
        _set_user_cameras(db, user.id, camera_ids or [])

    log_audit(
        db,
        acao="criar_usuario",
        usuario_id=admin_id,
        detalhe={"usuario_id": user.id, "email": user.email, "papel": user.papel},
    )
    db.commit()
    db.refresh(user)
    return user, temp_pwd


def update_user(
    db: Session,
    target_user_id: int,
    admin_id: int,
    nome: str | None = None,
    email: str | None = None,
    papel: str | None = None,
    ativo: bool | None = None,
    acesso_todas_cameras: bool | None = None,
    camera_ids: list[int] | None = None,
) -> Usuario:
    user = db.get(Usuario, target_user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="Usuário não encontrado.")

    if target_user_id == admin_id and ativo is False:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Você não pode desativar a própria conta.",
        )

    if target_user_id == admin_id and papel is not None and papel != "admin":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Você não pode rebaixar o próprio papel de administrador.",
        )

    removing_admin = (
        user.papel == "admin"
        and user.ativo
        and ((ativo is False) or (papel is not None and papel != "admin"))
    )
    if removing_admin:
        active_admins = db.exec(
            select(Usuario).where(Usuario.papel == "admin", Usuario.ativo.is_(True))
        ).all()
        if len(active_admins) <= 1:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Não é possível remover ou desativar o último administrador ativo.",
            )

    should_revoke_sessions = False

    if nome is not None and nome.strip():
        user.nome = nome.strip()
    if email is not None:
        norm_email = email.strip().lower().replace(" ", "")
        if not norm_email or "@" not in norm_email:
            raise HTTPException(status_code=400, detail="Informe um e-mail válido.")
        dup = db.exec(
            select(Usuario).where(Usuario.email == norm_email, Usuario.id != target_user_id)
        ).first()
        if dup is not None:
            raise HTTPException(status_code=400, detail="Já existe outro usuário com este e-mail.")
        user.email = norm_email

    if papel is not None and papel != user.papel:
        user.papel = papel
        should_revoke_sessions = True
    if ativo is not None and ativo != user.ativo:
        user.ativo = ativo
        if not ativo:
            should_revoke_sessions = True

    if acesso_todas_cameras is not None:
        user.acesso_todas_cameras = True if user.papel == "admin" else acesso_todas_cameras

    if camera_ids is not None and user.papel == "visualizador":
        _set_user_cameras(db, user.id, camera_ids)

    user.atualizado_em = utc_now()
    db.add(user)

    if should_revoke_sessions:
        revoke_user_sessions(db, user.id)

    log_audit(
        db,
        acao="editar_usuario",
        usuario_id=admin_id,
        detalhe={"usuario_id": user.id, "papel": user.papel, "ativo": user.ativo},
    )
    db.commit()
    db.refresh(user)
    return user


def reset_user_password(db: Session, target_user_id: int, admin_id: int) -> str:
    user = db.get(Usuario, target_user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="Usuário não encontrado.")

    temp_pwd = generate_temp_password(14)
    now = utc_now()
    user.senha_hash = hash_password(temp_pwd)
    user.trocar_senha = True
    user.senha_alterada_em = now
    user.atualizado_em = now
    db.add(user)

    revoke_user_sessions(db, user.id)
    log_audit(
        db,
        acao="redefinir_senha",
        usuario_id=admin_id,
        detalhe={"usuario_id": user.id},
    )
    db.commit()
    return temp_pwd


def revoke_all_sessions_admin(db: Session, target_user_id: int, admin_id: int) -> int:
    user = db.get(Usuario, target_user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="Usuário não encontrado.")
    count = revoke_user_sessions(db, user.id)
    log_audit(
        db,
        acao="encerrar_sessoes",
        usuario_id=admin_id,
        detalhe={"usuario_id": user.id, "quantidade": count},
    )
    db.commit()
    return count


def unlock_user_account(db: Session, target_user_id: int, admin_id: int) -> None:
    user = db.get(Usuario, target_user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="Usuário não encontrado.")
    user.desbloqueado_em = utc_now()
    user.atualizado_em = utc_now()
    db.add(user)
    log_audit(
        db,
        acao="desbloqueio_conta",
        usuario_id=admin_id,
        detalhe={"usuario_id": user.id},
    )
    db.commit()


def list_own_sessions(db: Session, user: Usuario, current_session: Sessao) -> list[dict[str, Any]]:
    now = utc_now()
    rows = db.exec(
        select(Sessao)
        .where(
            Sessao.usuario_id == user.id,
            Sessao.revogada.is_(False),
            Sessao.expira_em > now,
        )
        .order_by(Sessao.ultimo_uso_em.desc())
    ).all()
    return [
        {
            "id": s.id,
            "dispositivo": summarize_user_agent(s.user_agent),
            "ip": s.ip or "—",
            "criado_em": s.criado_em,
            "ultimo_uso_em": s.ultimo_uso_em,
            "expira_em": ensure_utc(s.expira_em),
            "atual": s.id == current_session.id,
        }
        for s in rows
    ]


def revoke_own_session(db: Session, user: Usuario, sessao_id: int) -> None:
    sess = db.get(Sessao, sessao_id)
    if sess is None or sess.usuario_id != user.id:
        raise HTTPException(status_code=404, detail="Sessão não encontrada.")
    revoke_session(db, sess)
    log_audit(db, acao="encerrar_sessoes", usuario_id=user.id, detalhe={"sessao_id": sessao_id})
    db.commit()


def revoke_other_own_sessions(db: Session, user: Usuario, current_session: Sessao) -> int:
    count = revoke_user_sessions(db, user.id, except_session_id=current_session.id)
    log_audit(
        db,
        acao="encerrar_sessoes",
        usuario_id=user.id,
        detalhe={"outras": True, "quantidade": count},
    )
    db.commit()
    return count
