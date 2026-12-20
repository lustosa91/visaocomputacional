"""Script CLI opcional para cadastrar câmera (Fase 1, §11)."""

from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

from sqlmodel import Session

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.config import get_settings  # noqa: E402
from app.db.session import get_engine, run_migrations  # noqa: E402
from app.models.schemas import CameraPayload  # noqa: E402
from app.services.cameras_service import create_camera  # noqa: E402


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Cadastra uma câmera no banco.")
    parser.add_argument("--nome", required=True, help="Nome da câmera (ex.: Portão)")
    parser.add_argument("--driver", default="yoosee", help="Driver (padrão: yoosee)")
    parser.add_argument("--host", default=None, help="IP ou hostname")
    parser.add_argument("--porta", type=int, default=None, help="Porta RTSP")
    parser.add_argument("--usuario", default=None, help="Usuário")
    parser.add_argument("--caminho", default=None, help="Caminho personalizado (ou arquivo/webcam)")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    settings = get_settings()
    settings.ensure_data_dirs()
    run_migrations(settings)
    engine = get_engine(settings)

    senha = getpass.getpass("Senha da câmera (Enter para vazio): ") if args.host else None
    payload = CameraPayload(
        nome=args.nome,
        driver=args.driver,
        host=args.host,
        porta_rtsp=args.porta,
        usuario=args.usuario,
        senha=senha or None,
        caminho_personalizado=args.caminho,
    )
    with Session(engine) as session:
        cam = create_camera(session, settings, payload, admin_id=None)
        print(f"Câmera cadastrada: id={cam.id}, nome={cam.nome}, driver={cam.driver}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
