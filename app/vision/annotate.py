"""Desenho de elipses, rótulos e modo nos quadros de vídeo/snapshot."""

from __future__ import annotations

import cv2
import numpy as np

from app.vision.tracker import FrameAnnotation

FONTE = cv2.FONT_HERSHEY_SIMPLEX
VERDE = (46, 204, 113)  # BGR
VERMELHO = (59, 68, 231)
BRANCO = (255, 255, 255)


def _escala(largura: int) -> float:
    """Fator de tamanho relativo a um quadro de 1000 px: o desenho fica legível em qualquer resolução
    (o quadro costuma ser reduzido para exibição, o que encolhia textos de tamanho fixo)."""
    return max(0.6, largura / 1000.0)


def _etiqueta(
    out: np.ndarray,
    texto: str,
    cx: int,
    topo: int,
    base: int,
    cor: tuple[int, int, int],
    s: float,
) -> None:
    """Etiqueta preenchida centrada em cx, acima de `topo` (ou abaixo de `base` se não couber)."""
    h, w = out.shape[:2]
    fonte_escala = 0.9 * s
    espessura = max(2, int(round(2 * s)))
    (tw, th), baseline = cv2.getTextSize(texto, FONTE, fonte_escala, espessura)
    pad = max(4, int(round(6 * s)))
    caixa_w = tw + 2 * pad
    caixa_h = th + baseline + 2 * pad
    margem = max(4, int(round(6 * s)))

    x1 = int(min(max(0, cx - caixa_w // 2), max(0, w - caixa_w)))
    y2 = topo - margem
    if y2 - caixa_h < 0:  # sem espaço acima: abaixo da elipse
        y1 = min(h - caixa_h, base + margem)
        y2 = y1 + caixa_h
    else:
        y1 = y2 - caixa_h
    cv2.rectangle(out, (x1, y1), (x1 + caixa_w, y2), cor, -1)
    cv2.putText(out, texto, (x1 + pad, y2 - pad - baseline), FONTE, fonte_escala, BRANCO, espessura, cv2.LINE_AA)


def draw_annotations(
    bgr: np.ndarray,
    annotations: list[FrameAnnotation],
    mode: str = "dia",
) -> np.ndarray:
    """Desenha elipses em volta dos rostos e rótulos sobre uma cópia do quadro BGR."""
    out = bgr.copy()
    w = out.shape[1]
    s = _escala(w)
    linha = max(3, int(round(4 * s)))

    for ann in annotations:
        x1, y1, x2, y2 = [float(v) for v in ann.bbox]
        cor = VERDE if ann.recognized else VERMELHO
        cx = int(round((x1 + x2) / 2))
        cy = int(round((y1 + y2) / 2))
        # O bbox do detector corta testa e queixo: elipse um pouco maior e mais alta que ele.
        ax = max(1, int(round((x2 - x1) / 2 * 1.10)))
        ay = max(1, int(round((y2 - y1) / 2 * 1.25)))
        cv2.ellipse(out, (cx, cy), (ax, ay), 0, 0, 360, cor, linha, cv2.LINE_AA)

        texto = f"{ann.label} ({ann.score:.2f})" if ann.score > 0 else ann.label
        _etiqueta(out, texto, cx, cy - ay, cy + ay, cor, s)

    badge = "NOITE (IR)" if mode == "noite" else "DIA"
    badge_color = (120, 80, 40) if mode == "noite" else (180, 130, 30)
    fonte_escala = 0.8 * s
    espessura = max(2, int(round(2 * s)))
    (tw, th), baseline = cv2.getTextSize(badge, FONTE, fonte_escala, espessura)
    pad = max(4, int(round(8 * s)))
    m = max(6, int(round(10 * s)))
    cv2.rectangle(out, (m, m), (m + tw + 2 * pad, m + th + baseline + 2 * pad), badge_color, -1)
    cv2.putText(out, badge, (m + pad, m + pad + th), FONTE, fonte_escala, BRANCO, espessura, cv2.LINE_AA)
    return out
