"""Sessões no servidor (tabela sessao) e cookie HttpOnly 'sid' (§2.3)."""

from __future__ import annotations

import hashlib
import secrets
from datetime import timedelta
from typing import Optional

from fastapi import Request, Response
from sqlmodel import Session, select

from app.config import Settings
from app.models.entities import Sessao, Usuario
from app.timeutil import ensure_utc, utc_now

SESSION_COOKIE_NAME = "sid"


def hash_session_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def summarize_user_agent(ua: str | None) -> str:
    """Resume o User-Agent para exibição na tela Minha Conta (§3.4)."""
    if not ua:
        return "Dispositivo desconhecido"
    lower = ua.lower()
    os_name = "Desconhecido"
    if "windows" in lower:
        os_name = "Windows"
    elif "android" in lower:
        os_name = "Android"
    elif "iphone" in lower or "ipad" in lower:
        os_name = "iOS"
    elif "mac os" in lower or "macintosh" in lower:
        os_name = "macOS"
    elif "linux" in lower:
        os_name = "Linux"

    browser = "Navegador"
    if "edg/" in lower:
        browser = "Edge"
    elif "chrome/" in lower and "chromium" not in lower:
        browser = "Chrome"
    elif "firefox/" in lower:
        browser = "Firefox"
    elif "safari/" in lower and "chrome/" not in lower:
        browser = "Safari"
    return f"{browser} em {os_name}"


def create_server_session(
    db: Session,
    user: Usuario,
    lembrar: bool,
    ip: str | None,
    user_agent: str | None,
    settings: Settings,
) -> tuple[Sessao, str]:
    """Cria nova sessão persistida no SQLite e retorna (Sessao, token_puro)."""
    raw_token = secrets.token_urlsafe(32)
    csrf_token = secrets.token_urlsafe(32)
    now = utc_now()
    ttl = (
        timedelta(days=settings.remember_days)
        if lembrar
        else timedelta(hours=settings.session_hours)
    )

    sess = Sessao(
        token_hash=hash_session_token(raw_token),
        usuario_id=user.id,
        csrf_token=csrf_token,
        lembrar=lembrar,
        criado_em=now,
        expira_em=now + ttl,
        ultimo_uso_em=now,
        ip=ip,
        user_agent=(user_agent or "")[:300] or None,
        revogada=False,
    )
    db.add(sess)
    db.flush()
    return sess, raw_token


def validate_session_token(
    db: Session,
    raw_token: str | None,
    settings: Settings,
) -> Optional[tuple[Sessao, Usuario]]:
    """Valida token do cookie contra a tabela sessao e usuário ativo (§2.3)."""
    if not raw_token:
        return None
    th = hash_session_token(raw_token)
    sess = db.exec(select(Sessao).where(Sessao.token_hash == th)).first()
    if sess is None or sess.revogada:
        return None

    now = utc_now()
    if ensure_utc(sess.expira_em) <= now:
        return None

    user = db.get(Usuario, sess.usuario_id)
    if user is None or not user.ativo:
        return None

    # Atualizar ultimo_uso_em no máximo uma vez a cada 10 minutos (§2.3)
    last_used = ensure_utc(sess.ultimo_uso_em)
    if (now - last_used) >= timedelta(minutes=10):
        sess.ultimo_uso_em = now
        if sess.lembrar:
            sess.expira_em = now + timedelta(days=settings.remember_days)
        db.add(sess)
        db.commit()

    return sess, user


def revoke_session(db: Session, sess: Sessao) -> None:
    sess.revogada = True
    sess.revogada_em = utc_now()
    db.add(sess)


def revoke_user_sessions(
    db: Session,
    usuario_id: int,
    except_session_id: Optional[int] = None,
) -> int:
    """Revoga sessões ativas de um usuário (opcionalmente preservando a sessão atual)."""
    now = utc_now()
    rows = db.exec(
        select(Sessao).where(Sessao.usuario_id == usuario_id, Sessao.revogada.is_(False))
    ).all()
    count = 0
    for s in rows:
        if except_session_id is not None and s.id == except_session_id:
            continue
        s.revogada = True
        s.revogada_em = now
        db.add(s)
        count += 1
    return count


def set_session_cookie(
    response: Response,
    raw_token: str,
    lembrar: bool,
    settings: Settings,
    request: Optional[Request] = None,
) -> None:
    max_age = int(timedelta(days=settings.remember_days).total_seconds()) if lembrar else None
    is_https = request is not None and request.url.scheme == "https"
    if not is_https and request is not None:
        direct = request.client.host if request.client else ""
        trusted = {
            p.strip() for p in str(getattr(settings, "trusted_proxies", "") or "").split(",") if p.strip()
        }
        if direct in trusted:
            proto = (request.headers.get("X-Forwarded-Proto") or "").split(",")[0].strip().lower()
            is_https = proto == "https"
    secure = bool(
        settings.cookie_secure
        or is_https
        or (request is None and settings.effective_cookie_secure)
    )
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=raw_token,
        httponly=True,
        samesite="lax",
        path="/",
        secure=secure,
        max_age=max_age,
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
