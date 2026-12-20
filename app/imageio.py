"""Leitura/gravação segura de imagens em caminhos não ASCII e pré-processamento IR."""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps
from pillow_heif import register_heif_opener

register_heif_opener()


def read_image(path: str | Path) -> np.ndarray:
    """Lê imagem (incluindo HEIC e caminhos com acento) e retorna array BGR."""
    img = Image.open(path)
    img = ImageOps.exif_transpose(img).convert("RGB")
    return cv2.cvtColor(np.asarray(img), cv2.COLOR_RGB2BGR)


def write_image(path: str | Path, bgr: np.ndarray, quality: int = 90) -> None:
    """Grava imagem BGR em JPEG sem usar cv2.imwrite (compatível com caminhos não ASCII)."""
    ok, buf = cv2.imencode(".jpg", bgr, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        raise IOError(f"Falha ao codificar JPEG: {path}")
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    buf.tofile(str(target))


def encode_jpeg(bgr: np.ndarray, quality: int = 85) -> bytes:
    """Codifica um quadro BGR em bytes JPEG."""
    ok, buf = cv2.imencode(".jpg", bgr, [cv2.IMWRITE_JPEG_QUALITY, quality])
    if not ok:
        raise IOError("Falha ao codificar quadro JPEG")
    return buf.tobytes()


def compute_color_diff(bgr: np.ndarray) -> float:
    """Calcula d = mean(|B - G|) + mean(|G - R|) reduzindo para 160 px de largura (§5.9)."""
    if bgr.ndim == 2:
        return 0.0
    if bgr.ndim == 3 and bgr.shape[2] == 4:
        bgr = bgr[:, :, :3]
    h, w = bgr.shape[:2]
    if w > 160 and w > 0:
        new_h = max(1, int(round(h * (160.0 / w))))
        small = cv2.resize(bgr, (160, new_h), interpolation=cv2.INTER_AREA)
    else:
        small = bgr
    b, g, r = cv2.split(small.astype(np.int16))
    return float(np.mean(np.abs(b - g)) + np.mean(np.abs(g - r)))


def apply_night_clahe(bgr: np.ndarray, use_clahe: bool = True) -> np.ndarray:
    """Converte imagem para cinza, aplica CLAHE (se ativo) e replica para 3 canais BGR."""
    if bgr.ndim == 2:
        gray = bgr.copy()
    elif bgr.ndim == 3 and bgr.shape[2] == 4:
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGRA2GRAY)
    else:
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    if use_clahe:
        clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
        gray = clahe.apply(gray)
    return cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)


def crop_with_margin(bgr: np.ndarray, bbox: list[float] | tuple[float, ...], margin: float = 0.20) -> np.ndarray:
    """Recorta bbox com margem percentual (padrão 20%) respeitando os limites da imagem."""
    h, w = bgr.shape[:2]
    x1, y1, x2, y2 = [float(v) for v in bbox]
    bw = max(1.0, x2 - x1)
    bh = max(1.0, y2 - y1)
    pad_x = bw * margin
    pad_y = bh * margin
    ix1 = max(0, int(round(x1 - pad_x)))
    iy1 = max(0, int(round(y1 - pad_y)))
    ix2 = min(w, int(round(x2 + pad_x)))
    iy2 = min(h, int(round(y2 + pad_y)))
    if ix2 <= ix1 or iy2 <= iy1:
        return bgr.copy()
    return bgr[iy1:iy2, ix1:ix2].copy()
