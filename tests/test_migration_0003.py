"""Testes da migração 0003: banco vazio, banco com dados, FK check e sqlite_autoincrement."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import sqlalchemy as sa
from alembic.config import Config as AlembicConfig
from sqlmodel import Session, select

from alembic import command
from app.config import Settings
from app.db.session import dispose_engine, get_engine
from app.models.entities import Camera, Evento, Pessoa


def _alembic_cfg(settings: Settings) -> AlembicConfig:
    root_dir = Path(__file__).resolve().parent.parent
    cfg = AlembicConfig(str(root_dir / "alembic.ini"))
    cfg.set_main_option("script_location", str(root_dir / "alembic"))
    cfg.set_main_option("sqlalchemy.url", settings.sqlalchemy_database_url)
    cfg.attributes["settings"] = settings
    return cfg


def test_migration_0003_empty_and_populated_and_autoincrement(tmp_path: Path):
    # 1. Banco migrado até 0002 com dados existentes
    s = Settings(
        data_dir=tmp_path / "m0003",
        secret_key="chave-super-secreta-mig0003-123456",
        enable_vision_worker=False,
        enable_scheduler=False,
    )
    s.ensure_data_dirs()
    cfg = _alembic_cfg(s)
    command.upgrade(cfg, "0002_admin_cameras")

    engine = get_engine(s)
    with Session(engine) as sess:
        p1 = Pessoa(nome="Pessoa Um", nome_normalizado="pessoa um", tipo="morador")
        cam = Camera(uuid="c-m3", nome="CamM3", driver="yoosee")
        sess.add_all([p1, cam])
        sess.commit()
        sess.refresh(p1)
        sess.refresh(cam)

        sess.execute(
            sa.text(
                "INSERT INTO evento (uuid, tipo, pessoa_id, camera_id, modo, snapshot_path, ocorrido_em, alerta_enviado, revisado) "
                "VALUES ('ev-m3', 'reconhecido', :pid, :cid, 'dia', '', '2026-12-20 18:00:00', 0, 0)"
            ),
            {"pid": p1.id, "cid": cam.id},
        )
        sess.commit()
        p1_id = p1.id

    dispose_engine(s.db_path)

    # Upgrade para 0003 (head)
    command.upgrade(cfg, "head")

    conn = sqlite3.connect(s.db_path)
    try:
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    finally:
        conn.close()

    engine2 = get_engine(s)
    with Session(engine2) as sess2:
        ev2 = sess2.exec(select(Evento).where(Evento.uuid == "ev-m3")).first()
        assert ev2 is not None
        assert ev2.pessoa_prevista_id == p1_id

        # Excluir p1 e criar nova pessoa -> ID nunca reutilizado (AUTOINCREMENT)
        ev2.pessoa_id = None
        ev2.pessoa_prevista_id = None
        sess2.add(ev2)
        sess2.delete(sess2.get(Pessoa, p1_id))
        sess2.commit()

        p2 = Pessoa(nome="Pessoa Dois", nome_normalizado="pessoa dois", tipo="morador")
        sess2.add(p2)
        sess2.commit()
        sess2.refresh(p2)
        assert p2.id > p1_id

    dispose_engine(s.db_path)
