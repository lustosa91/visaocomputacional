"""Utilitários de data/hora (UTC <-> America/Sao_Paulo) e agendamento de alertas."""

from __future__ import annotations

import logging
from datetime import datetime, time, timezone
from zoneinfo import ZoneInfo


def utc_now() -> datetime:
    """Retorna datetime atual em UTC (timezone-aware)."""
    return datetime.now(timezone.utc)


def ensure_utc(dt: datetime) -> datetime:
    """Garante que um datetime seja timezone-aware em UTC."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def to_local(dt: datetime, tz_name: str = "America/Sao_Paulo") -> datetime:
    """Converte um datetime UTC (ou naive UTC) para o fuso local."""
    return ensure_utc(dt).astimezone(ZoneInfo(tz_name))


def format_br(dt: datetime | None, tz_name: str = "America/Sao_Paulo") -> str:
    """Formata datetime no padrão brasileiro DD/MM/AAAA HH:MM."""
    if dt is None:
        return "—"
    return to_local(dt, tz_name).strftime("%d/%m/%Y %H:%M")


def local_date_parts(dt: datetime | None = None, tz_name: str = "America/Sao_Paulo") -> tuple[str, str, str]:
    """Retorna (AAAA, MM, DD) no fuso local para organização de pastas."""
    local_dt = to_local(dt or utc_now(), tz_name)
    return f"{local_dt.year:04d}", f"{local_dt.month:02d}", f"{local_dt.day:02d}"


def _parse_hhmm(value: str) -> time:
    hh, mm = value.strip().split(":")
    return time(hour=int(hh), minute=int(mm))


def is_within_alert_schedule(
    schedule_str: str | None,
    dt_utc: datetime | None = None,
    tz_name: str = "America/Sao_Paulo",
) -> bool:
    """Verifica se o horário local está dentro das faixas HH:MM-HH:MM.

    Vazio = 24h (sempre verdadeiro). Suporta faixas que cruzam a meia-noite (ex.: 22:00-06:00).
    """
    if not schedule_str or not schedule_str.strip():
        return True

    local_t = to_local(dt_utc or utc_now(), tz_name).time()
    ranges = [item.strip() for item in schedule_str.split(",") if item.strip()]
    if not ranges:
        return True

    for item in ranges:
        try:
            start_s, end_s = item.split("-", 1)
            start_t = _parse_hhmm(start_s)
            end_t = _parse_hhmm(end_s)
        except ValueError:
            # Agenda corrompida: melhor alertar sempre do que derrubar a análise ou perder alertas.
            logging.getLogger(__name__).warning("Faixa de agenda inválida ignorada: %r", item)
            return True

        if start_t <= end_t:
            if start_t <= local_t <= end_t:
                return True
        else:
            # Faixa cruza a meia-noite (ex.: 22:00-06:00)
            if local_t >= start_t or local_t <= end_t:
                return True

    return False
