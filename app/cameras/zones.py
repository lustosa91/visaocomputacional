"""Zonas de interesse normalizadas e filtragem de rostos/movimento (§4.9)."""

from __future__ import annotations

import json
from typing import Optional

import cv2
import numpy as np


class ZoneMask:
    """Converte polígonos normalizados (0..1) em máscara de pixels e testa pontos."""

    def __init__(self, zonas_json: Optional[str]) -> None:
        self.polygons: list[list[list[float]]] = []
        if zonas_json:
            try:
                data = json.loads(zonas_json)
                raw = data.get("zonas", []) if isinstance(data, dict) else []
                for poly in raw:
                    if isinstance(poly, list) and len(poly) >= 3:
                        pts = [
                            [
                                max(0.0, min(1.0, float(pt[0]))),
                                max(0.0, min(1.0, float(pt[1]))),
                            ]
                            for pt in poly
                            if isinstance(pt, (list, tuple)) and len(pt) >= 2
                        ]
                        if len(pts) >= 3:
                            self.polygons.append(pts)
            except Exception:
                self.polygons = []

        self._mask_cache: dict[tuple[int, int], np.ndarray] = {}

    @property
    def has_zones(self) -> bool:
        return len(self.polygons) > 0

    def get_mask(self, width: int, height: int) -> Optional[np.ndarray]:
        """Retorna máscara uint8 (0 ou 255) para a resolução (width, height), ou None se sem zonas."""
        if not self.polygons:
            return None
        key = (width, height)
        if key in self._mask_cache:
            return self._mask_cache[key]

        mask = np.zeros((height, width), dtype=np.uint8)
        for poly in self.polygons:
            pts = np.array(
                [
                    [
                        max(0, min(width - 1, int(round(x * width)))),
                        max(0, min(height - 1, int(round(y * height)))),
                    ]
                    for x, y in poly
                ],
                dtype=np.int32,
            )
            cv2.fillPoly(mask, [pts], 255)

        self._mask_cache[key] = mask
        return mask

    def contains_bbox_center(self, bbox: list[float], width: int, height: int) -> bool:
        """True se o centro do bbox está dentro de alguma zona (ou se não há zonas)."""
        if not self.polygons:
            return True
        cx = (float(bbox[0]) + float(bbox[2])) / 2.0
        cy = (float(bbox[1]) + float(bbox[3])) / 2.0

        for poly in self.polygons:
            pts = np.array(
                [[x * width, y * height] for x, y in poly],
                dtype=np.float32,
            )
            if cv2.pointPolygonTest(pts, (cx, cy), False) >= 0:
                return True
        return False
