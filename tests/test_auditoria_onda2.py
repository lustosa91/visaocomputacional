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


def test_o01_sql_pagination_no_blobs_and_retention_no_n_plus_1(app_client):
    import io
    from datetime import timedelta

    from PIL import Image
    from sqlmodel import Session

    from app.db.maintenance import run_daily_retention
    from app.models.entities import Camera, Evento, FonteFotos, Foto, Rosto
    from app.services.faces_service import list_faces
    from app.services.sources_service import list_sync_history
    from app.services.system_service import get_admin_dashboard_data, list_audit_entries
    from app.sources.upload import process_uploaded_bytes
    from app.timeutil import utc_now

    client, settings, engine = app_client
    client.cookies.clear()
    client.post("/api/auth/login", json={"email": "admin@casa.local", "senha": "SenhaForte123!"})

    with Session(engine) as sess:
        cam = Camera(uuid="cam-o01-uuid", nome="Cam O01", driver="yoosee", habilitada=True)
        sess.add(cam)
        sess.flush()
        fonte = sess.exec(select(FonteFotos).where(FonteFotos.tipo == "upload")).first()
        assert fonte is not None
        foto = Foto(fonte_id=fonte.id, id_externo="x1", nome_arquivo="x1.jpg", sha256="abc123", status="ok")
        sess.add(foto)
        sess.flush()
        for idx in range(5):
            sess.add(
                Rosto(
                    uuid=f"rosto-o01-{idx}",
                    origem="fonte",
                    foto_id=foto.id,
                    modo="dia",
                    bbox="[0,0,10,10]",
                    recorte_path="",
                    embedding=b"\x00" * 2048,
                    embedding_cinza=b"\x00" * 2048,
                    embedding_model="buffalo_l",
                    det_score=0.9,
                    quality_score=0.5 + idx * 0.05,
                    cluster_id=1 if idx < 3 else 2,
                    status="pendente",
                )
            )
        old_evt = Evento(
            uuid="evt-o01-uuid",
            camera_id=cam.id,
            tipo="desconhecido",
            modo="dia",
            ocorrido_em=utc_now() - timedelta(days=90),
            snapshot_path="",
        )
        sess.add(old_evt)
        sess.flush()
        sess.add(
            Rosto(
                uuid="rosto-o01-evt",
                origem="evento",
                evento_id=old_evt.id,
                modo="dia",
                bbox="[0,0,10,10]",
                recorte_path="",
                embedding=b"\x00" * 2048,
                embedding_model="buffalo_l",
                det_score=0.8,
                quality_score=0.4,
                status="pendente",
            )
        )
        sess.commit()

    with Session(engine) as sess:
        faces_p1 = list_faces(sess, page=1, page_size=2)
        faces_p2 = list_faces(sess, page=2, page_size=2)
        assert faces_p1["total"] >= 5
        assert len(faces_p1["items"]) == 2
        assert len(faces_p2["items"]) == 2
        assert faces_p1["items"][0]["id"] != faces_p2["items"][0]["id"]

        aud = list_audit_entries(sess, page=1, page_size=2)
        assert "total" in aud and "items" in aud
        sync_hist = list_sync_history(sess, page=1, page_size=2)
        assert "total" in sync_hist and "items" in sync_hist
        dash = get_admin_dashboard_data(sess, settings, None)
        assert dash["rostos_pendentes"] >= 5

        buf = io.BytesIO()
        Image.new("RGB", (32, 32), color=(5, 10, 15)).save(buf, format="JPEG")
        up = process_uploaded_bytes([("o01.jpg", buf.getvalue())], settings, sess)
        assert len(up["accepted_paths"]) == 1

    ret = run_daily_retention(settings, engine, retencao_dias=30)
    assert ret["eventos_removidos"] >= 1
    assert client.get("/api/avaliacao/historico?page=1&page_size=2").status_code == 200


def test_o02_maintenance_no_services_import_and_night_recalc(app_client):
    import ast
    from datetime import datetime, timezone
    from pathlib import Path

    from sqlmodel import Session

    from app.db.maintenance import run_maintenance_if_due
    from app.models.entities import Configuracao
    from app.sources.sync import recalculate_night_embeddings
    from tests.conftest import FakeFaceEngine

    maint_path = Path("app/db/maintenance.py")
    tree = ast.parse(maint_path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("app.services")
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            assert not mod.startswith("app.services")

    _, settings, engine = app_client
    with Session(engine) as sess:
        sess.add(Configuracao(chave="retencao_dias", valor="45"))
        sess.commit()

    # Força horário >= 03:00 local (12:00 UTC -> 09:00 America/Sao_Paulo)
    now_utc = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
    res = run_maintenance_if_due(settings, engine, now_utc=now_utc)
    assert res["backup"] is True and res["retencao"] is True

    updated = recalculate_night_embeddings(settings, engine, face_engine_factory=FakeFaceEngine)
    assert updated == 0


def test_s03_mask_xff_rightmost_proto_and_hide_internal_fields(app_client):
    from fastapi import Response
    from sqlmodel import Session
    from starlette.requests import Request

    from app.config import mask_secret_url
    from app.models.entities import Camera, Evento, Usuario
    from app.security.deps import get_client_ip
    from app.security.sessions import set_session_cookie

    client, settings, engine = app_client
    settings.trusted_proxies = "127.0.0.1,testclient"

    # 1) Máscara iCSee (_password=) e rtsps://
    assert "••••" in mask_secret_url("rtsp://192.168.1.50:554/user=admin&_password=Segredo123&channel=1")
    assert "Segredo123" not in mask_secret_url("rtsp://192.168.1.50:554/user=admin&_password=Segredo123&channel=1")
    assert "••••" in mask_secret_url("rtsps://admin:Senha123@192.168.1.50:554/onvif1")

    # 2) XFF aceito apenas de proxy confiável
    scope = {
        "type": "http",
        "method": "GET",
        "path": "/",
        "scheme": "http",
        "headers": [
            (b"x-forwarded-for", b"192.168.1.88, 10.0.0.1"),
            (b"x-forwarded-proto", b"https"),
        ],
        "client": ("127.0.0.1", 12345),
        "app": client.app,
    }
    req = Request(scope)
    assert get_client_ip(req) == "192.168.1.88"

    # 3) X-Forwarded-Proto marca Secure no cookie
    resp = Response()
    set_session_cookie(resp, "tok", lembrar=False, settings=settings, request=req)
    assert "Secure" in resp.headers.get("set-cookie", "")

    # 4) Visualizador não vê campos de rede e detalhe de evento não expõe snapshot_path
    with Session(engine) as sess:
        cam = Camera(uuid="cam-s03-uuid", nome="Cam S03", driver="yoosee", host="192.168.1.60", usuario="admin", habilitada=True)
        sess.add(cam)
        sess.flush()
        ev = Evento(
            uuid="evt-s03-uuid",
            camera_id=cam.id,
            tipo="desconhecido",
            modo="dia",
            snapshot_path="C:\\VisaoData\\events\\segredo.jpg",
        )
        sess.add(ev)
        viewer = sess.exec(select(Usuario).where(Usuario.papel == "visualizador")).first()
        assert viewer is not None
        sess.commit()
        cam_id = cam.id
        ev_id = ev.id

    client.cookies.clear()
    client.post("/api/auth/login", json={"email": "vis@casa.local", "senha": "SenhaForte123!"})
    cams = client.get("/api/cameras").json()
    cam_v = next(c for c in cams if c["id"] == cam_id)
    assert "host" not in cam_v and "url_mascarada" not in cam_v
    ev_detail = client.get(f"/api/eventos/{ev_id}").json()
    assert "snapshot_path" not in ev_detail


def test_s04_upload_xss_ws_revalidation_drive_id_and_rtsp_crlf(app_client, monkeypatch, tmp_path):
    from pathlib import Path

    import pytest

    from app.cameras.rtsp_probe import _send_rtsp_request
    from app.controllers.api import ws_controller
    from app.sources.base import SourceFile
    from app.sources.drive import DrivePhotoSource

    client, settings, _ = app_client

    # 1) RTSP CRLF rejeitado
    with pytest.raises(ValueError):
        _send_rtsp_request(None, "OPTIONS", "rtsp://127.0.0.1/onvif1\r\nInjected: 1", 1)  # type: ignore[arg-type]

    # 2) Drive file_id com path traversal rejeitado
    drv = DrivePhotoSource(
        folder_id="f1",
        sa_path=tmp_path / "sa.json",
        cache_dir=tmp_path / "cache",
        service=object(),
    )
    with pytest.raises(ValueError):
        drv.materialize_file(
            SourceFile(id_externo="../../evil", nome_arquivo="x.exe", caminho_relativo="")
        )

    # 3) upload.html não usa innerHTML para mensagens de erro/resultado
    up_html = Path("app/views/templates/pages/upload.html").read_text(encoding="utf-8")
    assert "fb.innerHTML" not in up_html

    # 4) WS revalida por tempo mesmo com cliente enviando ping contínuo < 5s
    monkeypatch.setattr(ws_controller, "_REVALIDATE_INTERVAL_S", 0.05)
    client.cookies.clear()
    login = client.post("/api/auth/login", json={"email": "admin@casa.local", "senha": "SenhaForte123!"})
    csrf = login.json()["csrf_token"]

    with client.websocket_connect("/ws/eventos") as ws:
        ws.send_text("ping")
        # Faz logout revogando a sessão no servidor
        assert client.post("/api/auth/logout", headers={"X-CSRF-Token": csrf}).status_code == 200
        # Continua enviando mensagens rápidas (< 5s); deve ser desconectado após 0.05s
        import time as _t

        _t.sleep(0.08)
        ws.send_text("ping")
        with pytest.raises(Exception):
            ws.receive_text()
