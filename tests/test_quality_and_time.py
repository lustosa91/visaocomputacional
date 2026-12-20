"""Testes de filtro de qualidade, ALERT_SCHEDULE e imageio em caminho com acento (§14)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from app.config import Settings
from app.imageio import read_image, write_image
from app.timeutil import is_within_alert_schedule
from app.vision.face_engine import evaluate_face_quality


def test_quality_filter_criteria(temp_settings: Settings):
    # Quadro texturizado para ter nitidez alta
    rng = np.random.default_rng(7)
    sharp_img = rng.integers(0, 255, size=(300, 300, 3), dtype=np.uint8)
    kps_good = [[80.0, 90.0], [160.0, 90.0], [120.0, 120.0], [90.0, 160.0], [150.0, 160.0]]

    _, _, q, valid, reasons = evaluate_face_quality(
        sharp_img, [50, 50, 190, 190], det_score=0.9, kps=kps_good, mode="dia", settings=temp_settings
    )
    assert valid is True
    assert reasons == []
    assert 0.5 <= q <= 1.0

    # Rosto pequeno (< 60 px)
    _, _, _, valid_small, reasons_small = evaluate_face_quality(
        sharp_img, [50, 50, 90, 90], det_score=0.9, kps=kps_good, mode="dia", settings=temp_settings
    )
    assert valid_small is False
    assert "tamanho_pequeno" in reasons_small

    # Rosto de perfil (yaw fora de 0.25..0.75)
    kps_side = [[80.0, 90.0], [160.0, 90.0], [155.0, 120.0], [90.0, 160.0], [150.0, 160.0]]
    _, _, _, valid_yaw, reasons_yaw = evaluate_face_quality(
        sharp_img, [50, 50, 190, 190], det_score=0.9, kps=kps_side, mode="dia", settings=temp_settings
    )
    assert valid_yaw is False
    assert "pose_invalida" in reasons_yaw


def test_alert_schedule_crossing_midnight():
    # 23:30 America/Sao_Paulo = 02:30 UTC do dia seguinte
    dt_2330 = datetime(2026, 12, 20, 2, 30, tzinfo=timezone.utc)
    dt_1400 = datetime(2026, 12, 19, 17, 0, tzinfo=timezone.utc)

    assert is_within_alert_schedule("", dt_1400) is True
    assert is_within_alert_schedule("22:00-06:00", dt_2330) is True
    assert is_within_alert_schedule("22:00-06:00", dt_1400) is False


def test_imageio_accented_path(tmp_path: Path):
    accented = tmp_path / "Área de Teste" / "João_foto.jpg"
    arr = np.full((80, 80, 3), (30, 120, 210), dtype=np.uint8)
    write_image(accented, arr)
    loaded = read_image(accented)
    assert loaded.shape == (80, 80, 3)
