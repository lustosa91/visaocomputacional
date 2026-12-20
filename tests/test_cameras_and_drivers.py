"""Testes de drivers de câmera, encoding de senha, cifra Fernet, rtsp_probe, SSRF e open_capture."""

from __future__ import annotations

import hashlib
import os
import socket
import threading

import pytest

from app.cameras import opener
from app.cameras.drivers import DRIVERS, get_driver
from app.cameras.drivers.base import CameraConfig
from app.cameras.rtsp_probe import (
    SsrfBlockedError,
    probe_rtsp_describe,
    probe_rtsp_options,
    validate_camera_host,
)
from app.security.crypto import CredentialDecryptError, cifrar, decifrar


def test_all_drivers_urls_encoding_and_mask():
    for drv_id, drv in DRIVERS.items():
        if drv_id in {"onvif", "webcam", "arquivo", "mjpeg_http"}:
            continue
        cfg1 = CameraConfig(driver=drv_id, host="192.168.1.50", usuario="adm@1", senha="p@:/#%w", canal=1)
        u1 = drv.montar_urls(cfg1)
        assert "p%40%3A%2F%23%25w" in u1.principal
        assert "p@:/#%w" not in u1.mascarada_principal
        assert "••••" in u1.mascarada_principal

        if drv.spec.suporta_canal:
            cfg2 = CameraConfig(driver=drv_id, host="192.168.1.50", usuario="admin", senha="123", canal=2)
            u2 = drv.montar_urls(cfg2)
            assert u1.principal != u2.principal

    with pytest.raises(ValueError):
        get_driver("inexistente")


def test_fernet_encrypt_decrypt_and_invalid_token(tmp_path):
    sec1 = tmp_path / "sec1"
    sec2 = tmp_path / "sec2"
    token = cifrar("SenhaCamera!99", sec1)
    assert decifrar(token, sec1) == "SenhaCamera!99"
    with pytest.raises(CredentialDecryptError):
        decifrar(token, sec2)


def test_ssrf_blocks_public_ips():
    assert validate_camera_host("192.168.1.65", allow_public=False) == "192.168.1.65"
    assert validate_camera_host("127.0.0.1", allow_public=False) == "127.0.0.1"
    with pytest.raises(SsrfBlockedError):
        validate_camera_host("8.8.8.8", allow_public=False)
    assert validate_camera_host("8.8.8.8", allow_public=True) == "8.8.8.8"


def test_rtsp_probe_with_fake_socket_server():
    nonce = "abc123nonce"
    realm = "CamRealm"

    def _serve(srv: socket.socket):
        for _ in range(3):
            conn, _ = srv.accept()
            with conn:
                data = conn.recv(4096).decode("latin-1")
                if data.startswith("OPTIONS"):
                    conn.sendall(b"RTSP/1.0 200 OK\r\nCSeq: 1\r\nPublic: DESCRIBE\r\n\r\n")
                elif data.startswith("DESCRIBE"):
                    if "Authorization: Digest" not in data:
                        conn.sendall(
                            f'RTSP/1.0 401 Unauthorized\r\nCSeq: 2\r\nWWW-Authenticate: Digest realm="{realm}", nonce="{nonce}"\r\n\r\n'.encode()
                        )
                        data2 = conn.recv(4096).decode("latin-1")
                        ha1 = hashlib.md5(f"admin:secret:{realm}".replace(f"secret:{realm}", f"{realm}:secret").encode()).hexdigest()
                        ha2 = hashlib.md5(b"DESCRIBE:rtsp://127.0.0.1:" + str(port).encode() + b"/onvif1").hexdigest()
                        expected = hashlib.md5(f"{ha1}:{nonce}:{ha2}".encode()).hexdigest()
                        if expected in data2:
                            conn.sendall(b"RTSP/1.0 200 OK\r\nCSeq: 3\r\n\r\n")
                        else:
                            conn.sendall(b"RTSP/1.0 401 Unauthorized\r\nCSeq: 3\r\n\r\n")

    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    port = srv.getsockname()[1]
    srv.listen(5)
    t = threading.Thread(target=_serve, args=(srv,), daemon=True)
    t.start()

    try:
        opt = probe_rtsp_options("127.0.0.1", port, timeout=2.0)
        assert opt.ok is True and opt.status_code == 200

        desc_ok = probe_rtsp_describe("127.0.0.1", port, "/onvif1", "admin", "secret", timeout=2.0)
        assert desc_ok.status_code == 200

        desc_bad = probe_rtsp_describe("127.0.0.1", port, "/onvif1", "admin", "errada", timeout=2.0)
        assert desc_bad.status_code == 401
    finally:
        srv.close()


def test_open_capture_lock_sets_per_camera_transport(monkeypatch):
    observed: list[str] = []

    class _FakeCap:
        def __init__(self, url, api, params=None):
            observed.append(os.environ.get("OPENCV_FFMPEG_CAPTURE_OPTIONS", ""))

    monkeypatch.setattr(opener.cv2, "VideoCapture", _FakeCap)
    t1 = threading.Thread(target=lambda: opener.open_capture("rtsp://127.0.0.1:554/a", "udp"))
    t2 = threading.Thread(target=lambda: opener.open_capture("rtsp://127.0.0.1:554/b", "tcp"))
    t1.start()
    t2.start()
    t1.join()
    t2.join()
    assert set(observed) == {"rtsp_transport;udp", "rtsp_transport;tcp"}
