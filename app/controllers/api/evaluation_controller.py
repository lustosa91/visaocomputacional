"""Controller de avaliação de acurácia e desempenho real (§7A, §10.2)."""

from __future__ import annotations

import asyncio
import json
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import func
from sqlmodel import Session, select

from app.db.session import get_session
from app.evaluation.evaluator import EvaluationInProgressError
from app.evaluation.production import compute_production_metrics
from app.models.entities import Avaliacao, Usuario
from app.models.schemas import ApplyThresholdRequest
from app.security.csrf import verify_csrf
from app.security.deps import require_admin
from app.services.audit_service import log_audit
from app.services.config_service import update_dynamic_config

router = APIRouter(prefix="/api/avaliacao", tags=["avaliacao"])


def _serialize_eval(ev: Avaliacao | None) -> dict[str, Any] | None:
    if ev is None:
        return None
    return {
        "id": ev.id,
        "execucao_uuid": ev.execucao_uuid,
        "criado_em": ev.criado_em,
        "disparo": ev.disparo,
        "embedding_model": ev.embedding_model,
        "modo": ev.modo,
        "simulada": ev.simulada,
        "status": ev.status,
        "limiar_usado": ev.limiar_usado,
        "n_pessoas": ev.n_pessoas,
        "n_genuinos": ev.n_genuinos,
        "n_consultas_impostor": ev.n_consultas_impostor,
        "acuracia": ev.acuracia,
        "frr": ev.frr,
        "erro_identidade": ev.erro_identidade,
        "far": ev.far,
        "eer": ev.eer,
        "limiar_sugerido": ev.limiar_sugerido,
        "detalhes": json.loads(ev.detalhes),
    }


@router.get("/atual")
def api_current_evaluation(
    _: Usuario = Depends(require_admin),
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    dia = session.exec(
        select(Avaliacao).where(Avaliacao.modo == "dia").order_by(Avaliacao.criado_em.desc())
    ).first()
    noite = session.exec(
        select(Avaliacao).where(Avaliacao.modo == "noite").order_by(Avaliacao.criado_em.desc())
    ).first()
    return {"dia": _serialize_eval(dia), "noite": _serialize_eval(noite)}


@router.get("/historico")
def api_evaluation_history(
    modo: Optional[str] = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=50, ge=1, le=200),
    _: Usuario = Depends(require_admin),
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    stmt = select(Avaliacao)
    if modo in ("dia", "noite"):
        stmt = stmt.where(Avaliacao.modo == modo)
    total = int(session.exec(select(func.count()).select_from(stmt.subquery())).one())
    start = (page - 1) * page_size
    sliced = list(
        session.exec(stmt.order_by(Avaliacao.criado_em.asc()).offset(start).limit(page_size)).all()
    )
    return {
        "items": [
            {
                "id": r.id,
                "criado_em": r.criado_em,
                "modo": r.modo,
                "simulada": r.simulada,
                "status": r.status,
                "acuracia": r.acuracia,
                "frr": r.frr,
                "far": r.far,
                "limiar_usado": r.limiar_usado,
                "limiar_sugerido": r.limiar_sugerido,
            }
            for r in sliced
        ],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


@router.post("/recalcular", status_code=202)
async def api_recalculate_evaluation(
    request: Request,
    _: None = Depends(verify_csrf),
    __: Usuario = Depends(require_admin),
) -> dict[str, str]:
    eval_svc = request.app.state.eval_service
    if eval_svc._lock.locked():
        raise HTTPException(status_code=409, detail="Avaliação já está em andamento.")

    async def _run():
        try:
            await asyncio.to_thread(eval_svc.run_evaluation, "manual")
        except EvaluationInProgressError:
            pass

    asyncio.create_task(_run())
    return {"status": "agendado"}


@router.post("/aplicar-limiar")
def api_apply_threshold(
    payload: ApplyThresholdRequest,
    request: Request,
    _: None = Depends(verify_csrf),
    admin: Usuario = Depends(require_admin),
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    latest = session.exec(
        select(Avaliacao)
        .where(Avaliacao.modo == payload.modo)
        .order_by(Avaliacao.criado_em.desc())
    ).first()
    if latest is None or latest.limiar_sugerido is None:
        raise HTTPException(
            status_code=400,
            detail=f"Não há limiar sugerido disponível para o modo '{payload.modo}'.",
        )
    if latest.simulada:
        raise HTTPException(
            status_code=400,
            detail="Não é permitido aplicar limiar de avaliação simulada.",
        )
    if latest.n_consultas_impostor < 30:
        raise HTTPException(
            status_code=400,
            detail="Poucas consultas de impostores para aplicar limiar automaticamente (mínimo 30).",
        )
    if latest.limiar_sugerido < 0.35:
        raise HTTPException(
            status_code=400,
            detail="Limiar sugerido abaixo do piso mínimo de segurança (0,35).",
        )

    key = "recognition_threshold_night" if payload.modo == "noite" else "recognition_threshold"
    update_dynamic_config(
        session=session,
        settings=request.app.state.settings,
        updates={key: latest.limiar_sugerido},
        admin_id=admin.id,
    )
    log_audit(
        session,
        acao="aplicar_limiar",
        usuario_id=admin.id,
        detalhe={"modo": payload.modo, "chave": key, "limiar": latest.limiar_sugerido},
    )
    session.commit()
    return {"status": "ok", "modo": payload.modo, "limiar": latest.limiar_sugerido}


@router.get("/producao")
def api_production_metrics(
    dias: int = Query(default=30, ge=1, le=365),
    _: Usuario = Depends(require_admin),
    session: Session = Depends(get_session),
) -> dict[str, Any]:
    return compute_production_metrics(session, dias=dias)
