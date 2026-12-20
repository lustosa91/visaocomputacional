"""Testes de zonas de interesse, filtro de movimento e CameraManager multi-câmera."""

from __future__ import annotations

import json
import time
from pathlib import Path

import cv2
import numpy as np
from sqlmodel import Session

from app.cameras.manager import CameraManager
from app.cameras.motion import MotionDetector
from app.cameras.zones import ZoneMask
from app.config import Settings
from app.db.session import get_engine
from app.models.entities import Camera
from tests.conftest import FakeFaceEngine


def test_zones_normalization_and_bbox_center():
    zm = ZoneMask(json.dumps({"zonas": [[[0.0, 0.0], [0.5, 0.0], [0.5, 1.0], [0.0, 1.0]]]}))
    assert zm.has_zones is True
    # Centro em x=100 (25% de 400) -> dentro
    assert zm.contains_bbox_center([50, 50, 150, 150], 400, 300) is True
    # Centro em x=300 (75% de 400) -> fora
    assert zm.contains_bbox_center([250, 50, 350, 150], 400, 300) is False


def test_motion_detector_inside_outside_zone_and_hold():
    zm = ZoneMask(json.dumps({"zonas": [[[0.0, 0.0], [0.5, 0.0], [0.5, 1.0], [0.0, 1.0]]]}))
    det = MotionDetector(sensibilidade="media", hold_seconds=3.0, zones=zm)

    base = np.full((240, 320, 3), 50, dtype=np.uint8)
    assert det.update(base, "dia", now_mono=0.0) is False
    # Estabilizar após período de graça
    assert det.update(base, "dia", now_mono=2.5) is False

    # Movimento fora da zona (metade direita) -> continua False
    outside = base.copy()
    outside[:, 200:300] = 240
    assert det.update(outside, "dia", now_mono=3.0) is False

    # Movimento dentro da zona (metade esquerda) -> True e mantém por 3s
    inside = base.copy()
    inside[:, 20:120] = 240
    assert det.update(inside, "dia", now_mono=4.0) is True
    assert det.update(base, "dia", now_mono=6.5) is True
    assert det.update(base, "dia", now_mono=7.5) is False


def test_camera_manager_lifecycle_two_cameras(temp_settings: Settings, db_session: Session, tmp_path: Path):
    vid1 = tmp_path / "cam1.mp4"
    vid2 = tmp_path / "cam2.mp4"
    for vp in (vid1, vid2):
        w = cv2.VideoWriter(str(vp), cv2.VideoWriter_fourcc(*"mp4v"), 10.0, (320, 240))
        for _ in range(15):
            w.write(np.full((240, 320, 3), (60, 120, 180), dtype=np.uint8))
        w.release()

    c1 = Camera(
        uuid="cm1", nome="Arquivo 1", driver="arquivo",
        caminho_personalizado=str(vid1), habilitada=True, movimento_ativo=False,
    )
    c2 = Camera(
        uuid="cm2", nome="Arquivo 2", driver="arquivo",
        caminho_personalizado=str(vid2), habilitada=True, movimento_ativo=False,
    )
    db_session.add_all([c1, c2])
    db_session.commit()
    db_session.refresh(c1)
    db_session.refresh(c2)

    engine = get_engine(temp_settings)
    mgr = CameraManager(
        settings=temp_settings,
        engine=engine,
        face_engine_factory=lambda s: FakeFaceEngine(),
        start_inference=True,
    )
    mgr.start_all()
    try:
        deadline = time.monotonic() + 5.0
        while time.monotonic() < deadline:
            s1 = mgr.get_camera_status(c1.id)
            s2 = mgr.get_camera_status(c2.id)
            if s1 and s2 and s1["status"] == "online" and s2["status"] == "online":
                break
            time.sleep(0.1)
        assert mgr.get_summary_counts()["online"] == 2

        # Desabilitar c2 e recarregar em tempo real
        with Session(engine) as s:
            cam2 = s.get(Camera, c2.id)
            cam2.habilitada = False
            s.add(cam2)
            s.commit()
        mgr.recarregar(c2.id, reconnect=True)
        assert mgr.get_camera_status(c2.id) is None
    finally:
        mgr.stop_all(timeout=5.0)

    assert mgr.get_captures_snapshot() == {}
