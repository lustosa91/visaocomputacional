"""Serviço de autenticação v2.0.0 (Argon2id + rehash bcrypt, sessões no servidor, rate limit)."""

from __future__ import annotations

from fastapi import HTTPException, status
from sqlmodel import Session, select

from app.config import Settings
from app.models.entities import Sessao, Usuario
from app.security.passwords import (
    hash_password,
    validate_password_policy,
    verify_and_check_rehash,
    verify_dummy_password,
)
from app.security.ratelimit import _LOCKOUT_LOCK, check_login_lockout, record_login_attempt
from app.security.sessions import create_server_session, revoke_session, revoke_user_sessions
from app.services.audit_service import log_audit
from app.timeutil import utc_now


def authenticate_and_create_session(
    db: Session,
    email: str,
    password: str,
    lembrar: bool,
    ip: str,
    user_agent: str | None,
    settings: Settings,
) -> tuple[Usuario, Sessao, str]:
    """Autentica usuário (com proteção contra enumeração, rate limit e rehash bcrypt->Argon2id)."""
    norm_email = (email or "").strip().lower()

    with _LOCKOUT_LOCK:
        blocked, mins_remaining = check_login_lockout(db, norm_email, ip, settings)
        if blocked:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"Muitas tentativas. Tente novamente em {mins_remaining} minutos.",
            )

        user = db.exec(select(Usuario).where(Usuario.email == norm_email)).first()
        if user is None:
            # Tempo semelhante para e-mail inexistente (§2.2)
            verify_dummy_password(password)
            record_login_attempt(db, norm_email, ip, sucesso=False, settings=settings, user=None)
            log_audit(db, acao="login_falhou", usuario_id=None, detalhe={"email": norm_email, "ip": ip})
            db.commit()
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="E-mail ou senha inválidos.",
            )

        valid, needs_rehash = verify_and_check_rehash(password, user.senha_hash)
        if not valid or not user.ativo:
            record_login_attempt(db, norm_email, ip, sucesso=False, settings=settings, user=user)
            log_audit(
                db,
                acao="login_falhou",
                usuario_id=user.id,
                detalhe={"email": norm_email, "ip": ip, "inativo": not user.ativo},
            )
            db.commit()
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="E-mail ou senha inválidos.",
            )

        now = utc_now()
        if needs_rehash:
            user.senha_hash = hash_password(password)
            user.atualizado_em = now

        user.ultimo_login_em = now
        db.add(user)

        record_login_attempt(db, norm_email, ip, sucesso=True, settings=settings, user=user)
        sess, raw_token = create_server_session(
            db=db,
            user=user,
            lembrar=lembrar,
            ip=ip,
            user_agent=user_agent,
            settings=settings,
        )
        log_audit(db, acao="login", usuario_id=user.id, detalhe={"ip": ip, "lembrar": lembrar})
        db.commit()
        db.refresh(user)
        db.refresh(sess)
        return user, sess, raw_token


def logout_session(db: Session, sess: Sessao, user: Usuario) -> None:
    revoke_session(db, sess)
    log_audit(db, acao="logout", usuario_id=user.id, detalhe={"sessao_id": sess.id})
    db.commit()


def change_own_password(
    db: Session,
    user: Usuario,
    current_session: Sessao,
    senha_atual: str,
    senha_nova: str,
) -> None:
    """Troca a própria senha, valida política e revoga outras sessões (§2.2, §2.3, §3.4)."""
    valid, _ = verify_and_check_rehash(senha_atual, user.senha_hash)
    if not valid:
        raise HTTPException(status_code=400, detail="Senha atual incorreta.")

    try:
        validate_password_policy(senha_nova, user.email, current_hash=user.senha_hash)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    now = utc_now()
    user.senha_hash = hash_password(senha_nova)
    user.trocar_senha = False
    user.senha_alterada_em = now
    user.atualizado_em = now
    db.add(user)

    revoke_user_sessions(db, user.id, except_session_id=current_session.id)
    log_audit(db, acao="trocar_senha", usuario_id=user.id, detalhe={"sessao_id": current_session.id})
    db.commit()
