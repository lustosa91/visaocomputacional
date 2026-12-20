"""Testes da migração Alembic 0001 -> 0002 em banco vazio e banco populado."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import bcrypt
import sqlalchemy as sa
from alembic.config import Config as AlembicConfig
from sqlmodel import Session, select

from alembic import command
from app.config import Settings
from app.db.session import create_db_engine, dispose_engine
from app.models.entities import Camera, Evento, Usuario
from app.security.crypto import decifrar


def _make_alembic_cfg(settings: Settings) -> AlembicConfig:
    root = Path(__file__).resolve().parent.parent
    cfg = AlembicConfig(str(root / "alembic.ini"))
    cfg.set_main_option("script_location", str(root / "alembic"))
    cfg.set_main_option("sqlalchemy.url", settings.sqlalchemy_database_url)
    cfg.attributes["settings"] = settings
    return cfg


def test_migration_0002_empty_db(tmp_path: Path):
    settings = Settings(data_dir=tmp_path / "EmptyData", secret_key="chave-muito-segura-1234567890")
    settings.ensure_data_dirs()
    cfg = _make_alembic_cfg(settings)

    command.upgrade(cfg, "0001_initial_schema")
    command.upgrade(cfg, "head")

    engine = create_db_engine(settings.db_path)
    with Session(engine) as s:
        assert s.exec(select(Camera)).all() == []
    dispose_engine(settings.db_path)


def test_migration_0002_populated_db_with_video_source_and_fallback(tmp_path: Path):
    # Caso A: com VIDEO_SOURCE no .env/settings (Yoosee) e dados existentes
    settings = Settings(
        data_dir=tmp_path / "PopData",
        secret_key="chave-muito-segura-1234567890",
        video_source="rtsp://admin:Senha@123@192.168.1.65:554/onvif2",
        camera_name="Portão",
    )
    # Testar com senha simples sem @ extra para urlparse padrão
    settings.video_source = "rtsp://admin:minhaSenha99@192.168.1.65:554/onvif2"
    settings.ensure_data_dirs()
    cfg = _make_alembic_cfg(settings)
    command.upgrade(cfg, "0001_initial_schema")

    engine = create_db_engine(settings.db_path)
    now = datetime.now(timezone.utc)
    legacy_hash = bcrypt.hashpw(b"admin123", bcrypt.gensalt()).decode("utf-8")

    with engine.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO usuario (email, nome, senha_hash, papel, ativo, criado_em) "
                "VALUES ('old@casa.local', 'Old Admin', :h, 'admin', 1, :dt)"
            ),
            {"h": legacy_hash, "dt": now},
        )
        conn.execute(
            sa.text(
                "INSERT INTO evento (uuid, tipo, camera, modo, snapshot_path, ocorrido_em, alerta_enviado, revisado) "
                "VALUES ('ev-1', 'desconhecido', 'yoosee-01', 'dia', '', :dt, 0, 0)"
            ),
            {"dt": now},
        )

    command.upgrade(cfg, "head")

    with Session(engine) as s:
        cams = s.exec(select(Camera)).all()
        assert len(cams) == 1
        assert cams[0].driver == "yoosee"
        assert cams[0].nome == "Portão"
        assert decifrar(cams[0].senha_cifrada, settings.secrets_dir) == "minhaSenha99"
        ev = s.exec(select(Evento)).first()
        assert ev.camera_id == cams[0].id
        user = s.exec(select(Usuario).where(Usuario.email == "old@casa.local")).first()
        assert user is not None and user.acesso_todas_cameras is True
    dispose_engine(settings.db_path)

    # Caso B: sem VIDEO_SOURCE, mas com evento existente -> "Câmera antiga" arquivada
    settings2 = Settings(data_dir=tmp_path / "PopNoSrc", secret_key="chave-muito-segura-1234567890")
    settings2.ensure_data_dirs()
    cfg2 = _make_alembic_cfg(settings2)
    command.upgrade(cfg2, "0001_initial_schema")
    eng2 = create_db_engine(settings2.db_path)
    with eng2.begin() as conn:
        conn.execute(
            sa.text(
                "INSERT INTO evento (uuid, tipo, camera, modo, snapshot_path, ocorrido_em, alerta_enviado, revisado) "
                "VALUES ('ev-2', 'desconhecido', 'yoosee-01', 'dia', '', :dt, 0, 0)"
            ),
            {"dt": now},
        )
    command.upgrade(cfg2, "head")
    with Session(eng2) as s:
        cam = s.exec(select(Camera)).first()
        assert cam is not None
        assert cam.nome == "Câmera antiga"
        assert cam.arquivada is True
        ev = s.exec(select(Evento)).first()
        assert ev.camera_id == cam.id
    dispose_engine(settings2.db_path)
