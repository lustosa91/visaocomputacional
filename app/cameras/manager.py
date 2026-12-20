"""CameraManager: ciclo de vida das threads de captura e InferenceWorker (§4.10)."""

from __future__ import annotations

import logging
import threading
from typing import Any, Callable, Optional

from sqlalchemy.engine import Engine
from sqlmodel import Session, select

from app.cameras.capture import CameraCaptureThread
from app.config import Settings
from app.inference.worker import InferenceWorker
from app.models.entities import Camera
from app.vision.face_engine import FaceEngineProtocol

logger = logging.getLogger(__name__)


class CameraManager:
    """Ponto único para iniciar, recarregar e encerrar câmeras e o worker compartilhado."""

    def __init__(
        self,
        settings: Settings,
        engine: Engine,
        on_event_created: Optional[Callable[[dict[str, Any]], None]] = None,
        on_camera_status: Optional[Callable[[dict[str, Any]], None]] = None,
        on_camera_offline_long: Optional[Callable[[int, str], None]] = None,
        face_engine_factory: Optional[Callable[[Settings], FaceEngineProtocol]] = None,
        start_inference: bool = True,
    ) -> None:
        self.settings = settings
        self.engine = engine
        self.on_event_created = on_event_created
        self.on_camera_status = on_camera_status
        self.on_camera_offline_long = on_camera_offline_long
        self._face_engine_factory = face_engine_factory
        self._start_inference = start_inference

        self._lock = threading.Lock()
        self._captures: dict[int, CameraCaptureThread] = {}
        self._worker: Optional[InferenceWorker] = None

    def start_all(self) -> None:
        with Session(self.engine) as session:
            cams = session.exec(
                select(Camera)
                .where(Camera.arquivada.is_(False), Camera.habilitada.is_(True))
                .order_by(Camera.ordem.asc(), Camera.id.asc())
            ).all()

        for cam in cams:
            self._start_capture(cam)

        if self._start_inference and self._worker is None:
            self._worker = InferenceWorker(
                settings=self.settings,
                engine=self.engine,
                get_captures=self.get_captures_snapshot,
                on_event_created=self.on_event_created,
                face_engine_factory=self._face_engine_factory,
            )
            self._worker.start()

    def _start_capture(self, cam: Camera) -> None:
        with self._lock:
            if cam.id in self._captures:
                return
            cap = CameraCaptureThread(
                cam=cam,
                settings=self.settings,
                engine=self.engine,
                on_status_change=self.on_camera_status,
                on_offline_long=self.on_camera_offline_long,
            )
            self._captures[cam.id] = cap
            cap.start()

    def _stop_capture(self, camera_id: int, timeout: float = 10.0) -> Optional[CameraCaptureThread]:
        with self._lock:
            cap = self._captures.pop(camera_id, None)
        if cap is not None:
            cap.stop()
            cap.join(timeout=timeout)
            if cap.is_alive():
                logger.warning(
                    "CaptureThread da câmera #%d ainda não encerrou após %.1fs; aguardando mais...",
                    camera_id,
                    timeout,
                )
                cap.join(timeout=3.0)
        return cap

    def recarregar(self, camera_id: int, reconnect: bool = True) -> None:
        """Aplica mudanças em tempo de execução sem reiniciar o servidor (§4.10.4)."""
        with Session(self.engine) as session:
            cam = session.get(Camera, camera_id)

        if cam is None or cam.arquivada or not cam.habilitada:
            self._stop_capture(camera_id)
            return

        with self._lock:
            existing = self._captures.get(camera_id)

        if existing is not None and not reconnect:
            existing.update_hot_config(cam)
            return

        self._stop_capture(camera_id, timeout=10.0)
        self._start_capture(cam)

    def restart_all(self) -> None:
        with self._lock:
            ids = list(self._captures.keys())
        for cid in ids:
            self._stop_capture(cid)
        with Session(self.engine) as session:
            cams = session.exec(
                select(Camera)
                .where(Camera.arquivada.is_(False), Camera.habilitada.is_(True))
                .order_by(Camera.ordem.asc(), Camera.id.asc())
            ).all()
        for cam in cams:
            self._start_capture(cam)

    def stop_all(self, timeout: float = 5.0) -> None:
        if self._worker is not None:
            self._worker.stop()
            self._worker.join(timeout=timeout)
            self._worker = None

        with self._lock:
            caps = list(self._captures.values())
            self._captures.clear()

        for cap in caps:
            cap.stop()
        for cap in caps:
            cap.join(timeout=timeout)

    def get_captures_snapshot(self) -> dict[int, CameraCaptureThread]:
        with self._lock:
            return dict(self._captures)

    def get_camera_status(self, camera_id: int) -> Optional[dict[str, Any]]:
        with self._lock:
            cap = self._captures.get(camera_id)
        if cap is None:
            return None
        snap = cap.get_status_snapshot()
        if self._worker is not None:
            snap["fps_analise"] = self._worker.get_camera_fps(camera_id)
        else:
            snap["fps_analise"] = 0.0
        return snap

    def get_live_jpeg(self, camera_id: int) -> Optional[bytes]:
        with self._lock:
            cap = self._captures.get(camera_id)
        return cap.get_live_jpeg() if cap is not None else None

    def get_provider_name(self) -> str:
        return self._worker.get_provider_name() if self._worker is not None else "desabilitado"

    def get_worker_health(self) -> dict:
        """Estado do worker de inferência (para /api/sistema)."""
        w = self._worker
        if w is None:
            return {"ativo": False, "reinicios": 0, "ultimo_erro": None}
        return {"ativo": w.is_alive(), "reinicios": w.reinicios, "ultimo_erro": w.ultimo_erro}

    def set_suggested_ip(self, camera_id: int, new_ip: Optional[str]) -> None:
        with self._lock:
            cap = self._captures.get(camera_id)
        if cap is not None:
            cap.set_suggested_ip(new_ip)

    def get_summary_counts(self, allowed_ids: Optional[set[int]] = None) -> dict[str, int]:
        with Session(self.engine) as session:
            stmt = select(Camera).where(Camera.arquivada.is_(False))
            if allowed_ids is not None:
                stmt = stmt.where(Camera.id.in_(allowed_ids)) if allowed_ids else stmt.where(False)
            cams = session.exec(stmt).all()

        total = len(cams)
        online = 0
        offline = 0
        disabled = 0
        for c in cams:
            if not c.habilitada:
                disabled += 1
                continue
            st = self.get_camera_status(c.id)
            if st and st.get("status") == "online":
                online += 1
            else:
                offline += 1
        return {"total": total, "online": online, "offline": offline, "desabilitadas": disabled}
