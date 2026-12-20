"""Cadastro guiado usando uma câmera já cadastrada (IP) como fonte da imagem."""

from __future__ import annotations

import base64
import time

import cv2
import numpy as np
from sqlmodel import Session

from app.models.entities import Camera
from tests.test_cadastro_guiado import (
    _EngineRoteiro,
    _face,
    _fotos_ok,
    _login,
    _usar_engine,
)


class _CapFalsa:
    def __init__(self, frame, idade_s: float = 0.0) -> None:
        self.frame = frame
        self.ts = time.monotonic() - idade_s

    def get_latest_for_inference(self):
        return (None if self.frame is None else self.frame.copy()), self.ts, "dia", False


class _ManagerFalso:
    def __init__(self, caps: dict) -> None:
        self.caps = caps

    def get_captures_snapshot(self) -> dict:
        return dict(self.caps)


def _quadro(w: int = 2560, h: int = 1440) -> np.ndarray:
    img = np.full((h, w, 3), (40, 120, 200), dtype=np.uint8)
    img[0, 0, 2] = 1
    return img


def test_analisar_camera_captura_foto_em_alta_e_limitada(app_client):
    client, settings, engine = app_client
    _usar_engine(client, settings, engine, _EngineRoteiro({}, padrao=[_face()]))
    client.app.state.camera_manager = _ManagerFalso({7: _CapFalsa(_quadro())})
    csrf = _login(client)

    r = client.post("/api/cadastro-guiado/analisar-camera?camera_id=7&alvo=frente", headers={"X-CSRF-Token": csrf})
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["capturavel"] is True
    foto = cv2.imdecode(np.frombuffer(base64.b64decode(data["quadro_jpeg_b64"]), np.uint8), cv2.IMREAD_COLOR)
    assert foto.shape[1] == 1920 and foto.shape[0] == 1080  # lado maior limitado a 1920 px


def test_analisar_camera_dicas_para_camera_fixa_e_sem_foto_quando_nao_capturavel(app_client):
    client, settings, engine = app_client
    pequeno = _face(valido=False, motivos=["tamanho_pequeno"])
    _usar_engine(client, settings, engine, _EngineRoteiro({}, padrao=[pequeno]))
    client.app.state.camera_manager = _ManagerFalso({7: _CapFalsa(_quadro(640, 360))})
    csrf = _login(client)

    data = client.post(
        "/api/cadastro-guiado/analisar-camera?camera_id=7&alvo=frente", headers={"X-CSRF-Token": csrf}
    ).json()
    assert data["capturavel"] is False
    assert "quadro_jpeg_b64" not in data
    assert data["dica"] == "Peça para a pessoa chegar mais perto da câmera"


def test_analisar_camera_erros(app_client):
    client, settings, engine = app_client
    _usar_engine(client, settings, engine, _EngineRoteiro({}))
    client.app.state.camera_manager = _ManagerFalso(
        {1: _CapFalsa(_quadro(320, 240), idade_s=30.0), 2: _CapFalsa(None)}
    )
    csrf = _login(client)
    h = {"X-CSRF-Token": csrf}
    url = "/api/cadastro-guiado/analisar-camera?alvo=frente&camera_id="
    assert client.post(url + "1", headers=h).status_code == 409  # quadro velho
    assert client.post(url + "2", headers=h).status_code == 409  # sem quadro
    assert client.post(url + "99", headers=h).status_code == 404  # câmera inativa
    assert client.post("/api/cadastro-guiado/analisar-camera?alvo=lado&camera_id=1", headers=h).status_code == 400
    assert client.post(url + "1").status_code in (401, 403)  # sem CSRF
    csrf_v = _login(client, "vis@casa.local")
    assert client.post(url + "1", headers={"X-CSRF-Token": csrf_v}).status_code == 403


def test_concluir_aceita_fotos_vindas_da_camera(app_client):
    client, settings, engine = app_client
    _usar_engine(client, settings, engine, _EngineRoteiro({}, padrao=[_face()]))
    client.app.state.camera_manager = _ManagerFalso({7: _CapFalsa(_quadro())})
    csrf = _login(client)
    b64 = client.post(
        "/api/cadastro-guiado/analisar-camera?camera_id=7&alvo=frente", headers={"X-CSRF-Token": csrf}
    ).json()["quadro_jpeg_b64"]
    jpg = base64.b64decode(b64)
    assert len(jpg) < 3 * 1024 * 1024  # cabe no limite do /concluir
    fotos = _fotos_ok()  # mesmos ângulos do fluxo pelo celular
    r = client.post(
        "/api/cadastro-guiado/concluir",
        data={"nome": "Diarista", "tipo": "visitante_frequente", "angulos": [a for a, _ in fotos] + ["frente"]},
        files=[("arquivos", (f"f{i}.png", b, "image/png")) for i, (_, b) in enumerate(fotos)]
        + [("arquivos", ("camera.jpg", jpg, "image/jpeg"))],
        headers={"X-CSRF-Token": csrf},
    )
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True


def test_pagina_lista_cameras_cadastradas_como_fonte(app_client):
    client, _, engine = app_client
    with Session(engine) as s:
        s.add(Camera(uuid="cam-portao", nome="Portão", driver="icsee"))
        s.add(Camera(uuid="cam-off", nome="Desligada", driver="icsee", habilitada=False))
        s.commit()
    _login(client)
    html = client.get("/admin/cadastrar-pessoa").text
    assert 'id="cg-fonte"' in html and "Câmera: Portão" in html
    assert "Desligada" not in html
    assert "/api/cadastro-guiado/analisar-camera" in html


def test_seletor_fica_dentro_do_formulario_e_pode_trocar_durante_a_captura(app_client):
    client, _, engine = app_client
    with Session(engine) as s:
        s.add(Camera(uuid="cam-teste", nome="Camera TESTE", driver="icsee"))
        s.commit()
    _login(client)
    html = client.get("/admin/cadastrar-pessoa").text
    form = html[html.index('id="cg-form-nome"'):html.index("</form>", html.index('id="cg-form-nome"'))]
    # o seletor está no formulário, antes do botão Continuar (não dá para passar sem ver)
    assert form.index('id="cg-fonte"') < form.index('id="cg-continuar"')
    assert "Câmera: Camera TESTE" in form
    # durante a captura também dá para trocar a fonte
    assert 'id="cg-fonte-sessao"' in html
    assert html.count('id="cg-fonte"') == 1
