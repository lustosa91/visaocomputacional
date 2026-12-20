"""Testes da Ordem 4: tester async, lockout por (e-mail, IP) e segurança WS/MJPEG."""

from __future__ import annotations

import asyncio
import time
from unittest.mock import patch

import httpx
import pytest
from starlette.websockets import WebSocketDisconnect


def _login(client, email: str, senha: str) -> str:
    client.cookies.clear()
    r = client.post("/api/auth/login", json={"email": email, "senha": senha})
    assert r.status_code == 200
    return r.json()["csrf_token"]


@pytest.mark.asyncio
async def test_camera_test_does_not_block_event_loop(app_client):
    client, _, _ = app_client
    csrf = _login(client, "admin@casa.local", "SenhaForte123!")

    def _slow_tcp(host: str, port: int, timeout: float = 3.0):
        time.sleep(0.6)
        return False, "timeout simulado"

    transport = httpx.ASGITransport(app=client.app)
    async with httpx.AsyncClient(
        transport=transport,
        base_url="http://testserver",
        cookies=client.cookies,
    ) as ac:
        with patch("app.cameras.tester.probe_rtsp_tcp", side_effect=_slow_tcp):
            t0 = time.monotonic()
            test_task = asyncio.create_task(
                ac.post(
                    "/api/cameras/testar",
                    json={"driver": "yoosee", "host": "192.168.1.99"},
                    headers={"X-CSRF-Token": csrf},
                )
            )
            await asyncio.sleep(0.05)
            health_t0 = time.monotonic()
            r_health = await ac.get("/health")
            health_dt = time.monotonic() - health_t0
            r_test = await test_task
            total_dt = time.monotonic() - t0

    assert r_health.status_code == 200
    assert health_dt < 0.3
    assert total_dt >= 0.55
    assert r_test.status_code == 200
    assert r_test.json()["ok"] is False


def test_lockout_scoped_to_email_and_ip(app_client):
    client, settings, _ = app_client
    settings.trusted_proxies = "127.0.0.1,testclient"
    client.cookies.clear()

    # 5 falhas do IP 10.0.0.1 travam (admin, 10.0.0.1), mas NÃO travam 10.0.0.2
    for _ in range(5):
        r = client.post(
            "/api/auth/login",
            json={"email": "admin@casa.local", "senha": "errada"},
            headers={"X-Forwarded-For": "10.0.0.1"},
        )
        assert r.status_code == 401

    r_blk = client.post(
        "/api/auth/login",
        json={"email": "admin@casa.local", "senha": "SenhaForte123!"},
        headers={"X-Forwarded-For": "10.0.0.1"},
    )
    assert r_blk.status_code == 429

    r_other_ip = client.post(
        "/api/auth/login",
        json={"email": "admin@casa.local", "senha": "SenhaForte123!"},
        headers={"X-Forwarded-For": "10.0.0.2"},
    )
    assert r_other_ip.status_code == 200


def test_websocket_origin_no_snapshot_path_and_revoked_session(app_client):
    client, _, _ = app_client
    csrf = _login(client, "admin@casa.local", "SenhaForte123!")

    # Origin externo -> 1008
    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect("/ws/eventos", headers={"Origin": "https://evil.example"}):
            pass
    assert exc.value.code == 1008

    # Conexão legítima: não vaza snapshot_path e fecha ao fazer logout
    with client.websocket_connect("/ws/eventos") as ws:
        hub = client.app.state.event_hub
        hub.publish_from_thread(
            {
                "type": "evento",
                "id": 99,
                "tipo": "desconhecido",
                "camera_id": None,
                "snapshot_path": r"C:\VisaoData\events\segredo.jpg",
                "should_notify": False,
            }
        )
        msg = ws.receive_json()
        assert "snapshot_path" not in msg
        assert msg["id"] == 99

        # Revoga sessão (logout) e tenta publicar novamente: hub fecha o WS
        assert client.post("/api/auth/logout", headers={"X-CSRF-Token": csrf}).status_code == 200
        hub.publish_from_thread(
            {
                "type": "evento",
                "id": 100,
                "tipo": "desconhecido",
                "camera_id": None,
                "should_notify": False,
            }
        )
        with pytest.raises(WebSocketDisconnect) as exc2:
            ws.receive_json()
        assert exc2.value.code == 1008
