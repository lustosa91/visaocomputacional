"""Engine SQLite em modo WAL, sessões por requisição/thread e execução de migrações."""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from alembic.config import Config as AlembicConfig
from sqlalchemy import event
from sqlalchemy.engine import Engine
from sqlmodel import Session, create_engine

from alembic import command
from app.config import Settings, get_settings

_ENGINE_CACHE: dict[str, Engine] = {}


def create_db_engine(db_path: Path) -> Engine:
    """Cria (ou retorna em cache) o engine SQLite configurado com WAL e FK."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    url = f"sqlite:///{db_path.as_posix()}"
    if url in _ENGINE_CACHE:
        return _ENGINE_CACHE[url]

    engine = create_engine(
        url,
        connect_args={"check_same_thread": False, "timeout": 15},
    )

    @event.listens_for(engine, "connect")
    def _set_sqlite_pragmas(dbapi_connection, _connection_record) -> None:
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL;")
        cursor.execute("PRAGMA synchronous=NORMAL;")
        cursor.execute("PRAGMA foreign_keys=ON;")
        cursor.execute("PRAGMA busy_timeout=15000;")
        cursor.close()

    _ENGINE_CACHE[url] = engine
    return engine


def get_engine(settings: Settings | None = None) -> Engine:
    cfg = settings or get_settings()
    return create_db_engine(cfg.db_path)


def get_session() -> Iterator[Session]:
    """Dependência FastAPI: uma Session por requisição."""
    engine = get_engine()
    with Session(engine) as session:
        yield session


@contextmanager
def session_scope(engine: Engine | None = None) -> Iterator[Session]:
    """Context manager de sessão para threads e scripts CLI."""
    eng = engine or get_engine()
    with Session(eng) as session:
        yield session


def dispose_engine(db_path: Path | None = None) -> None:
    """Fecha conexões do engine (útil em limpeza de testes)."""
    if db_path is not None:
        url = f"sqlite:///{db_path.as_posix()}"
        eng = _ENGINE_CACHE.pop(url, None)
        if eng is not None:
            eng.dispose()
        return
    for eng in list(_ENGINE_CACHE.values()):
        eng.dispose()
    _ENGINE_CACHE.clear()


def run_migrations(settings: Settings | None = None) -> None:
    """Executa 'alembic upgrade head' programaticamente."""
    cfg = settings or get_settings()
    cfg.ensure_data_dirs()
    root_dir = Path(__file__).resolve().parent.parent.parent
    alembic_ini = root_dir / "alembic.ini"
    alembic_cfg = AlembicConfig(str(alembic_ini))
    alembic_cfg.set_main_option("script_location", str(root_dir / "alembic"))
    alembic_cfg.set_main_option("sqlalchemy.url", cfg.sqlalchemy_database_url)
    alembic_cfg.attributes["settings"] = cfg
    alembic_cfg.attributes["configurar_logging"] = False  # não derrubar o log do app
    command.upgrade(alembic_cfg, "head")
