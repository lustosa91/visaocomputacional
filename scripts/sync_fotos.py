"""Fase 1 — Sincroniza fotos de uma pasta local ou do Google Drive via CLI (§15)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from sqlmodel import Session, select

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.config import get_settings  # noqa: E402
from app.db.session import get_engine, run_migrations  # noqa: E402
from app.logging_config import setup_logging  # noqa: E402
from app.models.entities import FonteFotos  # noqa: E402
from app.sources.drive import DrivePhotoSource, extract_folder_id  # noqa: E402
from app.sources.local import validate_local_path  # noqa: E402
from app.sources.sync import PhotoSyncService  # noqa: E402


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Sincroniza fotos de uma fonte local ou Drive.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--local", type=str, help="Caminho da pasta local dentro de LOCAL_PHOTO_ROOTS")
    group.add_argument("--drive", type=str, help="URL ou ID da pasta do Google Drive")
    parser.add_argument("--nome", type=str, default=None, help="Nome amigável da fonte")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    settings = get_settings()
    settings.ensure_data_dirs()
    setup_logging(settings.logs_dir, settings.log_level)
    run_migrations(settings)
    engine = get_engine(settings)

    with Session(engine) as session:
        if args.local:
            resolved = validate_local_path(args.local, settings.allowed_local_roots)
            fonte = session.exec(
                select(FonteFotos).where(FonteFotos.caminho_local == str(resolved))
            ).first()
            if fonte is None:
                fonte = FonteFotos(
                    tipo="local",
                    nome=args.nome or resolved.name or str(resolved),
                    caminho_local=str(resolved),
                    ativo=True,
                )
                session.add(fonte)
                session.commit()
                session.refresh(fonte)
        else:
            folder_id = extract_folder_id(args.drive)
            fonte = session.exec(
                select(FonteFotos).where(FonteFotos.folder_id == folder_id)
            ).first()
            if fonte is None:
                src = DrivePhotoSource(
                    folder_id=folder_id,
                    sa_path=settings.gdrive_service_account_file,
                    cache_dir=settings.drive_cache_dir,
                )
                meta = src.validate_folder()
                fonte = FonteFotos(
                    tipo="drive",
                    nome=args.nome or meta.get("name") or folder_id,
                    folder_id=folder_id,
                    ativo=True,
                )
                session.add(fonte)
                session.commit()
                session.refresh(fonte)

        fonte_id = fonte.id

    sync_service = PhotoSyncService(settings=settings, engine=engine)
    result = sync_service.run_sync(fonte_id=fonte_id, disparo="manual")
    print(
        f"Sync #{result.id} concluída (status={result.status}): "
        f"total={result.fotos_total}, novas={result.fotos_novas}, "
        f"alteradas={result.fotos_alteradas}, removidas={result.fotos_removidas}, "
        f"rostos_novos={result.rostos_novos}, erros={result.erros}"
    )
    return 0 if result.status == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
