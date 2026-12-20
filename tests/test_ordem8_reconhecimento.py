"""Testes da Ordem 8: max_age dinâmico, evento para rosto de perfil/borrado e avisos na rotulagem."""

from __future__ import annotations

import numpy as np
from sqlmodel import Session, select

from app.models.entities import FonteFotos, Foto, Pessoa, Rosto, embedding_to_bytes
from app.vision.face_engine import DetectedFace
from app.vision.gallery import FaceGallery, _ModeGallery
from app.vision.tracker import FaceTracker
from tests.conftest import make_unit_vec


def _login(client, email: str, senha: str) -> str:
    client.cookies.clear()
    r = client.post("/api/auth/login", json={"email": email, "senha": senha})
    assert r.status_code == 200
    return r.json()["csrf_token"]


def _gallery_with_person(pid: int, name: str, emb: np.ndarray) -> FaceGallery:
    gal = FaceGallery()
    gal._dia = _ModeGallery(
        embeddings=np.vstack([emb, emb, emb]).astype(np.float32),
        person_ids=np.array([pid, pid, pid], dtype=np.int64),
        person_names={pid: name},
        counts_by_person={pid: 3},
    )
    gal._noite = gal._dia
    return gal


def test_dynamic_max_age_keeps_track_alive_at_low_fps():
    gal = _gallery_with_person(1, "Maria", make_unit_vec(1))
    # Simula interval=1.0s -> max_age=3.0s
    tracker = FaceTracker(max_age_seconds=3.0, confirm_window=8, confirm_min_votes=5)
    frame = np.zeros((200, 200, 3), dtype=np.uint8)
    face = DetectedFace(
        bbox=[50.0, 50.0, 150.0, 150.0],
        det_score=0.95,
        kps=[[75.0, 80.0], [125.0, 80.0], [100.0, 100.0], [80.0, 130.0], [120.0, 130.0]],
        embedding=make_unit_vec(2),
        embedding_cinza=None,
        sharpness=100.0,
        yaw_ratio=0.5,
        quality_score=0.9,
        is_valid=True,
        invalid_reasons=[],
    )

    events = []
    # Quadros espaçados de 2.5s (> 2.0s padrão, mas <= 3.0s dinâmico)
    for i in range(6):
        evs, _ = tracker.process_detections([face], frame, gal, "dia", 0.45, now_mono=i * 2.5)
        events.extend(evs)

    assert len(events) == 1
    assert events[0].tipo == "desconhecido"


def test_profile_or_blurred_real_face_generates_nao_identificado_event():
    gal = _gallery_with_person(1, "Maria", make_unit_vec(1))
    tracker = FaceTracker(confirm_window=8, confirm_min_votes=5)
    frame = np.zeros((200, 200, 3), dtype=np.uint8)
    profile_face = DetectedFace(
        bbox=[50.0, 50.0, 150.0, 150.0],
        det_score=0.92,
        kps=[[75.0, 80.0], [125.0, 80.0], [100.0, 100.0], [80.0, 130.0], [120.0, 130.0]],
        embedding=make_unit_vec(99),
        embedding_cinza=None,
        sharpness=100.0,
        yaw_ratio=0.1,
        quality_score=0.4,
        is_valid=False,
        invalid_reasons=["pose_invalida"],
    )

    events = []
    last_anns = []
    for i in range(6):
        evs, anns = tracker.process_detections([profile_face], frame, gal, "dia", 0.45, now_mono=float(i))
        events.extend(evs)
        last_anns = anns

    assert len(last_anns) == 1
    assert last_anns[0].label == "Não identificado"
    assert len(events) == 1
    assert events[0].tipo == "desconhecido"
    assert events[0].pessoa_nome == "Não identificado"


def test_label_faces_warns_low_quality_outlier_and_enforces_200_limit(app_client):
    client, _, engine = app_client
    csrf = _login(client, "admin@casa.local", "SenhaForte123!")

    with Session(engine) as s:
        p = Pessoa(nome="Pedro", nome_normalizado="pedro", tipo="morador")
        fonte = s.exec(select(FonteFotos)).first()
        s.add(p)
        s.commit()
        s.refresh(p)
        foto = Foto(fonte_id=fonte.id, id_externo="pedro.jpg", nome_arquivo="pedro.jpg", status="ok")
        s.add(foto)
        s.commit()
        s.refresh(foto)

        base_emb = make_unit_vec(50)
        outlier_emb = -base_emb  # similaridade -1.0 (< 0.35)
        r_ok = Rosto(
            uuid="r-pedro-ok",
            origem="fonte",
            foto_id=foto.id,
            bbox="[0,0,10,10]",
            recorte_path="ok.jpg",
            embedding=embedding_to_bytes(base_emb),
            embedding_model="buffalo_l",
            embedding_cinza=embedding_to_bytes(base_emb),
            modo="dia",
            det_score=0.95,
            quality_score=0.9,
            status="rotulado",
            pessoa_id=p.id,
        )
        r_bad = Rosto(
            uuid="r-pedro-bad",
            origem="fonte",
            foto_id=foto.id,
            bbox="[0,0,10,10]",
            recorte_path="bad.jpg",
            embedding=embedding_to_bytes(outlier_emb),
            embedding_model="buffalo_l",
            embedding_cinza=embedding_to_bytes(outlier_emb),
            modo="dia",
            det_score=0.7,
            quality_score=0.2,
            status="baixa_qualidade",
        )
        s.add_all([r_ok, r_bad])
        s.commit()
        s.refresh(r_bad)
        p_id, bad_id = p.id, r_bad.id

    r_lbl = client.post(
        "/api/rostos/rotular",
        json={"rosto_ids": [bad_id], "pessoa_id": p_id},
        headers={"X-CSRF-Token": csrf},
    )
    assert r_lbl.status_code == 200
    avisos = r_lbl.json()["avisos"]
    assert any("baixa qualidade" in a for a in avisos)
    assert any("baixa similaridade" in a for a in avisos)

    # Limite de 200 rostos por lote -> 422
    r_too_many = client.post(
        "/api/rostos/rotular",
        json={"rosto_ids": list(range(1, 202)), "pessoa_id": p_id},
        headers={"X-CSRF-Token": csrf},
    )
    assert r_too_many.status_code == 422


def _rosto(valido: bool, marcador: int) -> DetectedFace:
    return DetectedFace(
        bbox=[50.0, 50.0, 150.0, 150.0],
        det_score=0.92,
        kps=[[75.0, 80.0], [125.0, 80.0], [100.0, 100.0], [80.0, 130.0], [120.0, 130.0]],
        embedding=make_unit_vec(marcador),
        embedding_cinza=None,
        sharpness=100.0,
        yaw_ratio=0.5 if valido else 0.1,
        quality_score=0.9 if valido else 0.4,
        is_valid=valido,
        invalid_reasons=[] if valido else ["pose_invalida"],
    )


def _confirmar(tracker, gal, rosto, t0: float):
    frame = np.zeros((200, 200, 3), dtype=np.uint8)
    eventos = []
    for i in range(6):
        evs, _ = tracker.process_detections([rosto], frame, gal, "dia", 0.45, now_mono=t0 + i)
        eventos.extend(evs)
    tracker.clear_tracks()
    return eventos


def test_rosto_borrado_nao_silencia_alerta_de_desconhecido_nitido():
    """Caso real: rosto borrado (era o morador) alertou e o desconhecido nítido 94 s depois ficou mudo."""
    gal = _gallery_with_person(1, "Maria", make_unit_vec(1))
    tracker = FaceTracker(confirm_window=8, confirm_min_votes=5, alert_cooldown_seconds=120)

    borrado = _confirmar(tracker, gal, _rosto(False, 99), t0=0.0)
    assert len(borrado) == 1 and borrado[0].pessoa_nome == "Não identificado"
    assert borrado[0].should_notify

    nitido = _confirmar(tracker, gal, _rosto(True, 50), t0=94.0)
    assert len(nitido) == 1 and nitido[0].pessoa_nome is None
    assert nitido[0].should_notify, "desconhecido nítido deve alertar mesmo após alerta de rosto borrado"

    # Cooldown continua valendo dentro de cada tipo.
    outro_borrado = _confirmar(tracker, gal, _rosto(False, 98), t0=100.0)
    assert len(outro_borrado) == 1 and not outro_borrado[0].should_notify
    outro_nitido = _confirmar(tracker, gal, _rosto(True, 51), t0=160.0)
    assert len(outro_nitido) == 1 and not outro_nitido[0].should_notify


def test_desfazer_evento_restaura_estado_do_tipo_certo():
    gal = _gallery_with_person(1, "Maria", make_unit_vec(1))
    tracker = FaceTracker(confirm_window=8, confirm_min_votes=5)
    ev = _confirmar(tracker, gal, _rosto(True, 50), t0=0.0)[0]
    tracker.desfazer_evento(ev)
    assert tracker.last_unknown_alert_at == {} and tracker.last_unknown_event_at == {}
    assert _confirmar(tracker, gal, _rosto(True, 51), t0=10.0)[0].should_notify


def _vec_com_similaridade(base: np.ndarray, sim: float, seed: int) -> np.ndarray:
    """Vetor unitário com cosseno exato ``sim`` em relação a ``base``."""
    ort = make_unit_vec(seed)
    ort = ort - float(ort @ base) * base
    ort /= np.linalg.norm(ort)
    v = sim * base + np.sqrt(1 - sim**2) * ort
    return (v / np.linalg.norm(v)).astype(np.float32)


def _rosto_com(emb: np.ndarray, valido: bool) -> DetectedFace:
    f = _rosto(valido, 1)
    f.embedding = emb
    return f


def test_rosto_de_lado_do_morador_e_reconhecido_pela_galeria():
    """Caso real: o morador de lado batia 0,84-0,87 com a galeria, mas nem era comparado e alertava."""
    base = make_unit_vec(1)
    gal = _gallery_with_person(1, "Henrique", base)
    tracker = FaceTracker(confirm_window=8, confirm_min_votes=5)
    frame = np.zeros((200, 200, 3), dtype=np.uint8)
    de_lado = _rosto_com(_vec_com_similaridade(base, 0.85, seed=7), valido=False)

    eventos, anotacoes = [], []
    for i in range(6):
        evs, anns = tracker.process_detections([de_lado], frame, gal, "dia", 0.45, now_mono=float(i))
        eventos.extend(evs)
        anotacoes = anns
    assert anotacoes[0].label == "Henrique" and anotacoes[0].recognized
    assert len(eventos) == 1
    assert eventos[0].tipo == "reconhecido" and eventos[0].pessoa_id == 1
    assert not eventos[0].should_notify


def test_rosto_de_lado_exige_margem_extra_de_certeza():
    base = make_unit_vec(1)
    gal = _gallery_with_person(1, "Henrique", base)
    frame = np.zeros((200, 200, 3), dtype=np.uint8)
    duvidoso = _vec_com_similaridade(base, 0.50, seed=8)  # passa 0,45, mas não 0,55

    _, anns = FaceTracker().process_detections(
        [_rosto_com(duvidoso, valido=True)], frame, gal, "dia", 0.45, now_mono=0.0
    )
    assert anns[0].recognized  # rosto de frente: limiar normal

    _, anns = FaceTracker().process_detections(
        [_rosto_com(duvidoso, valido=False)], frame, gal, "dia", 0.45, now_mono=0.0
    )
    assert not anns[0].recognized and anns[0].label == "Não identificado"
