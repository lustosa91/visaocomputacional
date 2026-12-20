"""API da câmera do navegador: recebe um quadro JPEG e devolve os rostos reconhecidos."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from app.models.entities import Usuario
from app.security.csrf import verify_csrf
from app.security.deps import require_admin
from app.services.browser_camera_service import (
    MAX_FRAME_BYTES,
    BrowserRecognizer,
    InvalidFrameError,
    load_ca_certificate_der,
    obter_recognizer,
)

router = APIRouter(tags=["camera-navegador"])


def _get_recognizer(request: Request) -> BrowserRecognizer:
    return obter_recognizer(request.app)


@router.get("/certificado-ca.crt", include_in_schema=False)
def download_ca_certificate(request: Request) -> Response:
    """Público de propósito: é o certificado da CA local para instalar nos aparelhos."""
    der = load_ca_certificate_der(request.app.state.settings)
    if der is None:
        raise HTTPException(status_code=404, detail="Certificado não gerado (scripts/gerar_certificado.py).")
    return Response(
        content=der,
        media_type="application/x-x509-ca-cert",
        headers={"Content-Disposition": 'attachment; filename="VisaoCasa-CA.crt"'},
    )


@router.post("/api/camera-navegador/quadro")
async def api_browser_frame(
    request: Request,
    _: None = Depends(verify_csrf),
    __: Usuario = Depends(require_admin),
) -> dict:
    declared = int(request.headers.get("content-length") or 0)
    if declared > MAX_FRAME_BYTES:
        raise HTTPException(status_code=413, detail="Quadro grande demais (máx. 3 MB).")
    data = await request.body()
    if len(data) > MAX_FRAME_BYTES:
        raise HTTPException(status_code=413, detail="Quadro grande demais (máx. 3 MB).")
    try:
        return await asyncio.to_thread(_get_recognizer(request).recognize_jpeg, data)
    except InvalidFrameError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
