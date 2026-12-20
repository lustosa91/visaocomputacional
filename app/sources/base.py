"""Interface base para fontes de fotos (§6)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Protocol


@dataclass
class SourceFile:
    id_externo: str
    nome_arquivo: str
    caminho_relativo: str
    md5_drive: str | None = None
    tamanho_bytes: int | None = None
    modificado_em: datetime | None = None
    local_path: Path | None = None
    mime_type: str | None = None


class PhotoSource(Protocol):
    tipo: str

    def list_files(self) -> list[SourceFile]:
        ...

    def materialize_file(self, item: SourceFile) -> Path:
        ...
