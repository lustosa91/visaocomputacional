"""Controller de pessoas (§10.2)."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from sqlmodel import Session

from app.db.session import get_session
from app.models.entities import Usuario
from app.models.schemas import PersonCreate, PersonUpdate
from app.security.csrf import verify_csrf
from app.security.deps import require_admin
from app.services.people_service import (
    create_person,
    delete_person,
    get_person_faces,
    list_people_with_counts,
    person_deletion_impact,
    update_person,
)

router = APIRouter(prefix="/api/pessoas", tags=["pessoas"])


@router.get("")
def api_list_people(
    _: Usuario = Depends(require_admin),
    session: Session = Depends(get_session),
) -> list[dict]:
    return list_people_with_counts(session)


@router.post("")
def api_create_person(
    payload: PersonCreate,
    _: None = Depends(verify_csrf),
    admin: Usuario = Depends(require_admin),
    session: Session = Depends(get_session),
) -> dict:
    p = create_person(
        session=session,
        nome=payload.nome,
        tipo=payload.tipo,
        observacao=payload.observacao,
        admin_id=admin.id,
    )
    return {"id": p.id, "nome": p.nome, "tipo": p.tipo, "ativo": p.ativo, "observacao": p.observacao}


@router.patch("/{pessoa_id}")
def api_update_person(
    pessoa_id: int,
    payload: PersonUpdate,
    request: Request,
    _: None = Depends(verify_csrf),
    admin: Usuario = Depends(require_admin),
    session: Session = Depends(get_session),
) -> dict:
    p = update_person(
        session=session,
        pessoa_id=pessoa_id,
        admin_id=admin.id,
        nome=payload.nome,
        tipo=payload.tipo,
        ativo=payload.ativo,
        observacao=payload.observacao,
    )
    if payload.ativo is not None:
        eval_svc = getattr(request.app.state, "eval_service", None)
        if eval_svc is not None:
            eval_svc.schedule_debounced()
    return {"id": p.id, "nome": p.nome, "tipo": p.tipo, "ativo": p.ativo, "observacao": p.observacao}


@router.delete("/{pessoa_id}")
def api_delete_person(
    pessoa_id: int,
    request: Request,
    _: None = Depends(verify_csrf),
    admin: Usuario = Depends(require_admin),
    session: Session = Depends(get_session),
) -> dict:
    """Exclui a pessoa, seus rostos e as fotos do cadastro guiado (sem volta)."""
    res = delete_person(session, request.app.state.settings, pessoa_id, admin.id)
    eval_svc = getattr(request.app.state, "eval_service", None)
    if eval_svc is not None:
        eval_svc.schedule_debounced()
    return res


@router.get("/{pessoa_id}/impacto-exclusao")
def api_person_deletion_impact(
    pessoa_id: int,
    _: Usuario = Depends(require_admin),
    session: Session = Depends(get_session),
) -> dict:
    """O que será apagado ao excluir a pessoa (para o aviso de confirmação)."""
    return person_deletion_impact(session, pessoa_id)


@router.get("/{pessoa_id}/rostos")
def api_person_faces(
    pessoa_id: int,
    _: Usuario = Depends(require_admin),
    session: Session = Depends(get_session),
) -> dict:
    person, faces = get_person_faces(session, pessoa_id)
    return {
        "pessoa": {"id": person.id, "nome": person.nome, "tipo": person.tipo, "ativo": person.ativo},
        "rostos": [
            {
                "id": r.id,
                "modo": r.modo,
                "origem": r.origem,
                "quality_score": round(r.quality_score, 3),
                "criado_em": r.criado_em,
            }
            for r in faces
        ],
    }
