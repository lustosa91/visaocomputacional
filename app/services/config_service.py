"""Serviço de configuração dinâmica e controle de gallery_version (§4.3, §8.6)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any, Optional

from sqlalchemy.dialects.sqlite import insert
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
from app.timeutil import ensure_utc, format_br, utc_now

ALERT_PAUSE_KEY = "alertas_pausados_ate"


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
        elif row.chave == ALERT_PAUSE_KEY:
            value = parse_config_json(row.valor)
            defaults[ALERT_PAUSE_KEY] = ensure_utc(datetime.fromisoformat(value)) if value else None
    return defaults


def alert_status(cfg: dict[str, Any], timezone: str) -> dict[str, Any]:
    until = cfg.get(ALERT_PAUSE_KEY)
    now = utc_now()
    if not cfg["alerts_enabled"]:
        return {"estado": "desativados"}
    if until and until > now:
        return {
            "estado": "pausados",
            "ate": format_br(until, timezone),
            "segundos_restantes": (until - now).total_seconds(),
        }
    return {"estado": "ativos"}


def event_alerts_enabled(cfg: dict[str, Any], now: datetime) -> bool:
    until = cfg.get(ALERT_PAUSE_KEY)
    return bool(cfg["alerts_enabled"]) and (until is None or until <= now)


def set_alert_pause(
    session: Session, settings: Settings, minutes: int | None, admin_id: int
) -> dict[str, Any]:
    now = utc_now()
    cfg = get_effective_config(session, settings)
    if minutes is not None and not cfg["alerts_enabled"]:
        raise ConfigValidationError("Ative os alertas em Configurações antes de programar uma pausa.")
    until = now + timedelta(minutes=minutes) if minutes is not None else None
    value = json.dumps(until.isoformat() if until else None)
    stmt = insert(Configuracao).values(chave=ALERT_PAUSE_KEY, valor=value, atualizado_em=now)
    session.execute(stmt.on_conflict_do_update(
        index_elements=["chave"], set_={"valor": value, "atualizado_em": now}
    ))
    log_audit(
        session, acao="pausar_alertas" if until else "retomar_alertas",
        usuario_id=admin_id, detalhe={"minutos": minutes},
    )
    session.commit()
    cfg[ALERT_PAUSE_KEY] = until
    return alert_status(cfg, settings.timezone)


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
