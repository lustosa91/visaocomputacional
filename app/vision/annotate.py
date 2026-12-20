"""Desenho de bboxes, rótulos e modo nos quadros de vídeo/snapshot."""

from __future__ import annotations

import cv2
import numpy as np

from app.vision.tracker import FrameAnnotation


def draw_annotations(
    bgr: np.ndarray,
    annotations: list[FrameAnnotation],
    mode: str = "dia",
) -> np.ndarray:
    """Desenha caixas e rótulos sobre uma cópia do quadro BGR."""
    out = bgr.copy()
    h, w = out.shape[:2]

    for ann in annotations:
        x1, y1, x2, y2 = [int(round(v)) for v in ann.bbox]
        x1 = max(0, min(w - 1, x1))
        y1 = max(0, min(h - 1, y1))
        x2 = max(0, min(w - 1, x2))
        y2 = max(0, min(h - 1, y2))

        color = (46, 204, 113) if ann.recognized else (59, 68, 231)  # verde / vermelho (BGR)
        cv2.rectangle(out, (x1, y1), (x2, y2), color, 2)

        text = f"{ann.label} ({ann.score:.2f})" if ann.score > 0 else ann.label
        (tw, th), baseline = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, 0.55, 2)
        ty1 = max(0, y1 - th - baseline - 6)
        cv2.rectangle(out, (x1, ty1), (min(w - 1, x1 + tw + 8), y1), color, -1)
        cv2.putText(
            out,
            text,
            (x1 + 4, max(th + 2, y1 - baseline - 2)),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.55,
            (255, 255, 255),
            2,
            cv2.LINE_AA,
        )

    badge = "NOITE (IR)" if mode == "noite" else "DIA"
    badge_color = (120, 80, 40) if mode == "noite" else (180, 130, 30)
    cv2.rectangle(out, (8, 8), (118, 34), badge_color, -1)
    cv2.putText(
        out,
        badge,
        (14, 26),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.55,
        (255, 255, 255),
        2,
        cv2.LINE_AA,
    )
    return out
