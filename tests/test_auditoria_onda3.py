"""Testes de regressão da Onda 3 da auditoria técnica."""

from __future__ import annotations

import inspect


def test_b05_sync_handlers_and_offloaded_async_routes():
    from app.controllers.api import faces_controller

    # Rotas de rotulagem em lote são síncronas (def) para não bloquear o event loop com SQLite
    for fn_name in ("api_label_faces", "api_accept_suggestions", "api_ignore_faces", "api_undo_faces"):
        fn = getattr(faces_controller, fn_name)
        assert not inspect.iscoroutinefunction(fn), f"{fn_name} não deve ser async def"


def test_b06_timezones_backups_chart_and_telegram(app_client, monkeypatch):
    import asyncio
    import os
    from datetime import datetime, timezone

    from sqlmodel import Session

    from app.alerts.telegram import TelegramNotifier
    from app.models.entities import Avaliacao
    from app.services.system_service import list_backups
    from app.timeutil import to_local

    client, settings, engine = app_client
    settings.backups_dir.mkdir(parents=True, exist_ok=True)
    bkp = settings.backups_dir / "visao-20261220.sqlite3"
    bkp.write_bytes(b"sqlite")
    fixed_utc = datetime(2026, 12, 20, 15, 30, tzinfo=timezone.utc)
    os.utime(bkp, (fixed_utc.timestamp(), fixed_utc.timestamp()))

    backups = list_backups(settings)
    assert len(backups) >= 1
    expected_local = to_local(fixed_utc, settings.timezone)
    assert backups[0]["modificado_em"].hour == expected_local.hour
    assert backups[0]["modificado_em"].minute == expected_local.minute

    # Gráfico de desempenho usa fuso local (15:00 UTC -> 12:00 BRT)
    with Session(engine) as sess:
        sess.add(
            Avaliacao(
                execucao_uuid="av-b06-uuid",
                disparo="manual",
                embedding_model="buffalo_l",
                modo="dia",
                simulada=True,
                status="insuficiente",
                n_pessoas=2,
                n_genuinos=10,
                n_consultas_impostor=20,
                acuracia=0.95,
                frr=0.05,
                erro_identidade=0.0,
                far=0.0,
                eer=0.02,
                limiar_usado=0.45,
                limiar_sugerido=0.45,
                detalhes='{"motivo": "teste"}',
                criado_em=datetime(2026, 12, 20, 15, 0, tzinfo=timezone.utc),
            )
        )
        sess.commit()

    client.cookies.clear()
    client.post("/api/auth/login", json={"email": "admin@casa.local", "senha": "SenhaForte123!"})
    html = client.get("/admin/desempenho").text
    assert "20/12 12:00" in html

    # Telegram usa ocorrido_em convertido para BRT
    settings.telegram_bot_token = "123:abc"
    settings.telegram_chat_id = "999"
    notifier = TelegramNotifier(settings)
    captured_text: list[str] = []

    class _FakeResp:
        def raise_for_status(self) -> None:
            return None

    class _FakeClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, _url, json=None, data=None, files=None):
            if json and "text" in json:
                captured_text.append(json["text"])
            elif data and "caption" in data:
                captured_text.append(data["caption"])
            return _FakeResp()

    import httpx

    monkeypatch.setattr(httpx, "AsyncClient", _FakeClient)
    ok = asyncio.run(
        notifier._send_unknown_event_once(
            {
                "id": 42,
                "camera_nome": "Garagem",
                "modo": "dia",
                "ocorrido_em": "2026-12-20T15:00:00+00:00",
                "snapshot_path": "",
            }
        )
    )
    assert ok is True
    assert "20/12/2026 12:00" in captured_text[0]


def test_v02_gray_bgra_frames_cred_status_and_worker_prune(app_client):
    import time

    import numpy as np

    from app.cameras.capture import CameraCaptureThread
    from app.cameras.motion import MotionDetector
    from app.imageio import apply_night_clahe, compute_color_diff
    from app.inference.worker import InferenceWorker
    from app.models.entities import Camera

    _, settings, engine = app_client

    # Frames 1 canal (GRAY) e 4 canais (BGRA) não quebram compute_color_diff / CLAHE / MotionDetector
    gray = np.full((64, 64), 120, dtype=np.uint8)
    bgra = np.full((64, 64, 4), 120, dtype=np.uint8)
    assert compute_color_diff(gray) == 0.0
    assert compute_color_diff(bgra) == 0.0
    assert apply_night_clahe(gray).shape == (64, 64, 3)
    assert apply_night_clahe(bgra).shape == (64, 64, 3)

    md = MotionDetector()
    md.update(gray, "noite", 1.0)
    md.update(bgra, "dia", 2.0)

    # erro_credencial não é sobrescrito por offline/reconectando e zera fps_capture
    cam = Camera(id=99, uuid="cam-v02", nome="V02", driver="yoosee", habilitada=True)
    thr = CameraCaptureThread(cam=cam, settings=settings, engine=engine)
    thr._fps_capture = 12.5
    thr._set_status("erro_credencial")
    assert thr._fps_capture == 0.0
    thr._last_frame_ok_mono = time.monotonic() - 200.0
    thr._check_offline_timers(time.monotonic())
    assert thr._status == "erro_credencial"

    # Worker poda câmeras removidas
    worker = InferenceWorker(settings=settings, engine=engine, get_captures=lambda: {})
    worker._actual_fps[77] = 5.0
    worker._last_mode[77] = "dia"
    worker._prune_stale_cameras({1})
    assert 77 not in worker._actual_fps and 77 not in worker._last_mode
