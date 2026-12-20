"""Admin, server sessions, login rate limit and multi-camera support

Revision ID: 0002_admin_cameras
Revises: 0001_initial_schema
Create Date: 2026-12-19 23:55:00

"""
from __future__ import annotations

import json
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence, Union
from urllib.parse import unquote, urlparse

from alembic import context, op
import sqlalchemy as sa
import sqlmodel

from app.config import get_settings
from app.security.crypto import cifrar

revision: str = "0002_admin_cameras"
down_revision: Union[str, Sequence[str], None] = "0001_initial_schema"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _parse_legacy_video_source(
    video_source: str,
    camera_name: str | None,
    rtsp_transport: str,
    secrets_dir: Path,
) -> dict[str, Any]:
    raw = video_source.strip()
    now = datetime.now(timezone.utc)
    cam_uuid = str(uuid.uuid4())
    nome = (camera_name or "").strip()[:40] or "Câmera principal"
    transporte = rtsp_transport.lower() if rtsp_transport.lower() in {"udp", "tcp"} else "auto"

    if raw.isdigit():
        return {
            "uuid": cam_uuid,
            "nome": nome,
            "driver": "webcam",
            "host": None,
            "porta_rtsp": None,
            "porta_onvif": None,
            "usuario": None,
            "senha_cifrada": None,
            "canal": 1,
            "caminho_personalizado": raw,
            "transporte": "auto",
            "habilitada": True,
            "arquivada": False,
            "criado_em": now,
            "atualizado_em": now,
        }

    lower = raw.lower()
    if lower.startswith("http://") or lower.startswith("https://"):
        parsed = urlparse(raw)
        pwd = unquote(parsed.password) if parsed.password else None
        user = unquote(parsed.username) if parsed.username else None
        clean_netloc = parsed.hostname or ""
        if parsed.port:
            clean_netloc = f"{clean_netloc}:{parsed.port}"
        clean_url = f"{parsed.scheme}://{clean_netloc}{parsed.path or ''}"
        if parsed.query:
            clean_url += f"?{parsed.query}"
        return {
            "uuid": cam_uuid,
            "nome": nome,
            "driver": "mjpeg_http",
            "host": parsed.hostname,
            "porta_rtsp": None,
            "porta_onvif": None,
            "usuario": user,
            "senha_cifrada": cifrar(pwd, secrets_dir) if pwd else None,
            "canal": 1,
            "caminho_personalizado": clean_url,
            "transporte": "auto",
            "habilitada": True,
            "arquivada": False,
            "criado_em": now,
            "atualizado_em": now,
        }

    if lower.startswith("rtsp://"):
        parsed = urlparse(raw)
        host = parsed.hostname
        port = parsed.port or 554
        user = unquote(parsed.username) if parsed.username else None
        pwd = unquote(parsed.password) if parsed.password else None
        path = parsed.path or ""
        if parsed.query:
            path = f"{path}?{parsed.query}"

        is_yoosee = port == 554 and path.lower() in {"/onvif1", "/onvif2"}
        driver = "yoosee" if is_yoosee else "rtsp_personalizado"
        return {
            "uuid": cam_uuid,
            "nome": nome,
            "driver": driver,
            "host": host,
            "porta_rtsp": port,
            "porta_onvif": 5000 if is_yoosee else None,
            "usuario": user,
            "senha_cifrada": cifrar(pwd, secrets_dir) if pwd else None,
            "canal": 1,
            "caminho_personalizado": None if is_yoosee else (path or "/"),
            "transporte": transporte if is_yoosee else "auto",
            "habilitada": True,
            "arquivada": False,
            "criado_em": now,
            "atualizado_em": now,
        }

    # Fallback: arquivo de vídeo local
    return {
        "uuid": cam_uuid,
        "nome": nome,
        "driver": "arquivo",
        "host": None,
        "porta_rtsp": None,
        "porta_onvif": None,
        "usuario": None,
        "senha_cifrada": None,
        "canal": 1,
        "caminho_personalizado": raw,
        "transporte": "auto",
        "habilitada": True,
        "arquivada": False,
        "criado_em": now,
        "atualizado_em": now,
    }


def _get_legacy_env(settings) -> tuple[str | None, str | None, str]:
    vs = getattr(settings, "video_source", None) or os.environ.get("VIDEO_SOURCE")
    cn = getattr(settings, "camera_name", None) or os.environ.get("CAMERA_NAME")
    rt = getattr(settings, "rtsp_transport", None) or os.environ.get("RTSP_TRANSPORT") or "udp"
    # Ignora o placeholder padrão do .env.example antigo caso não tenha sido alterado
    if vs and vs.strip() == "rtsp://admin:SENHA@192.168.1.65:554/onvif2":
        return None, cn, rt
    return (vs.strip() if vs and vs.strip() else None), cn, rt


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        bind.execute(sa.text("PRAGMA foreign_keys=OFF;"))

    cfg = context.config
    settings = cfg.attributes.get("settings") if cfg else None
    if settings is None:
        settings = get_settings()
    settings.ensure_data_dirs()

    now = datetime.now(timezone.utc)

    # 1. Atualizar tabela usuario (batch para SQLite)
    with op.batch_alter_table("usuario", schema=None) as batch_op:
        batch_op.add_column(
            sa.Column("trocar_senha", sa.Boolean(), nullable=False, server_default=sa.text("0"))
        )
        batch_op.add_column(sa.Column("desbloqueado_em", sa.DateTime(), nullable=True))
        batch_op.add_column(
            sa.Column(
                "acesso_todas_cameras",
                sa.Boolean(),
                nullable=False,
                server_default=sa.text("1"),
            )
        )
        batch_op.add_column(
            sa.Column(
                "atualizado_em",
                sa.DateTime(),
                nullable=False,
                server_default=sa.text("CURRENT_TIMESTAMP"),
            )
        )
        batch_op.add_column(
            sa.Column(
                "senha_alterada_em",
                sa.DateTime(),
                nullable=False,
                server_default=sa.text("CURRENT_TIMESTAMP"),
            )
        )

    bind.execute(
        sa.text(
            "UPDATE usuario SET atualizado_em = criado_em, senha_alterada_em = criado_em"
        )
    )

    # 2. Novas tabelas: sessao, tentativa_login, camera, usuario_camera
    op.create_table(
        "sessao",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("token_hash", sqlmodel.sql.sqltypes.AutoString(), nullable=False, unique=True),
        sa.Column(
            "usuario_id",
            sa.Integer(),
            sa.ForeignKey("usuario.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("csrf_token", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("lembrar", sa.Boolean(), nullable=False, server_default=sa.text("0")),
        sa.Column("criado_em", sa.DateTime(), nullable=False),
        sa.Column("expira_em", sa.DateTime(), nullable=False),
        sa.Column("ultimo_uso_em", sa.DateTime(), nullable=False),
        sa.Column("ip", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("user_agent", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("revogada", sa.Boolean(), nullable=False, server_default=sa.text("0")),
        sa.Column("revogada_em", sa.DateTime(), nullable=True),
    )
    op.create_index("ix_sessao_usuario_id", "sessao", ["usuario_id"])
    op.create_index("ix_sessao_expira_em", "sessao", ["expira_em"])

    op.create_table(
        "tentativa_login",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("email", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("ip", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("sucesso", sa.Boolean(), nullable=False),
        sa.Column("criado_em", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_tentativa_email_criado", "tentativa_login", ["email", "criado_em"])
    op.create_index("ix_tentativa_ip_criado", "tentativa_login", ["ip", "criado_em"])

    op.create_table(
        "camera",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("uuid", sqlmodel.sql.sqltypes.AutoString(), nullable=False, unique=True),
        sa.Column("nome", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("local", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("driver", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("host", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("porta_rtsp", sa.Integer(), nullable=True),
        sa.Column("porta_onvif", sa.Integer(), nullable=True),
        sa.Column("usuario", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("senha_cifrada", sa.LargeBinary(), nullable=True),
        sa.Column("canal", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("caminho_personalizado", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("caminho_principal_override", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("caminho_secundario_override", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("urls_resolvidas", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("onvif_endpoint", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("transporte", sqlmodel.sql.sqltypes.AutoString(), nullable=False, server_default="auto"),
        sa.Column("transporte_detectado", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("stream_analise", sqlmodel.sql.sqltypes.AutoString(), nullable=False, server_default="automatico"),
        sa.Column("stream_analise_efetivo", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("habilitada", sa.Boolean(), nullable=False, server_default=sa.text("1")),
        sa.Column("analisar_rostos", sa.Boolean(), nullable=False, server_default=sa.text("1")),
        sa.Column("analise_fps", sa.Float(), nullable=False, server_default=sa.text("5.0")),
        sa.Column("movimento_ativo", sa.Boolean(), nullable=False, server_default=sa.text("1")),
        sa.Column("movimento_sensibilidade", sqlmodel.sql.sqltypes.AutoString(), nullable=False, server_default="media"),
        sa.Column("modo_noturno", sqlmodel.sql.sqltypes.AutoString(), nullable=False, server_default="automatico"),
        sa.Column("alertas_ativos", sa.Boolean(), nullable=False, server_default=sa.text("1")),
        sa.Column("agenda_alertas", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("zonas", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("ordem", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("resolucao_principal", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("resolucao_secundaria", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("ultimo_teste_em", sa.DateTime(), nullable=True),
        sa.Column("ultimo_teste_ok", sa.Boolean(), nullable=True),
        sa.Column("arquivada", sa.Boolean(), nullable=False, server_default=sa.text("0")),
        sa.Column("criado_em", sa.DateTime(), nullable=False),
        sa.Column("atualizado_em", sa.DateTime(), nullable=False),
        sa.CheckConstraint("transporte IN ('auto','udp','tcp')", name="ck_camera_transporte"),
        sa.CheckConstraint(
            "stream_analise IN ('automatico','principal','secundario')",
            name="ck_camera_stream_analise",
        ),
        sa.CheckConstraint("analise_fps BETWEEN 1 AND 10", name="ck_camera_analise_fps"),
        sa.CheckConstraint(
            "movimento_sensibilidade IN ('baixa','media','alta')",
            name="ck_camera_movimento_sens",
        ),
        sa.CheckConstraint(
            "modo_noturno IN ('automatico','forcar_dia','forcar_noite')",
            name="ck_camera_modo_noturno",
        ),
        sa.UniqueConstraint("nome", name="uq_camera_nome"),
    )
    op.create_index("ix_camera_arquivada_ordem", "camera", ["arquivada", "ordem"])
    op.create_index(
        "ux_camera_endereco",
        "camera",
        ["host", "porta_rtsp", "canal", "driver"],
        unique=True,
        sqlite_where=sa.text("arquivada = 0 AND host IS NOT NULL"),
    )

    op.create_table(
        "usuario_camera",
        sa.Column(
            "usuario_id",
            sa.Integer(),
            sa.ForeignKey("usuario.id", ondelete="CASCADE"),
            primary_key=True,
            nullable=False,
        ),
        sa.Column(
            "camera_id",
            sa.Integer(),
            sa.ForeignKey("camera.id", ondelete="CASCADE"),
            primary_key=True,
            nullable=False,
        ),
    )

    # 3. Migrar VIDEO_SOURCE / eventos existentes para camera_id
    event_count = bind.execute(sa.text("SELECT COUNT(*) FROM evento")).scalar() or 0
    legacy_vs, legacy_name, legacy_transport = _get_legacy_env(settings)
    migrated_cam_id: int | None = None

    cam_table = sa.table(
        "camera",
        sa.column("uuid", sa.String()),
        sa.column("nome", sa.String()),
        sa.column("driver", sa.String()),
        sa.column("host", sa.String()),
        sa.column("porta_rtsp", sa.Integer()),
        sa.column("porta_onvif", sa.Integer()),
        sa.column("usuario", sa.String()),
        sa.column("senha_cifrada", sa.LargeBinary()),
        sa.column("canal", sa.Integer()),
        sa.column("caminho_personalizado", sa.String()),
        sa.column("transporte", sa.String()),
        sa.column("habilitada", sa.Boolean()),
        sa.column("arquivada", sa.Boolean()),
        sa.column("criado_em", sa.DateTime()),
        sa.column("atualizado_em", sa.DateTime()),
    )

    if legacy_vs:
        cam_data = _parse_legacy_video_source(
            legacy_vs, legacy_name, legacy_transport, settings.secrets_dir
        )
        op.bulk_insert(cam_table, [cam_data])
        migrated_cam_id = bind.execute(sa.text("SELECT id FROM camera ORDER BY id DESC LIMIT 1")).scalar()
    elif event_count > 0:
        op.bulk_insert(
            cam_table,
            [
                {
                    "uuid": str(uuid.uuid4()),
                    "nome": "Câmera antiga",
                    "driver": "rtsp_personalizado",
                    "host": None,
                    "porta_rtsp": None,
                    "porta_onvif": None,
                    "usuario": None,
                    "senha_cifrada": None,
                    "canal": 1,
                    "caminho_personalizado": None,
                    "transporte": "auto",
                    "habilitada": False,
                    "arquivada": True,
                    "criado_em": now,
                    "atualizado_em": now,
                }
            ],
        )
        migrated_cam_id = bind.execute(sa.text("SELECT id FROM camera ORDER BY id DESC LIMIT 1")).scalar()

    # 4. Converter evento.camera -> evento.camera_id FK
    with op.batch_alter_table("evento", schema=None) as batch_op:
        batch_op.add_column(sa.Column("camera_id", sa.Integer(), nullable=True))

    if event_count > 0 and migrated_cam_id is not None:
        bind.execute(
            sa.text("UPDATE evento SET camera_id = :cid WHERE camera_id IS NULL"),
            {"cid": migrated_cam_id},
        )

    with op.batch_alter_table("evento", schema=None) as batch_op:
        batch_op.alter_column("camera_id", existing_type=sa.Integer(), nullable=False)
        batch_op.create_foreign_key(
            "fk_evento_camera_id", "camera", ["camera_id"], ["id"]
        )
        batch_op.drop_column("camera")
        batch_op.create_index("ix_evento_camera_ocorrido", ["camera_id", "ocorrido_em"])

    # 5. Novas chaves globais padrão em configuracao (§6.3, §12)
    for k, v in (
        ("nome_sistema", json.dumps("Visão Casa")),
        ("agenda_alertas_global", json.dumps("")),
        ("max_analysis_fps_total", json.dumps("auto")),
    ):
        exists = bind.execute(
            sa.text("SELECT 1 FROM configuracao WHERE chave = :k"),
            {"k": k},
        ).first()
        if not exists:
            bind.execute(
                sa.text(
                    "INSERT INTO configuracao (chave, valor, atualizado_em) VALUES (:k, :v, :dt)"
                ),
                {"k": k, "v": v, "dt": now},
            )

    if bind.dialect.name == "sqlite":
        bind.execute(sa.text("PRAGMA foreign_keys=ON;"))


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        bind.execute(sa.text("PRAGMA foreign_keys=OFF;"))

    with op.batch_alter_table("evento", schema=None) as batch_op:
        batch_op.drop_index("ix_evento_camera_ocorrido")
        batch_op.drop_constraint("fk_evento_camera_id", type_="foreignkey")
        batch_op.add_column(
            sa.Column(
                "camera",
                sqlmodel.sql.sqltypes.AutoString(),
                nullable=False,
                server_default="yoosee-01",
            )
        )
        batch_op.drop_column("camera_id")

    op.drop_table("usuario_camera")
    op.drop_index("ux_camera_endereco", table_name="camera")
    op.drop_index("ix_camera_arquivada_ordem", table_name="camera")
    op.drop_table("camera")
    op.drop_index("ix_tentativa_ip_criado", table_name="tentativa_login")
    op.drop_index("ix_tentativa_email_criado", table_name="tentativa_login")
    op.drop_table("tentativa_login")
    op.drop_index("ix_sessao_expira_em", table_name="sessao")
    op.drop_index("ix_sessao_usuario_id", table_name="sessao")
    op.drop_table("sessao")

    with op.batch_alter_table("usuario", schema=None) as batch_op:
        batch_op.drop_column("senha_alterada_em")
        batch_op.drop_column("atualizado_em")
        batch_op.drop_column("acesso_todas_cameras")
        batch_op.drop_column("desbloqueado_em")
        batch_op.drop_column("trocar_senha")

    if bind.dialect.name == "sqlite":
        bind.execute(sa.text("PRAGMA foreign_keys=ON;"))
