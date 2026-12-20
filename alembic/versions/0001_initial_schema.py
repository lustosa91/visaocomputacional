"""Initial schema and seed data

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-19 23:30:00

"""
from datetime import datetime, timezone
from typing import Sequence, Union

from alembic import context, op
import sqlalchemy as sa
import sqlmodel

from app.config import get_settings

revision: str = "0001_initial_schema"
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "usuario",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("email", sqlmodel.sql.sqltypes.AutoString(), nullable=False, unique=True),
        sa.Column("nome", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("senha_hash", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("papel", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("ativo", sa.Boolean(), nullable=False, server_default=sa.text("1")),
        sa.Column("criado_em", sa.DateTime(), nullable=False),
        sa.Column("ultimo_login_em", sa.DateTime(), nullable=True),
        sa.CheckConstraint("papel IN ('admin','visualizador')", name="ck_usuario_papel"),
    )

    op.create_table(
        "pessoa",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("nome", sqlmodel.sql.sqltypes.AutoString(), nullable=False, unique=True),
        sa.Column("nome_normalizado", sqlmodel.sql.sqltypes.AutoString(), nullable=False, unique=True),
        sa.Column("tipo", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("ativo", sa.Boolean(), nullable=False, server_default=sa.text("1")),
        sa.Column("observacao", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("criado_em", sa.DateTime(), nullable=False),
        sa.CheckConstraint("tipo IN ('morador','visitante_frequente')", name="ck_pessoa_tipo"),
    )

    op.create_table(
        "fonte_fotos",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("tipo", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("nome", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("folder_id", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("caminho_local", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("ativo", sa.Boolean(), nullable=False, server_default=sa.text("1")),
        sa.Column("ultima_sync_em", sa.DateTime(), nullable=True),
        sa.Column("ultimo_erro", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("criado_por", sa.Integer(), sa.ForeignKey("usuario.id"), nullable=True),
        sa.Column("criado_em", sa.DateTime(), nullable=False),
        sa.CheckConstraint("tipo IN ('drive','local','upload')", name="ck_fonte_tipo"),
        sa.CheckConstraint("(tipo = 'drive') = (folder_id IS NOT NULL)", name="ck_fonte_drive_folder"),
        sa.CheckConstraint("(tipo = 'drive') <> (caminho_local IS NOT NULL)", name="ck_fonte_local_path"),
        sa.UniqueConstraint("folder_id", name="uq_fonte_folder_id"),
        sa.UniqueConstraint("caminho_local", name="uq_fonte_caminho_local"),
    )

    op.create_table(
        "foto",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("fonte_id", sa.Integer(), sa.ForeignKey("fonte_fotos.id"), nullable=False),
        sa.Column("id_externo", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("nome_arquivo", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("caminho_relativo", sqlmodel.sql.sqltypes.AutoString(), nullable=False, server_default=""),
        sa.Column("md5_drive", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("sha256", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("tamanho_bytes", sa.Integer(), nullable=True),
        sa.Column("modificado_em", sa.DateTime(), nullable=True),
        sa.Column("caminho_cache", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("modo", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("status", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("erro", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("sincronizada_em", sa.DateTime(), nullable=False),
        sa.CheckConstraint("modo IS NULL OR modo IN ('dia','noite')", name="ck_foto_modo"),
        sa.CheckConstraint(
            "status IN ('ok','sem_rosto','erro','removida','duplicada')",
            name="ck_foto_status",
        ),
        sa.UniqueConstraint("fonte_id", "id_externo", name="uq_foto_fonte_externo"),
    )
    op.create_index("ix_foto_fonte_status", "foto", ["fonte_id", "status"])
    op.create_index("ix_foto_sha256", "foto", ["sha256"])

    op.create_table(
        "evento",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("uuid", sqlmodel.sql.sqltypes.AutoString(), nullable=False, unique=True),
        sa.Column("tipo", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("pessoa_id", sa.Integer(), sa.ForeignKey("pessoa.id"), nullable=True),
        sa.Column("score", sa.Float(), nullable=True),
        sa.Column("camera", sqlmodel.sql.sqltypes.AutoString(), nullable=False, server_default="yoosee-01"),
        sa.Column("modo", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("snapshot_path", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("ocorrido_em", sa.DateTime(), nullable=False),
        sa.Column("alerta_enviado", sa.Boolean(), nullable=False, server_default=sa.text("0")),
        sa.Column("revisado", sa.Boolean(), nullable=False, server_default=sa.text("0")),
        sa.Column("revisado_por", sa.Integer(), sa.ForeignKey("usuario.id"), nullable=True),
        sa.Column("revisado_em", sa.DateTime(), nullable=True),
        sa.CheckConstraint("tipo IN ('desconhecido','reconhecido')", name="ck_evento_tipo"),
        sa.CheckConstraint("modo IN ('dia','noite')", name="ck_evento_modo"),
    )
    op.create_index("ix_evento_ocorrido_em", "evento", ["ocorrido_em"])
    op.create_index("ix_evento_tipo_revisado", "evento", ["tipo", "revisado"])
    op.create_index("ix_evento_modo_tipo", "evento", ["modo", "tipo"])

    op.create_table(
        "rosto",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("uuid", sqlmodel.sql.sqltypes.AutoString(), nullable=False, unique=True),
        sa.Column("origem", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("foto_id", sa.Integer(), sa.ForeignKey("foto.id"), nullable=True),
        sa.Column("evento_id", sa.Integer(), sa.ForeignKey("evento.id"), nullable=True),
        sa.Column("bbox", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("recorte_path", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("embedding", sa.LargeBinary(), nullable=False),
        sa.Column("embedding_model", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("embedding_cinza", sa.LargeBinary(), nullable=True),
        sa.Column("modo", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("preprocessamento", sqlmodel.sql.sqltypes.AutoString(), nullable=False, server_default=""),
        sa.Column("det_score", sa.Float(), nullable=False),
        sa.Column("quality_score", sa.Float(), nullable=False),
        sa.Column("cluster_id", sa.Integer(), nullable=True),
        sa.Column("pessoa_id", sa.Integer(), sa.ForeignKey("pessoa.id"), nullable=True),
        sa.Column("pessoa_sugerida_id", sa.Integer(), sa.ForeignKey("pessoa.id"), nullable=True),
        sa.Column("score_sugestao", sa.Float(), nullable=True),
        sa.Column("origem_sugestao", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("status", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("rotulado_por", sa.Integer(), sa.ForeignKey("usuario.id"), nullable=True),
        sa.Column("rotulado_em", sa.DateTime(), nullable=True),
        sa.Column("criado_em", sa.DateTime(), nullable=False),
        sa.CheckConstraint("origem IN ('fonte','evento')", name="ck_rosto_origem"),
        sa.CheckConstraint("modo IN ('dia','noite')", name="ck_rosto_modo"),
        sa.CheckConstraint(
            "origem_sugestao IS NULL OR origem_sugestao IN ('galeria','pasta','envio')",
            name="ck_rosto_origem_sugestao",
        ),
        sa.CheckConstraint(
            "status IN ('pendente','baixa_qualidade','rotulado','automatico','ignorado','removido')",
            name="ck_rosto_status",
        ),
        sa.CheckConstraint("(foto_id IS NULL) <> (evento_id IS NULL)", name="ck_rosto_uma_origem"),
        sa.CheckConstraint(
            "CASE WHEN status IN ('rotulado','automatico') "
            "THEN pessoa_id IS NOT NULL ELSE pessoa_id IS NULL END",
            name="ck_rosto_pessoa_status",
        ),
        sa.CheckConstraint("(origem = 'fonte') = (foto_id IS NOT NULL)", name="ck_rosto_origem_fk"),
        sa.CheckConstraint("origem <> 'fonte' OR embedding_cinza IS NOT NULL", name="ck_rosto_fonte_cinza"),
    )
    op.create_index("ix_rosto_status", "rosto", ["status"])
    op.create_index("ix_rosto_pessoa_id", "rosto", ["pessoa_id"])
    op.create_index("ix_rosto_cluster_id", "rosto", ["cluster_id"])
    op.create_index("ix_rosto_foto_id", "rosto", ["foto_id"])
    op.create_index("ix_rosto_evento_id", "rosto", ["evento_id"])
    op.create_index("ix_rosto_modo_status", "rosto", ["modo", "status"])

    op.create_table(
        "sync_execucao",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("fonte_id", sa.Integer(), sa.ForeignKey("fonte_fotos.id"), nullable=True),
        sa.Column("disparo", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("iniciado_em", sa.DateTime(), nullable=False),
        sa.Column("finalizado_em", sa.DateTime(), nullable=True),
        sa.Column("fotos_total", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("fotos_processadas", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("fotos_novas", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("fotos_alteradas", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("fotos_removidas", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("rostos_novos", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("erros", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("status", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("erro", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.CheckConstraint("disparo IN ('manual','agendado','envio')", name="ck_sync_disparo"),
        sa.CheckConstraint("status IN ('rodando','ok','erro')", name="ck_sync_status"),
    )

    op.create_table(
        "configuracao",
        sa.Column("chave", sqlmodel.sql.sqltypes.AutoString(), primary_key=True),
        sa.Column("valor", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("atualizado_em", sa.DateTime(), nullable=False),
    )

    op.create_table(
        "auditoria",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("usuario_id", sa.Integer(), sa.ForeignKey("usuario.id"), nullable=True),
        sa.Column("acao", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("detalhe", sqlmodel.sql.sqltypes.AutoString(), nullable=True),
        sa.Column("criado_em", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_auditoria_criado_em", "auditoria", ["criado_em"])

    op.create_table(
        "avaliacao",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("execucao_uuid", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("criado_em", sa.DateTime(), nullable=False),
        sa.Column("disparo", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("embedding_model", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("modo", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("simulada", sa.Boolean(), nullable=False, server_default=sa.text("0")),
        sa.Column("status", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.Column("limiar_usado", sa.Float(), nullable=False),
        sa.Column("n_pessoas", sa.Integer(), nullable=False),
        sa.Column("n_genuinos", sa.Integer(), nullable=False),
        sa.Column("n_consultas_impostor", sa.Integer(), nullable=False),
        sa.Column("acuracia", sa.Float(), nullable=True),
        sa.Column("frr", sa.Float(), nullable=True),
        sa.Column("erro_identidade", sa.Float(), nullable=True),
        sa.Column("far", sa.Float(), nullable=True),
        sa.Column("eer", sa.Float(), nullable=True),
        sa.Column("limiar_sugerido", sa.Float(), nullable=True),
        sa.Column("detalhes", sqlmodel.sql.sqltypes.AutoString(), nullable=False),
        sa.CheckConstraint("disparo IN ('automatico','manual')", name="ck_avaliacao_disparo"),
        sa.CheckConstraint("modo IN ('dia','noite')", name="ck_avaliacao_modo"),
        sa.CheckConstraint("status IN ('ok','insuficiente')", name="ck_avaliacao_status"),
    )
    op.create_index("ix_avaliacao_criado_em", "avaliacao", ["criado_em"])
    op.create_index("ix_avaliacao_modo_criado_em", "avaliacao", ["modo", "criado_em"])

    # Dados iniciais obrigatórios (§8.2)
    now = datetime.now(timezone.utc)
    cfg = context.config
    settings = cfg.attributes.get("settings") if cfg else None
    uploads_dir = str(settings.uploads_dir) if settings is not None else str(get_settings().uploads_dir)

    fonte_table = sa.table(
        "fonte_fotos",
        sa.column("tipo", sa.String()),
        sa.column("nome", sa.String()),
        sa.column("folder_id", sa.String()),
        sa.column("caminho_local", sa.String()),
        sa.column("ativo", sa.Boolean()),
        sa.column("criado_por", sa.Integer()),
        sa.column("criado_em", sa.DateTime()),
    )
    op.bulk_insert(
        fonte_table,
        [
            {
                "tipo": "upload",
                "nome": "Envios pelo navegador",
                "folder_id": None,
                "caminho_local": uploads_dir,
                "ativo": True,
                "criado_por": None,
                "criado_em": now,
            }
        ],
    )

    config_table = sa.table(
        "configuracao",
        sa.column("chave", sa.String()),
        sa.column("valor", sa.String()),
        sa.column("atualizado_em", sa.DateTime()),
    )
    op.bulk_insert(
        config_table,
        [
            {
                "chave": "gallery_version",
                "valor": "0",
                "atualizado_em": now,
            }
        ],
    )


def downgrade() -> None:
    op.drop_table("avaliacao")
    op.drop_table("auditoria")
    op.drop_table("configuracao")
    op.drop_table("sync_execucao")
    op.drop_table("rosto")
    op.drop_table("evento")
    op.drop_table("foto")
    op.drop_table("fonte_fotos")
    op.drop_table("pessoa")
    op.drop_table("usuario")
