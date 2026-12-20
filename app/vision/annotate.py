"""Desenho de elipses, rótulos (com acentuação via Pillow) e modo nos quadros de vídeo/snapshot."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from app.vision.tracker import FrameAnnotation

VERDE_BGR = (46, 204, 113)
VERMELHO_BGR = (59, 68, 231)

_FONT_CANDIDATES = (
    r"C:\Windows\Fonts\segoeui.ttf",
    r"C:\Windows\Fonts\arial.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
)


def _bgr_to_rgb(cor: tuple[int, int, int]) -> tuple[int, int, int]:
    return (cor[2], cor[1], cor[0])


@lru_cache(maxsize=32)
def _get_font(px_size: int) -> ImageFont.ImageFont | ImageFont.FreeTypeFont:
    for cand in _FONT_CANDIDATES:
        if Path(cand).exists():
            try:
                return ImageFont.truetype(cand, size=max(12, px_size))
            except OSError:
                continue
    return ImageFont.load_default()


def _escala(largura: int) -> float:
    """Fator de tamanho relativo a um quadro de 1000 px: o desenho fica legível em qualquer resolução."""
    return max(0.6, largura / 1000.0)


def _etiqueta_pil(
    draw: ImageDraw.ImageDraw,
    w: int,
    h: int,
    texto: str,
    cx: int,
    topo: int,
    base: int,
    cor_rgb: tuple[int, int, int],
    s: float,
) -> None:
    font = _get_font(int(round(24 * s)))
    bx1, by1, bx2, by2 = draw.textbbox((0, 0), texto, font=font)
    tw, th = max(1, bx2 - bx1), max(1, by2 - by1)
    pad = max(4, int(round(6 * s)))
    caixa_w = tw + 2 * pad
    caixa_h = th + 2 * pad
    margem = max(4, int(round(6 * s)))

    x1 = int(min(max(0, cx - caixa_w // 2), max(0, w - caixa_w)))
    y2 = topo - margem
    if y2 - caixa_h < 0:
        y1 = min(h - caixa_h, base + margem)
        y2 = y1 + caixa_h
    else:
        y1 = y2 - caixa_h
    draw.rectangle([x1, y1, x1 + caixa_w, y2], fill=cor_rgb)
    draw.text((x1 + pad - bx1, y1 + pad - by1), texto, font=font, fill=(255, 255, 255))


def draw_annotations(
    bgr: np.ndarray,
    annotations: list[FrameAnnotation],
    mode: str = "dia",
) -> np.ndarray:
    """Desenha elipses em volta dos rostos e rótulos com suporte completo a acentos."""
    out = bgr.copy()
    h, w = out.shape[:2]
    s = _escala(w)
    linha = max(3, int(round(4 * s)))

    label_items: list[tuple[str, int, int, int, tuple[int, int, int]]] = []
    for ann in annotations:
        x1, y1, x2, y2 = [float(v) for v in ann.bbox]
        cor_bgr = VERDE_BGR if ann.recognized else VERMELHO_BGR
        cx = int(round((x1 + x2) / 2))
        cy = int(round((y1 + y2) / 2))
        ax = max(1, int(round((x2 - x1) / 2 * 1.10)))
        ay = max(1, int(round((y2 - y1) / 2 * 1.25)))
        cv2.ellipse(out, (cx, cy), (ax, ay), 0, 0, 360, cor_bgr, linha, cv2.LINE_AA)

        texto = f"{ann.label} ({ann.score:.2f})" if ann.score > 0 else ann.label
        label_items.append((texto, cx, cy - ay, cy + ay, _bgr_to_rgb(cor_bgr)))

    pil_img = Image.fromarray(cv2.cvtColor(out, cv2.COLOR_BGR2RGB))
    draw = ImageDraw.Draw(pil_img)

    for texto, cx, topo, base, cor_rgb in label_items:
        _etiqueta_pil(draw, w, h, texto, cx, topo, base, cor_rgb, s)

    badge = "NOITE (IR)" if mode == "noite" else "DIA"
    badge_color_rgb = _bgr_to_rgb((120, 80, 40) if mode == "noite" else (180, 130, 30))
    badge_font = _get_font(int(round(20 * s)))
    bx1, by1, bx2, by2 = draw.textbbox((0, 0), badge, font=badge_font)
    tw, th = max(1, bx2 - bx1), max(1, by2 - by1)
    pad = max(4, int(round(8 * s)))
    m = max(6, int(round(10 * s)))
    draw.rectangle([m, m, m + tw + 2 * pad, m + th + 2 * pad], fill=badge_color_rgb)
    draw.text((m + pad - bx1, m + pad - by1), badge, font=badge_font, fill=(255, 255, 255))

    return cv2.cvtColor(np.asarray(pil_img), cv2.COLOR_RGB2BGR)
