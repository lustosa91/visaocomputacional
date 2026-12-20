"""Configuração de templates Jinja2 (camada View do MVC)."""

from __future__ import annotations

from pathlib import Path

from fastapi.templating import Jinja2Templates

from app.timeutil import format_br

VIEWS_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = VIEWS_DIR / "templates"
STATIC_DIR = VIEWS_DIR / "static"



def static_url(caminho: str) -> str:
    """URL de um estático com ?v=<data de modificação>: o navegador baixa de novo quando muda."""
    alvo = (STATIC_DIR / caminho).resolve()
    try:
        versao = int(alvo.stat().st_mtime) if alvo.is_relative_to(STATIC_DIR) else 0
    except OSError:
        versao = 0
    return f"/static/{caminho}?v={versao}"


templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
templates.env.filters["format_br"] = format_br
templates.env.globals["static_url"] = static_url
