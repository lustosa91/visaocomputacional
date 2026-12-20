"""Admin apaga eventos (lote ou um só) com foto da cena e recorte do rosto."""

from __future__ import annotations

from sqlmodel import Session, select

from app.models.entities import Auditoria, Evento, Pessoa, Rosto, normalize_person_name
from app.services.config_service import get_gallery_version
from tests.conftest import make_unit_vec
from tests.test_visitantes_e_exclusao import _camera, _evento_com_rosto, _login


def _evento_com_arquivos(s, cam, tmp_path, n: int, emb_seed: int):
    snap = tmp_path / f"snap{n}.jpg"
    rec = tmp_path / f"rec{n}.jpg"
    snap.write_bytes(b"x")
    rec.write_bytes(b"y")
    ev_id, r_id = _evento_com_rosto(s, cam, make_unit_vec(emb_seed), snapshot=str(snap))
    rosto = s.get(Rosto, r_id)
    rosto.recorte_path = str(rec)
    s.add(rosto)
    s.commit()
    return ev_id, r_id, snap, rec


def test_admin_exclui_eventos_em_lote_com_arquivos(app_client, tmp_path):
    client, _, engine = app_client
    with Session(engine) as s:
        cam = _camera(s)
        a, ra, snap_a, rec_a = _evento_com_arquivos(s, cam, tmp_path, 1, 3)
        b, rb, snap_b, rec_b = _evento_com_arquivos(s, cam, tmp_path, 2, 4)
        fica, _, snap_c, _ = _evento_com_arquivos(s, cam, tmp_path, 3, 5)
        p = Pessoa(nome="Diarista", nome_normalizado=normalize_person_name("Diarista"), tipo="visitante_frequente")
        s.add(p)
        s.commit()
        rosto_b = s.get(Rosto, rb)
        rosto_b.status, rosto_b.pessoa_id = "rotulado", p.id
        s.add(rosto_b)
        s.commit()
        versao_antes = get_gallery_version(s)

    csrf = _login(client)
    h = {"X-CSRF-Token": csrf}
    r = client.post("/api/eventos/excluir-lote", json={"evento_ids": [a, b], "simular": True}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json() == {"eventos": 2, "rostos_rotulados": 1}
    assert snap_a.exists()  # simular não apaga nada

    r = client.post("/api/eventos/excluir-lote", json={"evento_ids": [a, b]}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["eventos"] == 2

    with Session(engine) as s:
        restantes = [e.id for e in s.exec(select(Evento)).all()]
        assert restantes == [fica]
        assert s.get(Rosto, ra) is None and s.get(Rosto, rb) is None
        assert get_gallery_version(s) > versao_antes  # rosto rotulado saiu da galeria
        assert s.exec(select(Auditoria).where(Auditoria.acao == "excluir_eventos")).first() is not None
    assert not any(f.exists() for f in (snap_a, rec_a, snap_b, rec_b))
    assert snap_c.exists()


def test_excluir_eventos_exige_admin_e_csrf_e_ids_validos(app_client, tmp_path):
    client, _, engine = app_client
    with Session(engine) as s:
        cam = _camera(s)
        ev, _, _, _ = _evento_com_arquivos(s, cam, tmp_path, 1, 3)

    csrf = _login(client, "vis@casa.local")
    r = client.post("/api/eventos/excluir-lote", json={"evento_ids": [ev]}, headers={"X-CSRF-Token": csrf})
    assert r.status_code == 403

    csrf = _login(client)
    assert client.post("/api/eventos/excluir-lote", json={"evento_ids": [ev]}).status_code == 403
    r = client.post("/api/eventos/excluir-lote", json={"evento_ids": [ev, 9999]}, headers={"X-CSRF-Token": csrf})
    assert r.status_code == 404
    with Session(engine) as s:
        assert s.get(Evento, ev) is not None  # tudo ou nada


def test_paginas_mostram_botao_excluir_so_para_admin(app_client, tmp_path):
    client, _, engine = app_client
    with Session(engine) as s:
        cam = _camera(s)
        ev, _, _, _ = _evento_com_arquivos(s, cam, tmp_path, 1, 3)
    _login(client)
    assert 'id="btn-batch-delete"' in client.get("/eventos").text
    assert 'id="event-delete"' in client.get(f"/eventos/{ev}").text
    _login(client, "vis@casa.local")
    assert 'id="btn-batch-delete"' not in client.get("/eventos").text
    assert 'id="event-delete"' not in client.get(f"/eventos/{ev}").text
