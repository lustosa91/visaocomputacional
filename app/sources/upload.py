"""Recebimento, validação e gravação de fotos enviadas pelo navegador (§6.7)."""

from __future__ import annotations

import hashlib
import io
import uuid
from dataclasses import dataclass
from pathlib import Path

from PIL import Image
from pillow_heif import register_heif_opener
from sqlmodel import Session, select

from app.config import Settings
from app.models.entities import Foto
from app.timeutil import local_date_parts, utc_now

register_heif_opener()
Image.MAX_IMAGE_PIXELS = 40_000_000

FORMAT_TO_EXT = {
    "JPEG": ".jpg",
    "PNG": ".png",
    "WEBP": ".webp",
    "HEIF": ".heic",
    "HEIC": ".heic",
}


@dataclass
class UploadItemResult:
    nome: str
    motivo: str | None = None
    caminho: Path | None = None


def process_uploaded_bytes(
    files_payload: list[tuple[str, bytes]],
    settings: Settings,
    session: Session,
    *,
    min_accepted: int = 1,
) -> dict:
    """Valida limites, formato via Pillow e duplicidade por sha256; grava UUID em uploads/AAAA/MM/."""
    if len(files_payload) > settings.upload_max_files:
        raise ValueError(
            f"Máximo de {settings.upload_max_files} arquivos por envio (recebidos {len(files_payload)})."
        )

    max_bytes = settings.upload_max_mb * 1024 * 1024
    accepted_paths: list[Path] = []
    accepted_names: list[str] = []
    duplicates: list[str] = []
    rejected: list[dict[str, str]] = []
    pending: list[tuple[str, Path, bytes]] = []
    candidates: list[tuple[str, str, bytes, str]] = []
    batch_hashes: set[str] = set()

    yyyy, mm, _ = local_date_parts(utc_now(), settings.timezone)
    dest_dir = settings.uploads_dir / yyyy / mm
    dest_dir.mkdir(parents=True, exist_ok=True)

    for orig_name, raw_bytes in files_payload:
        if not raw_bytes:
            rejected.append({"arquivo": orig_name, "motivo": "Arquivo vazio."})
            continue
        if len(raw_bytes) > max_bytes:
            rejected.append(
                {
                    "arquivo": orig_name,
                    "motivo": f"Excede o limite de {settings.upload_max_mb} MB.",
                }
            )
            continue

        try:
            with Image.open(io.BytesIO(raw_bytes)) as img:
                img_format = (img.format or "").upper()
                w, h = img.size
                if w <= 0 or h <= 0 or (w * h) > 40_000_000:
                    raise ValueError("Dimensões de imagem fora do limite permitido.")
                img.verify()
        except Exception:
            rejected.append({"arquivo": orig_name, "motivo": "Arquivo não é uma imagem válida."})
            continue

        ext = FORMAT_TO_EXT.get(img_format)
        if not ext:
            rejected.append({"arquivo": orig_name, "motivo": f"Formato não suportado ({img_format})."})
            continue

        digest = hashlib.sha256(raw_bytes).hexdigest()
        if digest in batch_hashes:
            duplicates.append(orig_name)
            continue
        batch_hashes.add(digest)
        candidates.append((orig_name, ext, raw_bytes, digest))

    existing_hashes: set[str] = set()
    if batch_hashes:
        existing_hashes = set(
            session.exec(
                select(Foto.sha256).where(
                    Foto.sha256.in_(batch_hashes),
                    Foto.status != "removida",
                )
            ).all()
        )

    for orig_name, ext, raw_bytes, digest in candidates:
        if digest in existing_hashes:
            duplicates.append(orig_name)
            continue
        target_path = dest_dir / f"{uuid.uuid4()}{ext}"
        pending.append((orig_name, target_path, raw_bytes))

    if len(pending) >= min_accepted:
        for orig_name, target_path, raw_bytes in pending:
            target_path.write_bytes(raw_bytes)
            accepted_paths.append(target_path)
            accepted_names.append(orig_name)

    return {
        "accepted_paths": accepted_paths,
        "accepted_names": accepted_names,
        "duplicates": duplicates,
        "rejected": rejected,
        "valid_names": [name for name, _, _ in pending],
    }
