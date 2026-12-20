"""Dependências FastAPI de autenticação, RBAC, acesso por câmera e validação de caminhos."""

from __future__ import annotations

from pathlib import Path
from typing import Optional

from fastapi import Depends, HTTPException, Request, status
from sqlmodel import Session, select

from app.db.session import get_session
from app.models.entities import Camera, Sessao, Usuario, UsuarioCamera
from app.security.sessions import SESSION_COOKIE_NAME, validate_session_token


def validate_next_url(next_url: str | None) -> str:
    """Aceita apenas caminho relativo interno seguro (/...); evita open redirect (§2.1)."""
    if not next_url:
        return "/"
    raw = next_url.strip()
    # Navegadores descartam tab/CR/LF dentro da URL ("/\t/evil.com" vira "//evil.com").
    if not raw.isprintable() or any(c.isspace() for c in raw):
        return "/"
    if not raw.startswith("/") or raw.startswith("//") or "\\" in raw:
        return "/"
    if "://" in raw or raw.lower().startswith("/javascript:"):
        return "/"
    return raw


def get_client_ip(request: Request) -> str:
    """IP do cliente. X-Forwarded-For só vale quando a conexão vem de um proxy confiável.

    Sem essa checagem qualquer cliente forja o cabeçalho e burla o limite de tentativas
    por IP (§2.4). Proxies confiáveis: TRUSTED_PROXIES (lista separada por vírgula).
    """
    direct = request.client.host if request.client else "127.0.0.1"
    settings = getattr(getattr(request.app, "state", None), "settings", None)
    trusted = {
        p.strip() for p in str(getattr(settings, "trusted_proxies", "") or "").split(",") if p.strip()
    }
    if direct in trusted:
        forwarded = request.headers.get("X-Forwarded-For")
        if forwarded:
            parts = [p.strip() for p in forwarded.split(",") if p.strip()]
            for ip in reversed(parts):
                if ip not in trusted:
                    return ip
            if parts:
                return parts[-1]
    return direct


def get_current_auth(
    request: Request,
    session: Session = Depends(get_session),
) -> Optional[tuple[Sessao, Usuario]]:
    raw_token = request.cookies.get(SESSION_COOKIE_NAME)
    if not raw_token:
        return None
    settings = request.app.state.settings
    return validate_session_token(session, raw_token, settings)


def get_current_user_optional(
    auth: Optional[tuple[Sessao, Usuario]] = Depends(get_current_auth),
) -> Optional[Usuario]:
    return auth[1] if auth is not None else None


def require_user_allow_password_change(
    auth: Optional[tuple[Sessao, Usuario]] = Depends(get_current_auth),
) -> Usuario:
    if auth is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Autenticação necessária.",
        )
    return auth[1]


def require_user(
    auth: Optional[tuple[Sessao, Usuario]] = Depends(get_current_auth),
) -> Usuario:
    if auth is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Autenticação necessária.",
        )
    user = auth[1]
    if user.trocar_senha:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Troca de senha obrigatória antes de continuar.",
        )
    return user


def require_admin(user: Usuario = Depends(require_user)) -> Usuario:
    if user.papel != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Acesso restrito a administradores.",
        )
    return user


def cameras_permitidas(user: Usuario, session: Session) -> Optional[set[int]]:
    """Retorna None se o usuário vê todas as câmeras, ou conjunto explícito de IDs (§3.3)."""
    if user.papel == "admin" or user.acesso_todas_cameras:
        return None
    rows = session.exec(
        select(UsuarioCamera.camera_id).where(UsuarioCamera.usuario_id == user.id)
    ).all()
    return {int(cid) for cid in rows}


def require_camera_access(
    camera_id: int,
    user: Usuario,
    session: Session,
    include_archived: bool = False,
) -> Camera:
    """Garante acesso à câmera; retorna 404 (sem revelar existência) quando negado (§3.3)."""
    cam = session.get(Camera, camera_id)
    if cam is None or (cam.arquivada and not include_archived):
        raise HTTPException(status_code=404, detail="Câmera não encontrada.")
    allowed = cameras_permitidas(user, session)
    if allowed is not None and cam.id not in allowed:
        raise HTTPException(status_code=404, detail="Câmera não encontrada.")
    return cam


def safe_resolve_under_data_dir(path_str: str, data_dir: Path) -> Path:
    """Resolve caminho e garante que esteja estritamente dentro de DATA_DIR."""
    if not path_str:
        raise HTTPException(status_code=404, detail="Imagem não encontrada.")
    root = data_dir.resolve()
    target = Path(path_str).resolve()
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise HTTPException(status_code=403, detail="Caminho de arquivo não permitido.") from exc
    if not target.exists() or not target.is_file():
        raise HTTPException(status_code=404, detail="Imagem não encontrada.")
    return target
