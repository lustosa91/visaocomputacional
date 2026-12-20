"""Serviço de listagem e ações em lote sobre rostos (tudo ou nada, §7 e §10.2)."""

from __future__ import annotations

from typing import Any

import numpy as np
from fastapi import HTTPException
from sqlmodel import Session, select

from app.models.entities import FonteFotos, Foto, Pessoa, Rosto, bytes_to_embedding
from app.services.audit_service import log_audit
from app.services.config_service import increment_gallery_version
from app.timeutil import utc_now

COMPATIBLE_STATUSES = {
    "rotular": {"pendente", "baixa_qualidade", "ignorado", "rotulado"},
    "aceitar_sugestao": {"pendente", "baixa_qualidade"},
    "ignorar": {"pendente", "baixa_qualidade", "rotulado"},
    "desfazer": {"rotulado", "ignorado"},
}


def list_faces(
    session: Session,
    status: str | None = None,
    origem: str | None = None,
    modo: str | None = None,
    cluster_id: int | None = None,
    com_sugestao: bool | None = None,
    fonte_id: int | None = None,
    page: int = 1,
    page_size: int = 200,
) -> dict[str, Any]:
    page = max(1, page)
    page_size = max(1, min(200, page_size))

    light_stmt = select(Rosto.id, Rosto.cluster_id, Rosto.quality_score)
    if status:
        light_stmt = light_stmt.where(Rosto.status == status)
    else:
        light_stmt = light_stmt.where(Rosto.status.in_(["pendente", "baixa_qualidade"]))

    if origem:
        light_stmt = light_stmt.where(Rosto.origem == origem)
    if modo:
        light_stmt = light_stmt.where(Rosto.modo == modo)
    if cluster_id is not None:
        light_stmt = light_stmt.where(Rosto.cluster_id == cluster_id)
    if com_sugestao is True:
        light_stmt = light_stmt.where(Rosto.pessoa_sugerida_id.is_not(None))
    elif com_sugestao is False:
        light_stmt = light_stmt.where(Rosto.pessoa_sugerida_id.is_(None))
    if fonte_id is not None:
        light_stmt = light_stmt.join(Foto, Rosto.foto_id == Foto.id).where(Foto.fonte_id == fonte_id)

    all_meta = list(session.exec(light_stmt).all())

    # Ordenar grupos por tamanho decrescente, "Sem grupo" por último (§7)
    cluster_sizes: dict[int | None, int] = {}
    for _rid, cid, _q in all_meta:
        cluster_sizes[cid] = cluster_sizes.get(cid, 0) + 1

    all_meta.sort(
        key=lambda row: (
            row[1] is None,
            -cluster_sizes.get(row[1], 0),
            row[1] if row[1] is not None else 999999,
            -row[2],
            row[0] or 0,
        )
    )

    total = len(all_meta)
    start = (page - 1) * page_size
    sliced_ids = [row[0] for row in all_meta[start : start + page_size]]

    if not sliced_ids:
        return {"items": [], "total": total, "page": page, "page_size": page_size}

    rows_by_id: dict[int, Any] = {}
    face_rows = session.exec(
        select(
            Rosto.id,
            Rosto.uuid,
            Rosto.origem,
            Rosto.foto_id,
            Rosto.evento_id,
            Rosto.modo,
            Rosto.det_score,
            Rosto.quality_score,
            Rosto.cluster_id,
            Rosto.pessoa_id,
            Rosto.pessoa_sugerida_id,
            Rosto.score_sugestao,
            Rosto.origem_sugestao,
            Rosto.status,
            Rosto.criado_em,
        ).where(Rosto.id.in_(sliced_ids))
    ).all()
    for row in face_rows:
        rows_by_id[row[0]] = row

    sliced = [rows_by_id[rid] for rid in sliced_ids if rid in rows_by_id]

    person_ids = {
        pid
        for r in sliced
        for pid in (r.pessoa_id, r.pessoa_sugerida_id)
        if pid is not None
    }
    people_map: dict[int, str] = {}
    if person_ids:
        people_map = {
            pid: nome
            for pid, nome in session.exec(
                select(Pessoa.id, Pessoa.nome).where(Pessoa.id.in_(person_ids))
            ).all()
        }

    fonte_names_by_foto: dict[int, str] = {}
    foto_ids = [r.foto_id for r in sliced if r.foto_id is not None]
    if foto_ids:
        rows = session.exec(
            select(Foto.id, FonteFotos.nome)
            .join(FonteFotos, Foto.fonte_id == FonteFotos.id)
            .where(Foto.id.in_(foto_ids))
        ).all()
        fonte_names_by_foto = {fid: fname for fid, fname in rows}

    items = []
    for r in sliced:
        items.append(
            {
                "id": r.id,
                "uuid": r.uuid,
                "origem": r.origem,
                "foto_id": r.foto_id,
                "evento_id": r.evento_id,
                "modo": r.modo,
                "det_score": round(r.det_score, 3),
                "quality_score": round(r.quality_score, 3),
                "cluster_id": r.cluster_id,
                "pessoa_id": r.pessoa_id,
                "pessoa_nome": people_map.get(r.pessoa_id) if r.pessoa_id else None,
                "pessoa_sugerida_id": r.pessoa_sugerida_id,
                "pessoa_sugerida_nome": people_map.get(r.pessoa_sugerida_id)
                if r.pessoa_sugerida_id
                else None,
                "score_sugestao": round(r.score_sugestao, 3) if r.score_sugestao is not None else None,
                "origem_sugestao": r.origem_sugestao,
                "status": r.status,
                "fonte_nome": fonte_names_by_foto.get(r.foto_id) if r.foto_id else "Câmera",
                "criado_em": r.criado_em,
            }
        )

    return {"items": items, "total": total, "page": page, "page_size": page_size}


def _load_and_validate_batch(
    session: Session,
    rosto_ids: list[int],
    action: str,
) -> list[Rosto]:
    if not rosto_ids or len(rosto_ids) > 200:
        raise HTTPException(
            status_code=400,
            detail="Informe entre 1 e 200 IDs de rostos.",
        )

    unique_ids = list(dict.fromkeys(rosto_ids))
    faces = list(session.exec(select(Rosto).where(Rosto.id.in_(unique_ids))).all())
    found_map = {f.id: f for f in faces}

    missing = [rid for rid in unique_ids if rid not in found_map]
    if missing:
        raise HTTPException(
            status_code=400,
            detail=f"Rostos inexistentes: {missing}",
        )

    allowed = COMPATIBLE_STATUSES[action]
    incompatible = [f.id for f in faces if f.status not in allowed]
    if incompatible:
        raise HTTPException(
            status_code=400,
            detail=f"Rostos em status incompatível para '{action}': {incompatible}",
        )

    if action == "aceitar_sugestao":
        without_suggestion = [f.id for f in faces if f.pessoa_sugerida_id is None]
        if without_suggestion:
            raise HTTPException(
                status_code=400,
                detail=f"Rostos sem sugestão para aceitar: {without_suggestion}",
            )

    return faces


def label_faces_with_warnings(
    session: Session,
    rosto_ids: list[int],
    pessoa_id: int,
    admin_id: int,
) -> tuple[int, list[str]]:
    person = session.get(Pessoa, pessoa_id)
    if person is None:
        raise HTTPException(status_code=404, detail="Pessoa não encontrada.")

    faces = _load_and_validate_batch(session, rosto_ids, "rotular")
    avisos: list[str] = []
    low_q = [f.id for f in faces if f.status == "baixa_qualidade"]
    if low_q:
        avisos.append(
            f"{len(low_q)} rosto(s) de baixa qualidade rotulado(s); "
            "podem reduzir a precisão do reconhecimento."
        )

    existing_faces = session.exec(
        select(Rosto.embedding).where(
            Rosto.pessoa_id == pessoa_id,
            Rosto.status == "rotulado",
        )
    ).all()
    if existing_faces:
        embs = [bytes_to_embedding(b) for b in existing_faces]
        centroid = np.mean(embs, axis=0)
        norm = float(np.linalg.norm(centroid))
        if norm > 0:
            centroid = centroid / norm
            outliers = [
                f.id
                for f in faces
                if float(np.dot(bytes_to_embedding(f.embedding), centroid)) < 0.35
            ]
            if outliers:
                avisos.append(
                    f"{len(outliers)} rosto(s) com baixa similaridade ao perfil atual de {person.nome}."
                )

    now = utc_now()
    for f in faces:
        f.status = "rotulado"
        f.pessoa_id = pessoa_id
        f.cluster_id = None
        f.rotulado_por = admin_id
        f.rotulado_em = now
        session.add(f)

    increment_gallery_version(session)
    log_audit(
        session,
        acao="rotular",
        usuario_id=admin_id,
        detalhe={"pessoa_id": pessoa_id, "rosto_ids": [f.id for f in faces]},
    )
    session.commit()
    return len(faces), avisos


def label_faces(
    session: Session,
    rosto_ids: list[int],
    pessoa_id: int,
    admin_id: int,
) -> int:
    count, _ = label_faces_with_warnings(session, rosto_ids, pessoa_id, admin_id)
    return count


def accept_face_suggestions(
    session: Session,
    rosto_ids: list[int],
    admin_id: int,
) -> int:
    faces = _load_and_validate_batch(session, rosto_ids, "aceitar_sugestao")
    now = utc_now()
    for f in faces:
        f.status = "rotulado"
        f.pessoa_id = f.pessoa_sugerida_id
        f.cluster_id = None
        f.rotulado_por = admin_id
        f.rotulado_em = now
        session.add(f)

    increment_gallery_version(session)
    log_audit(
        session,
        acao="rotular",
        usuario_id=admin_id,
        detalhe={"via": "aceitar_sugestao", "rosto_ids": [f.id for f in faces]},
    )
    session.commit()
    return len(faces)


def ignore_faces(
    session: Session,
    rosto_ids: list[int],
    admin_id: int,
) -> int:
    faces = _load_and_validate_batch(session, rosto_ids, "ignorar")
    had_labeled = any(f.status == "rotulado" for f in faces)
    now = utc_now()
    for f in faces:
        f.status = "ignorado"
        f.pessoa_id = None
        f.cluster_id = None
        f.rotulado_por = admin_id
        f.rotulado_em = now
        session.add(f)

    if had_labeled:
        increment_gallery_version(session)
    log_audit(
        session,
        acao="ignorar",
        usuario_id=admin_id,
        detalhe={"rosto_ids": [f.id for f in faces]},
    )
    session.commit()
    return len(faces)


def undo_faces(
    session: Session,
    rosto_ids: list[int],
    admin_id: int,
) -> int:
    faces = _load_and_validate_batch(session, rosto_ids, "desfazer")
    had_labeled = any(f.status == "rotulado" for f in faces)
    for f in faces:
        f.status = "pendente"
        f.pessoa_id = None
        f.rotulado_por = None
        f.rotulado_em = None
        session.add(f)

    if had_labeled:
        increment_gallery_version(session)
    log_audit(
        session,
        acao="desfazer",
        usuario_id=admin_id,
        detalhe={"rosto_ids": [f.id for f in faces]},
    )
    session.commit()
    return len(faces)
