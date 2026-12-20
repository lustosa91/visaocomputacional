"""Galeria em memória (dia e noite) com recarga por gallery_version (§5.3, §5.9 e §8.5)."""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from sqlalchemy import text
from sqlmodel import Session

from app.models.entities import bytes_to_embedding


@dataclass
class MatchResult:
    pessoa_id: int | None
    pessoa_nome: str | None
    score: float
    recognized: bool


@dataclass
class _ModeGallery:
    embeddings: np.ndarray  # (N, 512) float32
    person_ids: np.ndarray  # (N,) int64
    person_names: dict[int, str] = field(default_factory=dict)
    counts_by_person: dict[int, int] = field(default_factory=dict)


def _empty_mode_gallery() -> _ModeGallery:
    return _ModeGallery(
        embeddings=np.zeros((0, 512), dtype=np.float32),
        person_ids=np.zeros((0,), dtype=np.int64),
        person_names={},
        counts_by_person={},
    )


class FaceGallery:
    """Mantém galerias dia e noite em memória e recarrega quando gallery_version muda."""

    def __init__(self) -> None:
        self.version: int = -1
        self._dia: _ModeGallery = _empty_mode_gallery()
        self._noite: _ModeGallery = _empty_mode_gallery()

    def _load_mode(self, rows: list[tuple[int, str, bytes]]) -> _ModeGallery:
        if not rows:
            return _empty_mode_gallery()

        embs: list[np.ndarray] = []
        pids: list[int] = []
        names: dict[int, str] = {}
        counts: dict[int, int] = {}

        for pid, pname, blob in rows:
            emb = bytes_to_embedding(blob)
            embs.append(emb)
            pids.append(int(pid))
            names[int(pid)] = pname
            counts[int(pid)] = counts.get(int(pid), 0) + 1

        return _ModeGallery(
            embeddings=np.vstack(embs).astype(np.float32),
            person_ids=np.array(pids, dtype=np.int64),
            person_names=names,
            counts_by_person=counts,
        )

    def reload_from_db(self, session: Session, embedding_model: str) -> int:
        """Recarrega galerias dia e noite conforme consultas SQL da seção 8.5."""
        ver_row = session.execute(
            text("SELECT valor FROM configuracao WHERE chave = 'gallery_version'")
        ).first()
        current_version = int(ver_row[0]) if ver_row is not None else 0

        dia_rows = session.execute(
            text(
                """
                SELECT r.pessoa_id, p.nome, r.embedding AS emb
                FROM rosto r
                JOIN pessoa p ON p.id = r.pessoa_id
                WHERE r.status = 'rotulado'
                  AND p.ativo = 1
                  AND r.embedding_model = :modelo
                  AND r.modo = 'dia'
                """
            ),
            {"modelo": embedding_model},
        ).all()

        noite_rows = session.execute(
            text(
                """
                SELECT r.pessoa_id, p.nome, r.embedding_cinza AS emb
                FROM rosto r
                JOIN pessoa p ON p.id = r.pessoa_id
                WHERE r.status = 'rotulado'
                  AND p.ativo = 1
                  AND r.embedding_model = :modelo
                  AND r.modo = 'dia'
                  AND r.embedding_cinza IS NOT NULL
                UNION ALL
                SELECT r.pessoa_id, p.nome, r.embedding AS emb
                FROM rosto r
                JOIN pessoa p ON p.id = r.pessoa_id
                WHERE r.status = 'rotulado'
                  AND p.ativo = 1
                  AND r.embedding_model = :modelo
                  AND r.modo = 'noite'
                """
            ),
            {"modelo": embedding_model},
        ).all()

        self._dia = self._load_mode([(r[0], r[1], r[2]) for r in dia_rows])
        self._noite = self._load_mode([(r[0], r[1], r[2]) for r in noite_rows])
        self.version = current_version
        return current_version

    def check_and_reload(self, session: Session, embedding_model: str) -> bool:
        """Recarrega apenas se gallery_version no banco mudou. Retorna True se recarregou."""
        ver_row = session.execute(
            text("SELECT valor FROM configuracao WHERE chave = 'gallery_version'")
        ).first()
        db_version = int(ver_row[0]) if ver_row is not None else 0
        if db_version != self.version:
            self.reload_from_db(session, embedding_model)
            return True
        return False

    def match(self, embedding: np.ndarray, mode: str, threshold: float) -> MatchResult:
        """Compara embedding com a galeria do modo atual usando maior similaridade por pessoa."""
        gal = self._noite if mode == "noite" else self._dia
        if gal.embeddings.shape[0] == 0:
            return MatchResult(pessoa_id=None, pessoa_nome=None, score=0.0, recognized=False)

        emb = np.asarray(embedding, dtype=np.float32).reshape(-1)
        norm = float(np.linalg.norm(emb))
        if norm > 0.0:
            emb = emb / norm

        sims = gal.embeddings @ emb
        best_pid: int | None = None
        best_score = -1.0

        for pid in gal.counts_by_person:
            mask = gal.person_ids == pid
            person_max = float(np.max(sims[mask]))
            if person_max > best_score:
                best_score = person_max
                best_pid = pid

        if best_pid is not None and best_score >= threshold:
            return MatchResult(
                pessoa_id=best_pid,
                pessoa_nome=gal.person_names.get(best_pid),
                score=best_score,
                recognized=True,
            )

        return MatchResult(
            pessoa_id=None,
            pessoa_nome=None,
            score=max(0.0, best_score) if best_score > -1.0 else 0.0,
            recognized=False,
        )

    def has_minimum_gallery(self) -> bool:
        """True se existir pelo menos uma pessoa ativa com >= 3 rostos rotulados (§5.3)."""
        combined: dict[int, int] = {}
        for pid, cnt in self._dia.counts_by_person.items():
            combined[pid] = max(combined.get(pid, 0), cnt)
        for pid, cnt in self._noite.counts_by_person.items():
            combined[pid] = max(combined.get(pid, 0), cnt)
        return any(cnt >= 3 for cnt in combined.values())

    def total_faces(self, mode: str = "dia") -> int:
        gal = self._noite if mode == "noite" else self._dia
        return int(gal.embeddings.shape[0])
