"""InferenceWorker compartilhado: uma única instância FaceEngine atendendo várias câmeras (§4.10)."""

from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from typing import Any, Callable, Optional

from sqlalchemy.engine import Engine
from sqlalchemy.exc import OperationalError
from sqlmodel import Session

from app.cameras.capture import CameraCaptureThread
from app.config import Settings
from app.imageio import crop_with_margin, write_image
from app.models.entities import Evento, Rosto, embedding_to_bytes
from app.services.config_service import event_alerts_enabled, get_effective_config
from app.timeutil import local_date_parts, utc_now
from app.vision.annotate import draw_annotations
from app.vision.face_engine import FaceEngineProtocol, InsightFaceEngine
from app.vision.gallery import FaceGallery
from app.vision.tracker import ConfirmedEvent, FaceTracker, FrameAnnotation

logger = logging.getLogger(__name__)

# Quadros mais velhos que isso (s) não são analisados.
FRAME_MAX_IDADE_S = 2.0


class InferenceWorker(threading.Thread):
    """Percorre câmeras ativas em rodízio respeitando MAX_ANALYSIS_FPS_TOTAL e zonas."""

    def __init__(
        self,
        settings: Settings,
        engine: Engine,
        get_captures: Callable[[], dict[int, CameraCaptureThread]],
        on_event_created: Optional[Callable[[dict[str, Any]], None]] = None,
        face_engine_factory: Optional[Callable[[Settings], FaceEngineProtocol]] = None,
    ) -> None:
        super().__init__(name="InferenceWorker", daemon=True)
        self.settings = settings
        self.engine = engine
        self._get_captures = get_captures
        self.on_event_created = on_event_created
        self._face_engine_factory = face_engine_factory or InsightFaceEngine

        self._stop_event = threading.Event()
        self._gallery = FaceGallery()
        self._trackers: dict[int, FaceTracker] = {}
        self._last_mode: dict[int, str] = {}
        self._last_analysis_at: dict[int, float] = {}
        self._last_frame_ts: dict[int, float] = {}
        self._actual_fps: dict[int, float] = {}
        self._provider_onnx = "desconhecido"
        self._gallery_ready = False
        self._falhas_por_camera: dict[int, int] = {}
        self.ultimo_erro: Optional[str] = None
        self.reinicios = 0

    def stop(self) -> None:
        self._stop_event.set()

    def get_provider_name(self) -> str:
        return self._provider_onnx

    def get_camera_fps(self, camera_id: int) -> float:
        return round(self._actual_fps.get(camera_id, 0.0), 1)

    def _prune_stale_cameras(self, active_ids: set[int]) -> None:
        for store in (
            self._trackers,
            self._last_mode,
            self._last_analysis_at,
            self._last_frame_ts,
            self._actual_fps,
            self._falhas_por_camera,
        ):
            for cid in [k for k in store if k not in active_ids]:
                del store[cid]

    def _get_tracker(self, camera_id: int, dyn_cfg: dict[str, Any]) -> FaceTracker:
        tr = self._trackers.get(camera_id)
        if tr is None:
            tr = FaceTracker(
                iou_min=self.settings.track_iou_min,
                max_age_seconds=self.settings.track_max_age_seconds,
                confirm_window=int(dyn_cfg["confirm_window"]),
                confirm_min_votes=int(dyn_cfg["confirm_min_votes"]),
                confirm_min_votes_night=int(dyn_cfg["confirm_min_votes_night"]),
                alert_cooldown_seconds=int(dyn_cfg["alert_cooldown_seconds"]),
            )
            self._trackers[camera_id] = tr
        else:
            tr.confirm_window = int(dyn_cfg["confirm_window"])
            tr.confirm_min_votes = int(dyn_cfg["confirm_min_votes"])
            tr.confirm_min_votes_night = int(dyn_cfg["confirm_min_votes_night"])
            tr.alert_cooldown_seconds = int(dyn_cfg["alert_cooldown_seconds"])
        return tr

    def _resolve_fps_budget(self, dyn_cfg: dict[str, Any]) -> float:
        raw = str(dyn_cfg.get("max_analysis_fps_total") or self.settings.max_analysis_fps_total).strip()
        if raw and raw != "auto":
            try:
                return max(1.0, float(raw))
            except ValueError:
                pass
        return 15.0 if self._provider_onnx == "CUDAExecutionProvider" else 6.0

    def _persist_event(
        self,
        cap: CameraCaptureThread,
        ev: ConfirmedEvent,
        model_name: str,
    ) -> None:
        now_utc = utc_now()
        yyyy, mm, dd = local_date_parts(now_utc, self.settings.timezone)
        event_uuid = str(uuid.uuid4())
        face_uuid = str(uuid.uuid4())

        snapshot_path = self.settings.events_dir / yyyy / mm / dd / f"{event_uuid}.jpg"
        crop_path = self.settings.faces_dir / f"{face_uuid}.jpg"

        ann = FrameAnnotation(
            bbox=ev.best_face.bbox,
            label=ev.pessoa_nome or "Desconhecido",
            score=ev.score,
            recognized=(ev.tipo == "reconhecido"),
        )
        annotated_snapshot = draw_annotations(ev.best_frame, [ann], mode=ev.modo)
        # O banco é a fonte de verdade: falha de disco não pode impedir o registro do evento.
        try:
            write_image(snapshot_path, annotated_snapshot, quality=90)
        except Exception as exc:
            logger.error("Não foi possível gravar o snapshot do evento: %s", exc)
        try:
            crop_img = crop_with_margin(ev.best_frame, ev.best_face.bbox, margin=0.20)
            write_image(crop_path, crop_img, quality=90)
        except Exception as exc:
            logger.error("Não foi possível gravar o recorte do rosto: %s", exc)

        with Session(self.engine) as session:
            should_notify = ev.should_notify
            if should_notify:
                # Confere a pausa no banco antes do disparo, mesmo entre consultas do laço.
                should_notify = event_alerts_enabled(get_effective_config(session, self.settings), utc_now())
            db_evento = Evento(
                uuid=event_uuid,
                tipo=ev.tipo,
                pessoa_id=ev.pessoa_id,
                pessoa_prevista_id=ev.pessoa_id,
                score=float(ev.score),
                camera_id=cap.camera_id,
                modo=ev.modo,
                snapshot_path=str(snapshot_path),
                ocorrido_em=now_utc,
                alerta_enviado=should_notify,
                revisado=False,
            )
            session.add(db_evento)
            session.flush()

            rosto_status = (
                "automatico"
                if ev.tipo == "reconhecido"
                else ("baixa_qualidade" if not ev.best_face.is_valid else "pendente")
            )
            db_rosto = Rosto(
                uuid=face_uuid,
                origem="evento",
                foto_id=None,
                evento_id=db_evento.id,
                bbox=json.dumps([round(float(v), 2) for v in ev.best_face.bbox]),
                recorte_path=str(crop_path),
                embedding=embedding_to_bytes(ev.best_face.embedding),
                embedding_model=model_name,
                embedding_cinza=None,
                modo=ev.modo,
                preprocessamento="clahe" if (ev.modo == "noite" and self.settings.night_clahe) else "",
                det_score=float(ev.best_face.det_score),
                quality_score=float(ev.best_face.quality_score),
                pessoa_id=ev.pessoa_id if rosto_status == "automatico" else None,
                status=rosto_status,
                criado_em=now_utc,
            )
            session.add(db_rosto)
            session.commit()
            session.refresh(db_evento)

            payload = {
                "type": "evento",
                "id": db_evento.id,
                "uuid": db_evento.uuid,
                "tipo": db_evento.tipo,
                "pessoa_id": db_evento.pessoa_id,
                "pessoa_nome": ev.pessoa_nome,
                "score": round(float(ev.score), 3),
                "modo": db_evento.modo,
                "camera_id": cap.camera_id,
                "camera_nome": cap.camera_name,
                "camera": cap.camera_name,
                "ocorrido_em": db_evento.ocorrido_em.isoformat(),
                "should_notify": should_notify,
                "snapshot_path": str(snapshot_path),
                "recorte_path": str(crop_path),
            }

        if self.on_event_created is not None:
            self.on_event_created(payload)

    def _persist_event_com_retry(
        self, cap: CameraCaptureThread, ev: ConfirmedEvent, model_name: str, tentativas: int = 3
    ) -> None:
        """Grava o evento tolerando travas momentâneas do SQLite (database is locked)."""
        for n in range(1, tentativas + 1):
            try:
                self._persist_event(cap, ev, model_name)
                return
            except OperationalError as exc:
                if n >= tentativas:
                    raise
                logger.warning("Banco ocupado ao gravar evento (tentativa %d): %s", n, exc)
                if self._stop_event.wait(0.5 * n):
                    raise

    def run(self) -> None:
        """Executa o laço de análise; se ele falhar de forma inesperada, reinicia com backoff.

        Uma exceção não tratada não pode derrubar o reconhecimento de todas as câmeras
        (a thread é única e compartilhada).
        """
        espera = 2.0
        while not self._stop_event.is_set():
            inicio = time.monotonic()
            try:
                self._run_once()
                return
            except Exception as exc:
                self.ultimo_erro = f"{type(exc).__name__}: {exc}"
                self.reinicios += 1
                logger.exception("InferenceWorker falhou; reiniciando em %.0fs: %s", espera, exc)
            # Se rodou estável por um tempo, zera o backoff.
            espera = 2.0 if (time.monotonic() - inicio) > 60.0 else min(espera * 2, 30.0)
            self._stop_event.wait(espera)

    def _registrar_falha(self, cam_id: int, exc: Exception) -> None:
        """Registra falha isolada de uma câmera sem interromper as demais."""
        n = self._falhas_por_camera.get(cam_id, 0) + 1
        self._falhas_por_camera[cam_id] = n
        self.ultimo_erro = f"câmera #{cam_id}: {type(exc).__name__}: {exc}"
        # Loga com traceback nas primeiras falhas e depois de tempos em tempos (evita inundar o log).
        if n <= 3 or n % 100 == 0:
            logger.exception("Erro ao analisar a câmera #%d (falha %d): %s", cam_id, n, exc)

    def _run_once(self) -> None:
        face_engine = self._face_engine_factory(self.settings)
        self._provider_onnx = face_engine.provider_name

        with Session(self.engine) as session:
            self._gallery.reload_from_db(session, face_engine.model_name)
            self._gallery_ready = self._gallery.has_minimum_gallery()
            dyn_cfg = get_effective_config(session, self.settings)

        last_config_poll = 0.0
        last_budget_warn = 0.0
        fps_counters: dict[int, int] = {}
        fps_win_start = time.monotonic()

        while not self._stop_event.is_set():
            now_mono = time.monotonic()

            if (now_mono - last_config_poll) >= 5.0:
                last_config_poll = now_mono
                try:
                    with Session(self.engine) as session:
                        self._gallery.check_and_reload(session, face_engine.model_name)
                        self._gallery_ready = self._gallery.has_minimum_gallery()
                        dyn_cfg = get_effective_config(session, self.settings)
                except Exception as exc:
                    logger.warning("Erro ao recarregar galeria/config no InferenceWorker: %s", exc)

            captures = self._get_captures()
            if not captures:
                self._prune_stale_cameras(set())
                self._stop_event.wait(0.1)
                continue

            # Calcular fator de escala proporcional se soma de FPS exceder MAX_ANALYSIS_FPS_TOTAL (§4.10.3)
            active_caps = [
                c for c in captures.values() if c.analisar_rostos
            ]
            total_requested = sum(c.analise_fps for c in active_caps)
            budget = self._resolve_fps_budget(dyn_cfg)
            scale = 1.0
            if total_requested > budget and total_requested > 0:
                scale = budget / total_requested
                if (now_mono - last_budget_warn) >= 60.0:
                    last_budget_warn = now_mono
                    logger.warning(
                        "Soma de FPS solicitada (%.1f) excede MAX_ANALYSIS_FPS_TOTAL (%.1f); escalando por %.2f",
                        total_requested,
                        budget,
                        scale,
                    )

            did_work = False
            for cam_id, cap in list(captures.items()):
                if self._stop_event.is_set():
                    break

                eff_fps = max(0.5, cap.analise_fps * scale)
                interval = 1.0 / eff_fps
                last_at = self._last_analysis_at.get(cam_id, 0.0)
                if (now_mono - last_at) < interval:
                    continue

                try:
                    frame, frame_ts, mode, active_for_analysis = cap.get_latest_for_inference()
                    if frame is None or frame_ts <= 0 or not active_for_analysis:
                        continue
                    # Não vota duas vezes no mesmo quadro nem analisa imagem congelada/velha
                    # (câmera caída): isso confirmaria eventos fantasmas.
                    if frame_ts <= self._last_frame_ts.get(cam_id, 0.0):
                        continue
                    if (time.monotonic() - frame_ts) > FRAME_MAX_IDADE_S:
                        continue
                    self._last_frame_ts[cam_id] = frame_ts

                    self._last_analysis_at[cam_id] = now_mono
                    did_work = True

                    prev_mode = self._last_mode.get(cam_id)
                    if prev_mode is not None and prev_mode != mode:
                        tr = self._trackers.get(cam_id)
                        if tr is not None:
                            tr.clear_tracks()
                    self._last_mode[cam_id] = mode

                    faces = face_engine.detect_faces(frame, mode=mode, extract_gray_embedding=False)
                    fh, fw = frame.shape[:2]
                    zone_mask = cap._zone_mask
                    filtered_faces = [
                        f for f in faces
                        if zone_mask.contains_bbox_center(f.bbox, fw, fh)
                    ]

                    tracker = self._get_tracker(cam_id, dyn_cfg)
                    tracker.max_age_seconds = max(
                        self.settings.track_max_age_seconds,
                        3.0 * interval,
                    )
                    threshold = (
                        float(dyn_cfg["recognition_threshold_night"])
                        if mode == "noite"
                        else float(dyn_cfg["recognition_threshold"])
                    )
                    global_sched = str(
                        dyn_cfg.get("agenda_alertas_global") or dyn_cfg.get("alert_schedule") or ""
                    )
                    cam_sched = cap.agenda_alertas if cap.agenda_alertas is not None else global_sched
                    alerts_on = cap.alertas_ativos and event_alerts_enabled(dyn_cfg, utc_now())

                    events, anns = tracker.process_detections(
                        faces=filtered_faces,
                        frame=frame,
                        gallery=self._gallery,
                        mode=mode,
                        threshold=threshold,
                        now_mono=now_mono,
                        alerts_enabled=alerts_on,
                        alert_schedule=cam_sched,
                        registrar_reconhecidos=bool(dyn_cfg["registrar_reconhecidos"]),
                        tz_name=self.settings.timezone,
                    )
                    cap.set_annotations(anns, time.monotonic())
                    fps_counters[cam_id] = fps_counters.get(cam_id, 0) + 1

                    for ev in events:
                        try:
                            self._persist_event_com_retry(cap, ev, face_engine.model_name)
                        except Exception as exc:
                            tracker.desfazer_evento(ev)
                            logger.exception("Erro ao persistir evento da câmera #%d: %s", cam_id, exc)
                except Exception as exc:
                    self._registrar_falha(cam_id, exc)
                else:
                    self._falhas_por_camera.pop(cam_id, None)

            if (now_mono - fps_win_start) >= 5.0:
                elapsed = now_mono - fps_win_start
                self._prune_stale_cameras(set(captures.keys()))
                for cid in captures:
                    self._actual_fps[cid] = fps_counters.get(cid, 0) / elapsed
                fps_counters.clear()
                fps_win_start = now_mono

            if not did_work:
                self._stop_event.wait(0.02)

        logger.info("InferenceWorker finalizado.")
