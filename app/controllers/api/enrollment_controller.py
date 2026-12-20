"""API do cadastro guiado de rosto pelo celular (análise ao vivo e conclusão)."""

from __future__ import annotations

import asyncio
import base64
import time
from typing import Literal, Optional

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from sqlmodel import Session

from app.models.entities import Usuario
from app.security.csrf import verify_csrf
from app.security.deps import require_admin
from app.services.browser_camera_service import MAX_FRAME_BYTES, obter_recognizer
from app.services.enrollment_service import (
    MAX_FOTOS,
    QuadroInvalidoError,
    analisar_bgr,
    analisar_quadro,
    concluir_cadastro,
    foto_de_camera_para_cadastro,
    preparar_fotos_cadastro,
)
from app.services.people_service import create_person
from app.sources.sync import SyncInProgressError
from app.vision.pose import ALVOS

router = APIRouter(prefix="/api/cadastro-guiado", tags=["cadastro-guiado"])

_MSG_GRANDE = "Imagem grande demais (máx. 3 MB)."
# Quadro mais velho que isso (s) não serve: a câmera está travada ou sem sinal.
IDADE_MAX_QUADRO_CAMERA_S = 3.0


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


@router.post("/analisar-camera")
async def api_analisar_camera(
    request: Request,
    camera_id: int = Query(..., gt=0),
    alvo: str = Query(...),
    ref_pitch: Optional[float] = Query(default=None, ge=0.0, le=2.0),
    _: None = Depends(verify_csrf),
    __: Usuario = Depends(require_admin),
) -> dict:
    """Analisa o quadro mais recente de uma câmera cadastrada (cadastro com câmera IP).

    Quando o ângulo foi atingido devolve também a foto (`quadro_jpeg_b64`) para o navegador
    juntar às capturas; a conclusão é a mesma do cadastro pelo celular.
    """
    if alvo not in ALVOS:
        raise HTTPException(status_code=400, detail=f"Ângulo inválido. Use: {', '.join(ALVOS)}.")
    manager = getattr(request.app.state, "camera_manager", None)
    cap = manager.get_captures_snapshot().get(camera_id) if manager is not None else None
    if cap is None:
        raise HTTPException(status_code=404, detail="Esta câmera não está ativa no momento.")
    frame, frame_ts, _modo, _ativo = cap.get_latest_for_inference()
    if frame is None or frame_ts <= 0 or (time.monotonic() - frame_ts) > IDADE_MAX_QUADRO_CAMERA_S:
        raise HTTPException(
            status_code=409,
            detail="A câmera está sem imagem agora. Confira se ela está online e tente de novo.",
        )

    rec = obter_recognizer(request.app)

    def _rodar() -> dict:
        with rec.engine_exclusivo() as face_engine:
            res = analisar_bgr(face_engine, frame, alvo, ref_pitch, camera_fixa=True)
        if res["capturavel"]:
            res["quadro_jpeg_b64"] = base64.b64encode(foto_de_camera_para_cadastro(frame)).decode("ascii")
        return res

    return await asyncio.to_thread(_rodar)


@router.post("/concluir")
async def api_concluir(
    request: Request,
    arquivos: list[UploadFile] = File(...),
    angulos: list[str] = Form(...),
    pessoa_id: int | None = Form(default=None, gt=0),
    nome: str | None = Form(default=None, max_length=100),
    tipo: Literal["morador", "visitante_frequente"] = Form(default="morador"),
    _: None = Depends(verify_csrf),
    admin: Usuario = Depends(require_admin),
) -> dict:
    if pessoa_id is None and not (nome and nome.strip()):
        raise HTTPException(status_code=422, detail="Informe o nome da pessoa.")
    if pessoa_id is not None and nome is not None:
        raise HTTPException(status_code=422, detail="Escolha uma pessoa ou cadastre uma nova.")
    if len(arquivos) != len(angulos):
        raise HTTPException(status_code=400, detail="Cada foto precisa do seu ângulo.")
    if len(arquivos) > MAX_FOTOS:
        raise HTTPException(status_code=400, detail=f"Máximo de {MAX_FOTOS} fotos por cadastro.")
    if any(a not in ALVOS for a in angulos):
        raise HTTPException(status_code=400, detail="Ângulo inválido.")

    fotos: list[tuple[str, bytes]] = []
    for arq, angulo in zip(arquivos, angulos):
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = await arq.read(65536)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_FRAME_BYTES:
                raise HTTPException(status_code=413, detail=_MSG_GRANDE)
            chunks.append(chunk)
        fotos.append((angulo, b"".join(chunks)))

    rec = obter_recognizer(request.app)
    settings = request.app.state.settings
    engine = request.app.state.engine
    sync_svc = getattr(request.app.state, "sync_service", None)

    def _rodar() -> dict:
        with rec.engine_exclusivo() as face_engine:
            preparadas = preparar_fotos_cadastro(settings, face_engine, fotos)

        def _exec() -> dict:
            with Session(engine) as sess:
                target_id = pessoa_id
                if target_id is None:
                    target_id = create_person(
                        sess, nome or "", tipo, admin_id=admin.id, commit=False
                    ).id
                result = concluir_cadastro(
                    sess, settings, None, target_id, admin.id, fotos, preparadas=preparadas
                )
                if result["ok"]:
                    result["pessoa_id"] = target_id
                return result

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
