"""Driver iCSee/XMEye (Xiongmai): credenciais no caminho, máscara e descoberta pela porta 34567."""

from __future__ import annotations

import asyncio

from app.cameras import discovery
from app.cameras.drivers import get_driver
from app.cameras.drivers.base import CameraConfig, expand_path_credentials, format_channel_path
from app.config import mask_secret_url


def test_icsee_monta_url_com_credenciais_no_caminho():
    drv = get_driver("icsee")
    assert drv.spec.porta_onvif_padrao == 8899
    cfg = CameraConfig(driver="icsee", host="192.168.1.116", usuario="admin", senha="ab&c 1", canal=1)
    urls = drv.montar_urls(cfg)

    assert urls.principal == (
        "rtsp://admin:ab%26c%201@192.168.1.116:554"
        "/user=admin&password=ab%26c%201&channel=1&stream=0.sdp?"
    )
    assert urls.secundario.endswith("/user=admin&password=ab%26c%201&channel=1&stream=1.sdp?")
    # A senha não pode vazar nem codificada na URL mascarada (nem no caminho).
    assert "ab%26c%201" not in urls.mascarada_principal
    assert "ab%26c%201" not in (urls.mascarada_secundario or "")
    assert "password=••••&channel=1" in urls.mascarada_principal


def test_icsee_canal_e_senha_vazia():
    drv = get_driver("icsee")
    urls = drv.montar_urls(CameraConfig(driver="icsee", host="10.0.0.5", usuario="admin", canal=3))
    assert urls.principal == "rtsp://admin@10.0.0.5:554/user=admin&password=&channel=3&stream=0.sdp?"


def test_format_channel_path_preserva_placeholders_de_credencial():
    path = format_channel_path("/user={usuario}&password={senha}&channel={canal}", 2)
    assert path == "/user={usuario}&password={senha}&channel=2"
    assert expand_path_credentials(path, "ad m", "x{y}") == "/user=ad%20m&password=x%7By%7D&channel=2"
    assert expand_path_credentials(path, "admin", "s", mask=True) == "/user=admin&password=••••&channel=2"


def test_mask_secret_url_mascara_password_no_caminho():
    txt = "abrindo rtsp://admin:s3nh4@192.168.1.116:554/user=admin&password=s3nh4&channel=1&stream=0.sdp?"
    out = mask_secret_url(txt)
    assert "s3nh4" not in out
    assert "password=••••&channel=1" in out


def test_descoberta_sugere_icsee_pela_porta_34567(monkeypatch):
    monkeypatch.setattr(discovery, "_porta_aberta", lambda ip, port, timeout=0.6: port == 34567)
    assert discovery._suggest_driver_from_scopes("onvif://www.onvif.org/name/IPC", "192.168.1.116") == "icsee"
    assert discovery._suggest_driver_from_scopes("onvif://www.onvif.org/name/XMEye", "1.2.3.4") == "icsee"


def test_varredura_rtsp_sugere_icsee(monkeypatch):
    import ipaddress

    monkeypatch.setattr(
        discovery, "_get_local_ipv4_subnets", lambda: [ipaddress.IPv4Network("192.168.50.0/30")]
    )

    class _W:
        def close(self):
            pass

        async def wait_closed(self):
            pass

    async def fake_open(ip, port):
        if ip == "192.168.50.1" and port == 554:
            return None, _W()
        raise OSError("fechada")

    monkeypatch.setattr(discovery.asyncio, "open_connection", fake_open)
    monkeypatch.setattr(discovery, "_porta_aberta", lambda ip, port, timeout=0.6: port == 34567)
    mgr = discovery.DiscoveryManager(engine=None)
    res = asyncio.run(mgr._run_rtsp_scan())
    assert [(r["ip"], r["driver_sugerido"]) for r in res] == [("192.168.50.1", "icsee")]


def test_assistente_tem_descoberta_e_mantem_portas_da_querystring(app_client):
    client, _, _ = app_client
    client.cookies.clear()
    resp = client.post(
        "/api/auth/login", json={"email": "admin@casa.local", "senha": "SenhaForte123!"}
    )
    assert resp.status_code == 200

    html = client.get("/admin/cameras/nova?driver=icsee&host=192.168.1.116&porta_onvif=8899").text
    assert "Procurar automaticamente" in html
    assert "iCSee / XMEye" in html
    assert 'document.getElementById("cam-porta-onvif").value = "8899"' in html
