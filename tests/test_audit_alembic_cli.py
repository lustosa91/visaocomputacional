"""Regressão AUD-001: o CLI do alembic deve respeitar DATA_DIR e nunca um caminho fixo."""

from __future__ import annotations

import configparser
import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def test_alembic_ini_nao_fixa_url_do_banco():
    cfg = configparser.RawConfigParser()
    cfg.read(ROOT / "alembic.ini", encoding="utf-8")
    url = cfg.get("alembic", "sqlalchemy.url", fallback="").strip()
    assert url == "", f"alembic.ini não pode fixar a URL do banco (achou: {url!r})"


def test_env_resolve_url_a_partir_de_data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from alembic.config import Config

    from app.config import get_settings

    monkeypatch.setenv("DATA_DIR", str(tmp_path / "Dados"))
    get_settings.cache_clear()
    try:
        cfg = Config(str(ROOT / "alembic.ini"))
        configured = cfg.get_main_option("sqlalchemy.url")
        assert not configured
        esperado = get_settings().sqlalchemy_database_url
        assert (tmp_path / "Dados").as_posix() in esperado
        assert "C:/VisaoData/" not in esperado
    finally:
        get_settings.cache_clear()
    assert importlib.util.find_spec("alembic") is not None
