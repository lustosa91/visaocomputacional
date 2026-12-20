"""Testes da Ordem 9: acentos na anotação, gallery_version ao renomear, clustering dinâmico, SSRF no update e JPEG sob demanda."""

from __future__ import annotations

import numpy as np
from sqlmodel import Session, select

from app.cameras.capture import CameraCaptureThread
from app.models.entities import Camera, FonteFotos, Foto, Pessoa, Rosto, embedding_to_bytes
from app.services.config_service import get_gallery_version, update_dynamic_config
from app.services.people_service import create_person, update_person
from app.sources.clustering import run_clustering_and_suggestions
from app.vision.annotate import draw_annotations
from app.vision.tracker import FrameAnnotation
from tests.conftest import make_near_vec, make_unit_vec


def _login(client, email: str, senha: str) -> str:
    client.cookies.clear()
    r = client.post("/api/auth/login", json={"email": email, "senha": senha})
    assert r.status_code == 200
    return r.json()["csrf_token"]


def test_draw_annotations_with_accents():
    img = np.zeros((320, 480, 3), dtype=np.uint8)
    anns = [
        FrameAnnotation(bbox=[120.0, 80.0, 260.0, 240.0], label="José Antônio", score=0.88, recognized=True)
    ]
    out = draw_annotations(img, anns, mode="dia")
    assert out.shape == img.shape
    assert int(out.sum()) > 0


def test_rename_person_increments_gallery_version(db_session: Session):
    p = create_person(db_session, nome="Joao", tipo="morador", admin_id=None)
    v0 = get_gallery_version(db_session)
    update_person(db_session, pessoa_id=p.id, admin_id=None, nome="João Silva")
    assert get_gallery_version(db_session) == v0 + 1


def test_clustering_uses_dynamic_threshold(temp_settings, db_session: Session):
    p = Pessoa(nome="Ana", nome_normalizado="ana", tipo="morador")
    fonte = db_session.exec(select(FonteFotos)).first()
    db_session.add(p)
    db_session.commit()
    db_session.refresh(p)

    foto = Foto(fonte_id=fonte.id, id_externo="ana.jpg", nome_arquivo="ana.jpg", status="ok")
    db_session.add(foto)
    db_session.commit()
    db_session.refresh(foto)

    base = make_unit_vec(71)
    # Embedding com ~0.55 de similaridade (acima de 0.45 padrão, abaixo de 0.75 dinâmico)
    cand = make_near_vec(base, noise=0.055, seed=72)
    sim = float(np.dot(base, cand))
    assert 0.45 < sim < 0.75

    r_rot = Rosto(
        uuid="r-ana-rot",
        origem="fonte",
        foto_id=foto.id,
        bbox="[0,0,10,10]",
        recorte_path="a.jpg",
        embedding=embedding_to_bytes(base),
        embedding_model=temp_settings.face_model,
        embedding_cinza=embedding_to_bytes(base),
        modo="dia",
        det_score=0.95,
        quality_score=0.9,
        status="rotulado",
        pessoa_id=p.id,
    )
    r_pend = Rosto(
        uuid="r-ana-pend",
        origem="fonte",
        foto_id=foto.id,
        bbox="[0,0,10,10]",
        recorte_path="b.jpg",
        embedding=embedding_to_bytes(cand),
        embedding_model=temp_settings.face_model,
        embedding_cinza=embedding_to_bytes(cand),
        modo="dia",
        det_score=0.95,
        quality_score=0.9,
        status="pendente",
    )
    db_session.add_all([r_rot, r_pend])
    db_session.commit()

    # Aumenta limiar dinâmico no banco para 0.75 -> não deve sugerir Ana
    update_dynamic_config(db_session, temp_settings, {"recognition_threshold": 0.75})
    run_clustering_and_suggestions(db_session, temp_settings)
    db_session.refresh(r_pend)
    assert r_pend.pessoa_sugerida_id is None


def test_update_camera_validates_ssrf_and_file_driver(app_client):
    client, settings, engine = app_client
    csrf = _login(client, "admin@casa.local", "SenhaForte123!")

    with Session(engine) as s:
        cam = Camera(uuid="c-upd-ssrf", nome="CamSSRF", driver="yoosee", host="192.168.1.50", habilitada=False)
        s.add(cam)
        s.commit()
        s.refresh(cam)
        cid = cam.id

    r_pub = client.patch(
        f"/api/cameras/{cid}",
        json={"host": "8.8.8.8"},
        headers={"X-CSRF-Token": csrf},
    )
    assert r_pub.status_code == 422

    settings.debug = False
    r_file = client.patch(
        f"/api/cameras/{cid}",
        json={"driver": "arquivo", "caminho_personalizado": "/tmp/x.mp4"},
        headers={"X-CSRF-Token": csrf},
    )
    assert r_file.status_code == 422


def test_capture_live_jpeg_generated_on_demand(temp_settings, db_session: Session):
    cam = Camera(uuid="c-jpeg-od", nome="CamOnDemand", driver="yoosee", habilitada=False)
    db_session.add(cam)
    db_session.commit()
    db_session.refresh(cam)

    th = CameraCaptureThread(cam=cam, settings=temp_settings, engine=db_session.get_bind())
    assert th.get_live_jpeg() is None

    th._latest_frame = np.full((120, 160, 3), 80, dtype=np.uint8)
    jpg = th.get_live_jpeg()
    assert jpg is not None and jpg.startswith(b"\xff\xd8")
