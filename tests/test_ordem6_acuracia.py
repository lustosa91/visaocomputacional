"""Testes da Ordem 6: limiar seguro, proteção do cadastro guiado, janela×votos e troca de identidade."""

from __future__ import annotations

import json

import cv2
import numpy as np
from sqlmodel import Session, select

from app.evaluation.metrics import EvalFaceSample, evaluate_embeddings
from app.evaluation.production import compute_production_metrics
from app.models.entities import (
    Avaliacao,
    Camera,
    Evento,
    FonteFotos,
    Foto,
    Pessoa,
    Rosto,
    embedding_to_bytes,
)
from app.services.enrollment_service import concluir_cadastro
from app.services.events_service import review_event
from tests.conftest import FakeFaceEngine, make_near_vec, make_unit_vec


def _login(client, email: str, senha: str) -> str:
    client.cookies.clear()
    r = client.post("/api/auth/login", json={"email": email, "senha": senha})
    assert r.status_code == 200
    return r.json()["csrf_token"]


def _jpeg(marker_r: int) -> bytes:
    img = np.full((240, 240, 3), (120, 160, 200), dtype=np.uint8)
    img[0, 0, 2] = marker_r
    ok, buf = cv2.imencode(".png", img)
    assert ok
    return buf.tobytes()


def test_suggested_threshold_guards_floor_and_min_impostors(app_client):
    client, _, engine = app_client
    csrf = _login(client, "admin@casa.local", "SenhaForte123!")

    base1 = make_unit_vec(101)
    base2 = make_unit_vec(202)
    samples = [
        EvalFaceSample(i + 1, 1, "Maria", make_near_vec(base1, 0.018, 10 + i))
        for i in range(6)
    ] + [
        EvalFaceSample(i + 10, 2, "Joao", make_near_vec(base2, 0.018, 30 + i))
        for i in range(6)
    ]
    # Menos de 30 impostores -> sem sugestão
    res_few = evaluate_embeddings(samples, [make_unit_vec(999)], limiar_atual=0.45)
    assert res_few["limiar_sugerido"] is None

    # Simulada recusada em /api/avaliacao/aplicar-limiar
    with Session(engine) as s:
        s.add(
            Avaliacao(
                execucao_uuid="av-sim",
                disparo="manual",
                embedding_model="buffalo_l",
                modo="dia",
                simulada=True,
                status="ok",
                limiar_usado=0.45,
                n_pessoas=2,
                n_genuinos=12,
                n_consultas_impostor=40,
                limiar_sugerido=0.42,
                detalhes=json.dumps({}),
            )
        )
        s.commit()
    assert (
        client.post(
            "/api/avaliacao/aplicar-limiar",
            json={"modo": "dia"},
            headers={"X-CSRF-Token": csrf},
        ).status_code
        == 400
    )


def test_guided_enrollment_rejects_other_resident_face(temp_settings, db_session: Session):
    maria = Pessoa(nome="Maria", nome_normalizado="maria", tipo="morador")
    joao = Pessoa(nome="Joao", nome_normalizado="joao", tipo="morador")
    fonte = db_session.exec(select(FonteFotos).where(FonteFotos.tipo == "upload")).first()
    db_session.add_all([maria, joao])
    db_session.commit()
    db_session.refresh(maria)
    db_session.refresh(joao)

    foto = Foto(fonte_id=fonte.id, id_externo="m.jpg", nome_arquivo="m.jpg", status="ok")
    db_session.add(foto)
    db_session.commit()
    db_session.refresh(foto)

    # Maria já tem embedding seed=10+20=30 (marker_r=20)
    maria_emb = make_unit_vec(30)
    db_session.add(
        Rosto(
            uuid="r-maria-1",
            origem="fonte",
            foto_id=foto.id,
            bbox="[0,0,10,10]",
            recorte_path="r.jpg",
            embedding=embedding_to_bytes(maria_emb),
            embedding_model="buffalo_l",
            embedding_cinza=embedding_to_bytes(maria_emb),
            modo="dia",
            det_score=0.95,
            quality_score=0.9,
            status="rotulado",
            pessoa_id=maria.id,
        )
    )
    db_session.commit()

    # Tenta cadastrar João usando fotos de Maria (marker_r=20 -> seed=30)
    engine = FakeFaceEngine(default_seed=10)
    fotos = [("frente", _jpeg(20)) for _ in range(5)]
    res = concluir_cadastro(db_session, temp_settings, engine, joao.id, None, fotos)
    assert res["ok"] is False
    assert "Maria" in res.get("erro", "")


def test_cross_validation_window_and_votes_returns_422(app_client):
    client, _, _ = app_client
    csrf = _login(client, "admin@casa.local", "SenhaForte123!")

    r = client.patch(
        "/api/config",
        json={"confirm_window": 5, "confirm_min_votes_night": 6},
        headers={"X-CSRF-Token": csrf},
    )
    assert r.status_code == 422

    r2 = client.patch(
        "/api/config",
        json={"confirm_window": 8, "confirm_min_votes": 3},
        headers={"X-CSRF-Token": csrf},
    )
    assert r2.status_code == 422


def test_identity_swap_counted_in_production_metrics(db_session: Session):
    joao = Pessoa(nome="Joao", nome_normalizado="joao", tipo="morador")
    maria = Pessoa(nome="Maria", nome_normalizado="maria", tipo="morador")
    cam = Camera(uuid="cam-swap", nome="Sala", driver="yoosee")
    db_session.add_all([joao, maria, cam])
    db_session.commit()
    db_session.refresh(joao)
    db_session.refresh(maria)
    db_session.refresh(cam)

    ev = Evento(
        uuid="ev-swap",
        tipo="reconhecido",
        pessoa_id=joao.id,
        pessoa_prevista_id=joao.id,
        camera_id=cam.id,
        modo="dia",
        snapshot_path="",
        revisado=False,
    )
    db_session.add(ev)
    db_session.commit()
    db_session.refresh(ev)

    # Admin corrige dizendo que era Maria (troca de identidade)
    review_event(db_session, evento_id=ev.id, pessoa_id=maria.id, admin_id=None)
    prod = compute_production_metrics(db_session, dias=30)
    assert prod["dia"]["erros_identificacao_reais"] == 1
