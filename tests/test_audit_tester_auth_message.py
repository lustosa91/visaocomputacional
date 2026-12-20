"""Regressão AUD-003: HTTP 400 após autenticar (firmware Yoosee) deve orientar o usuário."""

from __future__ import annotations

import asyncio

from app.cameras import tester
from app.cameras.drivers.base import CameraConfig
from app.cameras.rtsp_probe import RtspProbeResult
from app.config import Settings


def _run(monkeypatch, code: int):
    monkeypatch.setattr(tester, "probe_rtsp_tcp", lambda *a, **k: (True, None))
    monkeypatch.setattr(
        tester, "probe_rtsp_options", lambda *a, **k: RtspProbeResult(ok=True, status_code=200)
    )
    monkeypatch.setattr(
        tester,
        "probe_rtsp_describe",
        lambda *a, **k: RtspProbeResult(ok=False, status_code=code, status_line=f"RTSP/1.0 {code}"),
    )
    monkeypatch.setattr(tester, "validate_camera_host", lambda host, allow_public=False: host)
    cfg = CameraConfig(driver="yoosee", host="192.168.1.65", usuario="admin", senha="x", canal=1)
    resultado = asyncio.run(tester.test_camera_connection(cfg, Settings(), "auto"))
    return resultado["etapas"][-1]["mensagem"]


def test_400_apos_autenticar_orienta_conferir_usuario_e_senha(monkeypatch):
    msg = _run(monkeypatch, 400)
    assert "usuário" in msg.lower() and "senha" in msg.lower()
    assert "letras e números" in msg


def test_404_continua_indicando_caminho(monkeypatch):
    assert "Caminho de vídeo não encontrado" in _run(monkeypatch, 404)
