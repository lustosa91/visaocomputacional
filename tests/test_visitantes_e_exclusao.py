"""Outras aparições do mesmo rosto (vincular em lote) e aviso de impacto ao excluir pessoa."""

from __future__ import annotations

import uuid

from sqlmodel import Session, select

from app.models.entities import (
    Camera,
    Evento,
    Pessoa,
    Rosto,
    embedding_to_bytes,
    normalize_person_name,
)
from tests.conftest import make_near_vec, make_unit_vec


def _login(client, email="admin@casa.local") -> str:
    client.cookies.clear()
    r = client.post("/api/auth/login", json={"email": email, "senha": "SenhaForte123!", "lembrar": False})
    assert r.status_code == 200
    return r.json()["csrf_token"]


def _camera(s: Session) -> int:
    cam = Camera(uuid=f"cam-{uuid.uuid4()}", nome="Portão", driver="icsee")
    s.add(cam)
    s.commit()
    s.refresh(cam)
    return cam.id


def _evento_com_rosto(s: Session, cam_id: int, emb, *, revisado=False, snapshot="snap.jpg") -> tuple[int, int]:
    ev = Evento(
        uuid=str(uuid.uuid4()),
        tipo="desconhecido",
        camera_id=cam_id,
        modo="dia",
        snapshot_path=snapshot,
        revisado=revisado,
    )
    s.add(ev)
    s.flush()
    r = Rosto(
        uuid=str(uuid.uuid4()),
        origem="evento",
        evento_id=ev.id,
        bbox="[0,0,10,10]",
        recorte_path="x.jpg",
        embedding=embedding_to_bytes(emb),
        embedding_model="buffalo_l",
        modo="dia",
        det_score=0.9,
        quality_score=0.9,
        status="pendente",
    )
    s.add(r)
    s.commit()
    return ev.id, r.id


def test_semelhantes_lista_so_eventos_pendentes_do_mesmo_rosto(app_client):
    client, _, engine = app_client
    entregador = make_unit_vec(7)
    with Session(engine) as s:
        cam = _camera(s)
        base, _ = _evento_com_rosto(s, cam, entregador)
        parecido_1, _ = _evento_com_rosto(s, cam, make_near_vec(entregador, 0.02, seed=1))
        parecido_2, _ = _evento_com_rosto(s, cam, make_near_vec(entregador, 0.02, seed=2))
        _ja_revisado, _ = _evento_com_rosto(s, cam, make_near_vec(entregador, 0.02, seed=3), revisado=True)
        _outra_pessoa, _ = _evento_com_rosto(s, cam, make_unit_vec(99))

    _login(client)
    r = client.get(f"/api/eventos/{base}/semelhantes")
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["disponivel"] is True
    ids = [i["evento_id"] for i in data["itens"]]
    assert sorted(ids) == sorted([parecido_1, parecido_2])
    assert all(i["score"] >= data["limiar"] for i in data["itens"])
    assert data["itens"] == sorted(data["itens"], key=lambda i: i["score"], reverse=True)


def test_semelhantes_evento_sem_rosto_e_acesso_restrito_a_admin(app_client):
    client, _, engine = app_client
    with Session(engine) as s:
        cam = _camera(s)
        ev = Evento(uuid="sem-rosto", tipo="desconhecido", camera_id=cam, modo="dia", snapshot_path="")
        s.add(ev)
        s.commit()
        s.refresh(ev)
        ev_id = ev.id

    _login(client)
    r = client.get(f"/api/eventos/{ev_id}/semelhantes")
    assert r.status_code == 200 and r.json() == {"evento_id": ev_id, "disponivel": False, "itens": []}
    assert client.get("/api/eventos/999999/semelhantes").status_code == 404

    _login(client, "vis@casa.local")
    assert client.get(f"/api/eventos/{ev_id}/semelhantes").status_code == 403


def test_vincular_aparicoes_em_lote_ensina_a_galeria(app_client):
    client, _, engine = app_client
    emb = make_unit_vec(11)
    with Session(engine) as s:
        cam = _camera(s)
        base, _ = _evento_com_rosto(s, cam, emb)
        outro, outro_rosto = _evento_com_rosto(s, cam, make_near_vec(emb, 0.02, seed=5))
        p = Pessoa(nome="Diarista", nome_normalizado=normalize_person_name("Diarista"), tipo="visitante_frequente")
        s.add(p)
        s.commit()
        s.refresh(p)
        pid = p.id

    csrf = _login(client)
    itens = client.get(f"/api/eventos/{base}/semelhantes").json()["itens"]
    r = client.post(
        "/api/eventos/revisar-lote",
        json={"evento_ids": [i["evento_id"] for i in itens], "pessoa_id": pid},
        headers={"X-CSRF-Token": csrf},
    )
    assert r.status_code == 200, r.text
    with Session(engine) as s:
        rosto = s.get(Rosto, outro_rosto)
        assert rosto.status == "rotulado" and rosto.pessoa_id == pid
        assert s.get(Evento, outro).revisado is True
    # já revisado: não aparece mais como pendente
    assert client.get(f"/api/eventos/{base}/semelhantes").json()["itens"] == []


def test_impacto_da_exclusao_conta_eventos_que_perdem_a_foto(app_client):
    client, _, engine = app_client
    with Session(engine) as s:
        cam = _camera(s)
        p = Pessoa(nome="Henrique", nome_normalizado=normalize_person_name("Henrique"), tipo="morador")
        s.add(p)
        s.commit()
        s.refresh(p)
        pid = p.id
        for k in range(3):
            ev_id, r_id = _evento_com_rosto(s, cam, make_unit_vec(30 + k), snapshot="foto.jpg" if k < 2 else "")
            ev = s.get(Evento, ev_id)
            ev.pessoa_id = pid
            ev.revisado = True
            rosto = s.get(Rosto, r_id)
            rosto.status = "rotulado"
            rosto.pessoa_id = pid
            s.add_all([ev, rosto])
        s.commit()

    _login(client)
    r = client.get(f"/api/pessoas/{pid}/impacto-exclusao")
    assert r.status_code == 200, r.text
    assert r.json() == {
        "pessoa_id": pid,
        "nome": "Henrique",
        "rostos": 3,
        "rostos_de_eventos": 3,
        "eventos": 3,
        "eventos_com_imagem": 2,
    }
    # só consulta: nada foi apagado
    with Session(engine) as s:
        assert s.get(Pessoa, pid) is not None
        assert len(s.exec(select(Rosto).where(Rosto.pessoa_id == pid)).all()) == 3

    assert client.get("/api/pessoas/999999/impacto-exclusao").status_code == 404
    _login(client, "vis@casa.local")
    assert client.get(f"/api/pessoas/{pid}/impacto-exclusao").status_code == 403


def test_paginas_usam_o_aviso_de_impacto(app_client):
    client, _, engine = app_client
    with Session(engine) as s:
        cam = _camera(s)
        ev_id, _ = _evento_com_rosto(s, cam, make_unit_vec(5))
        p = Pessoa(nome="Ana", nome_normalizado=normalize_person_name("Ana"), tipo="morador")
        s.add(p)
        s.commit()
        s.refresh(p)
        pid = p.id
    _login(client)
    pagina_evento = client.get(f"/eventos/{ev_id}").text
    assert "similar-search" in pagina_evento and "/semelhantes" in pagina_evento
    for url in ("/admin/pessoas", f"/admin/pessoas/{pid}"):
        assert "excluirPessoaComAviso" in client.get(url).text
    assert "impacto-exclusao" in client.get("/static/js/app.js").text
