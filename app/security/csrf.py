"""Proteção CSRF: token de sessão autenticada + double-submit no login (§2.5)."""

from __future__ import annotations

import secrets

from fastapi import Depends, HTTPException, Request, Response, status

from app.config import Settings
from app.security.deps import get_current_auth

LOGIN_CSRF_COOKIE = "csrf_login"


def generate_login_csrf() -> str:
    return secrets.token_urlsafe(32)


def set_login_csrf_cookie(
    response: Response,
    token: str,
    settings: Settings,
    request: Request | None = None,
) -> None:
    is_https = request is not None and request.url.scheme == "https"
    secure = bool(
        settings.cookie_secure
        or is_https
        or (request is None and settings.effective_cookie_secure)
    )
    response.set_cookie(
        key=LOGIN_CSRF_COOKIE,
        value=token,
        httponly=True,
        samesite="strict",
        path="/",
        secure=secure,
        max_age=600,
    )


async def _extract_submitted_csrf(request: Request) -> str | None:
    header_token = request.headers.get("X-CSRF-Token")
    if header_token:
        return header_token
    content_type = request.headers.get("content-type", "")
    if (
        "application/x-www-form-urlencoded" in content_type
        or "multipart/form-data" in content_type
    ):
        form = await request.form()
        raw_val = form.get("csrf_token")
        if isinstance(raw_val, str):
            return raw_val
    return None


async def verify_login_csrf(request: Request) -> None:
    """Valida double-submit no login; POST /api/auth/login sem cookies é aceito (§2.5)."""
    if request.url.path == "/api/auth/login" and not request.cookies:
        return

    cookie_val = request.cookies.get(LOGIN_CSRF_COOKIE)
    submitted = await _extract_submitted_csrf(request)
    if (
        not cookie_val
        or not submitted
        or not secrets.compare_digest(str(cookie_val), str(submitted))
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Token CSRF de login inválido ou expirado. Recarregue a página.",
        )


async def verify_csrf(
    request: Request,
    auth=Depends(get_current_auth),
) -> None:
    """Valida token CSRF da sessão em toda requisição autenticada não-GET (§2.5)."""
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return

    if auth is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Autenticação necessária.",
        )

    sess, _ = auth
    submitted = await _extract_submitted_csrf(request)
    if not submitted or not secrets.compare_digest(str(sess.csrf_token), str(submitted)):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Token CSRF inválido ou ausente.",
        )
