from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

from sqlmodel import Session, select

from app.models.entities import Camera, Evento, FonteFotos, Pessoa
from app.services.config_service import (
    ALERT_PAUSE_KEY,
    alert_status,
    event_alerts_enabled,
    get_effective_config,
)
from tests.test_api_and_mvc import _login


def test_historico_por_dia_local_paginas_e_retorno(app_client):
    client, _, engine = app_client
    _login(client, "admin@casa.local", "SenhaForte123!")
    day = datetime(2026, 12, 20, 3, tzinfo=timezone.utc)
    with Session(engine) as session:
        camera = Camera(uuid="camera-fluxo-ux", nome="Porta", driver="local")
        session.add(camera)
        session.flush()
        for index in range(31):
            session.add(Evento(
                uuid=f"dia-local-{index}", tipo="desconhecido", camera_id=camera.id, modo="dia",
                snapshot_path="", ocorrido_em=day + timedelta(minutes=index),
            ))
        for index, instant in enumerate((day - timedelta(microseconds=1), day + timedelta(days=1))):
            session.add(Evento(
                uuid=f"fora-dia-{index}", tipo="desconhecido", camera_id=camera.id, modo="dia",
                snapshot_path="", ocorrido_em=instant,
            ))
        session.commit()
        first_id = session.exec(select(Evento.id).where(Evento.uuid == "dia-local-0")).one()

    assert client.get("/eventos", params={"dia": "", "alerta": ""}).status_code == 200
    filters = {"dia": "2026-12-20", "tipo": "desconhecido"}
    first = client.get("/eventos", params=filters)
    assert "Eventos (31)" in first.text
    assert "Página 1 de 2" in first.text
    second = client.get("/eventos", params={**filters, "page": 2})
    assert "Página 2 de 2" in second.text
    assert f'/eventos/{first_id}?voltar=' in second.text
    back = "/eventos?" + urlencode({**filters, "page": 2})
    detail = client.get(f"/eventos/{first_id}", params={"voltar": back})
    assert f'href="{back.replace("&", "&amp;")}"' in detail.text
    assert client.get("/eventos", params={"dia": "inválido"}).status_code == 400


def test_pausa_expira_sem_alterar_configuracao_global(app_client, monkeypatch):
    client, settings, engine = app_client
    csrf = _login(client, "admin@casa.local", "SenhaForte123!")
    headers = {"X-CSRF-Token": csrf}
    now = datetime(2026, 12, 20, 15, tzinfo=timezone.utc)
    monkeypatch.setattr("app.services.config_service.utc_now", lambda: now)
    response = client.patch("/api/config/alertas/pausa", json={"minutos": 30}, headers=headers)
    assert response.status_code == 200, response.text
    assert response.json()["estado"] == "pausados"
    assert response.json()["segundos_restantes"] == 1800
    with Session(engine) as session:
        cfg = get_effective_config(session, settings)
        assert cfg["alerts_enabled"] is True
        assert cfg[ALERT_PAUSE_KEY] == now + timedelta(minutes=30)
    assert not event_alerts_enabled(cfg, now)
    assert client.get("/api/config/alertas").json()["estado"] == "pausados"
    monkeypatch.setattr("app.services.config_service.utc_now", lambda: now + timedelta(minutes=30))
    assert alert_status(cfg, settings.timezone)["estado"] == "ativos"
    assert event_alerts_enabled(cfg, now + timedelta(minutes=30))
    assert not event_alerts_enabled({**cfg, "alerts_enabled": False}, now + timedelta(hours=1))
    assert client.patch("/api/config/alertas/pausa", json={"minutos": None}, headers=headers).json() == {
        "estado": "ativos"
    }


def test_cadastrar_visitante_no_alerta_e_trocar_fonte(app_client):
    client, settings, engine = app_client
    csrf = _login(client, "admin@casa.local", "SenhaForte123!")
    headers = {"X-CSRF-Token": csrf}
    with Session(engine) as session:
        camera = Camera(uuid="camera-alerta-ux", nome="Entrada", driver="local")
        old = FonteFotos(tipo="drive", nome="Fotos antigas", folder_id="teste-ux", ativo=True)
        session.add_all([camera, old])
        session.flush()
        ev = Evento(uuid="alerta-ux", tipo="desconhecido", camera_id=camera.id, modo="dia", snapshot_path="")
        session.add(ev)
        session.commit()
        event_id, old_id = ev.id, old.id

    new_person = {"nova_pessoa": {"nome": "Visita Teste", "tipo": "visitante_frequente"}}
    assert client.post("/api/eventos/99999/revisar", json=new_person, headers=headers).status_code == 404
    with Session(engine) as session:
        assert session.exec(select(Pessoa).where(Pessoa.nome == "Visita Teste")).first() is None
    response = client.post(f"/api/eventos/{event_id}/revisar", json=new_person, headers=headers)
    assert response.status_code == 200, response.text
    assert response.json()["recorte_vinculado"] is False
    assert client.get(f"/api/eventos/{event_id}").json()["pessoa_nome"] == "Visita Teste"

    folder = settings.allowed_local_roots[0] / "Outra pasta"
    folder.mkdir()
    new_source = {"tipo": "local", "caminho": str(folder), "substituir_fonte_id": old_id}
    response = client.post("/api/fontes", json=new_source, headers=headers)
    assert response.status_code == 200, response.text
    new_id = response.json()["id"]
    with Session(engine) as session:
        assert not session.get(FonteFotos, old_id).ativo
        assert session.get(FonteFotos, new_id).ativo
    response = client.patch(
        f"/api/fontes/{old_id}", json={"ativo": True, "substituir_fonte_id": new_id}, headers=headers
    )
    assert response.status_code == 200, response.text
    with Session(engine) as session:
        assert session.get(FonteFotos, old_id).ativo
        assert not session.get(FonteFotos, new_id).ativo
