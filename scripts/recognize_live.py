"""Fase 1 — Reconhecimento ao vivo no terminal usando galeria + tracker (§8, §11)."""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from sqlmodel import Session, select

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.cameras.drivers import get_driver  # noqa: E402
from app.cameras.opener import open_capture  # noqa: E402
from app.config import get_settings, mask_secret_url  # noqa: E402
from app.db.session import get_engine, run_migrations  # noqa: E402
from app.models.entities import Camera  # noqa: E402
from app.services.cameras_service import build_camera_config  # noqa: E402
from app.vision.face_engine import InsightFaceEngine  # noqa: E402
from app.vision.gallery import FaceGallery  # noqa: E402
from app.vision.tracker import FaceTracker, ModeDetector  # noqa: E402


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Reconhecimento facial no terminal (Fase 1).")
    parser.add_argument("--camera", type=str, default=None, help="ID ou nome da câmera no banco")
    parser.add_argument("--source", type=str, default=None, help="URL RTSP, arquivo .mp4 ou índice")
    parser.add_argument("--transporte", type=str, default="udp", help="udp ou tcp")
    parser.add_argument("--duracao", type=int, default=0, help="Duração máxima em segundos (0 = infinito)")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    settings = get_settings()
    settings.ensure_data_dirs()
    run_migrations(settings)
    engine = get_engine(settings)

    is_webcam = False
    transport = args.transporte
    if args.camera:
        with Session(engine) as session:
            cam = (
                session.get(Camera, int(args.camera))
                if args.camera.isdigit()
                else session.exec(select(Camera).where(Camera.nome == args.camera)).first()
            )
            if cam is None:
                print(f"Câmera '{args.camera}' não encontrada.")
                return 1
            cfg, _ = build_camera_config(cam, settings.secrets_dir)
            drv = get_driver(cam.driver)
            source = drv.montar_urls(cfg).principal
            transport = cam.transporte_detectado or drv.spec.transporte_padrao or "udp"
            is_webcam = cam.driver == "webcam"
    else:
        source = args.source or settings.video_source or "0"
        is_webcam = source.isdigit()

    print(f"Abrindo stream: {mask_secret_url(source)}")

    face_engine = InsightFaceEngine(settings)
    gallery = FaceGallery()
    with Session(engine) as session:
        gallery.reload_from_db(session, face_engine.model_name)

    mode_detector = ModeDetector(
        ir_color_diff_max=settings.ir_color_diff_max,
        mode_switch_frames=settings.mode_switch_frames,
        grace_seconds=settings.mode_switch_grace_seconds,
    )
    tracker = FaceTracker(
        iou_min=settings.track_iou_min,
        max_age_seconds=settings.track_max_age_seconds,
        confirm_window=settings.confirm_window,
        confirm_min_votes=settings.confirm_min_votes,
        confirm_min_votes_night=settings.confirm_min_votes_night,
        alert_cooldown_seconds=settings.alert_cooldown_seconds,
    )

    cap = open_capture(source, transporte=transport, is_webcam=is_webcam)
    start = time.monotonic()

    try:
        while cap.isOpened():
            now = time.monotonic()
            if args.duracao > 0 and (now - start) >= args.duracao:
                break
            ok, frame = cap.read()
            if not ok or frame is None:
                break

            mode, switched, in_grace = mode_detector.update(frame, now)
            if switched:
                tracker.clear_tracks()
                print(f"[MODO] Alternado para {mode}")

            if not in_grace:
                faces = face_engine.detect_faces(frame, mode=mode)
                thr = (
                    settings.recognition_threshold_night
                    if mode == "noite"
                    else settings.recognition_threshold
                )
                events, anns = tracker.process_detections(
                    faces=faces,
                    frame=frame,
                    gallery=gallery,
                    mode=mode,
                    threshold=thr,
                    now_mono=now,
                )
                for a in anns:
                    print(f"[{mode}] {a.label} ({a.score:.2f})")
                for ev in events:
                    print(
                        f"*** EVENTO CONFIRMADO: {ev.tipo} "
                        f"{ev.pessoa_nome or 'Desconhecido'} (score={ev.score:.2f}, modo={ev.modo}) ***"
                    )
            time.sleep(1.0 / max(1.0, settings.analysis_fps))
    finally:
        cap.release()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
