"""Fase 1 — Gera folhas de contato (até 40 rostos por cluster) em DATA_DIR/review/ (§15)."""

from __future__ import annotations

import math
import sys
from collections import defaultdict
from pathlib import Path

import cv2
import numpy as np
from sqlmodel import Session, select

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.config import get_settings  # noqa: E402
from app.db.session import get_engine, run_migrations  # noqa: E402
from app.imageio import read_image, write_image  # noqa: E402
from app.models.entities import Rosto  # noqa: E402


def main() -> int:
    settings = get_settings()
    settings.ensure_data_dirs()
    run_migrations(settings)
    engine = get_engine(settings)

    with Session(engine) as session:
        rostos = session.exec(
            select(Rosto).where(Rosto.status.in_(["pendente", "baixa_qualidade"]))
        ).all()

    if not rostos:
        print("Nenhum rosto pendente encontrado.")
        return 0

    grouped: dict[int | None, list[Rosto]] = defaultdict(list)
    for r in rostos:
        grouped[r.cluster_id].append(r)

    thumb_size = 112
    cols = 8
    generated = 0

    for cid, items in sorted(
        grouped.items(),
        key=lambda kv: (kv[0] is None, -len(kv[1])),
    ):
        subset = items[:40]
        rows = math.ceil(len(subset) / cols)
        canvas = np.full((rows * thumb_size, cols * thumb_size, 3), 30, dtype=np.uint8)

        for idx, r in enumerate(subset):
            row_i = idx // cols
            col_i = idx % cols
            y0 = row_i * thumb_size
            x0 = col_i * thumb_size
            try:
                img = read_image(r.recorte_path)
                tile = cv2.resize(img, (thumb_size, thumb_size), interpolation=cv2.INTER_AREA)
            except Exception:
                tile = np.full((thumb_size, thumb_size, 3), 60, dtype=np.uint8)

            cv2.putText(
                tile,
                f"#{r.id}",
                (4, 18),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.5,
                (0, 255, 255),
                1,
                cv2.LINE_AA,
            )
            canvas[y0 : y0 + thumb_size, x0 : x0 + thumb_size] = tile

        name = f"cluster_{cid}.jpg" if cid is not None else "cluster_sem_grupo.jpg"
        out_path = settings.review_dir / name
        write_image(out_path, canvas, quality=90)
        generated += 1
        print(f"Gerado: {out_path} ({len(subset)}/{len(items)} rostos)")

    print(f"Total de folhas de contato geradas: {generated}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
