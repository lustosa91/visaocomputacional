"""Serviço de configuração dinâmica e controle de gallery_version (§4.3, §8.6)."""

from __future__ import annotations

import json
from typing import Any, Optional

from sqlmodel import Session, select

from app.config import (
    DYNAMIC_CONFIG_SPECS,
    Settings,
    get_dynamic_defaults,
    parse_config_json,
    validate_dynamic_config_value,
)
from app.models.entities import Configuracao
from app.services.audit_service import log_audit
from app.timeutil import utc_now


class ConfigValidationError(ValueError):
    """Erro de validação cruzada entre parâmetros dinâmicos (HTTP 422)."""


def get_gallery_version(session: Session) -> int:
    row = session.get(Configuracao, "gallery_version")
    if row is None:
        return 0
    try:
        return int(parse_config_json(row.valor))
    except (TypeError, ValueError):
        return 0


def increment_gallery_version(session: Session) -> int:
    """Incrementa gallery_version na mesma transação."""
    row = session.get(Configuracao, "gallery_version")
    now = utc_now()
    if row is None:
        new_ver = 1
        row = Configuracao(chave="gallery_version", valor=json.dumps(new_ver), atualizado_em=now)
    else:
        new_ver = get_gallery_version(session) + 1
        row.valor = json.dumps(new_ver)
        row.atualizado_em = now
    session.add(row)
    return new_ver


def get_effective_config(session: Session, settings: Settings) -> dict[str, Any]:
    """Retorna configuração dinâmica com precedência: banco > .env > padrão (§8.6)."""
    defaults = get_dynamic_defaults(settings)
    rows = session.exec(select(Configuracao)).all()
    for row in rows:
        if row.chave in DYNAMIC_CONFIG_SPECS:
            defaults[row.chave] = parse_config_json(row.valor)
    return defaults


def update_dynamic_config(
    session: Session,
    settings: Settings,
    updates: dict[str, Any],
    admin_id: Optional[int] = None,
) -> dict[str, Any]:
    """Valida e persiste atualizações de configuração dinâmica."""
    now = utc_now()
    validated: dict[str, Any] = {}
    for key, raw_val in updates.items():
        validated[key] = validate_dynamic_config_value(key, raw_val)

    merged = get_effective_config(session, settings)
    merged.update(validated)
    window = int(merged["confirm_window"])
    for votes_key in ("confirm_min_votes", "confirm_min_votes_night"):
        votes = int(merged[votes_key])
        if votes <= (window // 2) or votes > window:
            raise ConfigValidationError(
                f"{votes_key} ({votes}) deve ser maior que metade da janela ({window // 2}) "
                f"e no máximo igual a confirm_window ({window})."
            )

    for key, val in validated.items():
        row = session.get(Configuracao, key)
        serialized = json.dumps(val, ensure_ascii=False)
        if row is None:
            row = Configuracao(chave=key, valor=serialized, atualizado_em=now)
        else:
            row.valor = serialized
            row.atualizado_em = now
        session.add(row)

    if validated:
        log_audit(session, acao="alterar_config", usuario_id=admin_id, detalhe=validated)
    session.commit()
    return get_effective_config(session, settings)
