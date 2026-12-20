"""Fonte de fotos local e navegador de pastas seguro (§6.6)."""

from __future__ import annotations

import os
import stat
from datetime import datetime, timezone
from pathlib import Path

from app.sources.base import SourceFile

ALLOWED_IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif"}
IGNORED_FILENAMES = {"thumbs.db", "desktop.ini"}


class LocalPathForbiddenError(PermissionError):
    """Caminho fora das raízes permitidas em LOCAL_PHOTO_ROOTS."""


class LocalPathNotFoundError(FileNotFoundError):
    """Pasta local inexistente ou inacessível."""


def validate_local_path(path_str: str, allowed_roots: list[Path]) -> Path:
    """Valida que path_str resolve para uma pasta legível dentro de allowed_roots (§6.6)."""
    if not allowed_roots:
        raise LocalPathForbiddenError("Nenhuma raiz local permitida configurada em LOCAL_PHOTO_ROOTS.")

    try:
        resolved = Path(path_str).expanduser().resolve()
    except OSError as exc:
        raise LocalPathNotFoundError(f"Caminho inválido: {path_str}") from exc

    is_inside = False
    for root in allowed_roots:
        resolved_root = root.resolve()
        try:
            resolved.relative_to(resolved_root)
            is_inside = True
            break
        except ValueError:
            continue

    if not is_inside:
        raise LocalPathForbiddenError(
            "Acesso negado: a pasta está fora das raízes permitidas em LOCAL_PHOTO_ROOTS."
        )

    if not resolved.exists() or not resolved.is_dir():
        raise LocalPathNotFoundError(f"Pasta não encontrada: {resolved}")

    return resolved


def list_subfolders(path_str: str | None, allowed_roots: list[Path]) -> dict:
    """Lista raízes permitidas ou subpastas de um caminho validado (§10.2)."""
    if not path_str or not path_str.strip():
        items = []
        for root in allowed_roots:
            resolved = root.resolve()
            items.append(
                {
                    "nome": resolved.name or str(resolved),
                    "caminho": str(resolved),
                    "existe": resolved.exists() and resolved.is_dir(),
                }
            )
        return {"atual": None, "pai": None, "pastas": items}

    current = validate_local_path(path_str, allowed_roots)
    parent: str | None = None
    for root in allowed_roots:
        resolved_root = root.resolve()
        if current != resolved_root:
            try:
                current.parent.relative_to(resolved_root)
                parent = str(current.parent)
                break
            except ValueError:
                continue

    subfolders: list[dict] = []
    try:
        with os.scandir(current) as it:
            for entry in it:
                if entry.name.startswith(".") or entry.name.startswith("~$"):
                    continue
                if entry.is_dir(follow_symlinks=False):
                    subfolders.append({"nome": entry.name, "caminho": str(Path(entry.path).resolve())})
    except OSError as exc:
        raise LocalPathNotFoundError(f"Não foi possível ler a pasta: {current}") from exc

    subfolders.sort(key=lambda item: item["nome"].lower())
    return {"atual": str(current), "pai": parent, "pastas": subfolders}


def _is_hidden_windows(entry: os.DirEntry[str]) -> bool:
    try:
        st = entry.stat(follow_symlinks=False)
        attrs = getattr(st, "st_file_attributes", 0)
        return bool(attrs & getattr(stat, "FILE_ATTRIBUTE_HIDDEN", 0x2))
    except OSError:
        return False


class LocalPhotoSource:
    """Varredura recursiva somente leitura de uma pasta local (§6.6)."""

    tipo = "local"

    def __init__(self, root_path: str | Path) -> None:
        self.root = Path(root_path).resolve()

    def list_files(self) -> list[SourceFile]:
        if not self.root.exists() or not self.root.is_dir():
            raise LocalPathNotFoundError(f"Pasta local inacessível: {self.root}")

        results: list[SourceFile] = []
        queue: list[Path] = [self.root]

        while queue:
            current = queue.pop(0)
            with os.scandir(current) as entries:
                for entry in entries:
                    name = entry.name
                    if name.startswith(".") or name.startswith("~$"):
                        continue
                    if name.lower() in IGNORED_FILENAMES:
                        continue
                    if _is_hidden_windows(entry):
                        continue

                    entry_path = Path(entry.path)
                    if entry.is_dir(follow_symlinks=False):
                        queue.append(entry_path)
                    elif entry.is_file(follow_symlinks=False):
                        if entry_path.suffix.lower() not in ALLOWED_IMAGE_EXTENSIONS:
                            continue
                        st = entry.stat(follow_symlinks=False)
                        rel_posix = entry_path.relative_to(self.root).as_posix()
                        rel_parent = entry_path.parent.relative_to(self.root).as_posix()
                        if rel_parent == ".":
                            rel_parent = ""
                        mtime_utc = datetime.fromtimestamp(st.st_mtime, tz=timezone.utc)
                        results.append(
                            SourceFile(
                                id_externo=rel_posix,
                                nome_arquivo=name,
                                caminho_relativo=rel_parent,
                                tamanho_bytes=int(st.st_size),
                                modificado_em=mtime_utc,
                                local_path=entry_path,
                            )
                        )

        results.sort(key=lambda f: f.id_externo)
        return results

    def materialize_file(self, item: SourceFile) -> Path:
        if item.local_path is None:
            raise FileNotFoundError(f"Caminho local ausente para {item.id_externo}")
        return item.local_path
