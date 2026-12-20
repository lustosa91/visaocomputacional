"""Testes de usuários, proteção do último admin, senha temporária e acesso por câmera (404)."""

from __future__ import annotations

from sqlmodel import Session

from app.models.entities import Camera, Evento


def _login(client, email: str, senha: str) -> str:
    client.cookies.clear()
    r = client.post("/api/auth/login", json={"email": email, "senha": senha})
    assert r.status_code == 200
    return r.json()["csrf_token"]


def test_user_rules_and_per_camera_404_isolation(app_client):
    client, _, engine = app_client
    csrf_a = _login(client, "admin@casa.local", "SenhaForte123!")

    with Session(engine) as s:
        c1 = Camera(uuid="c1", nome="Portão", driver="yoosee", habilitada=False)
        c2 = Camera(uuid="c2", nome="Garagem", driver="yoosee", habilitada=False)
        s.add_all([c1, c2])
        s.commit()
        s.refresh(c1)
        s.refresh(c2)
        ev1 = Evento(uuid="ev-c1", tipo="desconhecido", camera_id=c1.id, modo="dia", snapshot_path="")
        ev2 = Evento(uuid="ev-c2", tipo="desconhecido", camera_id=c2.id, modo="dia", snapshot_path="")
        s.add_all([ev1, ev2])
        s.commit()
        s.refresh(ev1)
        s.refresh(ev2)
        c1_id, c2_id, ev1_id, ev2_id = c1.id, c2.id, ev1.id, ev2.id

    # Criar visualizador com acesso apenas à câmera c1 e senha temporária
    r_create = client.post(
        "/api/usuarios",
        json={
            "email": "restrito@casa.local",
            "nome": "Restrito",
            "papel": "visualizador",
            "gerar_temporaria": True,
            "exigir_troca": True,
            "acesso_todas_cameras": False,
            "camera_ids": [c1_id],
        },
        headers={"X-CSRF-Token": csrf_a},
    )
    assert r_create.status_code == 201
    temp_pwd = r_create.json()["senha_temporaria"]
    assert len(temp_pwd) == 14

    # Não pode desativar último admin (admin@casa.local)
    users = client.get("/api/usuarios").json()
    admin_id = next(u["id"] for u in users if u["email"] == "admin@casa.local")
    assert (
        client.patch(
            f"/api/usuarios/{admin_id}",
            json={"ativo": False},
            headers={"X-CSRF-Token": csrf_a},
        ).status_code
        == 400
    )

    # Entrar como restrito: bloqueado até trocar senha
    client.cookies.clear()
    r_login = client.post("/api/auth/login", json={"email": "restrito@casa.local", "senha": temp_pwd})
    assert r_login.status_code == 200
    assert r_login.json()["trocar_senha"] is True
    csrf_r = r_login.json()["csrf_token"]
    assert client.get("/api/cameras").status_code == 403

    # Trocar senha
    assert (
        client.post(
            "/api/conta/trocar-senha",
            json={"senha_atual": temp_pwd, "senha_nova": "NovaSenhaSegura!2026"},
            headers={"X-CSRF-Token": csrf_r},
        ).status_code
        == 200
    )

    # Agora vê apenas c1 e ev1; c2 e ev2 retornam 404
    cams = client.get("/api/cameras").json()
    assert [c["id"] for c in cams] == [c1_id]
    assert client.get(f"/api/cameras/{c2_id}").status_code == 404
    assert client.get(f"/api/cameras/{c2_id}/snapshot").status_code == 404
    assert client.get(f"/stream/{c2_id}.mjpeg").status_code == 404

    evs = client.get("/api/eventos").json()["items"]
    assert [e["id"] for e in evs] == [ev1_id]
    assert client.get(f"/api/eventos/{ev2_id}").status_code == 404
