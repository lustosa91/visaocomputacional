"""Serviço de gerenciamento de pessoas e contagem de rostos dia/noite."""

from __future__ import annotations

from fastapi import HTTPException
from sqlmodel import Session, select

from app.models.entities import Pessoa, Rosto, normalize_person_name
from app.services.audit_service import log_audit
from app.services.config_service import increment_gallery_version
from app.timeutil import utc_now


def list_people_with_counts(session: Session) -> list[dict]:
    people = session.exec(select(Pessoa).order_by(Pessoa.nome)).all()
    labeled_faces = session.exec(
        select(Rosto.pessoa_id, Rosto.modo).where(Rosto.status == "rotulado")
    ).all()

    counts_day: dict[int, int] = {}
    counts_night: dict[int, int] = {}
    for pid, modo in labeled_faces:
        if pid is None:
            continue
        if modo == "noite":
            counts_night[pid] = counts_night.get(pid, 0) + 1
        else:
            counts_day[pid] = counts_day.get(pid, 0) + 1

    result = []
    for p in people:
        d_cnt = counts_day.get(p.id, 0)
        n_cnt = counts_night.get(p.id, 0)
        result.append(
            {
                "id": p.id,
                "nome": p.nome,
                "nome_normalizado": p.nome_normalizado,
                "tipo": p.tipo,
                "ativo": p.ativo,
                "observacao": p.observacao,
                "criado_em": p.criado_em,
                "rostos_dia": d_cnt,
                "rostos_noite": n_cnt,
                "rostos_total": d_cnt + n_cnt,
            }
        )
    return result


def create_person(
    session: Session,
    nome: str,
    tipo: str,
    observacao: str | None = None,
    admin_id: int | None = None,
) -> Pessoa:
    cleaned = " ".join(nome.strip().split())
    if not cleaned:
        raise HTTPException(status_code=400, detail="Informe o nome da pessoa.")
    norm = normalize_person_name(cleaned)

    existing = session.exec(
        select(Pessoa).where(Pessoa.nome_normalizado == norm)
    ).first()
    if existing is not None:
        raise HTTPException(status_code=400, detail=f"Já existe uma pessoa cadastrada como '{existing.nome}'.")

    person = Pessoa(
        nome=cleaned,
        nome_normalizado=norm,
        tipo=tipo,
        ativo=True,
        observacao=observacao.strip() if observacao else None,
        criado_em=utc_now(),
    )
    session.add(person)
    session.flush()
    log_audit(
        session,
        acao="criar_pessoa",
        usuario_id=admin_id,
        detalhe={"pessoa_id": person.id, "nome": person.nome, "tipo": person.tipo},
    )
    session.commit()
    session.refresh(person)
    return person


def update_person(
    session: Session,
    pessoa_id: int,
    admin_id: int,
    nome: str | None = None,
    tipo: str | None = None,
    ativo: bool | None = None,
    observacao: str | None = None,
) -> Pessoa:
    person = session.get(Pessoa, pessoa_id)
    if person is None:
        raise HTTPException(status_code=404, detail="Pessoa não encontrada.")

    gallery_changed = False
    if nome is not None:
        cleaned = " ".join(nome.strip().split())
        if not cleaned:
            raise HTTPException(status_code=400, detail="Nome inválido.")
        norm = normalize_person_name(cleaned)
        dup = session.exec(
            select(Pessoa).where(Pessoa.nome_normalizado == norm, Pessoa.id != pessoa_id)
        ).first()
        if dup is not None:
            raise HTTPException(status_code=400, detail="Já existe outra pessoa com este nome.")
        person.nome = cleaned
        person.nome_normalizado = norm

    if tipo is not None:
        person.tipo = tipo
    if ativo is not None and ativo != person.ativo:
        person.ativo = ativo
        gallery_changed = True
    if observacao is not None:
        person.observacao = observacao.strip() or None

    session.add(person)
    if gallery_changed:
        increment_gallery_version(session)
    log_audit(
        session,
        acao="editar_pessoa",
        usuario_id=admin_id,
        detalhe={"pessoa_id": person.id, "nome": person.nome, "ativo": person.ativo},
    )
    session.commit()
    session.refresh(person)
    return person


def get_person_faces(session: Session, pessoa_id: int) -> tuple[Pessoa, list[Rosto]]:
    person = session.get(Pessoa, pessoa_id)
    if person is None:
        raise HTTPException(status_code=404, detail="Pessoa não encontrada.")
    faces = session.exec(
        select(Rosto)
        .where(Rosto.pessoa_id == pessoa_id, Rosto.status == "rotulado")
        .order_by(Rosto.criado_em.desc())
    ).all()
    return person, list(faces)
