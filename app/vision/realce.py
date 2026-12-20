"""Realce do recorte do rosto para o alerta: amplia, dá nitidez e corrige contraste se apagado.

Só operações clássicas de imagem (sem IA generativa): nada é inventado no rosto, os traços que
aparecem são os que a câmera captou. O arquivo original do evento não é alterado.
"""

from __future__ import annotations

import logging
from pathlib import Path

import cv2
import numpy as np

from app.imageio import encode_jpeg, read_image

logger = logging.getLogger(__name__)

LADO_MAIOR_ALVO = 720  # px: tamanho bom para ver no celular
AMPLIACAO_MAX = 4.0  # acima disso a ampliação só mostra borrão maior
NITIDEZ = 0.2
CONTRASTE_MINIMO = 40.0  # desvio da luminância abaixo do qual a imagem é considerada apagada


def realcar_rosto(bgr: np.ndarray) -> np.ndarray:
    """Devolve uma cópia realçada do recorte BGR."""
    if bgr is None or bgr.size == 0:
        raise ValueError("Recorte vazio")
    img = bgr
    # 1) Ruído leve sai antes de ampliar (na imagem pequena é rápido e não vira "granulado grande").
    # Leve: mais forte apaga textura de olhos/boca e o rosto fica com cara de pintura.
    img = cv2.fastNlMeansDenoisingColored(img, None, 2, 2, 7, 21)

    # 2) Amplia (Lanczos) até o lado maior chegar ao alvo, no máximo 4x. Nunca reduz.
    h, w = img.shape[:2]
    escala = min(AMPLIACAO_MAX, LADO_MAIOR_ALVO / max(h, w))
    if escala > 1.0:
        img = cv2.resize(
            img, (round(w * escala), round(h * escala)), interpolation=cv2.INTER_LANCZOS4
        )

    # 3) Contraste local só na luminância e só em imagem apagada (escura/lavada). Os recortes da
    # câmera de dia já vêm com contraste alto (desvio ~55-67): reforçar estoura a foto.
    lab = cv2.cvtColor(img, cv2.COLOR_BGR2LAB)
    lum, a, b = cv2.split(lab)
    if float(lum.std()) < CONTRASTE_MINIMO:
        lum = cv2.createCLAHE(clipLimit=1.0, tileGridSize=(4, 4)).apply(lum)
        img = cv2.cvtColor(cv2.merge((lum, a, b)), cv2.COLOR_LAB2BGR)

    # 4) Nitidez suave (unsharp mask). Mais que isso realça os blocos do JPEG da câmera e cria
    # contornos escuros em volta dos traços.
    sigma = 1.5 * max(1.0, max(img.shape[:2]) / 360)
    borrada = cv2.GaussianBlur(img, (0, 0), sigma)
    return cv2.addWeighted(img, 1 + NITIDEZ, borrada, -NITIDEZ, 0)


def recorte_realcado_jpeg(caminho: str | Path) -> bytes | None:
    """JPEG do recorte realçado, ou None se não deu para realçar (aí envia o original)."""
    try:
        return encode_jpeg(realcar_rosto(read_image(caminho)), quality=92)
    except Exception as exc:  # realce é bônus: nunca impede o alerta
        logger.warning("Não foi possível realçar o rosto %s: %s", Path(caminho).name, exc)
        return None
