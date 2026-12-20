"""Controller de fontes de fotos, Drive, pasta local, upload e sincronização (§10.2)."""

from __future__ import annotations

import asyncio
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import JSONResponse
from sqlmodel import Session, select

from app.db.session import get_session
from app.models.entities import FonteFotos, Pessoa, SyncExecucao, Usuario
from app.models.schemas import SourceCreate, SourceUpdate, SyncTriggerRequest
from app.security.csrf import verify_csrf
from app.security.deps import require_admin
from app.services.audit_service import log_audit
from app.services.sources_service import (
    create_source,
    delete_source,
    list_sources,
    list_sync_history,
    update_source,
)
from app.sources.drive import DriveNotConfiguredError, DrivePhotoSource, get_service_account_info
from app.sources.local import (
    LocalPathForbiddenError,
    LocalPathNotFoundError,
    list_subfolders,
)
from app.sources.sync import SyncInProgressError
from app.sources.upload import process_uploaded_bytes

router = APIRouter(tags=["fontes"])


@router.get("/api/drive/conta-servico")
def api_drive_service_account(
    request: Request,
    _: Usuario = Depends(require_admin),
) -> dict:
    return get_service_account_info(request.app.state.settings.gdrive_service_account_file)


@router.get("/api/drive/pastas-disponiveis")
def api_drive_available_folders(
    request: Request,
    _: Usuario = Depends(require_admin),
) -> list[dict]:
    sa_path = request.app.state.settings.gdrive_service_account_file
    try:
        return DrivePhotoSource.list_shared_folders(sa_path)
    except DriveNotConfiguredError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/api/local/pastas")
def api_local_folders(
    request: Request,
    caminho: Optional[str] = None,
    _: Usuario = Depends(require_admin),
) -> dict:
    roots = request.app.state.settings.allowed_local_roots
    try:
        return list_subfolders(caminho, roots)
    except LocalPathForbiddenError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except LocalPathNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/api/fontes")
def api_list_sources(
    _: Usuario = Depends(require_admin),
    session: Session = Depends(get_session),
) -> list[FonteFotos]:
    return list_sources(session)


@router.post("/api/fontes")
def api_create_source(
    payload: SourceCreate,
    request: Request,
    _: None = Depends(verify_csrf),
    admin: Usuario = Depends(require_admin),
    session: Session = Depends(get_session),
) -> FonteFotos:
    return create_source(
        session=session,
        settings=request.app.state.settings,
        tipo=payload.tipo,
        admin_id=admin.id,
        url_ou_id=payload.url_ou_id,
        caminho=payload.caminho,
        nome=payload.nome,
        substituir_fonte_id=payload.substituir_fonte_id,
    )


@router.patch("/api/fontes/{fonte_id}")
def api_update_source(
    fonte_id: int,
    payload: SourceUpdate,
    _: None = Depends(verify_csrf),
    admin: Usuario = Depends(require_admin),
    session: Session = Depends(get_session),
) -> FonteFotos:
    return update_source(
        session=session,
        fonte_id=fonte_id,
        admin_id=admin.id,
        ativo=payload.ativo,
        nome=payload.nome,
        substituir_fonte_id=payload.substituir_fonte_id,
    )


@router.delete("/api/fontes/{fonte_id}")
def api_delete_source(
    fonte_id: int,
    request: Request,
    _: None = Depends(verify_csrf),
    admin: Usuario = Depends(require_admin),
    session: Session = Depends(get_session),
) -> dict[str, str]:
    delete_source(session=session, fonte_id=fonte_id, admin_id=admin.id)
    eval_svc = getattr(request.app.state, "eval_service", None)
    if eval_svc is not None:
        eval_svc.schedule_debounced()
    return {"status": "ok"}


@router.post("/api/fontes/upload/fotos", status_code=202)
async def api_upload_photos(
    request: Request,
    arquivos: list[UploadFile] = File(...),
    pessoa_id: Optional[int] = Form(default=None),
    _: None = Depends(verify_csrf),
    admin: Usuario = Depends(require_admin),
    session: Session = Depends(get_session),
):
    settings = request.app.state.settings
    if pessoa_id is not None and session.get(Pessoa, pessoa_id) is None:
        raise HTTPException(status_code=404, detail="Pessoa informada não encontrada.")

    upload_fonte = session.exec(
        select(FonteFotos).where(FonteFotos.tipo == "upload")
    ).first()
    if upload_fonte is None:
        raise HTTPException(status_code=500, detail="Fonte padrão de upload não encontrada.")

    if len(arquivos) > settings.upload_max_files:
        raise HTTPException(
            status_code=400,
            detail=f"Máximo de {settings.upload_max_files} arquivos por envio.",
        )

    max_bytes = settings.upload_max_mb * 1024 * 1024
    payload_bytes: list[tuple[str, bytes]] = []
    for f in arquivos:
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = await f.read(65536)
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
            if total > max_bytes:
                break
        payload_bytes.append((f.filename or "foto.jpg", b"".join(chunks)))

    sync_svc = request.app.state.sync_service
    try:
        exec_row = sync_svc.create_execution(fonte_id=upload_fonte.id, disparo="envio")
    except SyncInProgressError as exc:
        raise HTTPException(
            status_code=409,
            detail=f"Sincronização já em andamento (execucao_id={exc.execucao_id}).",
        ) from exc

    engine = request.app.state.engine

    def _process_upload() -> dict:
        with Session(engine) as s_up:
            return process_uploaded_bytes(payload_bytes, settings, s_up)

    try:
        res = await asyncio.to_thread(_process_upload)
    except ValueError as exc:
        sync_svc.cancel_execution(exec_row.id)
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception:
        sync_svc.cancel_execution(exec_row.id)
        raise

    accepted_paths = res["accepted_paths"]
    if not accepted_paths:
        sync_svc.cancel_execution(exec_row.id)
        return JSONResponse(
            status_code=202,
            content={
                "execucao_id": None,
                "aceitos": 0,
                "duplicados": res["duplicates"],
                "recusados": res["rejected"],
            },
        )

    try:
        hints: dict[str, int] = {}
        if pessoa_id is not None:
            base_dir = settings.uploads_dir.resolve()
            for p in accepted_paths:
                rel_posix = p.resolve().relative_to(base_dir).as_posix()
                hints[rel_posix] = pessoa_id

        log_audit(
            session,
            acao="enviar_fotos",
            usuario_id=admin.id,
            detalhe={"aceitos": len(accepted_paths), "duplicados": len(res["duplicates"])},
        )
        session.commit()

        asyncio.create_task(
            asyncio.to_thread(
                sync_svc.run_sync,
                upload_fonte.id,
                "envio",
                hints,
                exec_row.id,
            )
        )
    except Exception:
        sync_svc.cancel_execution(exec_row.id)
        raise

    return {
        "execucao_id": exec_row.id,
        "aceitos": len(accepted_paths),
        "duplicados": res["duplicates"],
        "recusados": res["rejected"],
    }


@router.post("/api/sync", status_code=202)
async def api_trigger_sync(
    request: Request,
    payload: Optional[SyncTriggerRequest] = None,
    _: None = Depends(verify_csrf),
    __: Usuario = Depends(require_admin),
) -> dict:
    fonte_id = payload.fonte_id if payload else None
    sync_svc = request.app.state.sync_service
    try:
        exec_row = sync_svc.create_execution(fonte_id=fonte_id, disparo="manual")
    except SyncInProgressError as exc:
        raise HTTPException(
            status_code=409,
            detail=f"Sincronização já em andamento (execucao_id={exc.execucao_id}).",
        ) from exc

    asyncio.create_task(
        asyncio.to_thread(
            sync_svc.run_sync,
            fonte_id,
            "manual",
            None,
            exec_row.id,
        )
    )
    return {"execucao_id": exec_row.id}


@router.get("/api/sync/{execucao_id}")
def api_get_sync_status(
    execucao_id: int,
    _: Usuario = Depends(require_admin),
    session: Session = Depends(get_session),
) -> SyncExecucao:
    row = session.get(SyncExecucao, execucao_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Execução de sincronização não encontrada.")
    return row


@router.get("/api/sync")
def api_list_sync_history(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    _: Usuario = Depends(require_admin),
    session: Session = Depends(get_session),
) -> dict:
    return list_sync_history(session, page=page, page_size=page_size)
