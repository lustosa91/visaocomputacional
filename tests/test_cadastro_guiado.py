"""Cadastro guiado de rosto pelo celular: pose, análise ao vivo, conclusão, API e página."""

from __future__ import annotations

from pathlib import Path

import cv2
import numpy as np
import pytest
from sqlmodel import Session, select

from app.models.entities import FonteFotos, Foto, Pessoa, Rosto, normalize_person_name
from app.services.browser_camera_service import BrowserRecognizer
from app.services.config_service import get_gallery_version
from app.services.enrollment_service import analisar_quadro, concluir_cadastro
from app.vision.face_engine import DetectedFace
from app.vision.pose import avaliar_alvo, medir_pose
from tests.conftest import make_unit_vec

EMB_MARIA = make_unit_vec(101)
EMB_OUTRO = make_unit_vec(202)


def _kps(yaw: float = 0.5, pitch: float = 0.5) -> list[list[float]]:
    """5 pontos com olhos em x=70/110 (y=70) e boca em y=120; nariz posicionado pelo yaw/pitch."""
    return [[70.0, 70.0], [110.0, 70.0], [70.0 + 40.0 * yaw, 70.0 + 50.0 * pitch], [75.0, 120.0], [105.0, 120.0]]


def _face(emb=EMB_MARIA, yaw=0.5, pitch=0.5, valido=True, motivos=None) -> DetectedFace:
    return DetectedFace(
        bbox=[40.0, 30.0, 140.0, 150.0], det_score=0.97, kps=_kps(yaw, pitch),
        embedding=emb, embedding_cinza=emb.copy(), sharpness=120.0, yaw_ratio=yaw,
        quality_score=0.9, is_valid=valido, invalid_reasons=list(motivos or []),
    )


class _EngineRoteiro:
    """Rostos escolhidos pelo pixel [0,0] (canal R) da imagem: permite roteirizar cada foto."""

    provider_name = "FakeCPUProvider"
    model_name = "buffalo_l"

    def __init__(self, roteiro: dict[int, list[DetectedFace]], padrao: list[DetectedFace] | None = None):
        self.roteiro = roteiro
        self.padrao = padrao if padrao is not None else [_face()]

    def detect_faces(self, bgr, mode="dia", extract_gray_embedding=False):
        return self.roteiro.get(int(bgr[0, 0, 2]), self.padrao)


def _png(marcador: int = 0, w: int = 320, h: int = 240) -> bytes:
    img = np.full((h, w, 3), (40, 120, 200), dtype=np.uint8)  # colorido -> modo dia
    img[0, 0, 2] = marcador
    img[1, 1, 1] = (marcador * 7) % 256  # bytes distintos por marcador (dedupe SHA-256)
    ok, buf = cv2.imencode(".png", img)
    assert ok
    return buf.tobytes()


def _criar_pessoa(engine, nome="Maria") -> int:
    with Session(engine) as s:
        p = Pessoa(nome=nome, nome_normalizado=normalize_person_name(nome), tipo="morador")
        s.add(p)
        s.commit()
        s.refresh(p)
        return p.id


# ---------- Pose ----------

def test_medir_pose_yaw_e_pitch():
    yaw, pitch = medir_pose(_kps(0.32, 0.4))
    assert yaw == pytest.approx(0.32)
    assert pitch == pytest.approx(0.4)
    # olhos sobrepostos (perfil total) não dividem por zero
    assert medir_pose([[80, 70], [80, 70], [80, 95], [75, 120], [105, 120]])[0] == 0.0


@pytest.mark.parametrize(
    ("alvo", "yaw", "pitch", "ref", "esperado"),
    [
        ("frente", 0.50, 0.55, None, True),
        ("frente", 0.40, 0.55, None, False),
        ("direita", 0.32, 0.55, None, True),   # direita da pessoa = lado esquerdo da imagem
        ("direita", 0.68, 0.55, None, False),
        ("esquerda", 0.68, 0.55, None, True),
        ("esquerda", 0.77, 0.55, None, False),  # passou do limite do filtro (0,75)
        ("cima", 0.50, 0.38, 0.50, True),
        ("cima", 0.50, 0.45, 0.50, False),
        ("cima", 0.30, 0.38, 0.50, False),     # cima exige rosto de frente no yaw
        ("baixo", 0.50, 0.62, 0.50, True),
        ("baixo", 0.50, 0.66, None, True),     # sem referência usa 0,55
        ("baixo", 0.50, 0.60, None, False),
    ],
)
def test_avaliar_alvo(alvo, yaw, pitch, ref, esperado):
    ok, dica = avaliar_alvo(alvo, yaw, pitch, ref)
    assert ok is esperado
    assert (dica is None) is esperado


def test_avaliar_alvo_dicas_de_direcao():
    assert "mais" in avaliar_alvo("direita", 0.45, 0.5, None)[1]
    assert "demais" in avaliar_alvo("direita", 0.20, 0.5, None)[1]
    with pytest.raises(ValueError):
        avaliar_alvo("lado", 0.5, 0.5, None)


# ---------- Análise ao vivo ----------

def test_analisar_quadro_capturavel_e_bloqueios(temp_settings):
    eng = _EngineRoteiro(
        {
            1: [_face(yaw=0.32)],
            2: [],
            3: [_face(), _face(emb=EMB_OUTRO)],
            4: [_face(valido=False, motivos=["borrado"])],
        }
    )
    r = analisar_quadro(eng, temp_settings, _png(1), "direita", None)
    assert r["capturavel"] is True and r["dica"] is None and r["rostos"] == 1
    assert r["bbox"] == [40 / 320, 30 / 240, 140 / 320, 150 / 240]
    assert r["yaw_ratio"] == pytest.approx(0.32)

    assert analisar_quadro(eng, temp_settings, _png(1), "frente", None)["capturavel"] is False

    vazio = analisar_quadro(eng, temp_settings, _png(2), "frente", None)
    assert vazio["capturavel"] is False and vazio["rostos"] == 0 and vazio["bbox"] is None

    dois = analisar_quadro(eng, temp_settings, _png(3), "frente", None)
    assert dois["capturavel"] is False and "Só a pessoa" in dois["dica"]

    tremido = analisar_quadro(eng, temp_settings, _png(4), "frente", None)
    assert tremido["capturavel"] is False and "tremida" in tremido["dica"]


# ---------- Conclusão ----------

def _fotos_ok(n_frente=3, por_lado=2) -> list[tuple[str, bytes]]:
    fotos = [("frente", _png(10 + i)) for i in range(n_frente)]
    for k, alvo in enumerate(("direita", "esquerda", "cima", "baixo")):
        fotos += [(alvo, _png(20 + 10 * k + i)) for i in range(por_lado)]
    return fotos


def test_concluir_grava_rostos_rotulados_e_sobrevive_a_sync(temp_settings, db_session):
    from app.db.session import get_engine
    from app.sources.sync import PhotoSyncService

    engine = get_engine(temp_settings)
    pid = _criar_pessoa(engine)
    eng = _EngineRoteiro({})
    versao_antes = get_gallery_version(db_session)

    res = concluir_cadastro(db_session, temp_settings, eng, pid, admin_id=None, fotos=_fotos_ok())
    assert res["ok"] is True and res["aceitas"] == 11 and res["descartadas"] == []

    rostos = db_session.exec(select(Rosto).where(Rosto.pessoa_id == pid)).all()
    assert len(rostos) == 11
    assert {r.status for r in rostos} == {"rotulado"}
    assert all(r.embedding_cinza is not None and r.modo == "dia" for r in rostos)
    assert get_gallery_version(db_session) == versao_antes + 1

    # Uma sincronização posterior da fonte de envio não pode remover nem reprocessar as fotos.
    fonte = db_session.exec(select(FonteFotos).where(FonteFotos.tipo == "upload")).first()
    PhotoSyncService(settings=temp_settings, engine=engine, face_engine_factory=lambda _s: eng).run_sync(
        fonte_id=fonte.id
    )
    with Session(engine) as s:
        assert len(s.exec(select(Rosto).where(Rosto.pessoa_id == pid, Rosto.status == "rotulado")).all()) == 11
        assert {f.status for f in s.exec(select(Foto).where(Foto.fonte_id == fonte.id)).all()} == {"ok"}


def test_concluir_descarta_outra_pessoa_e_fotos_invalidas(temp_settings, db_session):
    from app.db.session import get_engine

    pid = _criar_pessoa(get_engine(temp_settings))
    fotos = _fotos_ok()
    # 4ª foto (direita) é de outra pessoa; 6ª (esquerda) tem dois rostos; 8ª (cima) inválida
    eng = _EngineRoteiro(
        {
            20: [_face(emb=EMB_OUTRO)],
            30: [_face(), _face(emb=EMB_OUTRO)],
            40: [_face(valido=False, motivos=["borrado"])],
        }
    )
    res = concluir_cadastro(db_session, temp_settings, eng, pid, admin_id=None, fotos=fotos)
    assert res["ok"] is True and res["aceitas"] == 8
    motivos = {d["indice"]: d["motivo"] for d in res["descartadas"]}
    assert set(motivos) == {3, 5, 7}
    assert "outra pessoa" in motivos[3]


def test_concluir_com_poucas_fotos_nao_grava_nada(temp_settings, db_session):
    from app.db.session import get_engine

    pid = _criar_pessoa(get_engine(temp_settings))
    eng = _EngineRoteiro({}, padrao=[])  # nenhum rosto em nenhuma foto
    res = concluir_cadastro(db_session, temp_settings, eng, pid, admin_id=None, fotos=_fotos_ok())
    assert res["ok"] is False and res["aceitas"] == 0
    assert db_session.exec(select(Rosto)).all() == []
    assert db_session.exec(select(Foto)).all() == []


def test_concluir_pessoa_inexistente(temp_settings, db_session):
    with pytest.raises(LookupError):
        concluir_cadastro(db_session, temp_settings, _EngineRoteiro({}), 999, admin_id=None, fotos=_fotos_ok())


# ---------- API e página ----------

def _login(client, email="admin@casa.local") -> str:
    client.cookies.clear()
    r = client.post("/api/auth/login", json={"email": email, "senha": "SenhaForte123!", "lembrar": False})
    assert r.status_code == 200
    return r.json()["csrf_token"]


def _usar_engine(client, settings, engine, eng) -> None:
    client.app.state.browser_recognizer = BrowserRecognizer(settings, engine, face_engine_factory=lambda _s: eng)


def test_api_analisar_e_concluir(app_client):
    client, settings, engine = app_client
    pid = _criar_pessoa(engine)
    _usar_engine(client, settings, engine, _EngineRoteiro({1: [_face(yaw=0.32)]}))
    csrf = _login(client)
    h = {"X-CSRF-Token": csrf, "Content-Type": "image/jpeg"}

    r = client.post("/api/cadastro-guiado/analisar?alvo=direita", content=_png(1), headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["capturavel"] is True
    assert client.post("/api/cadastro-guiado/analisar?alvo=lado", content=_png(1), headers=h).status_code == 400
    assert client.post("/api/cadastro-guiado/analisar?alvo=frente", content=b"xx", headers=h).status_code == 400
    grande = b"\xff" * (3 * 1024 * 1024 + 1)
    assert client.post("/api/cadastro-guiado/analisar?alvo=frente", content=grande, headers=h).status_code == 413

    fotos = _fotos_ok()
    r = client.post(
        "/api/cadastro-guiado/concluir",
        data={"pessoa_id": str(pid), "angulos": [a for a, _ in fotos]},
        files=[("arquivos", (f"f{i}.png", b, "image/png")) for i, (_, b) in enumerate(fotos)],
        headers={"X-CSRF-Token": csrf},
    )
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True and r.json()["aceitas"] == 11

    r = client.post(
        "/api/cadastro-guiado/concluir",
        data={"pessoa_id": "999", "angulos": ["frente"]},
        files=[("arquivos", ("f.png", _png(1), "image/png"))],
        headers={"X-CSRF-Token": csrf},
    )
    assert r.status_code == 404


def test_novo_cadastro_so_grava_pessoa_com_fotos_distintas_suficientes(app_client):
    client, settings, engine = app_client
    _usar_engine(client, settings, engine, _EngineRoteiro({}))
    csrf = _login(client)
    headers = {"X-CSRF-Token": csrf}
    repeated = client.post(
        "/api/cadastro-guiado/concluir",
        data={"nome": "Pessoa de teste", "angulos": ["frente"] * 5},
        files=[("arquivos", (f"f{i}.png", _png(1), "image/png")) for i in range(5)],
        headers=headers,
    )
    assert repeated.status_code == 200, repeated.text
    assert repeated.json()["ok"] is False
    assert not list(settings.uploads_dir.rglob("*.png"))
    with Session(engine) as session:
        assert session.exec(select(Pessoa)).all() == []

    photos = _fotos_ok()
    accepted = client.post(
        "/api/cadastro-guiado/concluir",
        data={"nome": "Pessoa de teste", "angulos": [angle for angle, _ in photos]},
        files=[("arquivos", (f"f{i}.png", image, "image/png")) for i, (_, image) in enumerate(photos)],
        headers=headers,
    )
    assert accepted.status_code == 200, accepted.text
    assert accepted.json()["aceitas"] == 11
    with Session(engine) as session:
        assert session.get(Pessoa, accepted.json()["pessoa_id"]).nome == "Pessoa de teste"


def test_api_exige_admin_e_csrf(app_client):
    client, settings, engine = app_client
    _usar_engine(client, settings, engine, _EngineRoteiro({}))
    assert client.post("/api/cadastro-guiado/analisar?alvo=frente", content=_png()).status_code == 401
    csrf_v = _login(client, "vis@casa.local")
    h = {"X-CSRF-Token": csrf_v, "Content-Type": "image/jpeg"}
    assert client.post("/api/cadastro-guiado/analisar?alvo=frente", content=_png(), headers=h).status_code == 403


def test_pagina_cadastro_guiado(app_client):
    client, _, engine = app_client
    pid = _criar_pessoa(engine)
    _login(client)
    html = client.get(f"/admin/pessoas/{pid}/cadastro-guiado").text
    assert "Cadastro guiado" in html and "Maria" in html
    assert client.get("/admin/pessoas/999/cadastro-guiado").status_code == 404
    assert f"/admin/pessoas/{pid}/cadastro-guiado" in client.get(f"/admin/pessoas/{pid}").text

    _login(client, "vis@casa.local")
    r = client.get(f"/admin/pessoas/{pid}/cadastro-guiado", follow_redirects=False)
    assert r.status_code in (302, 303, 307, 403)


def test_menu_cadastrar_pessoa_abre_pagina_com_nome(app_client):
    client, _, engine = app_client
    _criar_pessoa(engine, "João")
    _login(client)
    html = client.get("/admin/cadastrar-pessoa").text
    assert 'id="cg-form-nome"' in html and "Continuar e abrir câmera" in html
    assert "João" in html  # opção de capturar mais ângulos de quem já existe
    assert "let PESSOA_ID = null" in html
    assert 'href="/admin/cadastrar-pessoa"' in client.get("/").text


# ---------- Exclusão de pessoa ----------

def test_excluir_pessoa_remove_rostos_fotos_do_cadastro_e_mantem_eventos(app_client):
    from app.models.entities import Camera, Evento

    client, settings, engine = app_client
    pid = _criar_pessoa(engine)
    outro = _criar_pessoa(engine, "Outro")
    with Session(engine) as s:
        concluir_cadastro(s, settings, _EngineRoteiro({}), pid, admin_id=None, fotos=_fotos_ok())
        cam = Camera(uuid="cam-x", nome="Portão", driver="icsee")
        s.add(cam)
        s.commit()
        s.refresh(cam)
        s.add(Evento(uuid="ev-1", tipo="reconhecido", pessoa_id=pid, camera_id=cam.id, modo="dia", snapshot_path="x.jpg"))
        s.commit()
        arquivos = [settings.uploads_dir / f.id_externo for f in s.exec(select(Foto)).all()]
        recortes = [r.recorte_path for r in s.exec(select(Rosto)).all()]
        versao = get_gallery_version(s)
    assert all(a.exists() for a in arquivos) and len(recortes) == 11

    csrf = _login(client)
    r = client.delete(f"/api/pessoas/{pid}", headers={"X-CSRF-Token": csrf})
    assert r.status_code == 200, r.text
    assert r.json() == {
        "ok": True,
        "rostos_removidos": 11,
        "fotos_removidas": 11,
        "eventos_apagados": 1,
        "eventos_desvinculados": 0,
    }

    with Session(engine) as s:
        assert s.get(Pessoa, pid) is None and s.get(Pessoa, outro) is not None
        assert s.exec(select(Rosto)).all() == []
        assert {f.status for f in s.exec(select(Foto)).all()} == {"removida"}
        assert s.exec(select(Evento)).all() == []  # evento da pessoa apagado junto
        assert get_gallery_version(s) == versao + 1
    assert not any(a.exists() for a in arquivos)
    assert not any(Path(p).exists() for p in recortes)

    assert client.delete(f"/api/pessoas/{pid}", headers={"X-CSRF-Token": csrf}).status_code == 404


def test_excluir_pessoa_exige_admin_e_csrf(app_client):
    client, _, engine = app_client
    pid = _criar_pessoa(engine)
    _login(client)
    assert client.delete(f"/api/pessoas/{pid}").status_code in (401, 403)
    csrf_v = _login(client, "vis@casa.local")
    assert client.delete(f"/api/pessoas/{pid}", headers={"X-CSRF-Token": csrf_v}).status_code == 403
    with Session(engine) as s:
        assert s.get(Pessoa, pid) is not None


def test_pessoas_vazio_mostra_aviso_e_atalho(app_client):
    client, _, engine = app_client
    _login(client)
    html = client.get("/admin/pessoas").text
    assert "Nenhuma pessoa cadastrada" in html and 'href="/admin/cadastrar-pessoa"' in html
    _criar_pessoa(engine)
    assert "Nenhuma pessoa cadastrada" not in client.get("/admin/pessoas").text


def test_paginas_nao_usam_dialogos_nativos():
    import re

    base = Path(__file__).resolve().parent.parent / "app" / "views" / "templates"
    nativos = [
        f"{f.name}:{n}"
        for f in base.rglob("*.html")
        for n, linha in enumerate(f.read_text(encoding="utf-8").splitlines(), 1)
        if re.search(r"(^|[^.\w])(alert|confirm|prompt)\(", linha)
    ]
    assert nativos == []  # use uiAlerta / uiErro / uiConfirmar / uiPerguntar (app.js)
