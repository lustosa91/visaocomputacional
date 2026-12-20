"""Entidades de banco de dados (SQLModel) — v2.0.0."""

from __future__ import annotations

import unicodedata
from datetime import datetime
from typing import Optional

import numpy as np
from sqlalchemy import CheckConstraint, ForeignKey, Index, LargeBinary, UniqueConstraint, text
from sqlmodel import Column, Field, Integer, SQLModel

from app.timeutil import utc_now

EMBEDDING_DIM = 512
EMBEDDING_BYTES = EMBEDDING_DIM * 4  # 2048 bytes (float32)


def normalize_person_name(name: str) -> str:
    """Normaliza nome para comparação por subpasta (minúsculas, sem acentos, sem espaços extras)."""
    cleaned = " ".join(name.strip().split()).lower()
    nfkd = unicodedata.normalize("NFKD", cleaned)
    return "".join(ch for ch in nfkd if not unicodedata.combining(ch))


def embedding_to_bytes(emb: np.ndarray) -> bytes:
    """Serializa embedding float32 de 512 posições em 2048 bytes."""
    arr = np.asarray(emb, dtype=np.float32).reshape(-1)
    if arr.shape != (EMBEDDING_DIM,):
        raise ValueError(f"Embedding deve ter {EMBEDDING_DIM} dimensões, recebido {arr.shape}")
    norm = float(np.linalg.norm(arr))
    if norm > 0:
        arr = arr / norm
    return arr.astype(np.float32).tobytes()


def bytes_to_embedding(blob: bytes) -> np.ndarray:
    """Desserializa BLOB validando exatamente 2048 bytes."""
    if not isinstance(blob, (bytes, bytearray, memoryview)):
        raise ValueError("Embedding inválido: tipo não binário")
    raw = bytes(blob)
    if len(raw) != EMBEDDING_BYTES:
        raise ValueError(f"Embedding inválido: esperado {EMBEDDING_BYTES} bytes, recebido {len(raw)}")
    arr = np.frombuffer(raw, dtype=np.float32).copy()
    norm = float(np.linalg.norm(arr))
    if norm > 0:
        arr = arr / norm
    return arr


class Usuario(SQLModel, table=True):
    __tablename__ = "usuario"
    __table_args__ = (
        CheckConstraint("papel IN ('admin','visualizador')", name="ck_usuario_papel"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    email: str = Field(unique=True, nullable=False)
    nome: str = Field(nullable=False)
    senha_hash: str = Field(nullable=False)
    papel: str = Field(nullable=False)
    ativo: bool = Field(default=True, nullable=False)
    trocar_senha: bool = Field(default=False, nullable=False)
    desbloqueado_em: Optional[datetime] = Field(default=None)
    acesso_todas_cameras: bool = Field(default=True, nullable=False)
    criado_em: datetime = Field(default_factory=utc_now, nullable=False)
    atualizado_em: datetime = Field(default_factory=utc_now, nullable=False)
    ultimo_login_em: Optional[datetime] = Field(default=None)
    senha_alterada_em: datetime = Field(default_factory=utc_now, nullable=False)


class Sessao(SQLModel, table=True):
    __tablename__ = "sessao"
    __table_args__ = (
        Index("ix_sessao_usuario_id", "usuario_id"),
        Index("ix_sessao_expira_em", "expira_em"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    token_hash: str = Field(unique=True, nullable=False)
    usuario_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("usuario.id", ondelete="CASCADE"),
            nullable=False,
        )
    )
    csrf_token: str = Field(nullable=False)
    lembrar: bool = Field(default=False, nullable=False)
    criado_em: datetime = Field(default_factory=utc_now, nullable=False)
    expira_em: datetime = Field(nullable=False)
    ultimo_uso_em: datetime = Field(default_factory=utc_now, nullable=False)
    ip: Optional[str] = Field(default=None)
    user_agent: Optional[str] = Field(default=None)
    revogada: bool = Field(default=False, nullable=False)
    revogada_em: Optional[datetime] = Field(default=None)


class TentativaLogin(SQLModel, table=True):
    __tablename__ = "tentativa_login"
    __table_args__ = (
        Index("ix_tentativa_email_criado", "email", "criado_em"),
        Index("ix_tentativa_ip_criado", "ip", "criado_em"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    email: str = Field(nullable=False)
    ip: str = Field(nullable=False)
    sucesso: bool = Field(nullable=False)
    criado_em: datetime = Field(default_factory=utc_now, nullable=False)


class Camera(SQLModel, table=True):
    __tablename__ = "camera"
    __table_args__ = (
        CheckConstraint("transporte IN ('auto','udp','tcp')", name="ck_camera_transporte"),
        CheckConstraint(
            "stream_analise IN ('automatico','principal','secundario')",
            name="ck_camera_stream_analise",
        ),
        CheckConstraint("analise_fps BETWEEN 1 AND 10", name="ck_camera_analise_fps"),
        CheckConstraint(
            "movimento_sensibilidade IN ('baixa','media','alta')",
            name="ck_camera_movimento_sens",
        ),
        CheckConstraint(
            "modo_noturno IN ('automatico','forcar_dia','forcar_noite')",
            name="ck_camera_modo_noturno",
        ),
        UniqueConstraint("nome", name="uq_camera_nome"),
        Index("ix_camera_arquivada_ordem", "arquivada", "ordem"),
        Index(
            "ux_camera_endereco",
            "host",
            "porta_rtsp",
            "canal",
            "driver",
            unique=True,
            sqlite_where=text("arquivada = 0 AND host IS NOT NULL"),
        ),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    uuid: str = Field(unique=True, nullable=False)
    nome: str = Field(nullable=False)
    local: Optional[str] = Field(default=None)
    driver: str = Field(nullable=False)
    host: Optional[str] = Field(default=None)
    porta_rtsp: Optional[int] = Field(default=None)
    porta_onvif: Optional[int] = Field(default=None)
    usuario: Optional[str] = Field(default=None)
    senha_cifrada: Optional[bytes] = Field(default=None, sa_column=Column(LargeBinary, nullable=True))
    canal: int = Field(default=1, nullable=False)
    caminho_personalizado: Optional[str] = Field(default=None)
    caminho_principal_override: Optional[str] = Field(default=None)
    caminho_secundario_override: Optional[str] = Field(default=None)
    urls_resolvidas: Optional[str] = Field(default=None)
    onvif_endpoint: Optional[str] = Field(default=None)
    transporte: str = Field(default="auto", nullable=False)
    transporte_detectado: Optional[str] = Field(default=None)
    stream_analise: str = Field(default="automatico", nullable=False)
    stream_analise_efetivo: Optional[str] = Field(default=None)
    habilitada: bool = Field(default=True, nullable=False)
    analisar_rostos: bool = Field(default=True, nullable=False)
    analise_fps: float = Field(default=5.0, nullable=False)
    movimento_ativo: bool = Field(default=True, nullable=False)
    movimento_sensibilidade: str = Field(default="media", nullable=False)
    modo_noturno: str = Field(default="automatico", nullable=False)
    alertas_ativos: bool = Field(default=True, nullable=False)
    agenda_alertas: Optional[str] = Field(default=None)
    zonas: Optional[str] = Field(default=None)
    ordem: int = Field(default=0, nullable=False)
    resolucao_principal: Optional[str] = Field(default=None)
    resolucao_secundaria: Optional[str] = Field(default=None)
    ultimo_teste_em: Optional[datetime] = Field(default=None)
    ultimo_teste_ok: Optional[bool] = Field(default=None)
    arquivada: bool = Field(default=False, nullable=False)
    criado_em: datetime = Field(default_factory=utc_now, nullable=False)
    atualizado_em: datetime = Field(default_factory=utc_now, nullable=False)


class UsuarioCamera(SQLModel, table=True):
    __tablename__ = "usuario_camera"

    usuario_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("usuario.id", ondelete="CASCADE"),
            primary_key=True,
            nullable=False,
        )
    )
    camera_id: int = Field(
        sa_column=Column(
            Integer,
            ForeignKey("camera.id", ondelete="CASCADE"),
            primary_key=True,
            nullable=False,
        )
    )


class Pessoa(SQLModel, table=True):
    __tablename__ = "pessoa"
    __table_args__ = (
        CheckConstraint("tipo IN ('morador','visitante_frequente')", name="ck_pessoa_tipo"),
        {"sqlite_autoincrement": True},
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    nome: str = Field(unique=True, nullable=False)
    nome_normalizado: str = Field(unique=True, nullable=False)
    tipo: str = Field(nullable=False)
    ativo: bool = Field(default=True, nullable=False)
    observacao: Optional[str] = Field(default=None)
    criado_em: datetime = Field(default_factory=utc_now, nullable=False)


class FonteFotos(SQLModel, table=True):
    __tablename__ = "fonte_fotos"
    __table_args__ = (
        CheckConstraint("tipo IN ('drive','local','upload')", name="ck_fonte_tipo"),
        CheckConstraint("(tipo = 'drive') = (folder_id IS NOT NULL)", name="ck_fonte_drive_folder"),
        CheckConstraint("(tipo = 'drive') <> (caminho_local IS NOT NULL)", name="ck_fonte_local_path"),
        UniqueConstraint("folder_id", name="uq_fonte_folder_id"),
        UniqueConstraint("caminho_local", name="uq_fonte_caminho_local"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    tipo: str = Field(nullable=False)
    nome: str = Field(nullable=False)
    folder_id: Optional[str] = Field(default=None)
    caminho_local: Optional[str] = Field(default=None)
    ativo: bool = Field(default=True, nullable=False)
    ultima_sync_em: Optional[datetime] = Field(default=None)
    ultimo_erro: Optional[str] = Field(default=None)
    criado_por: Optional[int] = Field(default=None, foreign_key="usuario.id")
    criado_em: datetime = Field(default_factory=utc_now, nullable=False)


class Foto(SQLModel, table=True):
    __tablename__ = "foto"
    __table_args__ = (
        CheckConstraint("modo IS NULL OR modo IN ('dia','noite')", name="ck_foto_modo"),
        CheckConstraint(
            "status IN ('ok','sem_rosto','erro','removida','duplicada')",
            name="ck_foto_status",
        ),
        UniqueConstraint("fonte_id", "id_externo", name="uq_foto_fonte_externo"),
        Index("ix_foto_fonte_status", "fonte_id", "status"),
        Index("ix_foto_sha256", "sha256"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    fonte_id: int = Field(foreign_key="fonte_fotos.id", nullable=False)
    id_externo: str = Field(nullable=False)
    nome_arquivo: str = Field(nullable=False)
    caminho_relativo: str = Field(default="", nullable=False)
    md5_drive: Optional[str] = Field(default=None)
    sha256: Optional[str] = Field(default=None)
    tamanho_bytes: Optional[int] = Field(default=None)
    modificado_em: Optional[datetime] = Field(default=None)
    caminho_cache: Optional[str] = Field(default=None)
    modo: Optional[str] = Field(default=None)
    status: str = Field(nullable=False)
    erro: Optional[str] = Field(default=None)
    sincronizada_em: datetime = Field(default_factory=utc_now, nullable=False)


class Evento(SQLModel, table=True):
    __tablename__ = "evento"
    __table_args__ = (
        CheckConstraint("tipo IN ('desconhecido','reconhecido')", name="ck_evento_tipo"),
        CheckConstraint("modo IN ('dia','noite')", name="ck_evento_modo"),
        Index("ix_evento_ocorrido_em", "ocorrido_em"),
        Index("ix_evento_tipo_revisado", "tipo", "revisado"),
        Index("ix_evento_modo_tipo", "modo", "tipo"),
        Index("ix_evento_camera_ocorrido", "camera_id", "ocorrido_em"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    uuid: str = Field(unique=True, nullable=False)
    tipo: str = Field(nullable=False)
    pessoa_id: Optional[int] = Field(default=None, foreign_key="pessoa.id")
    pessoa_prevista_id: Optional[int] = Field(default=None, foreign_key="pessoa.id")
    score: Optional[float] = Field(default=None)
    camera_id: int = Field(foreign_key="camera.id", nullable=False)
    modo: str = Field(nullable=False)
    snapshot_path: str = Field(nullable=False)
    ocorrido_em: datetime = Field(default_factory=utc_now, nullable=False)
    alerta_enviado: bool = Field(default=False, nullable=False)
    revisado: bool = Field(default=False, nullable=False)
    revisado_por: Optional[int] = Field(default=None, foreign_key="usuario.id")
    revisado_em: Optional[datetime] = Field(default=None)


class Rosto(SQLModel, table=True):
    __tablename__ = "rosto"
    __table_args__ = (
        CheckConstraint("origem IN ('fonte','evento')", name="ck_rosto_origem"),
        CheckConstraint("modo IN ('dia','noite')", name="ck_rosto_modo"),
        CheckConstraint(
            "origem_sugestao IS NULL OR origem_sugestao IN ('galeria','pasta','envio')",
            name="ck_rosto_origem_sugestao",
        ),
        CheckConstraint(
            "status IN ('pendente','baixa_qualidade','rotulado','automatico','ignorado','removido')",
            name="ck_rosto_status",
        ),
        CheckConstraint("(foto_id IS NULL) <> (evento_id IS NULL)", name="ck_rosto_uma_origem"),
        CheckConstraint(
            "CASE WHEN status IN ('rotulado','automatico') "
            "THEN pessoa_id IS NOT NULL ELSE pessoa_id IS NULL END",
            name="ck_rosto_pessoa_status",
        ),
        CheckConstraint("(origem = 'fonte') = (foto_id IS NOT NULL)", name="ck_rosto_origem_fk"),
        CheckConstraint(
            "origem <> 'fonte' OR embedding_cinza IS NOT NULL",
            name="ck_rosto_fonte_cinza",
        ),
        Index("ix_rosto_status", "status"),
        Index("ix_rosto_pessoa_id", "pessoa_id"),
        Index("ix_rosto_cluster_id", "cluster_id"),
        Index("ix_rosto_foto_id", "foto_id"),
        Index("ix_rosto_evento_id", "evento_id"),
        Index("ix_rosto_modo_status", "modo", "status"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    uuid: str = Field(unique=True, nullable=False)
    origem: str = Field(nullable=False)
    foto_id: Optional[int] = Field(default=None, foreign_key="foto.id")
    evento_id: Optional[int] = Field(default=None, foreign_key="evento.id")
    bbox: str = Field(nullable=False)
    recorte_path: str = Field(nullable=False)
    embedding: bytes = Field(sa_column=Column(LargeBinary, nullable=False))
    embedding_model: str = Field(nullable=False)
    embedding_cinza: Optional[bytes] = Field(default=None, sa_column=Column(LargeBinary, nullable=True))
    modo: str = Field(nullable=False)
    preprocessamento: str = Field(default="", nullable=False)
    det_score: float = Field(nullable=False)
    quality_score: float = Field(nullable=False)
    cluster_id: Optional[int] = Field(default=None)
    pessoa_id: Optional[int] = Field(default=None, foreign_key="pessoa.id")
    pessoa_sugerida_id: Optional[int] = Field(default=None, foreign_key="pessoa.id")
    score_sugestao: Optional[float] = Field(default=None)
    origem_sugestao: Optional[str] = Field(default=None)
    status: str = Field(nullable=False)
    rotulado_por: Optional[int] = Field(default=None, foreign_key="usuario.id")
    rotulado_em: Optional[datetime] = Field(default=None)
    criado_em: datetime = Field(default_factory=utc_now, nullable=False)


class SyncExecucao(SQLModel, table=True):
    __tablename__ = "sync_execucao"
    __table_args__ = (
        CheckConstraint("disparo IN ('manual','agendado','envio')", name="ck_sync_disparo"),
        CheckConstraint("status IN ('rodando','ok','erro')", name="ck_sync_status"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    fonte_id: Optional[int] = Field(default=None, foreign_key="fonte_fotos.id")
    disparo: str = Field(nullable=False)
    iniciado_em: datetime = Field(default_factory=utc_now, nullable=False)
    finalizado_em: Optional[datetime] = Field(default=None)
    fotos_total: int = Field(default=0, nullable=False)
    fotos_processadas: int = Field(default=0, nullable=False)
    fotos_novas: int = Field(default=0, nullable=False)
    fotos_alteradas: int = Field(default=0, nullable=False)
    fotos_removidas: int = Field(default=0, nullable=False)
    rostos_novos: int = Field(default=0, nullable=False)
    erros: int = Field(default=0, nullable=False)
    status: str = Field(nullable=False)
    erro: Optional[str] = Field(default=None)


class Configuracao(SQLModel, table=True):
    __tablename__ = "configuracao"

    chave: str = Field(primary_key=True)
    valor: str = Field(nullable=False)
    atualizado_em: datetime = Field(default_factory=utc_now, nullable=False)


class Auditoria(SQLModel, table=True):
    __tablename__ = "auditoria"
    __table_args__ = (Index("ix_auditoria_criado_em", "criado_em"),)

    id: Optional[int] = Field(default=None, primary_key=True)
    usuario_id: Optional[int] = Field(default=None, foreign_key="usuario.id")
    acao: str = Field(nullable=False)
    detalhe: Optional[str] = Field(default=None)
    criado_em: datetime = Field(default_factory=utc_now, nullable=False)


class Avaliacao(SQLModel, table=True):
    __tablename__ = "avaliacao"
    __table_args__ = (
        CheckConstraint("disparo IN ('automatico','manual')", name="ck_avaliacao_disparo"),
        CheckConstraint("modo IN ('dia','noite')", name="ck_avaliacao_modo"),
        CheckConstraint("status IN ('ok','insuficiente')", name="ck_avaliacao_status"),
        Index("ix_avaliacao_criado_em", "criado_em"),
        Index("ix_avaliacao_modo_criado_em", "modo", "criado_em"),
    )

    id: Optional[int] = Field(default=None, primary_key=True)
    execucao_uuid: str = Field(nullable=False)
    criado_em: datetime = Field(default_factory=utc_now, nullable=False)
    disparo: str = Field(nullable=False)
    embedding_model: str = Field(nullable=False)
    modo: str = Field(nullable=False)
    simulada: bool = Field(default=False, nullable=False)
    status: str = Field(nullable=False)
    limiar_usado: float = Field(nullable=False)
    n_pessoas: int = Field(nullable=False)
    n_genuinos: int = Field(nullable=False)
    n_consultas_impostor: int = Field(nullable=False)
    acuracia: Optional[float] = Field(default=None)
    frr: Optional[float] = Field(default=None)
    erro_identidade: Optional[float] = Field(default=None)
    far: Optional[float] = Field(default=None)
    eer: Optional[float] = Field(default=None)
    limiar_sugerido: Optional[float] = Field(default=None)
    detalhes: str = Field(nullable=False)
