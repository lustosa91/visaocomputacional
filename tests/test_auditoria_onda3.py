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
