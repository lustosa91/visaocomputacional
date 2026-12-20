"""Testes de regressão da Onda 1 da auditoria (C-01, S-01, S-02, B-01, B-03, B-04)."""

from __future__ import annotations

import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.cameras.drivers.base import CameraConfig
from app.cameras.drivers.onvif import OnvifDriver


@pytest.mark.asyncio
async def test_c01_onvif_keeps_session_open_for_get_stream_uri():
    state = {"closed": False}

    class _FakeMedia:
        async def GetProfiles(self):
            res = SimpleNamespace(Width=1920, Height=1080)
            return [SimpleNamespace(token="prof1", Name="Main", VideoEncoderConfiguration=SimpleNamespace(Resolution=res))]

        def create_type(self, name: str):
            return SimpleNamespace(ProfileToken=None, StreamSetup=None)

        async def GetStreamUri(self, req):
            if state["closed"]:
                raise RuntimeError("Session is closed!")
            return SimpleNamespace(Uri="rtsp://192.168.1.50:554/stream1")

    class _FakeONVIFCamera:
        def __init__(self, *args, **kwargs):
            pass

        async def update_xaddrs(self):
            return None

        async def create_media_service(self):
            return _FakeMedia()

        async def close(self):
            state["closed"] = True

    fake_mod = SimpleNamespace(ONVIFCamera=_FakeONVIFCamera)
    with patch.dict(sys.modules, {"onvif": fake_mod}):
        drv = OnvifDriver()
        urls = await drv.resolver(CameraConfig(driver="onvif", host="192.168.1.50", usuario="admin", senha="segredo"))

    assert state["closed"] is True
    assert urls.principal == "rtsp://admin:segredo@192.168.1.50:554/stream1"


def test_s01_onvif_urls_resolvidas_never_persist_or_return_password(app_client):
    from unittest.mock import AsyncMock

    from sqlmodel import Session

    from app.cameras.drivers.base import StreamUrls
    from app.models.entities import Camera
    from app.security.crypto import cifrar
    from app.services.cameras_service import build_camera_config

    client, settings, engine = app_client
    client.cookies.clear()
    r_login = client.post("/api/auth/login", json={"email": "admin@casa.local", "senha": "SenhaForte123!"})
    csrf = r_login.json()["csrf_token"]

    secret_pwd = "SenhaSuperSecretaOnvif99"
    with Session(engine) as s:
        cam = Camera(
            uuid="cam-s01",
            nome="OnvifS01",
            driver="onvif",
            host="192.168.1.60",
            porta_onvif=80,
            usuario="admin",
            senha_cifrada=cifrar(secret_pwd, settings.secrets_dir),
            habilitada=False,
        )
        s.add(cam)
        s.commit()
        s.refresh(cam)
        cam_id = cam.id

    fake_urls = StreamUrls(
        principal=f"rtsp://admin:{secret_pwd}@192.168.1.60:554/main",
        secundario=f"rtsp://admin:{secret_pwd}@192.168.1.60:554/sub",
        mascarada_principal="rtsp://admin:••••@192.168.1.60:554/main",
        perfis=[{"token": "p1", "nome": "Main", "uri": "rtsp://192.168.1.60:554/main", "pixels": 1000, "resolucao": "1920x1080"}],
    )
    with (
        patch("app.cameras.drivers.onvif.OnvifDriver.resolver", new=AsyncMock(return_value=fake_urls)),
        patch("app.cameras.tester.probe_rtsp_tcp", return_value=(True, None)),
        patch("app.cameras.tester.probe_rtsp_options", return_value=SimpleNamespace(ok=True, error=None)),
        patch("app.cameras.tester.probe_rtsp_describe", return_value=SimpleNamespace(status_code=200)),
        patch("app.cameras.tester._read_video_sample", return_value=(True, (1920, 1080), 25.0, None)),
    ):
        resp = client.post(f"/api/cameras/{cam_id}/testar", headers={"X-CSRF-Token": csrf})
        assert resp.status_code == 200
        body = resp.text
        assert secret_pwd not in body

    with Session(engine) as s:
        cam_db = s.get(Camera, cam_id)
        assert cam_db.urls_resolvidas is not None
        assert secret_pwd not in cam_db.urls_resolvidas
        cfg, _ = build_camera_config(cam_db, settings.secrets_dir)
        rebuilt = OnvifDriver().montar_urls(cfg)
        assert rebuilt.principal == f"rtsp://admin:{secret_pwd}@192.168.1.60:554/main"


def test_s02_ssrf_bypasses_blocked_in_custom_drivers_and_link_local(app_client):
    client, _, _ = app_client
    client.cookies.clear()
    csrf = client.post("/api/auth/login", json={"email": "admin@casa.local", "senha": "SenhaForte123!"}).json()["csrf_token"]

    # 1. mjpeg_http com host=127.0.0.1 mas caminho_personalizado apontando para IP público
    r1 = client.post(
        "/api/cameras",
        json={"nome": "SSRF1", "driver": "mjpeg_http", "host": "127.0.0.1", "caminho_personalizado": "http://8.8.8.8/mjpg"},
        headers={"X-CSRF-Token": csrf},
    )
    assert r1.status_code == 422

    # 2. mjpeg_http com esquema file://
    r2 = client.post(
        "/api/cameras",
        json={"nome": "SSRF2", "driver": "mjpeg_http", "caminho_personalizado": "file:///etc/passwd"},
        headers={"X-CSRF-Token": csrf},
    )
    assert r2.status_code == 422

    # 3. rtsp_personalizado sem host, mas com URL completa pública
    r3 = client.post(
        "/api/cameras",
        json={"nome": "SSRF3", "driver": "rtsp_personalizado", "caminho_personalizado": "rtsp://8.8.8.8:554/live"},
        headers={"X-CSRF-Token": csrf},
    )
    assert r3.status_code == 422

    # 4. Link-local (cloud metadata) e 0.0.0.0 bloqueados no create e no tester
    for bad_ip in ("169.254.169.254", "0.0.0.0"):
        r4 = client.post(
            "/api/cameras",
            json={"nome": f"SSRF-{bad_ip}", "driver": "yoosee", "host": bad_ip},
            headers={"X-CSRF-Token": csrf},
        )
        assert r4.status_code == 422
        rt = client.post(
            "/api/cameras/testar",
            json={"driver": "yoosee", "host": bad_ip},
            headers={"X-CSRF-Token": csrf},
        )
        assert rt.status_code == 200 and rt.json()["ok"] is False


def test_b01_locked_user_shows_blocked_and_unlock_button_in_admin(app_client):
    client, settings, engine = app_client
    settings.trusted_proxies = "127.0.0.1,testclient"
    client.cookies.clear()

    # 5 falhas de IP 10.0.0.5 no usuário vis@casa.local
    for _ in range(5):
        r = client.post(
            "/api/auth/login",
            json={"email": "vis@casa.local", "senha": "errada"},
            headers={"X-Forwarded-For": "10.0.0.5"},
        )
        assert r.status_code == 401

    r_adm = client.post("/api/auth/login", json={"email": "admin@casa.local", "senha": "SenhaForte123!"})
    assert r_adm.status_code == 200
    csrf = r_adm.json()["csrf_token"]

    users = client.get("/api/usuarios").json()
    vis = next(u for u in users if u["email"] == "vis@casa.local")
    assert vis["bloqueado"] is True
    assert "Desbloquear" in client.get("/admin/usuarios").text

    assert client.post(f"/api/usuarios/{vis['id']}/desbloquear", headers={"X-CSRF-Token": csrf}).status_code == 200
    users_after = client.get("/api/usuarios").json()
    vis_after = next(u for u in users_after if u["email"] == "vis@casa.local")
    assert vis_after["bloqueado"] is False


def test_b03_locks_released_if_audit_commit_fails(app_client):
    client, _, _ = app_client
    client.cookies.clear()
    csrf = client.post("/api/auth/login", json={"email": "admin@casa.local", "senha": "SenhaForte123!"}).json()["csrf_token"]

    with patch("app.controllers.api.cameras_controller.log_audit", side_effect=RuntimeError("db fail")):
        with pytest.raises(RuntimeError):
            client.post("/api/cameras/descobrir", json={"tipo": "onvif"}, headers={"X-CSRF-Token": csrf})

    assert client.app.state.discovery_manager._lock.locked() is False

    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (60, 60), color=(10, 20, 30)).save(buf, format="JPEG")
    jpg_bytes = buf.getvalue()

    with patch("app.controllers.api.sources_controller.log_audit", side_effect=RuntimeError("db fail")):
        with pytest.raises(RuntimeError):
            client.post(
                "/api/fontes/upload/fotos",
                files={"arquivos": ("up.jpg", jpg_bytes, "image/jpeg")},
                headers={"X-CSRF-Token": csrf},
            )

    assert client.app.state.sync_service._lock.locked() is False


def test_b04_upload_format_and_dimension_guards(app_client):
    import io

    from PIL import Image
    from sqlmodel import Session

    from app.services.browser_camera_service import BrowserRecognizer, InvalidFrameError
    from app.services.enrollment_service import QuadroInvalidoError, _decodificar
    from app.sources.upload import process_uploaded_bytes

    client, settings, engine = app_client
    client.cookies.clear()
    csrf = client.post("/api/auth/login", json={"email": "admin@casa.local", "senha": "SenhaForte123!"}).json()["csrf_token"]

    # 1) GIF renomeado como .jpg deve ser rejeitado (sem fallback por extensão)
    buf_gif = io.BytesIO()
    Image.new("RGB", (32, 32), color=(1, 2, 3)).save(buf_gif, format="GIF")
    with Session(engine) as sess:
        res = process_uploaded_bytes([("falso.jpg", buf_gif.getvalue())], settings, sess)
    assert len(res["rejected"]) == 1
    assert "Formato não suportado" in res["rejected"][0]["motivo"]

    # 2) Excesso de arquivos no endpoint retorna 400
    settings.upload_max_files = 2
    buf_jpg = io.BytesIO()
    Image.new("RGB", (32, 32), color=(10, 20, 30)).save(buf_jpg, format="JPEG")
    raw_jpg = buf_jpg.getvalue()
    r_many = client.post(
        "/api/fontes/upload/fotos",
        files=[("arquivos", (f"f{i}.jpg", raw_jpg, "image/jpeg")) for i in range(3)],
        headers={"X-CSRF-Token": csrf},
    )
    assert r_many.status_code == 400

    # 3) Dimensão > 8000 px bloqueada antes de cv2.imdecode
    buf_big = io.BytesIO()
    Image.new("L", (8001, 10), color=128).save(buf_big, format="PNG")
    big_bytes = buf_big.getvalue()
    with pytest.raises(QuadroInvalidoError):
        _decodificar(big_bytes)

    rec = BrowserRecognizer(engine, settings)
    with pytest.raises(InvalidFrameError):
        rec.recognize_jpeg(big_bytes)
