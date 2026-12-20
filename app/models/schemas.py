"""Schemas Pydantic (DTOs) para requisições e respostas JSON da API — v2.0.0."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Optional

from pydantic import BaseModel, Field, field_validator

from app.config import _validate_schedule_format as validar_agenda


class LoginRequest(BaseModel):
    email: str
    senha: str
    lembrar: bool = False


class ChangePasswordRequest(BaseModel):
    senha_atual: str
    senha_nova: str


class AccountUpdateRequest(BaseModel):
    nome: str = Field(min_length=1, max_length=120)


class UserOut(BaseModel):
    id: int
    email: str
    nome: str
    papel: str
    ativo: bool
    trocar_senha: bool
    acesso_todas_cameras: bool
    criado_em: datetime
    ultimo_login_em: Optional[datetime] = None
    sessoes_ativas: int = 0
    bloqueado: bool = False


class UserCreate(BaseModel):
    email: str
    nome: str
    papel: Literal["admin", "visualizador"] = "visualizador"
    senha: Optional[str] = None
    gerar_temporaria: bool = False
    exigir_troca: bool = True
    acesso_todas_cameras: bool = True
    camera_ids: list[int] = Field(default_factory=list)


class UserUpdate(BaseModel):
    nome: Optional[str] = None
    email: Optional[str] = None
    papel: Optional[Literal["admin", "visualizador"]] = None
    ativo: Optional[bool] = None
    acesso_todas_cameras: Optional[bool] = None
    camera_ids: Optional[list[int]] = None


class CameraPayload(BaseModel):
    nome: str = Field(min_length=1, max_length=40)
    local: Optional[str] = Field(default=None, max_length=80)
    driver: str
    host: Optional[str] = None
    porta_rtsp: Optional[int] = Field(default=None, ge=1, le=65535)
    porta_onvif: Optional[int] = Field(default=None, ge=1, le=65535)
    usuario: Optional[str] = None
    senha: Optional[str] = None
    canal: int = Field(default=1, ge=1, le=64)
    caminho_personalizado: Optional[str] = None
    caminho_principal_override: Optional[str] = None
    caminho_secundario_override: Optional[str] = None
    transporte: Literal["auto", "udp", "tcp"] = "auto"
    stream_analise: Literal["automatico", "principal", "secundario"] = "automatico"
    habilitada: bool = True
    analisar_rostos: bool = True
    analise_fps: float = Field(default=5.0, ge=1.0, le=10.0)
    movimento_ativo: bool = True
    movimento_sensibilidade: Literal["baixa", "media", "alta"] = "media"
    modo_noturno: Literal["automatico", "forcar_dia", "forcar_noite"] = "automatico"
    alertas_ativos: bool = True
    agenda_alertas: Optional[str] = None
    zonas: Optional[str] = None

    @field_validator("agenda_alertas")
    @classmethod
    def _agenda_valida(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and v.strip():
            validar_agenda(v)
        return v


class CameraUpdatePayload(BaseModel):
    nome: Optional[str] = Field(default=None, min_length=1, max_length=40)
    local: Optional[str] = Field(default=None, max_length=80)
    driver: Optional[str] = None
    host: Optional[str] = None
    porta_rtsp: Optional[int] = Field(default=None, ge=1, le=65535)
    porta_onvif: Optional[int] = Field(default=None, ge=1, le=65535)
    usuario: Optional[str] = None
    senha: Optional[str] = None
    canal: Optional[int] = Field(default=None, ge=1, le=64)
    caminho_personalizado: Optional[str] = None
    caminho_principal_override: Optional[str] = None
    caminho_secundario_override: Optional[str] = None
    transporte: Optional[Literal["auto", "udp", "tcp"]] = None
    stream_analise: Optional[Literal["automatico", "principal", "secundario"]] = None
    habilitada: Optional[bool] = None
    analisar_rostos: Optional[bool] = None
    analise_fps: Optional[float] = Field(default=None, ge=1.0, le=10.0)
    movimento_ativo: Optional[bool] = None
    movimento_sensibilidade: Optional[Literal["baixa", "media", "alta"]] = None
    modo_noturno: Optional[Literal["automatico", "forcar_dia", "forcar_noite"]] = None
    alertas_ativos: Optional[bool] = None
    agenda_alertas: Optional[str] = None
    zonas: Optional[str] = None

    @field_validator("agenda_alertas")
    @classmethod
    def _agenda_valida(cls, v: Optional[str]) -> Optional[str]:
        if v is not None and v.strip():
            validar_agenda(v)
        return v


class CameraTestPayload(BaseModel):
    driver: str
    host: Optional[str] = None
    porta_rtsp: Optional[int] = Field(default=None, ge=1, le=65535)
    porta_onvif: Optional[int] = Field(default=None, ge=1, le=65535)
    usuario: Optional[str] = None
    senha: Optional[str] = None
    canal: int = Field(default=1, ge=1, le=64)
    caminho_personalizado: Optional[str] = None
    caminho_principal_override: Optional[str] = None
    caminho_secundario_override: Optional[str] = None
    transporte: Literal["auto", "udp", "tcp"] = "auto"


class CameraOrderPayload(BaseModel):
    camera_ids: list[int] = Field(min_length=1)


class DiscoveryRequest(BaseModel):
    tipo: Literal["onvif", "rtsp"] = "onvif"


class PersonCreate(BaseModel):
    nome: str = Field(min_length=1, max_length=100)
    tipo: Literal["morador", "visitante_frequente"] = "morador"
    observacao: Optional[str] = None


class PersonUpdate(BaseModel):
    nome: Optional[str] = Field(default=None, min_length=1, max_length=100)
    tipo: Optional[Literal["morador", "visitante_frequente"]] = None
    ativo: Optional[bool] = None
    observacao: Optional[str] = None


class SourceCreate(BaseModel):
    tipo: Literal["drive", "local"]
    url_ou_id: Optional[str] = None
    caminho: Optional[str] = None
    nome: Optional[str] = None
    substituir_fonte_id: Optional[int] = Field(default=None, gt=0)


class SourceUpdate(BaseModel):
    ativo: Optional[bool] = None
    nome: Optional[str] = None
    substituir_fonte_id: Optional[int] = Field(default=None, gt=0)


class SyncTriggerRequest(BaseModel):
    fonte_id: Optional[int] = None


class NewEventPerson(BaseModel):
    nome: str = Field(min_length=1, max_length=100)
    tipo: Literal["morador", "visitante_frequente"]


class EventReviewRequest(BaseModel):
    pessoa_id: Optional[int] = None
    nova_pessoa: Optional[NewEventPerson] = None


class EventBatchReviewRequest(BaseModel):
    evento_ids: list[int] = Field(min_length=1, max_length=200)
    pessoa_id: Optional[int] = None


class EventBatchDeleteRequest(BaseModel):
    evento_ids: list[int] = Field(min_length=1, max_length=200)
    simular: bool = False


class FaceLabelRequest(BaseModel):
    rosto_ids: list[int] = Field(min_length=1, max_length=200)
    pessoa_id: int


class FaceBatchRequest(BaseModel):
    rosto_ids: list[int] = Field(min_length=1, max_length=200)


class ApplyThresholdRequest(BaseModel):
    modo: Literal["dia", "noite"]


class PaginatedResponse(BaseModel):
    items: list[Any]
    total: int
    page: int
    page_size: int
