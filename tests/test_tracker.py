"""Testes unitários do tracker, votação, cooldown e modo dia/noite (§14)."""

from __future__ import annotations

import numpy as np

from app.vision.face_engine import DetectedFace
from app.vision.gallery import FaceGallery, _ModeGallery
from app.vision.tracker import FaceTracker, ModeDetector
from tests.conftest import make_unit_vec


def _make_face(emb: np.ndarray, valid: bool = True, bbox=None, quality: float = 0.9) -> DetectedFace:
    return DetectedFace(
        bbox=bbox or [50.0, 50.0, 150.0, 150.0],
        det_score=0.95 if valid else 0.4,
        kps=[[75.0, 80.0], [125.0, 80.0], [100.0, 100.0], [80.0, 130.0], [120.0, 130.0]],
        embedding=emb,
        embedding_cinza=None,
        sharpness=100.0,
        yaw_ratio=0.5 if valid else 0.1,
        quality_score=quality,
        is_valid=valid,
        invalid_reasons=[] if valid else ["pose_invalida"],
    )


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


def test_invalid_face_does_not_generate_event():
    gal = _gallery_with_person(1, "Maria", make_unit_vec(1))
    tracker = FaceTracker(confirm_window=8, confirm_min_votes=5)
    frame = np.zeros((200, 200, 3), dtype=np.uint8)
    bad_face = _make_face(make_unit_vec(99), valid=False)

    for i in range(10):
        events, anns = tracker.process_detections([bad_face], frame, gal, "dia", 0.45, now_mono=float(i))
        assert events == []
        assert anns == []


def test_five_of_eight_unknown_generates_single_event_and_cooldown():
    known_emb = make_unit_vec(1)
    unknown_emb = make_unit_vec(2)
    gal = _gallery_with_person(1, "Maria", known_emb)
    tracker = FaceTracker(confirm_window=8, confirm_min_votes=5, alert_cooldown_seconds=120)
    frame = np.zeros((200, 200, 3), dtype=np.uint8)

    all_events = []
    for i in range(8):
        evs, _ = tracker.process_detections(
            [_make_face(unknown_emb)], frame, gal, "dia", 0.45, now_mono=float(i)
        )
        all_events.extend(evs)

    assert len(all_events) == 1
    assert all_events[0].tipo == "desconhecido"
    assert all_events[0].should_notify is True

    # Novo track fora da janela de agrupamento (60 s) mas dentro do cooldown (120 s):
    # grava evento com should_notify=False
    tracker.clear_tracks()
    second_events = []
    for i in range(70, 76):
        evs, _ = tracker.process_detections(
            [_make_face(unknown_emb)], frame, gal, "dia", 0.45, now_mono=float(i)
        )
        second_events.extend(evs)

    assert len(second_events) == 1
    assert second_events[0].should_notify is False


def test_mixed_person_and_short_track_do_not_confirm():
    emb1 = make_unit_vec(10)
    emb2 = make_unit_vec(20)
    gal = FaceGallery()
    gal._dia = _ModeGallery(
        embeddings=np.vstack([emb1, emb1, emb1, emb2, emb2, emb2]).astype(np.float32),
        person_ids=np.array([1, 1, 1, 2, 2, 2], dtype=np.int64),
        person_names={1: "Maria", 2: "Joao"},
        counts_by_person={1: 3, 2: 3},
    )
    tracker = FaceTracker(confirm_window=8, confirm_min_votes=5)
    frame = np.zeros((200, 200, 3), dtype=np.uint8)

    # Track curto (4 quadros < 5)
    for i in range(4):
        evs, _ = tracker.process_detections([_make_face(emb1)], frame, gal, "dia", 0.45, now_mono=float(i))
        assert evs == []

    # Mistura 4 de Maria e 4 de João na janela de 8 -> nenhum atinge 5 votos
    tracker.clear_tracks()
    for i in range(8):
        emb = emb1 if i % 2 == 0 else emb2
        evs, _ = tracker.process_detections([_make_face(emb)], frame, gal, "dia", 0.45, now_mono=float(i))
        assert evs == []


def test_mode_detector_hysteresis_and_grace():
    det = ModeDetector(ir_color_diff_max=6.0, mode_switch_frames=3, grace_seconds=5.0)
    color_frame = np.zeros((160, 160, 3), dtype=np.uint8)
    color_frame[:, :, 0] = 50
    color_frame[:, :, 1] = 100
    color_frame[:, :, 2] = 180
    gray_frame = np.full((160, 160, 3), 120, dtype=np.uint8)

    mode, switched, in_grace = det.update(color_frame, 1.0)
    assert (mode, switched, in_grace) == ("dia", False, False)

    # 2 quadros cinza ainda não trocam (exige 3)
    for t in (2.0, 3.0):
        mode, switched, _ = det.update(gray_frame, t)
        assert mode == "dia" and not switched

    # 3º quadro cinza troca para noite e entra em período de transição
    mode, switched, in_grace = det.update(gray_frame, 4.0)
    assert (mode, switched, in_grace) == ("noite", True, True)

    # Após 5s sai do período de transição
    mode, switched, in_grace = det.update(gray_frame, 10.0)
    assert (mode, switched, in_grace) == ("noite", False, False)


def _rodar(tracker, gal, emb, inicio, n):
    frame = np.zeros((200, 200, 3), dtype=np.uint8)
    out = []
    for i in range(inicio, inicio + n):
        evs, _ = tracker.process_detections([_make_face(emb)], frame, gal, "dia", 0.45, now_mono=float(i))
        out.extend(evs)
    return out


def test_desconhecido_que_reaparece_dentro_da_janela_gera_um_unico_evento():
    gal = _gallery_with_person(1, "Maria", make_unit_vec(1))
    tracker = FaceTracker(confirm_window=8, confirm_min_votes=5, alert_cooldown_seconds=120)
    unknown = make_unit_vec(2)

    total = len(_rodar(tracker, gal, unknown, 0, 8))
    for k in range(1, 4):  # sai e volta 3 vezes em menos de 60 s
        tracker.clear_tracks()
        total += len(_rodar(tracker, gal, unknown, 8 * k, 8))
    assert total == 1


def test_sem_galeria_minima_nao_gera_evento_de_desconhecido():
    gal = FaceGallery()  # vazia: todo rosto seria "desconhecido"
    tracker = FaceTracker(confirm_window=8, confirm_min_votes=5)
    assert _rodar(tracker, gal, make_unit_vec(2), 0, 12) == []


def test_score_do_desconhecido_ignora_votos_reconhecidos():
    known = make_unit_vec(1)
    gal = _gallery_with_person(1, "Maria", known)
    tracker = FaceTracker(confirm_window=8, confirm_min_votes=5)
    unknown = make_unit_vec(2)
    frame = np.zeros((200, 200, 3), dtype=np.uint8)
    eventos = []
    # 2 votos que reconhecem a Maria (score ~1.0) e depois 6 de desconhecido
    for i, emb in enumerate([known, known] + [unknown] * 6):
        evs, _ = tracker.process_detections([_make_face(emb)], frame, gal, "dia", 0.45, now_mono=float(i))
        eventos.extend(evs)
    assert len(eventos) == 1 and eventos[0].tipo == "desconhecido"
    assert eventos[0].score < 0.45


def test_desfazer_evento_restaura_cooldown_para_nao_perder_o_alerta():
    gal = _gallery_with_person(1, "Maria", make_unit_vec(1))
    tracker = FaceTracker(confirm_window=8, confirm_min_votes=5, alert_cooldown_seconds=120)
    ev = _rodar(tracker, gal, make_unit_vec(2), 0, 8)[0]
    assert ev.should_notify is True
    tracker.desfazer_evento(ev)  # a gravação falhou
    tracker.clear_tracks()
    novo = _rodar(tracker, gal, make_unit_vec(2), 20, 8)
    assert len(novo) == 1 and novo[0].should_notify is True
