"""Serviço de gerenciamento de pessoas e contagem de rostos dia/noite."""

from __future__ import annotations

import logging
from pathlib import Path

from fastapi import HTTPException
from sqlmodel import Session, select

from app.config import Settings
from app.models.entities import Evento, FonteFotos, Foto, Pessoa, Rosto, normalize_person_name
from app.services.audit_service import log_audit
from app.services.config_service import increment_gallery_version
from app.timeutil import utc_now

logger = logging.getLogger(__name__)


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
    *,
    commit: bool = True,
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
    if commit:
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
        if cleaned != person.nome:
            gallery_changed = True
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


def _apagar_arquivo(caminho: Path) -> None:
    try:
        caminho.unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("Não foi possível apagar %s: %s", caminho.name, exc)


def person_deletion_impact(session: Session, pessoa_id: int) -> dict:
    """O que a exclusão da pessoa vai apagar (para avisar antes de confirmar)."""
    person = session.get(Pessoa, pessoa_id)
    if person is None:
        raise HTTPException(status_code=404, detail="Pessoa não encontrada.")
    rostos = session.exec(select(Rosto).where(Rosto.pessoa_id == pessoa_id)).all()
    eventos = session.exec(
        select(Evento).where(
            (Evento.pessoa_id == pessoa_id) | (Evento.pessoa_prevista_id == pessoa_id)
        )
    ).all()
    return {
        "pessoa_id": pessoa_id,
        "nome": person.nome,
        "rostos": len(rostos),
        "eventos_apagados": sum(1 for ev in eventos if ev.pessoa_id == pessoa_id),
    }


def delete_person(session: Session, settings: Settings, pessoa_id: int, admin_id: int | None) -> dict:
    """Exclui a pessoa e seus dados biométricos.

    - Rostos rotulados com ela: linhas e recortes apagados (some da galeria).
    - Fotos da fonte "upload" (pasta de envios do sistema, onde o cadastro guiado grava) cujos
      rostos eram todos dela: arquivo apagado e foto marcada como removida. Fotos de pastas locais
      e do Google Drive nunca são apagadas: são arquivos do usuário.
    - Eventos dela (revisados ou reconhecidos como ela) são apagados, com foto e rostos.
      Eventos em que o sistema só achou que era ela, mas a revisão disse outra pessoa, ficam.
    """
    person = session.get(Pessoa, pessoa_id)
    if person is None:
        raise HTTPException(status_code=404, detail="Pessoa não encontrada.")
    nome = person.nome

    rostos = session.exec(select(Rosto).where(Rosto.pessoa_id == pessoa_id)).all()
    fotos_ids = {r.foto_id for r in rostos if r.foto_id is not None}
    ids_rostos = {r.id for r in rostos}

    for r in session.exec(select(Rosto).where(Rosto.pessoa_sugerida_id == pessoa_id)).all():
        if r.id not in ids_rostos:
            r.pessoa_sugerida_id = None
            r.score_sugestao = None
            r.origem_sugestao = None
            session.add(r)

    recortes = [Path(r.recorte_path) for r in rostos if r.recorte_path]
    for r in rostos:
        session.delete(r)
    session.flush()

    fotos_removidas = 0
    arquivos_fotos: list[Path] = []
    fonte_upload = session.exec(select(FonteFotos).where(FonteFotos.tipo == "upload")).first()
    if fonte_upload is not None and fotos_ids:
        raiz = Path(fonte_upload.caminho_local or settings.uploads_dir).resolve()
        for foto in session.exec(
            select(Foto).where(Foto.id.in_(fotos_ids), Foto.fonte_id == fonte_upload.id)
        ).all():
            restantes = session.exec(
                select(Rosto).where(Rosto.foto_id == foto.id, Rosto.status != "removido")
            ).first()
            if restantes is not None:
                continue  # a foto tem outras pessoas: fica
            alvo = (raiz / foto.id_externo).resolve()
            if alvo.is_relative_to(raiz):
                arquivos_fotos.append(alvo)
            foto.status = "removida"
            foto.sincronizada_em = utc_now()
            session.add(foto)
            fotos_removidas += 1

    eventos = session.exec(
        select(Evento).where(
            (Evento.pessoa_id == pessoa_id) | (Evento.pessoa_prevista_id == pessoa_id)
        )
    ).all()
    arquivos_snapshots: list[Path] = []
    eventos_apagados = 0
    eventos_desvinculados = 0
    for ev in eventos:
        if ev.pessoa_id == pessoa_id:
            # O evento é dessa pessoa: sem ela, sobraria só um registro sem foto e sem nome.
            # Apaga o evento, a foto da cena e os rostos que restarem dele.
            for r in session.exec(select(Rosto).where(Rosto.evento_id == ev.id)).all():
                if r.recorte_path:
                    recortes.append(Path(r.recorte_path))
                session.delete(r)
            session.flush()
            if ev.snapshot_path:
                arquivos_snapshots.append(Path(ev.snapshot_path))
            session.delete(ev)
            eventos_apagados += 1
        else:
            # O sistema achou que era ela, mas a revisão disse outra coisa: o evento é de outra
            # pessoa (ou de um desconhecido) e fica; só o palpite antigo é esquecido.
            ev.pessoa_prevista_id = None
            session.add(ev)
            eventos_desvinculados += 1
    session.flush()

    session.delete(person)
    increment_gallery_version(session)
    log_audit(
        session,
        acao="excluir_pessoa",
        usuario_id=admin_id,
        detalhe={
            "pessoa_id": pessoa_id,
            "nome": nome,
            "rostos_removidos": len(rostos),
            "fotos_removidas": fotos_removidas,
            "eventos_apagados": eventos_apagados,
        },
    )
    session.commit()

    # Arquivos só depois do commit: se o banco falhar, nada some do disco.
    for caminho in recortes + arquivos_fotos + arquivos_snapshots:
        _apagar_arquivo(caminho)

    return {
        "ok": True,
        "rostos_removidos": len(rostos),
        "fotos_removidas": fotos_removidas,
        "eventos_apagados": eventos_apagados,
        "eventos_desvinculados": eventos_desvinculados,
    }
