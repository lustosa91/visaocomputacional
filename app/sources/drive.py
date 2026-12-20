"""Integração opcional com Google Drive via conta de serviço (§6.1–6.3)."""

from __future__ import annotations

import json
import logging
import re
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from app.sources.base import SourceFile

logger = logging.getLogger(__name__)

DRIVE_SCOPE = ["https://www.googleapis.com/auth/drive.readonly"]
ACCEPTED_DRIVE_MIMES = {
    "image/jpeg",
    "image/png",
    "image/webp",
    "image/heic",
    "image/heif",
}
MIME_TO_EXT = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/heic": ".heic",
    "image/heif": ".heif",
}
FOLDER_MIME = "application/vnd.google-apps.folder"
SHORTCUT_MIME = "application/vnd.google-apps.shortcut"


class DriveNotConfiguredError(RuntimeError):
    """Arquivo de conta de serviço do Google Drive não encontrado."""


class DriveFolderNotFoundError(FileNotFoundError):
    """Pasta do Google Drive não encontrada ou não compartilhada com a conta de serviço."""


def extract_folder_id(url_or_id: str) -> str:
    """Extrai folder_id de URLs do Google Drive ou retorna o ID puro (§6.2)."""
    raw = (url_or_id or "").strip()
    if not raw:
        raise ValueError("Informe o link ou ID da pasta do Google Drive.")

    if "://" not in raw and "/" not in raw and "?" not in raw:
        if re.match(r"^[A-Za-z0-9_-]{10,}$", raw):
            return raw
        raise ValueError("ID de pasta do Google Drive inválido.")

    parsed = urlparse(raw)
    match = re.search(r"/folders/([A-Za-z0-9_-]+)", parsed.path)
    if match:
        return match.group(1)

    qs = parse_qs(parsed.query)
    if "id" in qs and qs["id"]:
        candidate = qs["id"][0].strip()
        if re.match(r"^[A-Za-z0-9_-]{10,}$", candidate):
            return candidate

    raise ValueError("Não foi possível extrair o folder_id do link informado.")


def get_service_account_info(sa_path: Path) -> dict[str, Any]:
    """Lê metadados públicos (e-mail) do JSON da conta de serviço sem expor chave privada."""
    if not sa_path.exists() or not sa_path.is_file():
        return {"configurada": False, "email": None}
    try:
        data = json.loads(sa_path.read_text(encoding="utf-8"))
        email = data.get("client_email")
        return {"configurada": bool(email), "email": email}
    except Exception:
        return {"configurada": False, "email": None}


def _execute_with_backoff(callable_req, max_retries: int = 5):
    from googleapiclient.errors import HttpError

    delay = 1.0
    for attempt in range(max_retries):
        try:
            return callable_req.execute()
        except HttpError as exc:
            status = getattr(exc.resp, "status", None)
            if status == 404:
                raise DriveFolderNotFoundError(
                    "Pasta não encontrada ou não compartilhada com a conta de serviço."
                ) from exc
            if status in (403, 429, 500, 502, 503, 504) and attempt < max_retries - 1:
                time.sleep(delay)
                delay = min(32.0, delay * 2.0)
                continue
            raise


class DrivePhotoSource:
    """Fonte de fotos do Google Drive com paginação, atalhos e download atômico (§6.2)."""

    tipo = "drive"

    def __init__(
        self,
        folder_id: str,
        sa_path: Path,
        cache_dir: Path,
        service: Any | None = None,
    ) -> None:
        self.folder_id = folder_id
        self.sa_path = sa_path
        self.cache_dir = cache_dir
        self._service = service

    def _get_service(self):
        if self._service is not None:
            return self._service
        if not self.sa_path.exists():
            raise DriveNotConfiguredError(
                f"Arquivo da conta de serviço não encontrado em {self.sa_path}."
            )
        from google.oauth2 import service_account
        from googleapiclient.discovery import build

        creds = service_account.Credentials.from_service_account_file(
            str(self.sa_path),
            scopes=DRIVE_SCOPE,
        )
        try:
            import httplib2
            from google_auth_httplib2 import AuthorizedHttp

            authed_http = AuthorizedHttp(creds, http=httplib2.Http(timeout=30))
            self._service = build("drive", "v3", http=authed_http, cache_discovery=False)
        except ImportError:
            self._service = build("drive", "v3", credentials=creds, cache_discovery=False)
        return self._service

    def validate_folder(self) -> dict[str, Any]:
        svc = self._get_service()
        meta = _execute_with_backoff(
            svc.files().get(
                fileId=self.folder_id,
                fields="id,name,mimeType,trashed",
                supportsAllDrives=True,
            )
        )
        if meta.get("trashed") or meta.get("mimeType") != FOLDER_MIME:
            raise ValueError("O ID informado não corresponde a uma pasta ativa no Google Drive.")
        return meta

    @staticmethod
    def list_shared_folders(sa_path: Path, service: Any | None = None) -> list[dict[str, str]]:
        if service is None:
            if not sa_path.exists():
                raise DriveNotConfiguredError(
                    f"Arquivo da conta de serviço não encontrado em {sa_path}."
                )
            from google.oauth2 import service_account
            from googleapiclient.discovery import build

            creds = service_account.Credentials.from_service_account_file(
                str(sa_path),
                scopes=DRIVE_SCOPE,
            )
            service = build("drive", "v3", credentials=creds, cache_discovery=False)

        folders: list[dict[str, str]] = []
        page_token: str | None = None
        while True:
            resp = _execute_with_backoff(
                service.files().list(
                    q=f"mimeType = '{FOLDER_MIME}' and sharedWithMe = true and trashed = false",
                    fields="nextPageToken, files(id, name, mimeType, shortcutDetails, trashed)",
                    supportsAllDrives=True,
                    includeItemsFromAllDrives=True,
                    pageToken=page_token,
                    pageSize=100,
                )
            )
            for f in resp.get("files", []):
                folders.append({"id": f["id"], "name": f["name"]})
            page_token = resp.get("nextPageToken")
            if not page_token:
                break
        return folders

    def _list_folder_children(self, svc, folder_id: str) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        page_token: str | None = None
        while True:
            resp = _execute_with_backoff(
                svc.files().list(
                    q=f"'{folder_id}' in parents and trashed = false",
                    fields=(
                        "nextPageToken, files(id, name, mimeType, md5Checksum, "
                        "modifiedTime, parents, shortcutDetails, trashed, size)"
                    ),
                    supportsAllDrives=True,
                    includeItemsFromAllDrives=True,
                    pageToken=page_token,
                    pageSize=200,
                )
            )
            items.extend(resp.get("files", []))
            page_token = resp.get("nextPageToken")
            if not page_token:
                break
        return items

    def list_files(self) -> list[SourceFile]:
        svc = self._get_service()
        visited_folders: set[str] = set()
        seen_file_ids: set[str] = set()
        queue: deque[tuple[str, str]] = deque([(self.folder_id, "")])
        results: list[SourceFile] = []

        while queue:
            current_id, rel_path = queue.popleft()
            if current_id in visited_folders:
                continue
            visited_folders.add(current_id)

            children = self._list_folder_children(svc, current_id)
            for item in children:
                if item.get("trashed"):
                    continue
                mime = item.get("mimeType", "")
                name = item.get("name", "")
                item_id = item.get("id", "")

                if mime == SHORTCUT_MIME:
                    sc = item.get("shortcutDetails") or {}
                    target_id = sc.get("targetId")
                    target_mime = sc.get("targetMimeType", "")
                    if not target_id:
                        continue
                    if target_mime == FOLDER_MIME:
                        if target_id not in visited_folders:
                            sub_rel = f"{rel_path}/{name}" if rel_path else name
                            queue.append((target_id, sub_rel))
                        continue
                    if target_mime in ACCEPTED_DRIVE_MIMES:
                        try:
                            target_meta = _execute_with_backoff(
                                svc.files().get(
                                    fileId=target_id,
                                    fields="id,name,mimeType,md5Checksum,modifiedTime,size,trashed",
                                    supportsAllDrives=True,
                                )
                            )
                        except DriveFolderNotFoundError:
                            continue
                        if target_meta.get("trashed"):
                            continue
                        item = target_meta
                        mime = item.get("mimeType", target_mime)
                        item_id = item.get("id", target_id)
                    else:
                        continue

                if mime == FOLDER_MIME:
                    if item_id not in visited_folders:
                        sub_rel = f"{rel_path}/{name}" if rel_path else name
                        queue.append((item_id, sub_rel))
                    continue

                if mime not in ACCEPTED_DRIVE_MIMES:
                    continue

                if item_id in seen_file_ids:
                    continue
                seen_file_ids.add(item_id)

                mod_dt: datetime | None = None
                if item.get("modifiedTime"):
                    mod_dt = datetime.fromisoformat(
                        item["modifiedTime"].replace("Z", "+00:00")
                    ).astimezone(timezone.utc)

                size_val = int(item["size"]) if item.get("size") is not None else None
                results.append(
                    SourceFile(
                        id_externo=item_id,
                        nome_arquivo=item.get("name", name),
                        caminho_relativo=rel_path,
                        md5_drive=item.get("md5Checksum"),
                        tamanho_bytes=size_val,
                        modificado_em=mod_dt,
                        mime_type=mime,
                    )
                )

        return results

    def materialize_file(self, item: SourceFile) -> Path:
        import re

        from googleapiclient.errors import HttpError
        from googleapiclient.http import MediaIoBaseDownload

        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", item.id_externo or ""):
            raise ValueError(f"ID externo de arquivo do Drive inválido: {item.id_externo!r}")

        svc = self._get_service()
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        allowed_exts = {".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif"}
        ext = Path(item.nome_arquivo).suffix.lower()
        if ext not in allowed_exts:
            ext = MIME_TO_EXT.get(item.mime_type or "", ".jpg")

        cache_root = self.cache_dir.resolve()
        target = (cache_root / f"{item.id_externo}{ext}").resolve()
        tmp_target = (cache_root / f".tmp_{item.id_externo}{ext}").resolve()
        if not target.is_relative_to(cache_root) or not tmp_target.is_relative_to(cache_root):
            raise ValueError("Caminho de cache fora do diretório permitido.")

        last_exc: Exception | None = None
        for attempt in range(3):
            try:
                request = svc.files().get_media(fileId=item.id_externo, supportsAllDrives=True)
                with tmp_target.open("wb") as fh:
                    downloader = MediaIoBaseDownload(fh, request)
                    done = False
                    while not done:
                        _, done = downloader.next_chunk()
                tmp_target.replace(target)
                return target
            except HttpError as exc:
                tmp_target.unlink(missing_ok=True)
                status = getattr(getattr(exc, "resp", None), "status", None)
                last_exc = exc
                if status in (429, 500, 502, 503, 504) and attempt < 2:
                    time.sleep(1.0 * (attempt + 1))
                    continue
                raise
            except OSError as exc:
                tmp_target.unlink(missing_ok=True)
                last_exc = exc
                if attempt < 2:
                    time.sleep(1.0 * (attempt + 1))
                    continue
                raise
            except Exception:
                tmp_target.unlink(missing_ok=True)
                raise
        assert last_exc is not None
        raise last_exc
