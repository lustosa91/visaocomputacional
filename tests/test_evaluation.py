"""Testes da engine de avaliação (métricas, quase duplicados, Wilson, insuficiente, produção, §14)."""

from __future__ import annotations

from sqlmodel import Session

from app.evaluation.metrics import EvalFaceSample, evaluate_embeddings, wilson_ci
from app.evaluation.production import compute_production_metrics
from app.models.entities import Camera, Evento, Pessoa
from tests.conftest import make_near_vec, make_unit_vec


def test_metrics_known_clusters_near_duplicates_and_threshold():
    base1 = make_unit_vec(100)
    base2 = make_unit_vec(200)

    samples = []
    rid = 1
    # Pessoa 1: 6 rostos próximos (não quase-duplicados entre si, noise=0.018 -> sim ~0.85)
    for i in range(6):
        samples.append(
            EvalFaceSample(
                rosto_id=rid,
                pessoa_id=1,
                pessoa_nome="Maria",
                embedding=make_near_vec(base1, noise=0.018, seed=10 + i),
            )
        )
        rid += 1

    # Pessoa 2: 6 rostos
    for i in range(6):
        samples.append(
            EvalFaceSample(
                rosto_id=rid,
                pessoa_id=2,
                pessoa_nome="Joao",
                embedding=make_near_vec(base2, noise=0.018, seed=30 + i),
            )
        )
        rid += 1

    impostors = [make_unit_vec(900 + i) for i in range(30)]
    res = evaluate_embeddings(
        samples=samples,
        real_impostor_embeddings=impostors,
        limiar_atual=0.45,
        target_far=0.01,
    )
    assert res["status"] == "ok"
    assert res["acuracia"] == 1.0
    assert res["frr"] == 0.0
    assert res["far"] == 0.0
    assert res["limiar_sugerido"] is not None
    assert res["limiar_sugerido"] >= 0.35
    assert "acuracia" in res["detalhes"]["intervalos"]  # < 200 amostras -> Wilson CI


def test_near_duplicates_excluded_together_in_loo():
    base1 = make_unit_vec(300)
    # 5 cópias quase idênticas (sim >= 0.99) -> ao retirar o grupo todo, pessoa fica sem nenhum rosto na galeria
    samples = [
        EvalFaceSample(
            rosto_id=i + 1,
            pessoa_id=1,
            pessoa_nome="Solo",
            embedding=make_near_vec(base1, noise=0.001, seed=i),
        )
        for i in range(5)
    ]
    res = evaluate_embeddings(samples=samples, real_impostor_embeddings=[], limiar_atual=0.45)
    assert res["status"] == "insuficiente"


def test_insufficient_when_less_than_5_faces():
    base = make_unit_vec(400)
    samples = [
        EvalFaceSample(rosto_id=i + 1, pessoa_id=1, pessoa_nome="Ana", embedding=make_near_vec(base, 0.05, i))
        for i in range(4)
    ]
    res = evaluate_embeddings(samples=samples, real_impostor_embeddings=[], limiar_atual=0.45)
    assert res["status"] == "insuficiente"
    assert len(res["detalhes"]["pessoas_insuficientes"]) == 1


def test_wilson_ci_bounds():
    lo, hi = wilson_ci(19, 20)
    assert 0.75 < lo < 0.95
    assert 0.95 < hi <= 1.0


def test_production_metrics_from_reviewed_events(db_session: Session):
    p = Pessoa(nome="Maria", nome_normalizado="maria", tipo="morador")
    cam = Camera(uuid="cam-eval-1", nome="CamEval", driver="yoosee")
    db_session.add(p)
    db_session.add(cam)
    db_session.commit()
    db_session.refresh(p)
    db_session.refresh(cam)

    # 1 desconhecido revisado como desconhecido mesmo (verdadeiro positivo)
    e1 = Evento(uuid="e1", tipo="desconhecido", camera_id=cam.id, modo="dia", snapshot_path="", revisado=True, pessoa_id=None)
    # 1 desconhecido revisado como Maria (falso alarme)
    e2 = Evento(uuid="e2", tipo="desconhecido", camera_id=cam.id, modo="dia", snapshot_path="", revisado=True, pessoa_id=p.id)
    # 1 reconhecido revisado como desconhecido (erro real)
    e3 = Evento(uuid="e3", tipo="reconhecido", camera_id=cam.id, modo="dia", snapshot_path="", revisado=True, pessoa_id=None)
    db_session.add_all([e1, e2, e3])
    db_session.commit()

    prod = compute_production_metrics(db_session, dias=30)
    assert prod["dia"]["total_eventos"] == 3
    assert prod["dia"]["falsos_alarmes"] == 1
    assert prod["dia"]["precisao_alertas"] == 0.5
    assert prod["dia"]["erros_identificacao_reais"] == 1
