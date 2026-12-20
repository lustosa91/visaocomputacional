"""Filtro de movimento por câmera com máscara de zonas (§4.8)."""

from __future__ import annotations

from typing import Optional

import cv2
import numpy as np

from app.cameras.zones import ZoneMask

SENSITIVITY_THRESHOLDS = {
    "alta": 0.005,   # 0,5%
    "media": 0.01,   # 1,0%
    "baixa": 0.02,   # 2,0%
}


class MotionDetector:
    """Detecta movimento em 320 px cinza com fundo médio e período de espera."""

    def __init__(
        self,
        sensibilidade: str = "media",
        hold_seconds: float = 3.0,
        zones: Optional[ZoneMask] = None,
    ) -> None:
        self.sensibilidade = sensibilidade if sensibilidade in SENSITIVITY_THRESHOLDS else "media"
        self.hold_seconds = hold_seconds
        self.zones = zones or ZoneMask(None)

        self._bg: Optional[np.ndarray] = None
        self._active_until: float = 0.0
        self._ignore_until: float = 0.0

    def reset(self, grace_seconds: float = 2.0, now_mono: float = 0.0) -> None:
        self._bg = None
        self._ignore_until = now_mono + grace_seconds

    def set_ignore_until(self, until_mono: float) -> None:
        self._ignore_until = max(self._ignore_until, until_mono)

    def update(
        self,
        bgr: np.ndarray,
        mode: str,
        now_mono: float,
    ) -> bool:
        """Atualiza com quadro BGR e retorna True se a câmera está ativa para análise."""
        h, w = bgr.shape[:2]
        target_w = 320
        if w > target_w and w > 0:
            target_h = max(1, int(round(h * (target_w / float(w)))))
            small = cv2.resize(bgr, (target_w, target_h), interpolation=cv2.INTER_AREA)
        else:
            small = bgr
            target_w, target_h = w, h

        if small.ndim == 2:
            gray = small
        elif small.ndim == 3 and small.shape[2] == 4:
            gray = cv2.cvtColor(small, cv2.COLOR_BGRA2GRAY)
        else:
            gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        blurred = cv2.GaussianBlur(gray, (5, 5), 0)

        if self._bg is None or self._bg.shape != blurred.shape:
            self._bg = blurred.astype(np.float32)
            return now_mono < self._active_until

        diff = cv2.absdiff(blurred, cv2.convertScaleAbs(self._bg))
        cv2.accumulateWeighted(blurred.astype(np.float32), self._bg, 0.05)

        if now_mono < self._ignore_until:
            return now_mono < self._active_until

        pix_thr = 35 if mode == "noite" else 25
        _, thresh = cv2.threshold(diff, pix_thr, 255, cv2.THRESH_BINARY)
        dilated = cv2.dilate(thresh, None, iterations=2)

        mask = self.zones.get_mask(target_w, target_h)
        if mask is not None:
            masked = cv2.bitwise_and(dilated, mask)
            area_total = float(cv2.countNonZero(mask))
        else:
            masked = dilated
            area_total = float(target_w * target_h)

        if area_total > 0:
            changed_ratio = float(cv2.countNonZero(masked)) / area_total
            min_ratio = SENSITIVITY_THRESHOLDS[self.sensibilidade]
            if changed_ratio >= min_ratio:
                self._active_until = now_mono + self.hold_seconds

        return now_mono < self._active_until
