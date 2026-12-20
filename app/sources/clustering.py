"""Agrupamento DBSCAN e geração de sugestões pela galeria (§6.5)."""

from __future__ import annotations

import logging

import numpy as np
from sklearn.cluster import DBSCAN
from sqlmodel import Session, select

from app.config import Settings
from app.models.entities import Rosto, bytes_to_embedding
from app.services.config_service import get_effective_config
from app.vision.gallery import FaceGallery

logger = logging.getLogger(__name__)


def run_clustering_and_suggestions(session: Session, settings: Settings) -> dict[str, int]:
    """Agrupa rostos pendentes/baixa_qualidade com DBSCAN e sugere pessoas via galeria."""
    pending_faces = session.exec(
        select(Rosto).where(
            Rosto.status.in_(["pendente", "baixa_qualidade"]),
            Rosto.embedding_model == settings.face_model,
        )
    ).all()

    if not pending_faces:
        return {"total": 0, "clusters": 0, "sugestoes_galeria": 0}

    embeddings = np.vstack([bytes_to_embedding(r.embedding) for r in pending_faces]).astype(np.float32)

    if len(pending_faces) >= 2:
        labels = DBSCAN(
            eps=settings.dbscan_eps,
            min_samples=2,
            metric="cosine",
        ).fit_predict(embeddings)
    else:
        labels = np.array([-1], dtype=np.int64)

    gallery = FaceGallery()
    gallery.reload_from_db(session, settings.face_model)
    dyn_cfg = get_effective_config(session, settings)
    thr_dia = float(dyn_cfg["recognition_threshold"])
    thr_noite = float(dyn_cfg["recognition_threshold_night"])

    cluster_ids: set[int] = set()
    suggestions_count = 0

    for face, raw_label, emb in zip(pending_faces, labels, embeddings):
        cid = int(raw_label)
        face.cluster_id = None if cid == -1 else cid
        if cid != -1:
            cluster_ids.add(cid)

        thr = thr_noite if face.modo == "noite" else thr_dia
        match = gallery.match(emb, mode=face.modo, threshold=thr)
        if match.recognized and match.pessoa_id is not None:
            # Sugestão pela galeria tem prioridade sobre pasta/envio (§6.5)
            face.pessoa_sugerida_id = match.pessoa_id
            face.score_sugestao = float(match.score)
            face.origem_sugestao = "galeria"
            suggestions_count += 1
        elif face.origem_sugestao == "galeria":
            # Limpa sugestão antiga de galeria se não bater mais
            face.pessoa_sugerida_id = None
            face.score_sugestao = None
            face.origem_sugestao = None

        session.add(face)

    session.commit()
    logger.info(
        "Clustering concluído: %d rostos, %d grupos, %d sugestões pela galeria",
        len(pending_faces),
        len(cluster_ids),
        suggestions_count,
    )
    return {
        "total": len(pending_faces),
        "clusters": len(cluster_ids),
        "sugestoes_galeria": suggestions_count,
    }
