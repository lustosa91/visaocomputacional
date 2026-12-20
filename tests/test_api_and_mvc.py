"""Testes de API, CSRF, RBAC, redirecionamentos 301, ações em lote, 409 sync e WebSocket."""

from __future__ import annotations

import pytest
from sqlmodel import Session, select

from app.models.entities import (
    Auditoria,
    Camera,
    Evento,
    FonteFotos,
    Foto,
    Pessoa,
    Rosto,
    embedding_to_bytes,
)
from app.services.config_service import get_gallery_version
from tests.conftest import make_unit_vec


def _login(client, email: str, senha: str) -> str:
    client.cookies.clear()
    resp = client.post("/api/auth/login", json={"email": email, "senha": senha})
    assert resp.status_code == 200
    return resp.json()["csrf_token"]


def test_health_no_auth_and_auth_guards(app_client):
    client, _, _ = app_client
    assert client.get("/health").json() == {"status": "ok"}
    assert client.get("/api/eventos").status_code == 401
    page_resp = client.get("/eventos", follow_redirects=False)
    assert page_resp.status_code == 303
    assert page_resp.headers["location"].startswith("/login")


def test_csrf_rejection_rbac_and_301_redirects(app_client):
    client, _, _ = app_client

    # Login como visualizador
    csrf_v = _login(client, "vis@casa.local", "SenhaForte123!")
    assert client.get("/").status_code == 200
    assert client.get("/eventos").status_code == 200
    assert client.get("/admin").status_code == 403
    assert client.get("/admin/rotular").status_code == 403
    assert client.get("/admin/desempenho").status_code == 403
    assert client.get("/admin/config").status_code == 403
    assert client.post("/api/pessoas", json={"nome": "X", "tipo": "morador"}, headers={"X-CSRF-Token": csrf_v}).status_code == 403

    # Logout e login como admin
    assert client.post("/api/auth/logout", headers={"X-CSRF-Token": csrf_v}).status_code == 200
    csrf_a = _login(client, "admin@casa.local", "SenhaForte123!")

    # Sem CSRF -> 403
    assert client.post("/api/pessoas", json={"nome": "Maria", "tipo": "morador"}).status_code == 403

    # Com CSRF -> 200
    r = client.post("/api/pessoas", json={"nome": "Maria", "tipo": "morador"}, headers={"X-CSRF-Token": csrf_a})
    assert r.status_code == 200

    # Redirecionamentos 301 das rotas antigas
    for old, new in (
        ("/rotular", "/admin/rotular"),
        ("/pessoas", "/admin/pessoas"),
        ("/enviar", "/admin/enviar"),
        ("/desempenho", "/admin/desempenho"),
        ("/config", "/admin/config"),
    ):
        resp = client.get(old, follow_redirects=False)
        assert resp.status_code == 301
        assert resp.headers["location"] == new

    # Páginas Bootstrap renderizam 200 para admin
    for path in (
        "/",
        "/eventos",
        "/conta",
        "/admin",
        "/admin/cameras",
        "/admin/cameras/nova",
        "/admin/cameras/descobrir",
        "/admin/usuarios",
        "/admin/rotular",
        "/admin/pessoas",
        "/admin/enviar",
        "/admin/fontes",
        "/admin/desempenho",
        "/admin/config",
        "/admin/sistema",
        "/admin/auditoria",
    ):
        assert client.get(path).status_code == 200


def test_batch_label_all_or_nothing_and_event_review(app_client):
    client, settings, engine = app_client
    csrf = _login(client, "admin@casa.local", "SenhaForte123!")

    with Session(engine) as s:
        p = Pessoa(nome="Ana", nome_normalizado="ana", tipo="morador")
        cam = Camera(uuid="cam-api-1", nome="Portão", driver="yoosee")
        s.add(p)
        s.add(cam)
        fonte = s.exec(select(FonteFotos)).first()
        foto = Foto(fonte_id=fonte.id, id_externo="f.jpg", nome_arquivo="f.jpg", status="ok")
        s.add(foto)
        s.commit()
        s.refresh(p)
        s.refresh(cam)
        s.refresh(foto)

        r1 = Rosto(
            uuid="r101", origem="fonte", foto_id=foto.id, bbox="[0,0,10,10]", recorte_path="r1.jpg",
            embedding=embedding_to_bytes(make_unit_vec(1)), embedding_model="buffalo_l",
            embedding_cinza=embedding_to_bytes(make_unit_vec(1)), modo="dia",
            det_score=0.9, quality_score=0.9, status="pendente",
        )
        ev = Evento(
            uuid="ev101", tipo="desconhecido", camera_id=cam.id,
            modo="dia", snapshot_path="", revisado=False,
        )
        s.add(r1)
        s.add(ev)
        s.commit()
        s.refresh(r1)
        s.refresh(ev)
        p_id, r1_id, ev_id = p.id, r1.id, ev.id
        v0 = get_gallery_version(s)

    bad = client.post(
        "/api/rostos/rotular",
        json={"rosto_ids": [r1_id, 999999], "pessoa_id": p_id},
        headers={"X-CSRF-Token": csrf},
    )
    assert bad.status_code == 400
    with Session(engine) as s:
        assert s.get(Rosto, r1_id).status == "pendente"
        assert get_gallery_version(s) == v0

    ok = client.post(
        "/api/rostos/rotular",
        json={"rosto_ids": [r1_id], "pessoa_id": p_id},
        headers={"X-CSRF-Token": csrf},
    )
    assert ok.status_code == 200
    with Session(engine) as s:
        assert s.get(Rosto, r1_id).status == "rotulado"
        assert get_gallery_version(s) == v0 + 1
        assert s.exec(select(Auditoria).where(Auditoria.acao == "rotular")).first() is not None

    rev = client.post(
        f"/api/eventos/{ev_id}/revisar",
        json={"pessoa_id": p_id},
        headers={"X-CSRF-Token": csrf},
    )
    assert rev.status_code == 200
    assert rev.json()["revisado"] is True


def test_concurrent_sync_returns_409(app_client):
    client, _, _ = app_client
    csrf = _login(client, "admin@casa.local", "SenhaForte123!")
    sync_svc = client.app.state.sync_service
    sync_svc._lock.acquire()
    sync_svc._active_execucao_id = 42
    try:
        resp = client.post("/api/sync", json={}, headers={"X-CSRF-Token": csrf})
        assert resp.status_code == 409
    finally:
        sync_svc._active_execucao_id = None
        sync_svc._lock.release()


def test_websocket_rejects_unauthenticated_with_1008(app_client):
    client, _, _ = app_client
    from starlette.websockets import WebSocketDisconnect

    client.cookies.clear()
    with pytest.raises(WebSocketDisconnect) as exc:
        with client.websocket_connect("/ws/eventos"):
            pass
    assert exc.value.code == 1008
