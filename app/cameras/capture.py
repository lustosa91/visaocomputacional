"""Thread de captura por câmera com movimento, modo dia/noite, live JPEG e reconexão (§4.10)."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from typing import Any, Callable, Optional

import cv2
import numpy as np
from sqlalchemy.engine import Engine
from sqlmodel import Session

from app.cameras.drivers import get_driver
from app.cameras.drivers.onvif import strip_rtsp_credentials
from app.cameras.motion import MotionDetector
from app.cameras.opener import open_capture
from app.cameras.zones import ZoneMask
from app.config import Settings
from app.imageio import encode_jpeg
from app.models.entities import Camera
from app.services.cameras_service import build_camera_config
from app.timeutil import utc_now
from app.vision.annotate import draw_annotations
from app.vision.tracker import FrameAnnotation, ModeDetector

logger = logging.getLogger(__name__)


class CameraCaptureThread(threading.Thread):
    """Lê stream de uma câmera específica, gerencia movimento, modo dia/noite e buffer ao vivo."""

    def __init__(
        self,
        cam: Camera,
        settings: Settings,
        engine: Engine,
        on_status_change: Optional[Callable[[dict[str, Any]], None]] = None,
        on_offline_long: Optional[Callable[[int, str], None]] = None,
    ) -> None:
        super().__init__(name=f"CaptureCam-{cam.id}", daemon=True)
        self.camera_id: int = cam.id
        self.camera_name: str = cam.nome
        self.settings = settings
        self.engine = engine
        self.on_status_change = on_status_change
        self.on_offline_long = on_offline_long

        self._stop_event = threading.Event()
        self._lock = threading.Lock()
        self._live_lock = threading.Lock()

        self._latest_frame: Optional[np.ndarray] = None
        self._latest_ts_mono: float = 0.0
        self._latest_utc = None
        self._resolution: tuple[int, int] = (0, 0)
        self._fps_capture: float = 0.0
        self._status: str = "reconectando"
        self._analisando: bool = False
        self._live_jpeg: Optional[bytes] = None
        self._last_annotations: list[FrameAnnotation] = []
        self._last_annotations_ts: float = 0.0
        self._ip_sugerido: Optional[str] = None

        self._mode_detector = ModeDetector(
            ir_color_diff_max=settings.ir_color_diff_max,
            mode_switch_frames=settings.mode_switch_frames,
            grace_seconds=settings.mode_switch_grace_seconds,
        )
        self._zone_mask = ZoneMask(cam.zonas)
        self._motion = MotionDetector(
            sensibilidade=cam.movimento_sensibilidade,
            hold_seconds=settings.motion_hold_seconds,
            zones=self._zone_mask,
        )

        # Parâmetros dinâmicos da câmera (podem ser atualizados em quente sem reconectar)
        self.driver_id = cam.driver
        self.analisar_rostos = cam.analisar_rostos
        self.analise_fps = float(cam.analise_fps)
        self.movimento_ativo = cam.movimento_ativo
        self.modo_noturno = cam.modo_noturno
        self.alertas_ativos = cam.alertas_ativos
        self.agenda_alertas = cam.agenda_alertas
        self.transporte = cam.transporte
        self.stream_analise = cam.stream_analise
        self.stream_analise_efetivo = cam.stream_analise_efetivo
        self.onvif_endpoint = cam.onvif_endpoint

        self._last_frame_ok_mono = time.monotonic()
        self._offline_notified = False
        self._consecutive_failures = 0
        self._last_live_at = 0.0
        self._last_live_request_mono = 0.0
        self._last_live_generated_mono = 0.0
        self._last_motion_at = 0.0

    def update_hot_config(self, cam: Camera) -> None:
        """Atualiza configurações de análise/zonas/alertas sem reconectar o stream (§4.10.4)."""
        with self._lock:
            self.camera_name = cam.nome
            self.analisar_rostos = cam.analisar_rostos
            self.analise_fps = float(cam.analise_fps)
            self.movimento_ativo = cam.movimento_ativo
            self.modo_noturno = cam.modo_noturno
            self.alertas_ativos = cam.alertas_ativos
            self.agenda_alertas = cam.agenda_alertas
            self._zone_mask = ZoneMask(cam.zonas)
            self._motion.zones = self._zone_mask
            self._motion.sensibilidade = cam.movimento_sensibilidade

    def set_suggested_ip(self, new_ip: Optional[str]) -> None:
        with self._lock:
            self._ip_sugerido = new_ip

    def stop(self) -> None:
        self._stop_event.set()

    def set_annotations(self, anns: list[FrameAnnotation], ts_mono: float) -> None:
        with self._live_lock:
            self._last_annotations = anns
            self._last_annotations_ts = ts_mono

    def get_latest_for_inference(self) -> tuple[Optional[np.ndarray], float, str, bool]:
        """Retorna (frame_copy, ts_mono, modo, ativo_para_analise)."""
        with self._lock:
            if self._latest_frame is None:
                return None, 0.0, self.get_effective_mode(), False
            active = self.analisar_rostos and (not self.movimento_ativo or self._analisando)
            return self._latest_frame.copy(), self._latest_ts_mono, self.get_effective_mode(), active

    def get_effective_mode(self) -> str:
        if self.modo_noturno == "forcar_dia":
            return "dia"
        if self.modo_noturno == "forcar_noite":
            return "noite"
        return self._mode_detector.current_mode

    def get_live_jpeg(self) -> Optional[bytes]:
        now_mono = time.monotonic()
        with self._live_lock:
            self._last_live_request_mono = now_mono
            if self._live_jpeg is not None and (now_mono - self._last_live_generated_mono) <= 1.0:
                return self._live_jpeg

        with self._lock:
            frame = self._latest_frame.copy() if self._latest_frame is not None else None
        if frame is not None:
            self._update_live_jpeg(frame, now_mono)

        with self._live_lock:
            return self._live_jpeg

    def get_status_snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "camera_id": self.camera_id,
                "camera_nome": self.camera_name,
                "status": self._status,
                "modo": self.get_effective_mode(),
                "analisando": self._analisando if self.analisar_rostos else False,
                "fps_captura": round(self._fps_capture, 1),
                "resolucao": f"{self._resolution[0]}x{self._resolution[1]}"
                if self._resolution[0] > 0
                else "—",
                "ultimo_quadro_em": self._latest_utc.isoformat() if self._latest_utc else None,
                "ip_sugerido": self._ip_sugerido,
            }

    def _set_status(self, new_status: str) -> None:
        changed = False
        with self._lock:
            if new_status in ("offline", "erro_credencial"):
                self._fps_capture = 0.0
            if self._status != new_status:
                self._status = new_status
                changed = True
        if changed:
            snap = self.get_status_snapshot()
            logger.info("Câmera #%d (%s): status=%s", self.camera_id, self.camera_name, new_status)
            if self.on_status_change is not None:
                try:
                    self.on_status_change({"type": "camera_status", **snap})
                except Exception:
                    logger.exception("Callback on_status_change falhou (câmera #%d)", self.camera_id)

    def _resolve_stream_url_and_transport(self) -> tuple[Optional[str], str, bool]:
        with Session(self.engine) as session:
            cam = session.get(Camera, self.camera_id)
            if cam is None:
                return None, "udp", False
            cfg, cred_err = build_camera_config(cam, self.settings.secrets_dir)
            if cred_err:
                self._set_status("erro_credencial")
                return None, "udp", False

            drv = get_driver(cam.driver)
            if cam.driver == "onvif" and (not cfg.urls_resolvidas or self._consecutive_failures >= 3):
                try:
                    urls = asyncio.run(asyncio.wait_for(drv.resolver(cfg), timeout=15.0))
                    cam.urls_resolvidas = json.dumps(
                        {
                            "principal": strip_rtsp_credentials(urls.principal),
                            "secundario": strip_rtsp_credentials(urls.secundario or ""),
                        }
                    )
                    session.add(cam)
                    session.commit()
                except Exception as exc:
                    logger.warning("Falha ao resolver ONVIF da câmera #%d: %s", self.camera_id, exc)
                    if not cfg.urls_resolvidas:
                        return None, "tcp", False
                    urls = drv.montar_urls(cfg)
            else:
                urls = drv.montar_urls(cfg)

            chosen = cam.stream_analise
            if chosen == "automatico":
                chosen = cam.stream_analise_efetivo or "principal"
            target_url = urls.secundario if (chosen == "secundario" and urls.secundario) else urls.principal

            tr = cam.transporte_detectado or (
                cam.transporte if cam.transporte in ("udp", "tcp") else (drv.spec.transporte_padrao or "tcp")
            )
            return target_url, tr, (cam.driver == "webcam")

    def _update_live_jpeg(self, frame: np.ndarray, now_mono: float) -> None:
        with self._live_lock:
            anns = (
                self._last_annotations
                if (now_mono - self._last_annotations_ts) <= 1.0
                else []
            )
        h, w = frame.shape[:2]
        target = frame
        scaled_anns = anns
        if w > self.settings.live_max_width and w > 0:
            scale = self.settings.live_max_width / float(w)
            new_w = self.settings.live_max_width
            new_h = max(1, int(round(h * scale)))
            target = cv2.resize(
                frame,
                (new_w, new_h),
                interpolation=cv2.INTER_AREA,
            )
            if anns:
                sx = new_w / float(w)
                sy = new_h / float(h)
                scaled_anns = [
                    FrameAnnotation(
                        bbox=[
                            a.bbox[0] * sx,
                            a.bbox[1] * sy,
                            a.bbox[2] * sx,
                            a.bbox[3] * sy,
                        ],
                        label=a.label,
                        score=a.score,
                        recognized=a.recognized,
                    )
                    for a in anns
                ]
        annotated = draw_annotations(target, scaled_anns, mode=self.get_effective_mode())
        jpg = encode_jpeg(annotated, quality=80)
        with self._live_lock:
            self._live_jpeg = jpg
            self._last_live_generated_mono = now_mono

    def _check_offline_timers(self, now_mono: float) -> None:
        with self._lock:
            if self._status == "erro_credencial":
                return
        elapsed = now_mono - self._last_frame_ok_mono
        if elapsed > 120.0:
            self._set_status("offline")
        elif self._status == "online" and elapsed > self.settings.rtsp_timeout_seconds:
            self._set_status("reconectando")

        if elapsed > 600.0 and not self._offline_notified:
            self._offline_notified = True
            if self.on_offline_long is not None:
                try:
                    self.on_offline_long(self.camera_id, self.camera_name)
                except Exception:
                    logger.exception("Callback on_offline_long falhou (câmera #%d)", self.camera_id)

    def run(self) -> None:
        """Reinicia o laço de captura se ele falhar de forma inesperada (a câmera volta sozinha)."""
        espera = 2.0
        while not self._stop_event.is_set():
            inicio = time.monotonic()
            try:
                self._run_loop()
                return
            except Exception as exc:
                self._consecutive_failures += 1
                logger.exception(
                    "Captura da câmera #%d (%s) falhou; reiniciando em %.0fs: %s",
                    self.camera_id,
                    self.camera_name,
                    espera,
                    exc,
                )
            espera = 2.0 if (time.monotonic() - inicio) > 60.0 else min(espera * 2, 30.0)
            self._stop_event.wait(espera)

    def _run_loop(self) -> None:
        backoff = 1.0
        frames_count = 0
        fps_window_start = time.monotonic()
        live_interval = 1.0 / max(1.0, float(self.settings.live_fps))
        cap: Optional[cv2.VideoCapture] = None

        try:
            while not self._stop_event.is_set():
                if cap is None or not cap.isOpened():
                    self._check_offline_timers(time.monotonic())
                    url, tr, is_webcam = self._resolve_stream_url_and_transport()
                    if not url:
                        if self._stop_event.wait(min(30.0, backoff)):
                            break
                        backoff = min(30.0, backoff * 2.0)
                        continue

                    cap = open_capture(
                        url,
                        transporte=tr,
                        is_webcam=is_webcam,
                        timeout_ms=int(self.settings.rtsp_timeout_seconds * 1000),
                    )
                    if not cap.isOpened():
                        cap.release()
                        cap = None
                        with self._lock:
                            self._fps_capture = 0.0
                        self._consecutive_failures += 1
                        if self._stop_event.wait(backoff):
                            break
                        backoff = min(30.0, backoff * 2.0)
                        continue

                    self._motion.reset(grace_seconds=2.0, now_mono=time.monotonic())

                ok, frame = cap.read()
                now_mono = time.monotonic()

                if (not ok or frame is None) and self.driver_id == "arquivo":
                    cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                    ok, frame = cap.read()

                if not ok or frame is None:
                    cap.release()
                    cap = None
                    with self._lock:
                        self._fps_capture = 0.0
                    self._consecutive_failures += 1
                    self._check_offline_timers(now_mono)
                    if self._stop_event.wait(backoff):
                        break
                    backoff = min(30.0, backoff * 2.0)
                    continue

                backoff = 1.0
                self._consecutive_failures = 0
                self._last_frame_ok_mono = now_mono
                self._offline_notified = False
                self._ip_sugerido = None

                frames_count += 1
                if now_mono - fps_window_start >= 2.0:
                    fps_val = frames_count / (now_mono - fps_window_start)
                    frames_count = 0
                    fps_window_start = now_mono
                else:
                    fps_val = None

                # Modo dia/noite e movimento (~5 fps)
                if (now_mono - self._last_motion_at) >= 0.2:
                    self._last_motion_at = now_mono
                    if self.modo_noturno == "automatico":
                        _, switched, in_grace = self._mode_detector.update(frame, now_mono)
                        if switched:
                            self._motion.set_ignore_until(now_mono + self.settings.mode_switch_grace_seconds)
                        eff_mode = self._mode_detector.current_mode
                    else:
                        eff_mode = self.get_effective_mode()

                    if self.movimento_ativo:
                        self._analisando = self._motion.update(frame, eff_mode, now_mono)
                    else:
                        self._analisando = self.analisar_rostos

                h, w = frame.shape[:2]
                with self._lock:
                    self._latest_frame = frame
                    self._latest_ts_mono = now_mono
                    self._latest_utc = utc_now()
                    self._resolution = (w, h)
                    if fps_val is not None:
                        self._fps_capture = fps_val

                self._set_status("online")

                with self._live_lock:
                    has_viewer = (now_mono - self._last_live_request_mono) <= 10.0
                if has_viewer and (now_mono - self._last_live_at) >= live_interval:
                    self._last_live_at = now_mono
                    self._update_live_jpeg(frame, now_mono)

                if self.driver_id == "arquivo":
                    self._stop_event.wait(0.03)

        finally:
            if cap is not None:
                try:
                    cap.release()
                except Exception:
                    logger.debug("Falha ao liberar captura da câmera #%d", self.camera_id)
        logger.info("CaptureThread da câmera #%d (%s) finalizada.", self.camera_id, self.camera_name)
