"""Fase 0 — Validação de stream RTSP/vídeo/webcam ou câmera cadastrada no banco (§8, §11)."""

from __future__ import annotations

import argparse
import sys
import time
from datetime import datetime
from pathlib import Path

import cv2
from sqlmodel import Session, select

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.cameras.drivers import get_driver  # noqa: E402
from app.cameras.opener import open_capture  # noqa: E402
from app.config import get_settings, mask_secret_url  # noqa: E402
from app.db.session import get_engine, run_migrations  # noqa: E402
from app.imageio import compute_color_diff  # noqa: E402
from app.models.entities import Camera  # noqa: E402
from app.services.cameras_service import build_camera_config  # noqa: E402


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Valida stream de vídeo (Fase 0).")
    parser.add_argument("--camera", type=str, default=None, help="ID ou nome da câmera no banco")
    parser.add_argument("--source", type=str, default=None, help="URL RTSP, arquivo .mp4 ou índice (0)")
    parser.add_argument("--transporte", type=str, default="udp", help="udp ou tcp (com --source)")
    parser.add_argument("--gravar", type=int, default=0, help="Segundos para gravar clipe em DATA_DIR/review/clips/")
    parser.add_argument("--duracao", type=int, default=0, help="Encerrar após N segundos (0 = contínuo)")
    parser.add_argument("--no-gui", action="store_true", help="Executa sem abrir janela OpenCV")
    return parser.parse_args()


def _resolve_camera_source(camera_arg: str, settings) -> tuple[str, str, bool]:
    run_migrations(settings)
    engine = get_engine(settings)
    with Session(engine) as session:
        if camera_arg.isdigit():
            cam = session.get(Camera, int(camera_arg))
        else:
            cam = session.exec(select(Camera).where(Camera.nome == camera_arg)).first()
        if cam is None:
            raise RuntimeError(f"Câmera '{camera_arg}' não encontrada no banco.")
        cfg, cred_err = build_camera_config(cam, settings.secrets_dir)
        if cred_err:
            raise RuntimeError("Erro ao decifrar senha da câmera com app.key.")
        drv = get_driver(cam.driver)
        urls = drv.montar_urls(cfg)
        tr = cam.transporte_detectado or (
            cam.transporte if cam.transporte in ("udp", "tcp") else (drv.spec.transporte_padrao or "udp")
        )
        return urls.principal, tr, (cam.driver == "webcam")


def main() -> int:
    args = parse_args()
    settings = get_settings()
    settings.ensure_data_dirs()

    if args.camera:
        source, transport, is_webcam = _resolve_camera_source(args.camera, settings)
    else:
        source = args.source or settings.video_source or "0"
        transport = args.transporte
        is_webcam = source.isdigit()

    print(f"Conectando em: {mask_secret_url(source)} (transporte={transport})")

    cap = open_capture(source, transporte=transport, is_webcam=is_webcam)
    backoff = 1
    writer: cv2.VideoWriter | None = None
    record_end_at: float | None = None
    clip_path: Path | None = None

    start_time = time.monotonic()
    last_report = start_time
    frames_since_report = 0

    try:
        while True:
            now = time.monotonic()
            if args.duracao > 0 and (now - start_time) >= args.duracao:
                break

            if not cap.isOpened():
                print(f"Stream fechado. Reconectando em {backoff}s...")
                time.sleep(backoff)
                backoff = min(30, backoff * 2)
                cap.release()
                cap = open_capture(source, transporte=transport, is_webcam=is_webcam)
                continue

            ok, frame = cap.read()
            if not ok or frame is None:
                print(f"Falha ao ler quadro. Reconectando em {backoff}s...")
                time.sleep(backoff)
                backoff = min(30, backoff * 2)
                cap.release()
                cap = open_capture(source, transporte=transport, is_webcam=is_webcam)
                continue

            backoff = 1
            frames_since_report += 1
            h, w = frame.shape[:2]

            if args.gravar > 0 and writer is None:
                ts = datetime.now().strftime("%Y%m%d_%H%M%S")
                clip_path = settings.clips_dir / f"clip_{ts}.mp4"
                fourcc = cv2.VideoWriter_fourcc(*"mp4v")
                writer = cv2.VideoWriter(str(clip_path), fourcc, 15.0, (w, h))
                record_end_at = now + args.gravar
                print(f"Gravando clipe por {args.gravar}s em: {clip_path}")

            if writer is not None:
                writer.write(frame)
                if record_end_at is not None and now >= record_end_at:
                    writer.release()
                    writer = None
                    print(f"Clipe salvo com sucesso: {clip_path}")
                    if args.duracao == 0:
                        break

            if now - last_report >= 5.0:
                fps = frames_since_report / (now - last_report)
                d_val = compute_color_diff(frame)
                mode_guess = "noite" if d_val < settings.ir_color_diff_max else "dia"
                print(f"[Stream] {w}x{h} | FPS={fps:.1f} | d={d_val:.2f} ({mode_guess})")
                last_report = now
                frames_since_report = 0

            if not args.no_gui:
                cv2.imshow("Fase 0 - Stream", frame)
                if cv2.waitKey(1) & 0xFF == ord("q"):
                    break
    finally:
        if writer is not None:
            writer.release()
        cap.release()
        if not args.no_gui:
            cv2.destroyAllWindows()

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
