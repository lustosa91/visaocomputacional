"""Testes de regressão da Onda 2 da auditoria técnica."""

from __future__ import annotations

import asyncio
import time
from unittest.mock import AsyncMock

from sqlmodel import Session, select

from app.alerts.hub import EventHub
from app.models.entities import Usuario


def test_b02_s06_eventhub_decouples_telegram_and_filters_sync_for_viewer(app_client):
    _, settings, engine = app_client

    with Session(engine) as sess:
        admin = sess.exec(select(Usuario).where(Usuario.papel == "admin")).first()
        viewer = sess.exec(select(Usuario).where(Usuario.papel == "visualizador")).first()
        assert admin is not None and viewer is not None
        admin_id = admin.id
        viewer_id = viewer.id

    async def _run() -> None:
        hub = EventHub(settings, engine)
        hub.bind_loop(asyncio.get_running_loop())

        # S-06: mensagem sem camera_id (ex.: sync) deve ser visível apenas para admin
        assert hub._user_can_see(admin_id, None) is True
        assert hub._user_can_see(viewer_id, None) is False

        # B-02: Telegram lento não pode atrasar o broadcast WebSocket
        async def slow_send(_payload):
            await asyncio.sleep(0.5)
            return True

        hub.telegram.send_unknown_event = slow_send
        hub._is_telegram_enabled = lambda: True  # type: ignore[method-assign]

        class _FakeWS:
            def __init__(self) -> None:
                self.send_json = AsyncMock(side_effect=lambda _msg: sent_to_ws.set())
                self.close = AsyncMock()

        sent_to_ws = asyncio.Event()
        fake_ws = _FakeWS()
        hub._connections[fake_ws] = (admin_id, None)  # type: ignore[index]

        t0 = time.perf_counter()
        await hub.publish_async(
            {
                "type": "evento",
                "tipo": "desconhecido",
                "camera_id": None,
                "should_notify": True,
            }
        )
        await asyncio.wait_for(sent_to_ws.wait(), timeout=0.25)
        elapsed = time.perf_counter() - t0
        assert elapsed < 0.25

        await hub.stop()

    asyncio.run(_run())


def test_v01_opener_buffersize_timeout_and_resize_before_draw(app_client, monkeypatch):
    import cv2
    import numpy as np

    from app.cameras import capture as cap_mod
    from app.cameras.opener import open_capture
    from app.models.entities import Camera
    from app.vision.tracker import FrameAnnotation

    _, settings, engine = app_client

    calls: list[tuple] = []

    class _FakeCap:
        def __init__(self, source, backend, params=None):
            calls.append(("init", source, backend, params))
            self.set_calls: list[tuple[int, int]] = []

        def isOpened(self) -> bool:
            return True

        def set(self, prop: int, val: int) -> bool:
            self.set_calls.append((prop, val))
            return True

    monkeypatch.setattr(cv2, "VideoCapture", _FakeCap)
    cap = open_capture("rtsp://192.168.1.50:554/onvif1", transporte="udp", timeout_ms=12000)
    assert calls[0][1] == "rtsp://192.168.1.50:554/onvif1"
    if hasattr(cv2, "CAP_PROP_OPEN_TIMEOUT_MSEC"):
        assert 12000 in calls[0][3]
    if hasattr(cv2, "CAP_PROP_BUFFERSIZE"):
        assert (cv2.CAP_PROP_BUFFERSIZE, 1) in cap.set_calls

    settings.live_max_width = 640
    cam = Camera(id=1, nome="Garagem", driver="yoosee", habilitada=True)
    thread = cap_mod.CameraCaptureThread(
        cam=cam,
        settings=settings,
        engine=engine,
    )
    orig_ann = FrameAnnotation(bbox=[300.0, 150.0, 600.0, 450.0], label="Teste", score=0.9, recognized=True)
    now_mono = time.monotonic()
    with thread._live_lock:
        thread._last_annotations = [orig_ann]
        thread._last_annotations_ts = now_mono

    drawn: list[tuple[tuple[int, ...], list[float]]] = []

    def _fake_draw(img, anns, mode="dia"):
        drawn.append((img.shape, list(anns[0].bbox)))
        return img

    monkeypatch.setattr(cap_mod, "draw_annotations", _fake_draw)
    frame_1080p = np.zeros((1080, 1920, 3), dtype=np.uint8)
    thread._update_live_jpeg(frame_1080p, now_mono)

    assert len(drawn) == 1
    assert drawn[0][0][1] == 640
    assert drawn[0][1] == [100.0, 50.0, 200.0, 150.0]
    assert orig_ann.bbox == [300.0, 150.0, 600.0, 450.0]
