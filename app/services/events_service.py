"""Serviço de eventos e revisão de eventos com filtro por câmeras permitidas (§3.3, §7)."""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

import numpy as np
from fastapi import HTTPException
from sqlmodel import Session, func, select

from app.models.entities import Camera, Evento, Pessoa, Rosto, bytes_to_embedding
from app.services.audit_service import log_audit
from app.services.config_service import increment_gallery_version
from app.timeutil import ensure_utc, utc_now

logger = logging.getLogger(__name__)


def list_events(
    session: Session,
    tipo: str | None = None,
    modo: str | None = None,
    de: datetime | None = None,
    ate: datetime | None = None,
    revisado: bool | None = None,
    pessoa_id: int | None = None,
    camera_id: int | None = None,
    allowed_camera_ids: Optional[set[int]] = None,
    page: int = 1,
    page_size: int = 50,
    *,
    antes_de: datetime | None = None,
    alerta_enviado: bool | None = None,
) -> dict[str, Any]:
    page = max(1, page)
    page_size = max(1, min(200, page_size))

    if allowed_camera_ids is not None and not allowed_camera_ids:
        return {"items": [], "total": 0, "page": page, "page_size": page_size}

    if camera_id is not None and allowed_camera_ids is not None and camera_id not in allowed_camera_ids:
        return {"items": [], "total": 0, "page": page, "page_size": page_size}

    stmt = select(Evento)
    if allowed_camera_ids is not None:
        stmt = stmt.where(Evento.camera_id.in_(allowed_camera_ids))
    if camera_id is not None:
        stmt = stmt.where(Evento.camera_id == camera_id)
    if tipo:
        stmt = stmt.where(Evento.tipo == tipo)
    if modo:
        stmt = stmt.where(Evento.modo == modo)
    if revisado is not None:
        stmt = stmt.where(Evento.revisado == revisado)
    if pessoa_id is not None:
        stmt = stmt.where(Evento.pessoa_id == pessoa_id)
    if de is not None:
        stmt = stmt.where(Evento.ocorrido_em >= ensure_utc(de))
    if ate is not None:
        stmt = stmt.where(Evento.ocorrido_em <= ensure_utc(ate))
    if antes_de is not None:
        stmt = stmt.where(Evento.ocorrido_em < ensure_utc(antes_de))
    if alerta_enviado is not None:
        stmt = stmt.where(Evento.alerta_enviado == alerta_enviado)

    total = session.exec(select(func.count()).select_from(stmt.subquery())).one()
    sliced = session.exec(
        stmt.order_by(Evento.ocorrido_em.desc(), Evento.id.desc())
        .offset((page - 1) * page_size).limit(page_size)
    ).all()
    if not sliced:
        return {"items": [], "total": total, "page": page, "page_size": page_size}

    people_map = {p.id: p.nome for p in session.exec(select(Pessoa)).all()}
    cam_map = {c.id: c.nome for c in session.exec(select(Camera)).all()}
    faces = session.exec(
        select(Rosto.id, Rosto.evento_id)
        .where(Rosto.evento_id.in_([ev.id for ev in sliced]))
        .order_by(Rosto.id)
    ).all()
    first_face_ids: dict[int, int] = {}
    for rosto_id, evento_id in faces:
        first_face_ids.setdefault(evento_id, rosto_id)

    items = []
    for ev in sliced:
        items.append(
            {
                "id": ev.id,
                "uuid": ev.uuid,
                "tipo": ev.tipo,
                "pessoa_id": ev.pessoa_id,
                "pessoa_nome": people_map.get(ev.pessoa_id) if ev.pessoa_id else None,
                "pessoa_prevista_nome": people_map.get(ev.pessoa_prevista_id),
                "score": round(ev.score, 3) if ev.score is not None else None,
                "camera_id": ev.camera_id,
                "camera": cam_map.get(ev.camera_id, f"Câmera #{ev.camera_id}"),
                "camera_nome": cam_map.get(ev.camera_id, f"Câmera #{ev.camera_id}"),
                "modo": ev.modo,
                "snapshot_disponivel": bool(ev.snapshot_path),
                "rosto_id": first_face_ids.get(ev.id),
                "ocorrido_em": ev.ocorrido_em,
                "alerta_enviado": ev.alerta_enviado,
                "revisado": ev.revisado,
                "revisado_em": ev.revisado_em,
            }
        )

    return {"items": items, "total": total, "page": page, "page_size": page_size}


def get_event_detail(
    session: Session,
    evento_id: int,
    allowed_camera_ids: Optional[set[int]] = None,
) -> dict[str, Any]:
    ev = session.get(Evento, evento_id)
    if ev is None:
        raise HTTPException(status_code=404, detail="Evento não encontrado.")
    if allowed_camera_ids is not None and ev.camera_id not in allowed_camera_ids:
        raise HTTPException(status_code=404, detail="Evento não encontrado.")

    rosto = session.exec(select(Rosto).where(Rosto.evento_id == ev.id)).first()
    pessoa = session.get(Pessoa, ev.pessoa_id) if ev.pessoa_id else None
    prevista = session.get(Pessoa, ev.pessoa_prevista_id) if ev.pessoa_prevista_id else None
    cam = session.get(Camera, ev.camera_id)
    cam_name = cam.nome if cam else f"Câmera #{ev.camera_id}"

    return {
        "id": ev.id,
        "uuid": ev.uuid,
        "tipo": ev.tipo,
        "pessoa_id": ev.pessoa_id,
        "pessoa_nome": pessoa.nome if pessoa else None,
        "pessoa_prevista_nome": prevista.nome if prevista else None,
        "score": round(ev.score, 3) if ev.score is not None else None,
        "camera_id": ev.camera_id,
        "camera": cam_name,
        "camera_nome": cam_name,
        "modo": ev.modo,
        "snapshot_path": ev.snapshot_path,
        "snapshot_disponivel": bool(ev.snapshot_path),
        "rosto_id": rosto.id if rosto else None,
        "ocorrido_em": ev.ocorrido_em,
        "alerta_enviado": ev.alerta_enviado,
        "revisado": ev.revisado,
        "revisado_por": ev.revisado_por,
        "revisado_em": ev.revisado_em,
    }


def review_event(
    session: Session,
    evento_id: int,
    pessoa_id: Optional[int],
    admin_id: int,
) -> Evento:
    """Revisa evento desconhecido ou reconhecido (§7)."""
    ev = session.get(Evento, evento_id)
    if ev is None:
        raise HTTPException(status_code=404, detail="Evento não encontrado.")

    if pessoa_id is not None:
        person = session.get(Pessoa, pessoa_id)
        if person is None:
            raise HTTPException(status_code=404, detail="Pessoa não encontrada.")

    rosto = session.exec(select(Rosto).where(Rosto.evento_id == ev.id)).first()
    now = utc_now()

    if not ev.revisado and ev.pessoa_prevista_id is None and ev.tipo == "reconhecido":
        ev.pessoa_prevista_id = ev.pessoa_id

    if pessoa_id is not None:
        ev.pessoa_id = pessoa_id
        if rosto is not None:
            rosto.status = "rotulado"
            rosto.pessoa_id = pessoa_id
            rosto.rotulado_por = admin_id
            rosto.rotulado_em = now
            session.add(rosto)
    else:
        ev.pessoa_id = None
        if rosto is not None:
            rosto.status = "ignorado"
            rosto.pessoa_id = None
            rosto.rotulado_por = admin_id
            rosto.rotulado_em = now
            session.add(rosto)

    ev.revisado = True
    ev.revisado_por = admin_id
    ev.revisado_em = now
    session.add(ev)

    increment_gallery_version(session)
    log_audit(
        session,
        acao="revisar_evento",
        usuario_id=admin_id,
        detalhe={"evento_id": ev.id, "pessoa_id": pessoa_id},
    )
    session.commit()
    session.refresh(ev)
    return ev


def review_events_batch(
    session: Session,
    evento_ids: list[int],
    pessoa_id: Optional[int],
    admin_id: int,
) -> int:
    """Revisa múltiplos eventos em lote de forma atômica (tudo ou nada)."""
    unique_ids = list(dict.fromkeys(evento_ids))
    if not unique_ids or len(unique_ids) > 200:
        raise HTTPException(status_code=400, detail="Informe entre 1 e 200 IDs de eventos.")

    if pessoa_id is not None:
        person = session.get(Pessoa, pessoa_id)
        if person is None:
            raise HTTPException(status_code=404, detail="Pessoa não encontrada.")

    events = list(session.exec(select(Evento).where(Evento.id.in_(unique_ids))).all())
    found_map = {ev.id: ev for ev in events}
    missing = [eid for eid in unique_ids if eid not in found_map]
    if missing:
        raise HTTPException(status_code=400, detail=f"Eventos inexistentes: {missing}")

    rostos = list(session.exec(select(Rosto).where(Rosto.evento_id.in_(unique_ids))).all())
    rosto_by_event = {r.evento_id: r for r in rostos if r.evento_id is not None}
    now = utc_now()

    for ev in events:
        if not ev.revisado and ev.pessoa_prevista_id is None and ev.tipo == "reconhecido":
            ev.pessoa_prevista_id = ev.pessoa_id
        rosto = rosto_by_event.get(ev.id)
        if pessoa_id is not None:
            ev.pessoa_id = pessoa_id
            if rosto is not None:
                rosto.status = "rotulado"
                rosto.pessoa_id = pessoa_id
                rosto.rotulado_por = admin_id
                rosto.rotulado_em = now
                session.add(rosto)
        else:
            ev.pessoa_id = None
            if rosto is not None:
                rosto.status = "ignorado"
                rosto.pessoa_id = None
                rosto.rotulado_por = admin_id
                rosto.rotulado_em = now
                session.add(rosto)
        ev.revisado = True
        ev.revisado_por = admin_id
        ev.revisado_em = now
        session.add(ev)

    increment_gallery_version(session)
    log_audit(
        session,
        acao="revisar_eventos_lote",
        usuario_id=admin_id,
        detalhe={"evento_ids": unique_ids, "pessoa_id": pessoa_id},
    )
    session.commit()
    return len(events)


def find_similar_events(
    session: Session,
    evento_id: int,
    limiar: float,
    limite: int = 48,
) -> dict[str, Any]:
    """Eventos ainda não revisados cujo rosto se parece com o rosto deste evento.

    Serve para vincular de uma vez as outras aparições da mesma pessoa (entregador, diarista...)
    e assim dar mais exemplos ao modelo. Compara por similaridade de cosseno (embeddings
    normalizados); o limiar é o de reconhecimento.
    """
    ev = session.get(Evento, evento_id)
    if ev is None:
        raise HTTPException(status_code=404, detail="Evento não encontrado.")
    base = session.exec(select(Rosto).where(Rosto.evento_id == evento_id)).first()
    if base is None or not base.embedding:
        return {"evento_id": evento_id, "disponivel": False, "itens": []}
    ref = bytes_to_embedding(base.embedding)
    ref = ref / (float(np.linalg.norm(ref)) or 1.0)

    rows = session.exec(
        select(Rosto, Evento)
        .join(Evento, Evento.id == Rosto.evento_id)
        .where(
            Rosto.evento_id.is_not(None),
            Rosto.evento_id != evento_id,
            Rosto.embedding_model == base.embedding_model,
            Evento.revisado == False,  # noqa: E712
        )
    ).all()
    cam_names = {c.id: c.nome for c in session.exec(select(Camera)).all()}

    itens: list[dict[str, Any]] = []
    for rosto, evento in rows:
        if not rosto.embedding:
            continue
        emb = bytes_to_embedding(rosto.embedding)
        norma = float(np.linalg.norm(emb))
        if norma <= 0.0:
            continue
        score = float(np.dot(ref, emb / norma))
        if score < limiar:
            continue
        itens.append(
            {
                "evento_id": evento.id,
                "rosto_id": rosto.id,
                "score": round(score, 3),
                "tipo": evento.tipo,
                "modo": evento.modo,
                "camera": cam_names.get(evento.camera_id, "—"),
                "ocorrido_em": ensure_utc(evento.ocorrido_em).isoformat(),
            }
        )
    itens.sort(key=lambda item: item["score"], reverse=True)
    return {"evento_id": evento_id, "disponivel": True, "limiar": limiar, "itens": itens[:limite]}


def _eventos_para_excluir(session: Session, evento_ids: list[int]) -> tuple[list[int], list[Evento]]:
    ids = list(dict.fromkeys(evento_ids))
    if not ids or len(ids) > 200:
        raise HTTPException(status_code=400, detail="Informe entre 1 e 200 IDs de eventos.")
    eventos = list(session.exec(select(Evento).where(Evento.id.in_(ids))).all())
    encontrados = {ev.id for ev in eventos}
    faltando = [eid for eid in ids if eid not in encontrados]
    if faltando:
        raise HTTPException(status_code=404, detail=f"Eventos inexistentes: {faltando}")
    return ids, eventos


def delete_events(
    session: Session,
    evento_ids: list[int],
    admin_id: Optional[int],
    simular: bool = False,
) -> dict:
    """Apaga eventos com a foto da cena e o recorte do rosto (tudo ou nada).

    O rosto de um evento só existe ligado a ele (ck_rosto_uma_origem): se ele já tinha sido
    vinculado a uma pessoa, sai também da galeria de reconhecimento. ``simular`` só conta.
    """
    ids, eventos = _eventos_para_excluir(session, evento_ids)
    rostos = list(session.exec(select(Rosto).where(Rosto.evento_id.in_(ids))).all())
    rostos_rotulados = sum(1 for r in rostos if r.status == "rotulado")
    resumo = {
        "eventos": len(eventos),
        "rostos_rotulados": rostos_rotulados,
    }
    if simular:
        return resumo

    arquivos = [Path(r.recorte_path) for r in rostos if r.recorte_path]
    arquivos += [Path(ev.snapshot_path) for ev in eventos if ev.snapshot_path]
    for r in rostos:
        session.delete(r)
    session.flush()
    for ev in eventos:
        session.delete(ev)
    if rostos_rotulados:
        increment_gallery_version(session)
    log_audit(
        session,
        acao="excluir_eventos",
        usuario_id=admin_id,
        detalhe={"evento_ids": ids, "rostos_rotulados_removidos": rostos_rotulados},
    )
    session.commit()

    # Arquivos só depois do commit: se o banco falhar, nada some do disco.
    for caminho in arquivos:
        try:
            caminho.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("Não foi possível apagar %s: %s", caminho.name, exc)
    return {"ok": True, **resumo}
