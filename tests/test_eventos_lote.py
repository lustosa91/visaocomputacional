"""Testes de revisão em lote na tela e API de Eventos."""

from __future__ import annotations

from sqlmodel import Session, select

from app.models.entities import (
    Auditoria,
    Camera,
    Evento,
    Pessoa,
    Rosto,
    embedding_to_bytes,
)
from app.services.config_service import get_gallery_version
from tests.conftest import make_unit_vec


def _login(client, email: str, senha: str) -> str:
    client.cookies.clear()
    r = client.post("/api/auth/login", json={"email": email, "senha": senha})
    assert r.status_code == 200
    return r.json()["csrf_token"]


def test_events_batch_review_api_and_ui(app_client):
    client, _, engine = app_client
    csrf = _login(client, "admin@casa.local", "SenhaForte123!")

    with Session(engine) as s:
        p = Pessoa(nome="Lucas", nome_normalizado="lucas", tipo="morador")
        cam = Camera(uuid="cam-lote", nome="Entrada", driver="yoosee", habilitada=False)
        s.add_all([p, cam])
        s.commit()
        s.refresh(p)
        s.refresh(cam)

        ev1 = Evento(uuid="ev-lote-1", tipo="desconhecido", camera_id=cam.id, modo="dia", snapshot_path="")
        ev2 = Evento(uuid="ev-lote-2", tipo="desconhecido", camera_id=cam.id, modo="dia", snapshot_path="")
        ev3 = Evento(uuid="ev-lote-3", tipo="desconhecido", camera_id=cam.id, modo="dia", snapshot_path="")
        s.add_all([ev1, ev2, ev3])
        s.commit()
        for e in (ev1, ev2, ev3):
            s.refresh(e)

        r1 = Rosto(
            uuid="r-lote-1", origem="evento", evento_id=ev1.id, bbox="[0,0,10,10]",
            recorte_path="l1.jpg", embedding=embedding_to_bytes(make_unit_vec(1)),
            embedding_model="buffalo_l", modo="dia", det_score=0.9, quality_score=0.9, status="pendente",
        )
        r2 = Rosto(
            uuid="r-lote-2", origem="evento", evento_id=ev2.id, bbox="[0,0,10,10]",
            recorte_path="l2.jpg", embedding=embedding_to_bytes(make_unit_vec(2)),
            embedding_model="buffalo_l", modo="dia", det_score=0.9, quality_score=0.9, status="pendente",
        )
        r3 = Rosto(
            uuid="r-lote-3", origem="evento", evento_id=ev3.id, bbox="[0,0,10,10]",
            recorte_path="l3.jpg", embedding=embedding_to_bytes(make_unit_vec(3)),
            embedding_model="buffalo_l", modo="dia", det_score=0.9, quality_score=0.9, status="pendente",
        )
        s.add_all([r1, r2, r3])
        s.commit()
        p_id = p.id
        ev_ids = [ev1.id, ev2.id, ev3.id]
        r_ids = [r1.id, r2.id, r3.id]
        v0 = get_gallery_version(s)

    # Página /eventos exibe barra de lote para admin
    html_adm = client.get("/eventos").text
    assert 'id="batch-review-bar"' in html_adm

    # Tudo-ou-nada: ID inexistente -> 400 sem alterar ev1
    r_bad = client.post(
        "/api/eventos/revisar-lote",
        json={"evento_ids": [ev_ids[0], 999999], "pessoa_id": p_id},
        headers={"X-CSRF-Token": csrf},
    )
    assert r_bad.status_code == 400
    with Session(engine) as s:
        assert s.get(Evento, ev_ids[0]).revisado is False

    # Sem CSRF -> 403
    assert (
        client.post(
            "/api/eventos/revisar-lote",
            json={"evento_ids": [ev_ids[0]], "pessoa_id": p_id},
        ).status_code
        == 403
    )

    # Lote confirmando pessoa em ev1 e ev2
    r_ok = client.post(
        "/api/eventos/revisar-lote",
        json={"evento_ids": ev_ids[:2], "pessoa_id": p_id},
        headers={"X-CSRF-Token": csrf},
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["atualizados"] == 2

    with Session(engine) as s:
        assert s.get(Evento, ev_ids[0]).pessoa_id == p_id
        assert s.get(Evento, ev_ids[1]).revisado is True
        assert s.get(Rosto, r_ids[0]).status == "rotulado"
        assert s.get(Rosto, r_ids[1]).pessoa_id == p_id
        assert get_gallery_version(s) == v0 + 1
        assert s.exec(select(Auditoria).where(Auditoria.acao == "revisar_eventos_lote")).first() is not None

    # Lote marcando ev3 como desconhecido
    r_unk = client.post(
        "/api/eventos/revisar-lote",
        json={"evento_ids": [ev_ids[2]], "pessoa_id": None},
        headers={"X-CSRF-Token": csrf},
    )
    assert r_unk.status_code == 200
    with Session(engine) as s:
        assert s.get(Evento, ev_ids[2]).revisado is True
        assert s.get(Rosto, r_ids[2]).status == "ignorado"

    # Visualizador não vê barra na UI e recebe 403 na API
    csrf_v = _login(client, "vis@casa.local", "SenhaForte123!")
    html_vis = client.get("/eventos").text
    assert 'id="batch-review-bar"' not in html_vis
    assert (
        client.post(
            "/api/eventos/revisar-lote",
            json={"evento_ids": [ev_ids[0]], "pessoa_id": None},
            headers={"X-CSRF-Token": csrf_v},
        ).status_code
        == 403
    )
