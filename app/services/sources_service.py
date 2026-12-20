"""Serviço de gerenciamento de fontes de fotos (Drive, local, upload) (§6, §10.2)."""

from __future__ import annotations

from pathlib import Path

from fastapi import HTTPException
from sqlalchemy import func
from sqlmodel import Session, select

from app.config import Settings
from app.models.entities import FonteFotos, Foto, Rosto, SyncExecucao
from app.services.audit_service import log_audit
from app.services.config_service import increment_gallery_version
from app.sources.drive import (
    DriveFolderNotFoundError,
    DriveNotConfiguredError,
    DrivePhotoSource,
    extract_folder_id,
)
from app.sources.local import (
    LocalPathForbiddenError,
    LocalPathNotFoundError,
    validate_local_path,
)
from app.timeutil import utc_now


def list_sources(session: Session) -> list[FonteFotos]:
    return list(session.exec(select(FonteFotos).order_by(FonteFotos.id)).all())


def create_source(
    session: Session,
    settings: Settings,
    tipo: str,
    admin_id: int,
    url_ou_id: str | None = None,
    caminho: str | None = None,
    nome: str | None = None,
    substituir_fonte_id: int | None = None,
) -> FonteFotos:
    if tipo == "drive":
        if not url_ou_id:
            raise HTTPException(status_code=400, detail="Informe o link ou ID da pasta do Drive.")
        try:
            folder_id = extract_folder_id(url_ou_id)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        existing = session.exec(
            select(FonteFotos).where(FonteFotos.folder_id == folder_id)
        ).first()
        if existing is not None:
            raise HTTPException(status_code=400, detail="Esta pasta do Google Drive já está cadastrada.")

        adapter = DrivePhotoSource(
            folder_id=folder_id,
            sa_path=settings.gdrive_service_account_file,
            cache_dir=settings.drive_cache_dir,
        )
        try:
            meta = adapter.validate_folder()
        except DriveNotConfiguredError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except DriveFolderNotFoundError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        fonte = FonteFotos(
            tipo="drive",
            nome=(nome or meta.get("name") or folder_id).strip(),
            folder_id=folder_id,
            caminho_local=None,
            ativo=True,
            criado_por=admin_id,
            criado_em=utc_now(),
        )
    elif tipo == "local":
        if not caminho:
            raise HTTPException(status_code=400, detail="Informe o caminho da pasta local.")
        try:
            resolved = validate_local_path(caminho, settings.allowed_local_roots)
        except LocalPathForbiddenError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        except LocalPathNotFoundError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        existing = session.exec(
            select(FonteFotos).where(FonteFotos.caminho_local == str(resolved))
        ).first()
        if existing is not None:
            raise HTTPException(status_code=400, detail="Esta pasta local já está cadastrada.")

        fonte = FonteFotos(
            tipo="local",
            nome=(nome or resolved.name or str(resolved)).strip(),
            folder_id=None,
            caminho_local=str(resolved),
            ativo=True,
            criado_por=admin_id,
            criado_em=utc_now(),
        )
    else:
        raise HTTPException(status_code=400, detail="Tipo de fonte não suportado para criação.")

    if substituir_fonte_id is not None:
        anterior = session.get(FonteFotos, substituir_fonte_id)
        if anterior is None or anterior.tipo not in {"local", "drive"} or not anterior.ativo:
            raise HTTPException(status_code=409, detail="A fonte anterior não está ativa. Atualize a página.")
        anterior.ativo = False
        session.add(anterior)
    session.add(fonte)
    session.flush()
    log_audit(
        session,
        acao="criar_fonte",
        usuario_id=admin_id,
        detalhe={"fonte_id": fonte.id, "tipo": fonte.tipo, "nome": fonte.nome, "substituiu": substituir_fonte_id},
    )
    session.commit()
    session.refresh(fonte)
    return fonte


def update_source(
    session: Session,
    fonte_id: int,
    admin_id: int,
    ativo: bool | None = None,
    nome: str | None = None,
    substituir_fonte_id: int | None = None,
) -> FonteFotos:
    fonte = session.get(FonteFotos, fonte_id)
    if fonte is None:
        raise HTTPException(status_code=404, detail="Fonte não encontrada.")

    if substituir_fonte_id is not None:
        anterior = session.get(FonteFotos, substituir_fonte_id)
        if (
            anterior is None or anterior.id == fonte.id
            or anterior.tipo not in {"local", "drive"} or fonte.tipo not in {"local", "drive"}
            or ativo is not True
        ):
            raise HTTPException(status_code=400, detail="Escolha duas fontes de fotos diferentes para a troca.")
        if not anterior.ativo and not fonte.ativo:
            raise HTTPException(status_code=409, detail="A fonte anterior já foi desativada. Atualize a página.")
        anterior.ativo = False
        session.add(anterior)

    if ativo is not None:
        fonte.ativo = ativo
    if nome is not None and nome.strip():
        fonte.nome = nome.strip()

    session.add(fonte)
    log_audit(
        session,
        acao="editar_fonte",
        usuario_id=admin_id,
        detalhe={"fonte_id": fonte.id, "ativo": fonte.ativo, "substituiu": substituir_fonte_id},
    )
    session.commit()
    session.refresh(fonte)
    return fonte


def delete_source(session: Session, fonte_id: int, admin_id: int) -> None:
    """Marca fotos e rostos da fonte como removidos e incrementa gallery_version (§10.2)."""
    fonte = session.get(FonteFotos, fonte_id)
    if fonte is None:
        raise HTTPException(status_code=404, detail="Fonte não encontrada.")
    if fonte.tipo == "upload":
        raise HTTPException(
            status_code=400,
            detail="A fonte padrão 'Envios pelo navegador' não pode ser excluída.",
        )

    photos = session.exec(select(Foto).where(Foto.fonte_id == fonte.id)).all()
    photo_ids = [p.id for p in photos]
    files_to_unlink: list[Path] = []
    for p in photos:
        if p.caminho_cache:
            files_to_unlink.append(Path(p.caminho_cache))
            p.caminho_cache = None
        p.status = "removida"
        session.add(p)

    if photo_ids:
        faces = session.exec(
            select(Rosto).where(Rosto.foto_id.in_(photo_ids), Rosto.status != "removido")
        ).all()
        for f in faces:
            if f.recorte_path:
                files_to_unlink.append(Path(f.recorte_path))
            f.status = "removido"
            f.pessoa_id = None
            f.cluster_id = None
            session.add(f)

    fonte.ativo = False
    session.add(fonte)
    increment_gallery_version(session)
    log_audit(
        session,
        acao="remover_fonte",
        usuario_id=admin_id,
        detalhe={"fonte_id": fonte.id, "nome": fonte.nome},
    )
    session.commit()

    for path in files_to_unlink:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


def list_sync_history(session: Session, page: int = 1, page_size: int = 20) -> dict:
    page = max(1, page)
    page_size = max(1, min(100, page_size))
    total = int(session.exec(select(func.count(SyncExecucao.id))).one())
    start = (page - 1) * page_size
    items = list(
        session.exec(
            select(SyncExecucao)
            .order_by(SyncExecucao.iniciado_em.desc())
            .offset(start)
            .limit(page_size)
        ).all()
    )
    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
    }
