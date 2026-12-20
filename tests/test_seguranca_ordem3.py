"""Testes da Ordem 3: segurança rápida (XSS, RBAC, logs, cookie Secure, cabeçalhos, /docs)."""

from __future__ import annotations

import logging
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
from fastapi.testclient import TestClient
from sqlmodel import Session

from app.config import Settings
from app.db.session import dispose_engine, get_engine, get_session
from app.imageio import write_image
from app.logging_config import SecretMaskingFilter, SecretMaskingFormatter
from app.main import create_app
from app.models.entities import (
    Camera,
    Evento,
    FonteFotos,
    Foto,
    Pessoa,
    Rosto,
    UsuarioCamera,
    embedding_to_bytes,
)
from tests.conftest import make_unit_vec


def _login(client, email: str, senha: str) -> str:
    client.cookies.clear()
    r = client.post("/api/auth/login", json={"email": email, "senha": senha})
    assert r.status_code == 200
    return r.json()["csrf_token"]


def test_rbac_visualizador_rostos_e_pessoas(app_client):
    client, settings, engine = app_client
    _login(client, "admin@casa.local", "SenhaForte123!")

    crop_fonte = settings.faces_dir / "rf.jpg"
    crop_ev1 = settings.faces_dir / "re1.jpg"
    crop_ev2 = settings.faces_dir / "re2.jpg"
    import numpy as np

    dummy = np.zeros((40, 40, 3), dtype=np.uint8)
    for p in (crop_fonte, crop_ev1, crop_ev2):
        write_image(p, dummy)

    with Session(engine) as s:
        p = Pessoa(nome="Morador Secreto", nome_normalizado="morador secreto", tipo="morador")
        c1 = Camera(uuid="c-ord3-1", nome="Portão", driver="yoosee", habilitada=False)
        c2 = Camera(uuid="c-ord3-2", nome="Quarto", driver="yoosee", habilitada=False)
        fonte = s.exec(
            __import__("sqlmodel").select(FonteFotos)
        ).first()
        s.add_all([p, c1, c2])
        s.commit()
        s.refresh(p)
        s.refresh(c1)
        s.refresh(c2)

        foto = Foto(fonte_id=fonte.id, id_externo="m.jpg", nome_arquivo="m.jpg", status="ok")
        ev1 = Evento(uuid="ev-ord3-1", tipo="desconhecido", camera_id=c1.id, modo="dia", snapshot_path="")
        ev2 = Evento(uuid="ev-ord3-2", tipo="desconhecido", camera_id=c2.id, modo="dia", snapshot_path="")
        s.add_all([foto, ev1, ev2])
        s.commit()
        s.refresh(foto)
        s.refresh(ev1)
        s.refresh(ev2)

        rf = Rosto(
            uuid="rf-ord3", origem="fonte", foto_id=foto.id, bbox="[0,0,10,10]",
            recorte_path=str(crop_fonte), embedding=embedding_to_bytes(make_unit_vec(1)),
            embedding_model="buffalo_l", embedding_cinza=embedding_to_bytes(make_unit_vec(1)),
            modo="dia", det_score=0.9, quality_score=0.9, status="rotulado", pessoa_id=p.id,
        )
        re1 = Rosto(
            uuid="re1-ord3", origem="evento", evento_id=ev1.id, bbox="[0,0,10,10]",
            recorte_path=str(crop_ev1), embedding=embedding_to_bytes(make_unit_vec(2)),
            embedding_model="buffalo_l", modo="dia", det_score=0.9, quality_score=0.9, status="pendente",
        )
        re2 = Rosto(
            uuid="re2-ord3", origem="evento", evento_id=ev2.id, bbox="[0,0,10,10]",
            recorte_path=str(crop_ev2), embedding=embedding_to_bytes(make_unit_vec(3)),
            embedding_model="buffalo_l", modo="dia", det_score=0.9, quality_score=0.9, status="pendente",
        )
        vis = s.exec(
            __import__("sqlmodel").select(__import__("app.models.entities", fromlist=["Usuario"]).Usuario)
            .where(__import__("app.models.entities", fromlist=["Usuario"]).Usuario.email == "vis@casa.local")
        ).first()
        vis.acesso_todas_cameras = False
        s.add_all([rf, re1, re2, vis])
        s.commit()
        s.refresh(rf)
        s.refresh(re1)
        s.refresh(re2)
        s.add(UsuarioCamera(usuario_id=vis.id, camera_id=c1.id))
        s.commit()
        p_id, rf_id, re1_id, re2_id = p.id, rf.id, re1.id, re2.id

    _login(client, "vis@casa.local", "SenhaForte123!")
    assert client.get("/api/pessoas").status_code == 403
    assert client.get(f"/api/pessoas/{p_id}/rostos").status_code == 403
    assert client.get(f"/api/rostos/{rf_id}/recorte").status_code == 403
    assert client.get(f"/api/rostos/{re2_id}/recorte").status_code == 404
    assert client.get(f"/api/rostos/{re1_id}/recorte").status_code == 200


def test_telegram_token_mascarado_em_logs_e_resposta(app_client):
    client, settings, _ = app_client
    csrf = _login(client, "admin@casa.local", "SenhaForte123!")

    token = "123456789:ABCDefghIJKLmnopQRSTuvwxyz"
    formatter = SecretMaskingFormatter("%(message)s")
    filt = SecretMaskingFilter()
    rec = logging.LogRecord(
        name="httpx",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg="HTTP Request: POST %s",
        args=(httpx.URL(f"https://api.telegram.org/bot{token}/sendMessage"),),
        exc_info=None,
    )
    filt.filter(rec)
    rendered = formatter.format(rec)
    assert token not in rendered
    assert "bot123456789:***" in rendered

    settings.telegram_bot_token = token
    settings.telegram_chat_id = "999"
    req = httpx.Request("POST", f"https://api.telegram.org/bot{token}/sendMessage")
    resp_err = httpx.Response(401, request=req)
    with patch(
        "app.alerts.telegram.httpx.AsyncClient.post",
        new=AsyncMock(side_effect=httpx.HTTPStatusError("err", request=req, response=resp_err)),
    ):
        r = client.post("/api/config/telegram/teste", headers={"X-CSRF-Token": csrf})
        assert r.status_code == 400
        assert token not in r.text


def test_security_headers_docs_disabled_and_secure_cookie(tmp_path: Path):
    s = Settings(
        data_dir=tmp_path / "secdata",
        secret_key="chave-super-secreta-para-testes-12345",
        debug=False,
        cookie_secure=True,
        ssl_certfile="cert.pem",
        ssl_keyfile="key.pem",
        enable_vision_worker=False,
        enable_scheduler=False,
    )
    app = create_app(s)
    engine = get_engine(s)

    def _override_session():
        with Session(engine) as sess:
            yield sess

    app.dependency_overrides[get_session] = _override_session

    try:
        with TestClient(app, base_url="https://testserver") as c:
            r = c.get("/health")
            assert r.status_code == 200
            assert r.headers["x-content-type-options"] == "nosniff"
            assert r.headers["x-frame-options"] == "DENY"
            assert "content-security-policy" in r.headers
            assert "strict-transport-security" in r.headers
            assert c.get("/docs").status_code == 404
            assert c.get("/openapi.json").status_code == 404

            r_login = c.get("/login")
            set_cookie = r_login.headers.get("set-cookie", "")
            assert "Secure" in set_cookie
    finally:
        dispose_engine(s.db_path)
