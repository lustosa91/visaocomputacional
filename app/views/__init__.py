"""Configuração de templates Jinja2 (camada View do MVC)."""

from __future__ import annotations

from pathlib import Path

from fastapi.templating import Jinja2Templates

from app.timeutil import format_br

VIEWS_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = VIEWS_DIR / "templates"
STATIC_DIR = VIEWS_DIR / "static"

templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
templates.env.filters["format_br"] = format_br
