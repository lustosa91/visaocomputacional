"""Testes de segurança v2.0.0: Argon2id, rehash bcrypt, sessões, rate limit, CSRF e next."""

from __future__ import annotations

from datetime import timedelta

import bcrypt
import pytest
from sqlmodel import Session, select

from app.models.entities import Sessao, Usuario
from app.security.deps import validate_next_url
from app.security.passwords import (
    validate_password_policy,
    verify_and_check_rehash,
)
from app.security.sessions import SESSION_COOKIE_NAME, hash_session_token
from app.timeutil import ensure_utc


def test_password_policy_and_bcrypt_rehash():
    with pytest.raises(ValueError):
        validate_password_policy("curta123", "maria@casa.local")
    with pytest.raises(ValueError):
        validate_password_policy("MariaSenha1234", "maria@casa.local")

    validate_password_policy("SeguraCasa!2026", "maria@casa.local")

    # Hash bcrypt legado valida e pede rehash
    leg = bcrypt.hashpw(b"SenhaLegada123!", bcrypt.gensalt()).decode("utf-8")
    ok, rehash = verify_and_check_rehash("SenhaLegada123!", leg)
    assert ok is True and rehash is True


def test_login_rehashes_bcrypt_and_session_lifecycle(app_client):
    client, settings, engine = app_client

    # Criar usuário com hash bcrypt legado
    leg_hash = bcrypt.hashpw(b"SenhaLegada123!", bcrypt.gensalt()).decode("utf-8")
    with Session(engine) as s:
        u = Usuario(
            email="legado@casa.local",
            nome="Legado",
            senha_hash=leg_hash,
            papel="admin",
            ativo=True,
        )
        s.add(u)
        s.commit()

    # Login via API sem cookies (aceito sem CSRF)
    client.cookies.clear()
    r = client.post("/api/auth/login", json={"email": "legado@casa.local", "senha": "SenhaLegada123!", "lembrar": True})
    assert r.status_code == 200
    sid_token = client.cookies.get(SESSION_COOKIE_NAME)
    assert sid_token is not None

    with Session(engine) as s:
        u2 = s.exec(select(Usuario).where(Usuario.email == "legado@casa.local")).first()
        assert u2.senha_hash.startswith("$argon2id$")  # rehash transparente concluído
        sess = s.exec(select(Sessao).where(Sessao.token_hash == hash_session_token(sid_token))).first()
        assert sess is not None
        assert (ensure_utc(sess.expira_em) - ensure_utc(sess.criado_em)) > timedelta(days=25)

    # Desativar usuário revoga acesso na próxima requisição
    with Session(engine) as s:
        u2 = s.exec(select(Usuario).where(Usuario.email == "legado@casa.local")).first()
        u2.ativo = False
        s.add(u2)
        s.commit()

    assert client.get("/api/auth/me").status_code == 401


def test_rate_limit_email_and_ip_and_admin_unlock(app_client):
    client, _, engine = app_client
    client.cookies.clear()

    # 5 falhas em e-mail inexistente -> 429 na 6ª tentativa
    for _ in range(5):
        r = client.post("/api/auth/login", json={"email": "naoexiste@casa.local", "senha": "errada"})
        assert r.status_code == 401
    r_blk = client.post("/api/auth/login", json={"email": "naoexiste@casa.local", "senha": "errada"})
    assert r_blk.status_code == 429

    # 5 falhas em usuário existente -> bloqueado mesmo com senha certa
    for _ in range(5):
        client.post("/api/auth/login", json={"email": "vis@casa.local", "senha": "errada"})
    assert client.post("/api/auth/login", json={"email": "vis@casa.local", "senha": "SenhaForte123!"}).status_code == 429

    # Admin desbloqueia -> volta a entrar
    r_adm = client.post("/api/auth/login", json={"email": "admin@casa.local", "senha": "SenhaForte123!"})
    csrf = r_adm.json()["csrf_token"]
    with Session(engine) as s:
        vis = s.exec(select(Usuario).where(Usuario.email == "vis@casa.local")).first()
        vis_id = vis.id

    assert client.post(f"/api/usuarios/{vis_id}/desbloquear", headers={"X-CSRF-Token": csrf}).status_code == 200
    client.cookies.clear()
    assert client.post("/api/auth/login", json={"email": "vis@casa.local", "senha": "SenhaForte123!"}).status_code == 200


def test_login_csrf_double_submit_and_next_validation(app_client):
    client, _, _ = app_client
    assert validate_next_url("//evil.com") == "/"
    assert validate_next_url("https://evil.com") == "/"
    assert validate_next_url("/javascript:alert(1)") == "/"
    assert validate_next_url("/eventos?modo=noite") == "/eventos?modo=noite"

    # GET /login emite cookie csrf_login; POST sem campo csrf_token falha com 403
    client.cookies.clear()
    r_get = client.get("/login")
    assert r_get.status_code == 200
    r_bad = client.post("/login", data={"email": "admin@casa.local", "senha": "SenhaForte123!"})
    assert r_bad.status_code == 403


def test_validate_next_url_rejeita_caracteres_de_controle_e_variantes():
    from app.security.deps import validate_next_url

    for ruim in ["/\t/evil.com", "/\n/evil.com", "/\r/evil.com", "//evil.com", "/\\evil.com",
                 "https://evil.com", "/a b", "/javascript:alert(1)"]:
        assert validate_next_url(ruim) == "/", ruim
    assert validate_next_url("/eventos?pagina=2") == "/eventos?pagina=2"
    assert validate_next_url(None) == "/"
