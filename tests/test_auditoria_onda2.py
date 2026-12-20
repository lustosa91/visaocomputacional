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
