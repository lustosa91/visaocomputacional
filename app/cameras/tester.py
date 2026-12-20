"""Diagnóstico em 5 etapas da conexão de uma câmera (§4.7)."""

from __future__ import annotations

import asyncio
import base64
import time
from typing import Any
from urllib.parse import urlparse

import cv2

from app.cameras.drivers import get_driver
from app.cameras.drivers.base import CameraConfig, format_channel_path
from app.cameras.drivers.onvif import strip_rtsp_credentials
from app.cameras.opener import open_capture
from app.cameras.rtsp_probe import (
    SsrfBlockedError,
    probe_rtsp_describe,
    probe_rtsp_options,
    probe_rtsp_tcp,
    validate_camera_host,
)
from app.config import Settings
from app.imageio import compute_color_diff


def _read_video_sample(
    source: str,
    transporte: str,
    is_webcam: bool = False,
    timeout_s: float = 8.0,
) -> tuple[bool, tuple[int, int] | None, float | None, bytes | None]:
    cap = open_capture(source, transporte=transporte, is_webcam=is_webcam)
    try:
        if not cap.isOpened():
            return False, None, None, None
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            ok, frame = cap.read()
            if ok and frame is not None and frame.size > 0:
                h, w = frame.shape[:2]
                fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
                if fps <= 0 or fps > 120:
                    fps = 0.0
                ok_jpg, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 80])
                jpg = buf.tobytes() if ok_jpg else None
                return True, (w, h), fps, jpg
            time.sleep(0.05)
        return False, None, None, None
    finally:
        cap.release()


async def test_camera_connection(
    cam_cfg: CameraConfig,
    settings: Settings,
    transporte: str = "auto",
) -> dict[str, Any]:
    """Executa diagnóstico completo em etapas com limite total de CAMERA_TEST_TIMEOUT_SECONDS."""
    etapas: list[dict[str, Any]] = []
    driver = get_driver(cam_cfg.driver)
    spec = driver.spec
    is_network = cam_cfg.driver not in {"webcam", "arquivo"}

    if is_network:
        hosts_to_check: list[str] = []
        if (cam_cfg.host or "").strip():
            hosts_to_check.append((cam_cfg.host or "").strip())
        if cam_cfg.caminho_personalizado and "://" in cam_cfg.caminho_personalizado:
            p_custom = urlparse(cam_cfg.caminho_personalizado)
            if p_custom.hostname:
                hosts_to_check.append(p_custom.hostname)
        if cam_cfg.driver != "onvif":
            try:
                urls_preview = driver.montar_urls(cam_cfg)
            except ValueError as exc:
                etapas.append({"etapa": "rede", "ok": False, "mensagem": str(exc)})
                return {"ok": False, "etapas": etapas}
            if urls_preview.principal and "://" in urls_preview.principal:
                p_prev = urlparse(urls_preview.principal)
                if p_prev.hostname:
                    hosts_to_check.append(p_prev.hostname)

        if not hosts_to_check:
            etapas.append({"etapa": "rede", "ok": False, "mensagem": "Informe o host/IP da câmera."})
            return {"ok": False, "etapas": etapas}

        for h_chk in dict.fromkeys(hosts_to_check):
            try:
                await asyncio.to_thread(
                    validate_camera_host,
                    h_chk,
                    allow_public=settings.camera_allow_public_hosts,
                )
            except (SsrfBlockedError, ValueError) as exc:
                etapas.append({"etapa": "rede", "ok": False, "mensagem": str(exc)})
                return {"ok": False, "etapas": etapas}

    # ONVIF: resolver perfis antes
    urls_resolvidas_save: dict[str, str] | None = None
    perfis_onvif: list[dict] = []
    if cam_cfg.driver == "onvif":
        try:
            urls = await driver.resolver(cam_cfg)
            perfis_onvif = urls.perfis
            urls_resolvidas_save = {
                "principal": strip_rtsp_credentials(urls.principal),
                "secundario": strip_rtsp_credentials(urls.secundario or ""),
            }
            etapas.append(
                {
                    "etapa": "onvif",
                    "ok": True,
                    "mensagem": f"{len(perfis_onvif)} perfil(is) ONVIF encontrado(s).",
                }
            )
        except Exception as exc:
            etapas.append({"etapa": "onvif", "ok": False, "mensagem": str(exc)})
            return {"ok": False, "etapas": etapas}
    else:
        urls = driver.montar_urls(cam_cfg)

    working_main_path: str | None = None
    alternative_used: str | None = None

    # Etapas 1–3 apenas para drivers RTSP
    if spec.porta_rtsp_padrao is not None or cam_cfg.driver == "onvif":
        p_main = urlparse(urls.principal)
        host = (cam_cfg.host or p_main.hostname or "").strip()
        port = cam_cfg.porta_rtsp or p_main.port or spec.porta_rtsp_padrao or 554

        # Etapa 1: Rede
        ok_tcp, err_tcp = await asyncio.to_thread(probe_rtsp_tcp, host, port, 3.0)
        if not ok_tcp:
            etapas.append({"etapa": "rede", "ok": False, "mensagem": err_tcp})
            return {"ok": False, "etapas": etapas}
        etapas.append({"etapa": "rede", "ok": True, "mensagem": f"Conexão TCP OK em {host}:{port}."})

        # Etapa 2: Servidor RTSP
        opt_res = await asyncio.to_thread(probe_rtsp_options, host, port, 3.0)
        if not opt_res.ok:
            etapas.append({"etapa": "rtsp", "ok": False, "mensagem": opt_res.error})
            return {"ok": False, "etapas": etapas}
        etapas.append({"etapa": "rtsp", "ok": True, "mensagem": "Servidor RTSP respondeu ao OPTIONS."})

        # Etapa 3: Autenticação e caminho (+ alternativas em caso de 404/454)
        candidate_paths: list[str] = []
        if cam_cfg.caminho_principal_override:
            candidate_paths.append(cam_cfg.caminho_principal_override)
        elif cam_cfg.driver == "rtsp_personalizado":
            candidate_paths.append(cam_cfg.caminho_personalizado or "/")
        elif cam_cfg.driver == "onvif":
            raw_p = p_main.path or "/"
            if p_main.query:
                raw_p = f"{raw_p}?{p_main.query}"
            candidate_paths.append(raw_p)
        else:
            for tpl in spec.caminhos_principal:
                candidate_paths.append(format_channel_path(tpl, cam_cfg.canal))

        user = cam_cfg.usuario if cam_cfg.usuario is not None else spec.usuario_padrao
        auth_ok = False
        last_code = None
        for idx, cand_path in enumerate(candidate_paths):
            desc = await asyncio.to_thread(
                probe_rtsp_describe, host, port, cand_path, user, cam_cfg.senha, 4.0
            )
            last_code = desc.status_code
            if desc.status_code == 200:
                auth_ok = True
                working_main_path = cand_path
                if idx > 0:
                    alternative_used = cand_path
                    urls = driver.montar_urls(cam_cfg, caminho_principal=cand_path)
                break
            if desc.status_code == 401:
                etapas.append(
                    {
                        "etapa": "autenticacao",
                        "ok": False,
                        "mensagem": "Usuário ou senha incorretos.",
                    }
                )
                return {"ok": False, "etapas": etapas}

        if not auth_ok:
            if last_code in (404, 454, None):
                msg = (
                    "Caminho de vídeo não encontrado para este modelo. "
                    "Tente ONVIF genérico ou URL personalizada."
                )
            elif last_code == 400:
                # Firmwares Yoosee/HiSilicon respondem 400 (e não 401) quando o Digest é recusado.
                msg = (
                    "A câmera recusou a autenticação (resposta 400). Confira o usuário "
                    "(normalmente 'admin') e a senha definidos no app ao ativar o RTSP/NVR. "
                    "Se a senha tiver símbolos como @ ou #, defina uma só com letras e números."
                )
            else:
                msg = f"Erro RTSP {last_code} ao consultar stream."
            etapas.append({"etapa": "autenticacao", "ok": False, "mensagem": msg})
            return {"ok": False, "etapas": etapas}

        etapas.append(
            {
                "etapa": "autenticacao",
                "ok": True,
                "mensagem": (
                    f"Autenticação e caminho OK (alternativa usada: {alternative_used})."
                    if alternative_used
                    else "Autenticação e caminho principal OK."
                ),
            }
        )

    # Etapa 4: Vídeo (com transporte auto tentando padrão do driver e depois o outro)
    is_webcam = cam_cfg.driver == "webcam"
    if transporte == "auto":
        transports_to_try = [spec.transporte_padrao or "tcp"]
        other = "tcp" if transports_to_try[0] == "udp" else "udp"
        transports_to_try.append(other)
    else:
        transports_to_try = [transporte]

    ok_main = False
    res_main = None
    fps_main = None
    jpg_main = None
    detected_transport = transports_to_try[0]

    for tr in transports_to_try:
        ok_main, res_main, fps_main, jpg_main = await asyncio.to_thread(
            _read_video_sample, urls.principal, tr, is_webcam, 8.0
        )
        if ok_main:
            detected_transport = tr
            break

    if not ok_main or res_main is None:
        etapas.append(
            {
                "etapa": "video",
                "ok": False,
                "mensagem": "Conectou, mas não recebeu vídeo. Tente mudar o transporte para TCP/UDP.",
            }
        )
        return {"ok": False, "etapas": etapas}

    ok_sub = False
    res_sub = None
    if urls.secundario:
        ok_sub, res_sub, _, _ = await asyncio.to_thread(
            _read_video_sample, urls.secundario, detected_transport, False, 6.0
        )

    # Regra da seção 5.1: secundário se altura >= 480 px, senão principal
    rec_stream = "secundario" if (ok_sub and res_sub and res_sub[1] >= 480) else "principal"

    mode_detected = "dia"
    snapshot_b64 = None
    if jpg_main is not None:
        import numpy as np

        arr = cv2.imdecode(np.frombuffer(jpg_main, dtype=np.uint8), cv2.IMREAD_COLOR)
        if arr is not None:
            d_val = compute_color_diff(arr)
            mode_detected = "noite" if d_val < settings.ir_color_diff_max else "dia"
        snapshot_b64 = "data:image/jpeg;base64," + base64.b64encode(jpg_main).decode("ascii")

    etapas.append(
        {
            "etapa": "video",
            "ok": True,
            "mensagem": (
                f"Vídeo recebido via {detected_transport.upper()}: "
                f"{res_main[0]}x{res_main[1]}"
                + (f" | Secundário: {res_sub[0]}x{res_sub[1]}" if res_sub else "")
            ),
        }
    )

    return {
        "ok": True,
        "etapas": etapas,
        "transporte_detectado": detected_transport,
        "caminho_alternativo": alternative_used,
        "working_main_path": working_main_path,
        "resolucao_principal": f"{res_main[0]}x{res_main[1]}",
        "resolucao_secundaria": f"{res_sub[0]}x{res_sub[1]}" if res_sub else None,
        "fps_principal": round(fps_main, 1) if fps_main else None,
        "stream_recomendado": rec_stream,
        "modo_detectado": mode_detected,
        "snapshot_base64": snapshot_b64,
        "perfis_onvif": perfis_onvif,
        "urls_resolvidas": urls_resolvidas_save,
        "url_mascarada": urls.mascarada_principal,
    }
