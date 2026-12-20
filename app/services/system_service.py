"""Serviços da área administrativa: painel, sistema (psutil/GPU/logs/backups) e auditoria (§5.2–5.4)."""

from __future__ import annotations

import os
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import cv2
import insightface
import onnxruntime as ort
import psutil
from fastapi import HTTPException
from sqlalchemy import func
from sqlmodel import Session, select

from app.__version__ import __version__
from app.config import Settings, mask_secret_url
from app.models.entities import (
    Auditoria,
    Avaliacao,
    Evento,
    FonteFotos,
    Rosto,
    Usuario,
)
from app.timeutil import ensure_utc, to_local, utc_now

_PROCESS_START_MONO = time.monotonic()
_DATA_DIR_SIZES_CACHE: dict[str, Any] = {"ts": 0.0, "sizes": {}}


def _calc_dir_size_mb(path: Path) -> float:
    total = 0
    if not path.exists():
        return 0.0
    for root, _, files in os.walk(path):
        for fn in files:
            try:
                total += (Path(root) / fn).stat().st_size
            except OSError:
                pass
    return round(total / (1024 * 1024), 2)


def get_cached_data_dir_sizes(settings: Settings) -> dict[str, float]:
    """Calcula tamanho de DATA_DIR por pasta com cache de 1 hora (§5.3)."""
    now = time.monotonic()
    if (now - _DATA_DIR_SIZES_CACHE["ts"]) < 3600.0 and _DATA_DIR_SIZES_CACHE["sizes"]:
        return _DATA_DIR_SIZES_CACHE["sizes"]

    folders = {
        "db": settings.db_dir,
        "backups": settings.backups_dir,
        "models": settings.models_dir,
        "cache": settings.data_dir / "cache",
        "uploads": settings.uploads_dir,
        "faces": settings.faces_dir,
        "events": settings.events_dir,
        "logs": settings.logs_dir,
        "review": settings.review_dir,
    }
    sizes = {name: _calc_dir_size_mb(p) for name, p in folders.items()}
    _DATA_DIR_SIZES_CACHE["ts"] = now
    _DATA_DIR_SIZES_CACHE["sizes"] = sizes
    return sizes


def get_gpu_metrics() -> Optional[dict[str, Any]]:
    pynvml = None
    initialized = False
    try:
        import pynvml as _pynvml

        pynvml = _pynvml
        pynvml.nvmlInit()
        initialized = True
        handle = pynvml.nvmlDeviceGetHandleByIndex(0)
        name = pynvml.nvmlDeviceGetName(handle)
        if isinstance(name, bytes):
            name = name.decode("utf-8", errors="replace")
        util = pynvml.nvmlDeviceGetUtilizationRates(handle)
        mem = pynvml.nvmlDeviceGetMemoryInfo(handle)
        return {
            "nome": name,
            "uso_pct": int(util.gpu),
            "mem_usada_mb": round(mem.used / (1024 * 1024), 1),
            "mem_total_mb": round(mem.total / (1024 * 1024), 1),
        }
    except Exception:
        return None
    finally:
        if initialized and pynvml is not None:
            try:
                pynvml.nvmlShutdown()
            except Exception:
                pass


def list_backups(settings: Settings) -> list[dict[str, Any]]:
    if not settings.backups_dir.exists():
        return []
    items = []
    for p in sorted(settings.backups_dir.glob("visao-*.sqlite3"), key=lambda x: x.name, reverse=True):
        st = p.stat()
        items.append(
            {
                "nome": p.name,
                "tamanho_mb": round(st.st_size / (1024 * 1024), 2),
                "modificado_em": to_local(
                    datetime.fromtimestamp(st.st_mtime, tz=timezone.utc),
                    settings.timezone,
                ),
            }
        )
    return items


def get_backup_file_validated(settings: Settings, nome: str) -> Path:
    """Valida nome contra lista de backups existentes (sem path traversal, §7)."""
    valid_names = {b["nome"] for b in list_backups(settings)}
    if nome not in valid_names:
        raise HTTPException(status_code=404, detail="Arquivo de backup não encontrado.")
    return (settings.backups_dir / nome).resolve()


def get_admin_dashboard_data(
    session: Session,
    settings: Settings,
    camera_manager,
) -> dict[str, Any]:
    counts = camera_manager.get_summary_counts() if camera_manager else {
        "total": 0, "online": 0, "offline": 0, "desabilitadas": 0
    }

    now_local = to_local(utc_now(), settings.timezone)
    today_start_local = now_local.replace(hour=0, minute=0, second=0, microsecond=0)
    today_start_utc = today_start_local.astimezone(__import__("datetime").timezone.utc)

    unk_alerted = int(
        session.exec(
            select(func.count(Evento.id)).where(
                Evento.ocorrido_em >= today_start_utc,
                Evento.tipo == "desconhecido",
                Evento.alerta_enviado.is_(True),
            )
        ).one()
    )
    unk_cooldown = int(
        session.exec(
            select(func.count(Evento.id)).where(
                Evento.ocorrido_em >= today_start_utc,
                Evento.tipo == "desconhecido",
                Evento.alerta_enviado.is_(False),
            )
        ).one()
    )
    rec_today = int(
        session.exec(
            select(func.count(Evento.id)).where(
                Evento.ocorrido_em >= today_start_utc,
                Evento.tipo == "reconhecido",
            )
        ).one()
    )

    unreviewed_unk = int(
        session.exec(
            select(func.count(Evento.id)).where(
                Evento.tipo == "desconhecido", Evento.revisado.is_(False)
            )
        ).one()
    )
    pending_faces = int(
        session.exec(
            select(func.count(Rosto.id)).where(Rosto.status.in_(["pendente", "baixa_qualidade"]))
        ).one()
    )

    eval_day = session.exec(
        select(Avaliacao).where(Avaliacao.modo == "dia").order_by(Avaliacao.criado_em.desc())
    ).first()
    eval_night = session.exec(
        select(Avaliacao).where(Avaliacao.modo == "noite").order_by(Avaliacao.criado_em.desc())
    ).first()

    sources = session.exec(select(FonteFotos).order_by(FonteFotos.id)).all()
    backups = list_backups(settings)

    usage = shutil.disk_usage(settings.data_dir)
    free_gb = round(usage.free / (1024**3), 1)
    proc = psutil.Process()

    return {
        "cameras": counts,
        "eventos_hoje": {
            "desconhecidos_alertados": unk_alerted,
            "desconhecidos_cooldown": unk_cooldown,
            "reconhecidos": rec_today,
        },
        "desconhecidos_nao_revisados": unreviewed_unk,
        "rostos_pendentes": pending_faces,
        "acuracia": {
            "dia": round(eval_day.acuracia * 100, 1) if eval_day and eval_day.acuracia is not None else None,
            "noite": round(eval_night.acuracia * 100, 1) if eval_night and eval_night.acuracia is not None else None,
        },
        "fontes": [
            {
                "id": s.id,
                "nome": s.nome,
                "tipo": s.tipo,
                "ultima_sync_em": s.ultima_sync_em,
                "ultimo_erro": s.ultimo_erro,
            }
            for s in sources
        ],
        "recursos": {
            "cpu_pct": psutil.cpu_percent(interval=None),
            "ram_proc_mb": round(proc.memory_info().rss / (1024 * 1024), 1),
            "ram_total_gb": round(psutil.virtual_memory().total / (1024**3), 1),
            "disco_livre_gb": free_gb,
            "alerta_disco": free_gb < 10.0,
            "gpu": get_gpu_metrics(),
            "ultimo_backup": backups[0] if backups else None,
        },
    }


def get_system_status(settings: Settings, camera_manager) -> dict[str, Any]:
    import sys

    proc = psutil.Process()
    uptime_s = int(time.monotonic() - _PROCESS_START_MONO)
    return {
        "versao_sistema": __version__,
        "python": sys.version.split()[0],
        "opencv": cv2.__version__,
        "onnxruntime": ort.__version__,
        "insightface": getattr(insightface, "__version__", "—"),
        "provider_onnx": camera_manager.get_provider_name() if camera_manager else "desabilitado",
        "worker_inferencia": (
            camera_manager.get_worker_health()
            if camera_manager
            else {"ativo": False, "reinicios": 0, "ultimo_erro": None}
        ),
        "uptime_segundos": uptime_s,
        "cpu_pct": psutil.cpu_percent(interval=None),
        "ram_proc_mb": round(proc.memory_info().rss / (1024 * 1024), 1),
        "gpu": get_gpu_metrics(),
        "pastas_mb": get_cached_data_dir_sizes(settings),
        "bootstrap_password_presente": bool(settings.bootstrap_camera_password.strip()),
    }


def read_system_logs(
    settings: Settings,
    nivel: Optional[str] = None,
    texto: Optional[str] = None,
    linhas: int = 300,
) -> list[str]:
    linhas = max(1, min(2000, linhas))
    from app.logging_config import arquivos_de_log

    raw_lines: list[str] = []
    # Do mais recente para trás até juntar linhas suficientes (um arquivo por dia).
    for log_file in reversed(arquivos_de_log(settings.logs_dir)):
        try:
            texto_arquivo = log_file.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        raw_lines = texto_arquivo.splitlines() + raw_lines
        if len(raw_lines) >= linhas * 5:
            break
    filtered = []
    for ln in raw_lines:
        if nivel and f"| {nivel.upper()}" not in ln:
            continue
        if texto and texto.lower() not in ln.lower():
            continue
        filtered.append(mask_secret_url(ln))
    return filtered[-linhas:]


def list_audit_entries(
    session: Session,
    usuario_id: Optional[int] = None,
    acao: Optional[str] = None,
    de: Optional[Any] = None,
    ate: Optional[Any] = None,
    page: int = 1,
    page_size: int = 50,
) -> dict[str, Any]:
    page = max(1, page)
    page_size = max(1, min(200, page_size))

    stmt = select(Auditoria)
    if usuario_id is not None:
        stmt = stmt.where(Auditoria.usuario_id == usuario_id)
    if acao:
        stmt = stmt.where(Auditoria.acao == acao)
    if de is not None:
        stmt = stmt.where(Auditoria.criado_em >= ensure_utc(de))
    if ate is not None:
        stmt = stmt.where(Auditoria.criado_em <= ensure_utc(ate))

    total = int(session.exec(select(func.count()).select_from(stmt.subquery())).one())
    start = (page - 1) * page_size
    sliced = list(
        session.exec(stmt.order_by(Auditoria.criado_em.desc()).offset(start).limit(page_size)).all()
    )

    user_ids = {r.usuario_id for r in sliced if r.usuario_id is not None}
    users_map: dict[int, str] = {}
    if user_ids:
        users_map = {
            uid: nome
            for uid, nome in session.exec(
                select(Usuario.id, Usuario.nome).where(Usuario.id.in_(user_ids))
            ).all()
        }
    return {
        "items": [
            {
                "id": r.id,
                "usuario_id": r.usuario_id,
                "usuario_nome": users_map.get(r.usuario_id, "Sistema") if r.usuario_id else "Sistema",
                "acao": r.acao,
                "detalhe": r.detalhe,
                "criado_em": r.criado_em,
            }
            for r in sliced
        ],
        "total": total,
        "page": page,
        "page_size": page_size,
    }
