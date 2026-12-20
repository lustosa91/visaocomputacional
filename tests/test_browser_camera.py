"""Câmera do navegador: reconhecimento de um quadro JPEG enviado pelo celular."""

from __future__ import annotations

import cv2
import numpy as np
from sqlmodel import Session, select

from app.models.entities import (
    FonteFotos,
    Foto,
    Pessoa,
    Rosto,
    embedding_to_bytes,
    normalize_person_name,
)
from app.services.browser_camera_service import BrowserRecognizer
from app.services.config_service import increment_gallery_version
from app.vision.face_engine import DetectedFace
from tests.conftest import make_unit_vec

EMB_MARIA = make_unit_vec(101)
EMB_ESTRANHO = make_unit_vec(202)


class _EngineFixo:
    """Devolve sempre um rosto com o embedding configurado (sem modelo real)."""

    provider_name = "FakeCPUProvider"
    model_name = "buffalo_l"

    def __init__(self, emb: np.ndarray, valido: bool = True) -> None:
        self.emb = emb
        self.valido = valido

    def detect_faces(self, bgr, mode="dia", extract_gray_embedding=False):
        return [
            DetectedFace(
                bbox=[40.0, 30.0, 140.0, 150.0], det_score=0.97,
                kps=[[70, 70], [110, 70], [90, 95], [75, 120], [105, 120]],
                embedding=self.emb, embedding_cinza=None, sharpness=120.0, yaw_ratio=0.5,
                quality_score=0.9, is_valid=self.valido,
                invalid_reasons=[] if self.valido else ["borrado"],
            )
        ]


def _jpeg(w: int = 320, h: int = 240) -> bytes:
    img = np.full((h, w, 3), (40, 120, 200), dtype=np.uint8)  # colorido -> modo dia
    ok, buf = cv2.imencode(".jpg", img)
    assert ok
    return buf.tobytes()


def _cadastrar_maria(engine) -> None:
    with Session(engine) as s:
        p = Pessoa(nome="Maria", nome_normalizado=normalize_person_name("Maria"), tipo="morador")
        s.add(p)
        s.commit()
        s.refresh(p)
        fonte = s.exec(select(FonteFotos)).first()
        foto = Foto(fonte_id=fonte.id, id_externo="m.jpg", nome_arquivo="m.jpg", status="ok")
        s.add(foto)
        s.commit()
        s.refresh(foto)
        s.add(
            Rosto(
                uuid="rm1", origem="fonte", foto_id=foto.id, bbox="[0,0,10,10]", recorte_path="m.jpg",
                embedding=embedding_to_bytes(EMB_MARIA), embedding_model="buffalo_l",
                embedding_cinza=embedding_to_bytes(EMB_MARIA), modo="dia",
                det_score=0.9, quality_score=0.9, pessoa_id=p.id, status="rotulado",
            )
        )
        increment_gallery_version(s)
        s.commit()


def _login(client, email="admin@casa.local") -> str:
    r = client.post("/api/auth/login", json={"email": email, "senha": "SenhaForte123!", "lembrar": False})
    assert r.status_code == 200
    return r.json()["csrf_token"]


def _usar_engine(client, settings, engine, emb, valido=True) -> None:
    client.app.state.browser_recognizer = BrowserRecognizer(
        settings, engine, face_engine_factory=lambda _s: _EngineFixo(emb, valido)
    )


def test_reconhece_pessoa_cadastrada(app_client):
    client, settings, engine = app_client
    _cadastrar_maria(engine)
    _usar_engine(client, settings, engine, EMB_MARIA)
    csrf = _login(client)
    r = client.post(
        "/api/camera-navegador/quadro", content=_jpeg(),
        headers={"X-CSRF-Token": csrf, "Content-Type": "image/jpeg"},
    )
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["largura"] == 320 and data["altura"] == 240 and data["modo"] == "dia"
    (rosto,) = data["rostos"]
    assert rosto["reconhecido"] is True and rosto["nome"] == "Maria"
    assert rosto["score"] > 0.99
    # bbox normalizado 0..1 para desenhar em qualquer tamanho de tela
    assert rosto["bbox"] == [40 / 320, 30 / 240, 140 / 320, 150 / 240]


def test_desconhecido_e_rosto_de_baixa_qualidade(app_client):
    client, settings, engine = app_client
    _cadastrar_maria(engine)
    _usar_engine(client, settings, engine, EMB_ESTRANHO)
    csrf = _login(client)
    h = {"X-CSRF-Token": csrf, "Content-Type": "image/jpeg"}
    (rosto,) = client.post("/api/camera-navegador/quadro", content=_jpeg(), headers=h).json()["rostos"]
    assert rosto["reconhecido"] is False and rosto["nome"] is None and rosto["valido"] is True

    _usar_engine(client, settings, engine, EMB_MARIA, valido=False)
    (rosto,) = client.post("/api/camera-navegador/quadro", content=_jpeg(), headers=h).json()["rostos"]
    assert rosto["valido"] is False and rosto["motivos"] == ["borrado"]


def test_imagem_invalida_vazia_ou_grande_demais(app_client):
    client, settings, engine = app_client
    _usar_engine(client, settings, engine, EMB_MARIA)
    csrf = _login(client)
    h = {"X-CSRF-Token": csrf, "Content-Type": "image/jpeg"}
    assert client.post("/api/camera-navegador/quadro", content=b"nao-e-imagem", headers=h).status_code == 400
    assert client.post("/api/camera-navegador/quadro", content=b"", headers=h).status_code == 400
    grande = b"\xff" * (3 * 1024 * 1024 + 1)
    assert client.post("/api/camera-navegador/quadro", content=grande, headers=h).status_code == 413


def test_exige_admin_e_csrf(app_client):
    client, settings, engine = app_client
    _usar_engine(client, settings, engine, EMB_MARIA)
    assert client.post("/api/camera-navegador/quadro", content=_jpeg()).status_code == 401
    csrf_v = _login(client, "vis@casa.local")
    h = {"X-CSRF-Token": csrf_v, "Content-Type": "image/jpeg"}
    assert client.post("/api/camera-navegador/quadro", content=_jpeg(), headers=h).status_code == 403
    client.post("/api/auth/logout", headers={"X-CSRF-Token": csrf_v})
    _login(client)
    sem_csrf = client.post(
        "/api/camera-navegador/quadro", content=_jpeg(), headers={"Content-Type": "image/jpeg"}
    )
    assert sem_csrf.status_code == 403


def test_pagina_exige_admin(app_client):
    client, _settings, _engine = app_client
    r = client.get("/camera-navegador", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/login")
    _login(client)
    r = client.get("/camera-navegador")
    assert r.status_code == 200 and 'id="cam-video"' in r.text


def test_https_opcional_e_certificado_autoassinado(tmp_path):
    import importlib.util
    import ipaddress

    import pytest
    from cryptography import x509

    from app.__main__ import uvicorn_kwargs
    from app.config import Settings

    base = {"data_dir": tmp_path, "secret_key": "x" * 32, "_env_file": None}
    assert "ssl_certfile" not in uvicorn_kwargs(Settings(**base, ssl_certfile="", ssl_keyfile=""))
    with pytest.raises(SystemExit):
        uvicorn_kwargs(Settings(**base, ssl_certfile=str(tmp_path / "c.pem"), ssl_keyfile=""))

    spec = importlib.util.spec_from_file_location("gerar_certificado", "scripts/gerar_certificado.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    tls = tmp_path / "secrets" / "tls"
    cert_path, key_path, ca_path = mod.gerar(tls, ["127.0.0.1", "192.168.1.70"], ["localhost"], 30)
    cert, ca_na_cadeia = x509.load_pem_x509_certificates(cert_path.read_bytes())
    ca = x509.load_pem_x509_certificate(ca_path.read_bytes())
    assert ca_na_cadeia == ca
    san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert ipaddress.ip_address("192.168.1.70") in san.get_values_for_type(x509.IPAddress)
    # servidor assinado pela CA; CA restrita por NameConstraints; chave da CA não gravada
    cert.verify_directly_issued_by(ca)
    assert ca.extensions.get_extension_for_class(x509.BasicConstraints).value.ca is True
    nc = ca.extensions.get_extension_for_class(x509.NameConstraints)
    assert nc.critical and nc.value.permitted_subtrees
    assert sorted(p.name for p in tls.iterdir()) == ["ca.crt", "cert.pem", "key.pem"]
    assert b"PRIVATE KEY" not in ca_path.read_bytes()

    kw = uvicorn_kwargs(Settings(**base, ssl_certfile=str(cert_path), ssl_keyfile=str(key_path)))
    assert kw["ssl_certfile"] == str(cert_path) and kw["workers"] == 1


def test_download_do_certificado_da_ca(app_client):
    import importlib.util

    from cryptography import x509

    client, settings, _engine = app_client
    assert client.get("/certificado-ca.crt").status_code == 404

    spec = importlib.util.spec_from_file_location("gerar_certificado", "scripts/gerar_certificado.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.gerar(settings.secrets_dir / "tls", ["127.0.0.1"], ["localhost"], 30)

    r = client.get("/certificado-ca.crt")  # público: usado antes de confiar no site
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/x-x509-ca-cert"
    ca = x509.load_der_x509_certificate(r.content)
    assert ca.extensions.get_extension_for_class(x509.BasicConstraints).value.ca is True
