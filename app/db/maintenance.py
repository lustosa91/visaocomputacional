"""Rotinas diárias de backup SQLite e retenção de eventos/rostos (§8.7)."""

from __future__ import annotations

import json
import logging
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy.engine import Engine
from sqlmodel import Session, select

from app.config import Settings
from app.models.entities import Configuracao, Evento, Foto, Rosto, Sessao
from app.timeutil import to_local, utc_now

logger = logging.getLogger(__name__)


def _unlink_if_exists(path_str: str | None) -> None:
    if not path_str:
        return
    try:
        p = Path(path_str)
        if p.exists() and p.is_file():
            p.unlink()
    except OSError as exc:
        logger.warning("Falha ao remover arquivo %s: %s", path_str, exc)


def run_daily_backup(settings: Settings) -> Path | None:
    """Cria backup consistente do SQLite em DATA_DIR/backups/ mantendo os 7 mais recentes."""
    if not settings.db_path.exists():
        return None

    settings.backups_dir.mkdir(parents=True, exist_ok=True)
    local_today = to_local(utc_now(), settings.timezone).strftime("%Y%m%d")
    dest = settings.backups_dir / f"visao-{local_today}.sqlite3"

    src_conn = sqlite3.connect(str(settings.db_path), timeout=15)
    try:
        dst_conn = sqlite3.connect(str(dest))
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
    finally:
        src_conn.close()

    backups = sorted(
        settings.backups_dir.glob("visao-*.sqlite3"),
        key=lambda p: p.name,
        reverse=True,
    )
    for old_backup in backups[7:]:
        _unlink_if_exists(str(old_backup))

    logger.info("Backup SQLite concluído: %s", dest.name)
    return dest


def run_daily_retention(
    settings: Settings,
    engine: Engine,
    retencao_dias: int | None = None,
) -> dict[str, int]:
    """Aplica política de retenção de eventos e limpeza de cache removido (§8.7)."""
    days = retencao_dias if retencao_dias is not None else settings.retencao_dias
    cutoff = utc_now() - timedelta(days=days)

    files_to_delete: list[str] = []
    preserved = 0
    deleted_events = 0
    deleted_cache = 0
    purged_faces = 0

    with Session(engine) as session:
        old_events = session.exec(
            select(Evento).where(Evento.ocorrido_em < cutoff)
        ).all()

        rostos_by_evento: dict[int, list[Rosto]] = {}
        old_event_ids = [evt.id for evt in old_events if evt.id is not None]
        if old_event_ids:
            for r in session.exec(
                select(Rosto).where(Rosto.evento_id.in_(old_event_ids))
            ).all():
                if r.evento_id is not None:
                    rostos_by_evento.setdefault(r.evento_id, []).append(r)

        for evt in old_events:
            rostos = rostos_by_evento.get(evt.id, []) if evt.id is not None else []
            has_labeled = any(r.status == "rotulado" for r in rostos)

            if has_labeled:
                if evt.snapshot_path:
                    files_to_delete.append(evt.snapshot_path)
                    evt.snapshot_path = ""
                    session.add(evt)
                preserved += 1
            else:
                if evt.snapshot_path:
                    files_to_delete.append(evt.snapshot_path)
                for r in rostos:
                    if r.recorte_path:
                        files_to_delete.append(r.recorte_path)
                    session.delete(r)
                session.flush()
                session.delete(evt)
                session.flush()
                deleted_events += 1

        removed_photos = session.exec(
            select(Foto).where(
                Foto.status == "removida",
                Foto.caminho_cache.is_not(None),
            )
        ).all()
        for photo in removed_photos:
            if photo.caminho_cache:
                files_to_delete.append(photo.caminho_cache)
                photo.caminho_cache = None
                session.add(photo)
                deleted_cache += 1

        # Purga rostos marcados como 'removido' para não reter embeddings biométricos órfãos
        removed_faces = session.exec(
            select(Rosto).where(Rosto.status == "removido")
        ).all()
        for rf in removed_faces:
            if rf.recorte_path:
                files_to_delete.append(rf.recorte_path)
            session.delete(rf)
            purged_faces += 1

        # Limpeza de sessões expiradas ou revogadas há mais de 30 dias (§2.3)
        session_cutoff = utc_now() - timedelta(days=30)
        old_sessions = session.exec(
            select(Sessao).where(
                (Sessao.expira_em < session_cutoff)
                | (Sessao.revogada.is_(True) & (Sessao.revogada_em < session_cutoff))
            )
        ).all()
        for sess in old_sessions:
            session.delete(sess)

        session.commit()

    # Arquivos removidos somente após commit bem-sucedido
    for path_str in files_to_delete:
        _unlink_if_exists(path_str)

    logger.info(
        "Retenção concluída: eventos_removidos=%d, preservados=%d, cache_drive_limpo=%d, rostos_purgados=%d",
        deleted_events,
        preserved,
        deleted_cache,
        purged_faces,
    )
    return {
        "eventos_removidos": deleted_events,
        "eventos_preservados": preserved,
        "cache_limpo": deleted_cache,
        "rostos_purgados": purged_faces,
    }


def _get_or_set_date_flag(session: Session, key: str, value: str | None = None) -> str | None:
    row = session.get(Configuracao, key)
    if value is None:
        if row is None:
            return None
        try:
            return str(json.loads(row.valor))
        except Exception:
            return row.valor
    now = utc_now()
    serialized = json.dumps(value)
    if row is None:
        row = Configuracao(chave=key, valor=serialized, atualizado_em=now)
    else:
        row.valor = serialized
        row.atualizado_em = now
    session.add(row)
    return value


def run_maintenance_if_due(
    settings: Settings,
    engine: Engine,
    now_utc: datetime | None = None,
) -> dict[str, bool]:
    """Executa backup e retenção diários a partir das 03:00 locais (com catch-up se hibernou)."""
    local_now = to_local(now_utc or utc_now(), settings.timezone)
    if local_now.hour < 3:
        return {"backup": False, "retencao": False}

    date_str = local_now.strftime("%Y-%m-%d")
    with Session(engine) as session:
        last_bkp = _get_or_set_date_flag(session, "ultima_data_backup")
        last_ret = _get_or_set_date_flag(session, "ultima_data_retencao")
        ret_row = session.get(Configuracao, "retencao_dias")
        retencao_dias = settings.retencao_dias
        if ret_row is not None:
            try:
                retencao_dias = int(json.loads(ret_row.valor))
            except Exception:
                pass

    did_bkp = False
    did_ret = False

    if last_bkp != date_str:
        run_daily_backup(settings)
        with Session(engine) as session:
            _get_or_set_date_flag(session, "ultima_data_backup", date_str)
            session.commit()
        did_bkp = True

    if last_ret != date_str:
        run_daily_retention(settings, engine, retencao_dias)
        with Session(engine) as session:
            _get_or_set_date_flag(session, "ultima_data_retencao", date_str)
            session.commit()
        did_ret = True

    return {"backup": did_bkp, "retencao": did_ret}
