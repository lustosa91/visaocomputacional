"""Limite de tentativas de login calculado em tabela tentativa_login (§2.4)."""

from __future__ import annotations

import math
import threading
from datetime import timedelta
from typing import Optional

from sqlmodel import Session, select

from app.config import Settings
from app.models.entities import TentativaLogin, Usuario
from app.services.audit_service import log_audit
from app.timeutil import ensure_utc, utc_now

_LOCKOUT_LOCK = threading.Lock()


def check_login_lockout(
    db: Session,
    email: str,
    ip: str,
    settings: Settings,
) -> tuple[bool, int]:
    """Verifica se e-mail ou IP está bloqueado. Retorna (bloqueado, minutos_restantes)."""
    norm_email = (email or "").strip().lower()
    now = utc_now()
    window_start = now - timedelta(minutes=settings.login_lock_minutes)

    # 1. Bloqueio por IP: 20 ou mais falhas nos últimos 15 min
    ip_fails = db.exec(
        select(TentativaLogin)
        .where(
            TentativaLogin.ip == ip,
            TentativaLogin.sucesso.is_(False),
            TentativaLogin.criado_em >= window_start,
        )
        .order_by(TentativaLogin.criado_em.desc())
    ).all()
    if len(ip_fails) >= settings.login_max_fails_ip:
        last_fail = ensure_utc(ip_fails[0].criado_em)
        unlock_at = last_fail + timedelta(minutes=settings.login_lock_minutes)
        if unlock_at > now:
            mins = max(1, math.ceil((unlock_at - now).total_seconds() / 60.0))
            return True, mins

    # 2. Bloqueio por par (e-mail, IP): 5 ou mais falhas nos últimos 15 min, posteriores ao último sucesso e desbloqueado_em
    cutoff = window_start
    last_success = db.exec(
        select(TentativaLogin)
        .where(
            TentativaLogin.email == norm_email,
            TentativaLogin.ip == ip,
            TentativaLogin.sucesso.is_(True),
            TentativaLogin.criado_em >= window_start,
        )
        .order_by(TentativaLogin.criado_em.desc())
    ).first()
    if last_success is not None:
        s_dt = ensure_utc(last_success.criado_em)
        if s_dt > cutoff:
            cutoff = s_dt

    user = db.exec(select(Usuario).where(Usuario.email == norm_email)).first()
    if user is not None and user.desbloqueado_em is not None:
        u_dt = ensure_utc(user.desbloqueado_em)
        if u_dt > cutoff:
            cutoff = u_dt

    email_fails = db.exec(
        select(TentativaLogin)
        .where(
            TentativaLogin.email == norm_email,
            TentativaLogin.ip == ip,
            TentativaLogin.sucesso.is_(False),
            TentativaLogin.criado_em > cutoff,
        )
        .order_by(TentativaLogin.criado_em.desc())
    ).all()

    if len(email_fails) >= settings.login_max_fails_account:
        last_fail = ensure_utc(email_fails[0].criado_em)
        unlock_at = last_fail + timedelta(minutes=settings.login_lock_minutes)
        if unlock_at > now:
            mins = max(1, math.ceil((unlock_at - now).total_seconds() / 60.0))
            return True, mins

    return False, 0


def get_locked_emails_any_ip(
    db: Session,
    users: list[Usuario],
    settings: Settings,
) -> set[str]:
    """Retorna e-mails bloqueados em qualquer IP na janela atual (para listagem admin em 2 queries)."""
    if not users:
        return set()
    now = utc_now()
    window_start = now - timedelta(minutes=settings.login_lock_minutes)
    attempts = db.exec(
        select(TentativaLogin)
        .where(TentativaLogin.criado_em >= window_start)
        .order_by(TentativaLogin.criado_em.desc())
    ).all()
    if not attempts:
        return set()

    unlock_by_email = {
        u.email: ensure_utc(u.desbloqueado_em)
        for u in users
        if u.desbloqueado_em is not None
    }
    last_success_by_pair: dict[tuple[str, str], object] = {}
    for att in attempts:
        if att.sucesso:
            pair = (att.email, att.ip)
            if pair not in last_success_by_pair:
                last_success_by_pair[pair] = ensure_utc(att.criado_em)

    fails_by_pair: dict[tuple[str, str], int] = {}
    for att in attempts:
        if att.sucesso:
            continue
        pair = (att.email, att.ip)
        dt = ensure_utc(att.criado_em)
        cutoff = window_start
        u_dt = unlock_by_email.get(att.email)
        if u_dt is not None and u_dt > cutoff:
            cutoff = u_dt
        s_dt = last_success_by_pair.get(pair)
        if s_dt is not None and s_dt > cutoff:  # type: ignore[operator]
            cutoff = s_dt  # type: ignore[assignment]
        if dt > cutoff:
            fails_by_pair[pair] = fails_by_pair.get(pair, 0) + 1

    return {
        email
        for (email, _ip), cnt in fails_by_pair.items()
        if cnt >= settings.login_max_fails_account
    }


def record_login_attempt(
    db: Session,
    email: str,
    ip: str,
    sucesso: bool,
    settings: Settings,
    user: Optional[Usuario] = None,
) -> None:
    """Registra tentativa em tentativa_login e audita bloqueio_conta quando atingir o limite."""
    norm_email = (email or "").strip().lower()
    attempt = TentativaLogin(
        email=norm_email,
        ip=ip,
        sucesso=sucesso,
        criado_em=utc_now(),
    )
    db.add(attempt)
    db.flush()

    if not sucesso and user is not None:
        blocked, _ = check_login_lockout(db, norm_email, ip, settings)
        if blocked:
            log_audit(
                db,
                acao="bloqueio_conta",
                usuario_id=user.id,
                detalhe={"email": norm_email, "ip": ip},
            )
