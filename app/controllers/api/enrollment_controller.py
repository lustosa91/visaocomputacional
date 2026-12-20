"""API do cadastro guiado de rosto pelo celular (análise ao vivo e conclusão)."""

from __future__ import annotations

import asyncio
from typing import Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from sqlmodel import Session

from app.models.entities import Usuario
from app.security.csrf import verify_csrf
from app.security.deps import require_admin
from app.services.browser_camera_service import MAX_FRAME_BYTES, obter_recognizer
from app.services.enrollment_service import (
    MAX_FOTOS,
    QuadroInvalidoError,
    analisar_quadro,
    concluir_cadastro,
)
from app.sources.sync import SyncInProgressError
from app.vision.pose import ALVOS

router = APIRouter(prefix="/api/cadastro-guiado", tags=["cadastro-guiado"])

_MSG_GRANDE = "Imagem grande demais (máx. 3 MB)."


@router.post("/analisar")
async def api_analisar(
    request: Request,
    alvo: str = Query(...),
    ref_pitch: Optional[float] = Query(default=None, ge=0.0, le=2.0),
    _: None = Depends(verify_csrf),
    __: Usuario = Depends(require_admin),
) -> dict:
    if alvo not in ALVOS:
        raise HTTPException(status_code=400, detail=f"Ângulo inválido. Use: {', '.join(ALVOS)}.")
    if int(request.headers.get("content-length") or 0) > MAX_FRAME_BYTES:
        raise HTTPException(status_code=413, detail=_MSG_GRANDE)
    data = await request.body()
    if len(data) > MAX_FRAME_BYTES:
        raise HTTPException(status_code=413, detail=_MSG_GRANDE)

    rec = obter_recognizer(request.app)
    settings = request.app.state.settings

    def _rodar() -> dict:
        with rec.engine_exclusivo() as face_engine:
            return analisar_quadro(face_engine, settings, data, alvo, ref_pitch)

    try:
        return await asyncio.to_thread(_rodar)
    except QuadroInvalidoError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/concluir")
async def api_concluir(
    request: Request,
    pessoa_id: int = Form(...),
    arquivos: list[UploadFile] = File(...),
    angulos: list[str] = Form(...),
    _: None = Depends(verify_csrf),
    admin: Usuario = Depends(require_admin),
) -> dict:
    if len(arquivos) != len(angulos):
        raise HTTPException(status_code=400, detail="Cada foto precisa do seu ângulo.")
    if len(arquivos) > MAX_FOTOS:
        raise HTTPException(status_code=400, detail=f"Máximo de {MAX_FOTOS} fotos por cadastro.")
    if any(a not in ALVOS for a in angulos):
        raise HTTPException(status_code=400, detail="Ângulo inválido.")

    fotos: list[tuple[str, bytes]] = []
    for arq, angulo in zip(arquivos, angulos):
        data = await arq.read()
        if len(data) > MAX_FRAME_BYTES:
            raise HTTPException(status_code=413, detail=_MSG_GRANDE)
        fotos.append((angulo, data))

    rec = obter_recognizer(request.app)
    settings = request.app.state.settings
    engine = request.app.state.engine
    sync_svc = getattr(request.app.state, "sync_service", None)

    def _rodar() -> dict:
        def _exec() -> dict:
            with Session(engine) as sess:
                with rec.engine_exclusivo() as face_engine:
                    return concluir_cadastro(sess, settings, face_engine, pessoa_id, admin.id, fotos)

        if sync_svc is not None:
            with sync_svc.exclusive_write_lock(blocking=False):
                return _exec()
        return _exec()

    try:
        res = await asyncio.to_thread(_rodar)
    except SyncInProgressError as exc:
        raise HTTPException(
            status_code=409,
            detail=f"Sincronização já em andamento (execucao_id={exc.execucao_id}).",
        ) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    if res["ok"]:
        eval_svc = getattr(request.app.state, "eval_service", None)
        if eval_svc is not None:
            eval_svc.schedule_debounced()
    return res
