"""Registro de auditoria de ações do sistema e dos usuários."""

from __future__ import annotations

import json
from typing import Any, Optional

from sqlmodel import Session

from app.models.entities import Auditoria
from app.timeutil import utc_now


def log_audit(
    session: Session,
    acao: str,
    usuario_id: Optional[int] = None,
    detalhe: Optional[dict[str, Any]] = None,
) -> None:
    """Adiciona registro de auditoria na transação atual."""
    entry = Auditoria(
        usuario_id=usuario_id,
        acao=acao,
        detalhe=json.dumps(detalhe, ensure_ascii=False) if detalhe is not None else None,
        criado_em=utc_now(),
    )
    session.add(entry)
