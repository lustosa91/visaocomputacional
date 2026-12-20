"""Tracker de rostos, votação temporal, cooldown e histerese dia/noite (§5.4, §5.5, §5.9)."""

from __future__ import annotations

from collections import Counter, deque
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

import numpy as np

from app.imageio import compute_color_diff
from app.timeutil import is_within_alert_schedule, utc_now
from app.vision.face_engine import DetectedFace
from app.vision.gallery import FaceGallery


@dataclass
class VoteRecord:
    is_unknown: bool
    pessoa_id: int | None
    pessoa_nome: str | None
    score: float
    invalid_face: bool = False


@dataclass
class FaceTrack:
    track_id: int
    last_bbox: list[float]
    last_embedding: np.ndarray
    last_seen: float
    votes: deque[VoteRecord] = field(default_factory=deque)
    best_quality: float = -1.0
    best_face: Optional[DetectedFace] = None
    best_frame: Optional[np.ndarray] = None
    best_label: str = "Desconhecido"
    best_score: float = 0.0
    decided: bool = False


@dataclass
class ConfirmedEvent:
    tipo: str  # 'desconhecido' | 'reconhecido'
    pessoa_id: int | None
    pessoa_nome: str | None
    score: float
    modo: str
    should_notify: bool
    best_face: DetectedFace
    best_frame: np.ndarray
    # Estado do tracker antes de decidir este evento; permite desfazer se a gravação falhar.
    estado_anterior: tuple[bool, float | None, float | None] | None = None


@dataclass
class FrameAnnotation:
    bbox: list[float]
    label: str
    score: float
    recognized: bool


class ModeDetector:
    """Detecta modo dia/noite com histerese e janela de transição (§5.9)."""

    def __init__(
        self,
        ir_color_diff_max: float = 6.0,
        mode_switch_frames: int = 10,
        grace_seconds: float = 5.0,
    ) -> None:
        self.ir_color_diff_max = ir_color_diff_max
        self.mode_switch_frames = mode_switch_frames
        self.grace_seconds = grace_seconds
        self.current_mode: str = "dia"
        self._candidate_mode: str | None = None
        self._candidate_count: int = 0
        self._grace_until: float = 0.0

    def update(self, bgr: np.ndarray, now_mono: float) -> tuple[str, bool, bool]:
        """Atualiza com novo quadro. Retorna (modo_atual, mudou_agora, em_transicao)."""
        d_val = compute_color_diff(bgr)
        return self.update_from_diff(d_val, now_mono)

    def update_from_diff(self, color_diff: float, now_mono: float) -> tuple[str, bool, bool]:
        observed = "noite" if color_diff < self.ir_color_diff_max else "dia"
        switched = False

        if observed == self.current_mode:
            self._candidate_mode = None
            self._candidate_count = 0
        else:
            if self._candidate_mode == observed:
                self._candidate_count += 1
            else:
                self._candidate_mode = observed
                self._candidate_count = 1

            if self._candidate_count >= self.mode_switch_frames:
                self.current_mode = observed
                self._candidate_mode = None
                self._candidate_count = 0
                self._grace_until = now_mono + self.grace_seconds
                switched = True

        in_grace = now_mono < self._grace_until
        return self.current_mode, switched, in_grace


def _iou(box_a: list[float], box_b: list[float]) -> float:
    ax1, ay1, ax2, ay2 = box_a
    bx1, by1, bx2, by2 = box_b
    ix1 = max(ax1, bx1)
    iy1 = max(ay1, by1)
    ix2 = min(ax2, bx2)
    iy2 = min(ay2, by2)
    iw = max(0.0, ix2 - ix1)
    ih = max(0.0, iy2 - iy1)
    inter = iw * ih
    if inter <= 0.0:
        return 0.0
    area_a = max(0.0, ax2 - ax1) * max(0.0, ay2 - ay1)
    area_b = max(0.0, bx2 - bx1) * max(0.0, by2 - by1)
    union = area_a + area_b - inter
    return inter / union if union > 0.0 else 0.0


def _bbox_center(bbox: list[float]) -> tuple[float, float]:
    return (bbox[0] + bbox[2]) / 2.0, (bbox[1] + bbox[3]) / 2.0


# Rosto fora do filtro de qualidade (perfil, borrado) só é reconhecido com limiar + esta margem.
# Medido nos dados reais: o morador de lado ficou em 0,84-0,87 contra a própria galeria e
# rostos desconhecidos em ~0,05; com limiar 0,45 de dia isso exige 0,55.
MARGEM_ROSTO_DIFICIL = 0.10


class FaceTracker:
    """Associa rostos em sequência e aplica votação temporal para evitar falsos alarmes."""

    def __init__(
        self,
        iou_min: float = 0.3,
        max_age_seconds: float = 2.0,
        confirm_window: int = 8,
        confirm_min_votes: int = 5,
        confirm_min_votes_night: int = 6,
        alert_cooldown_seconds: int = 120,
        recognized_cooldown_seconds: int = 600,
        unknown_event_interval_seconds: float = 60.0,
    ) -> None:
        self.unknown_event_interval_seconds = unknown_event_interval_seconds
        self.iou_min = iou_min
        self.max_age_seconds = max_age_seconds
        self.confirm_window = confirm_window
        self.confirm_min_votes = confirm_min_votes
        self.confirm_min_votes_night = confirm_min_votes_night
        self.alert_cooldown_seconds = alert_cooldown_seconds
        self.recognized_cooldown_seconds = recognized_cooldown_seconds

        self._next_id = 1
        self.tracks: dict[int, FaceTrack] = {}
        # Janela de agrupamento e cooldown de desconhecido, separados por tipo de rosto:
        # chave False = rosto comparável com a galeria; True = só perfil/borrado ("Não identificado").
        # Um rosto borrado (que muitas vezes é de um morador) não pode silenciar o alerta de um
        # rosto desconhecido nítido logo em seguida.
        self.last_unknown_event_at: dict[bool, float] = {}
        self.last_unknown_alert_at: dict[bool, float] = {}
        self.last_recognized_at: dict[int, float] = {}

    def desfazer_evento(self, ev: ConfirmedEvent) -> None:
        """Restaura cooldown/intervalo quando o evento não pôde ser gravado (não perder o alerta)."""
        if ev.tipo == "desconhecido" and ev.estado_anterior is not None:
            chave, alerta, evento = ev.estado_anterior
            for estado, valor in ((self.last_unknown_alert_at, alerta), (self.last_unknown_event_at, evento)):
                if valor is None:
                    estado.pop(chave, None)
                else:
                    estado[chave] = valor

    def clear_tracks(self) -> None:
        """Descarta todos os tracks ativos (usado na transição dia/noite)."""
        self.tracks.clear()

    def _expire_old(self, now_mono: float) -> None:
        expired = [
            tid for tid, tr in self.tracks.items()
            if (now_mono - tr.last_seen) > self.max_age_seconds
        ]
        for tid in expired:
            del self.tracks[tid]

    def _match_track(self, face: DetectedFace, used_ids: set[int]) -> FaceTrack | None:
        best_track: FaceTrack | None = None
        best_iou = -1.0

        for tid, tr in self.tracks.items():
            if tid in used_ids:
                continue
            val = _iou(face.bbox, tr.last_bbox)
            if val >= self.iou_min and val > best_iou:
                best_iou = val
                best_track = tr

        if best_track is not None:
            return best_track

        # Fallback por similaridade de embedding + distância de centro (§5.4)
        fx, fy = _bbox_center(face.bbox)
        fw = max(1.0, face.bbox[2] - face.bbox[0])
        best_sim = -1.0
        for tid, tr in self.tracks.items():
            if tid in used_ids:
                continue
            tx, ty = _bbox_center(tr.last_bbox)
            dist = float(np.hypot(fx - tx, fy - ty))
            if dist >= 1.5 * fw:
                continue
            sim = float(np.dot(face.embedding, tr.last_embedding))
            if sim >= 0.5 and sim > best_sim:
                best_sim = sim
                best_track = tr

        return best_track

    def process_detections(
        self,
        faces: list[DetectedFace],
        frame: np.ndarray,
        gallery: FaceGallery,
        mode: str,
        threshold: float,
        now_mono: float,
        *,
        alerts_enabled: bool = True,
        alert_schedule: str = "",
        registrar_reconhecidos: bool = True,
        tz_name: str = "America/Sao_Paulo",
        now_utc: datetime | None = None,
    ) -> tuple[list[ConfirmedEvent], list[FrameAnnotation]]:
        """Processa detecções de um quadro e retorna (eventos_confirmados, anotações_live)."""
        self._expire_old(now_mono)
        confirmed: list[ConfirmedEvent] = []
        annotations: list[FrameAnnotation] = []
        used_track_ids: set[int] = set()

        min_votes = self.confirm_min_votes_night if mode == "noite" else self.confirm_min_votes

        for face in faces:
            if not face.is_valid:
                # Ignora detecções muito fracas/ruído, mas acompanha rostos reais de perfil/borrados.
                if "baixa_confianca" in face.invalid_reasons or face.det_score < 0.5:
                    continue
                # Rosto de lado/borrado também é comparado com a galeria (que aprende esses ângulos
                # quando o admin confirma a pessoa nos eventos), mas exige mais certeza.
                match = gallery.match(
                    face.embedding, mode=mode, threshold=threshold + MARGEM_ROSTO_DIFICIL
                )
                if match.recognized and match.pessoa_nome:
                    label = match.pessoa_nome
                    match_recognized = True
                    match_pid = match.pessoa_id
                    match_nome = match.pessoa_nome
                    match_score = match.score
                else:
                    label = "Não identificado"
                    match_recognized = False
                    match_pid = None
                    match_nome = None
                    match_score = 0.0
            else:
                match = gallery.match(face.embedding, mode=mode, threshold=threshold)
                label = match.pessoa_nome if match.recognized and match.pessoa_nome else "Desconhecido"
                match_recognized = match.recognized
                match_pid = match.pessoa_id if match.recognized else None
                match_nome = match.pessoa_nome if match.recognized else None
                match_score = match.score

            annotations.append(
                FrameAnnotation(
                    bbox=face.bbox,
                    label=label,
                    score=match_score,
                    recognized=match_recognized,
                )
            )

            track = self._match_track(face, used_track_ids)
            if track is None:
                track = FaceTrack(
                    track_id=self._next_id,
                    last_bbox=face.bbox,
                    last_embedding=face.embedding,
                    last_seen=now_mono,
                    votes=deque(maxlen=self.confirm_window),
                )
                self.tracks[track.track_id] = track
                self._next_id += 1

            used_track_ids.add(track.track_id)
            track.last_bbox = face.bbox
            track.last_embedding = face.embedding
            track.last_seen = now_mono

            if face.quality_score > track.best_quality:
                track.best_quality = face.quality_score
                track.best_face = face
                track.best_frame = frame.copy()
                track.best_label = label
                track.best_score = match_score

            if track.decided:
                continue

            track.votes.append(
                VoteRecord(
                    is_unknown=not match_recognized,
                    pessoa_id=match_pid,
                    pessoa_nome=match_nome,
                    score=match_score,
                    invalid_face=not face.is_valid,
                )
            )

            if len(track.votes) < min_votes:
                continue

            unknown_votes = sum(1 for v in track.votes if v.is_unknown)
            person_counts = Counter(v.pessoa_id for v in track.votes if not v.is_unknown and v.pessoa_id is not None)

            if unknown_votes >= min_votes:
                track.decided = True
                # Sem galeria mínima todo rosto seria "desconhecido": não é informação útil.
                if not gallery.has_minimum_gallery():
                    continue
                unk_votes = [v for v in track.votes if v.is_unknown]
                all_invalid = bool(unk_votes) and all(v.invalid_face for v in unk_votes)
                # Mesmo desconhecido parado/intermitente reaparece como novo track a cada poucos
                # segundos: agrupa num único evento dentro da janela (o alerta já tem cooldown).
                ultimo_evento = self.last_unknown_event_at.get(all_invalid)
                if (
                    ultimo_evento is not None
                    and (now_mono - ultimo_evento) < self.unknown_event_interval_seconds
                ):
                    continue
                ultimo_alerta = self.last_unknown_alert_at.get(all_invalid)
                estado_anterior = (all_invalid, ultimo_alerta, ultimo_evento)
                self.last_unknown_event_at[all_invalid] = now_mono
                in_schedule = is_within_alert_schedule(
                    alert_schedule,
                    dt_utc=now_utc or utc_now(),
                    tz_name=tz_name,
                )
                in_cooldown = (
                    ultimo_alerta is not None
                    and (now_mono - ultimo_alerta) < self.alert_cooldown_seconds
                )
                should_notify = alerts_enabled and in_schedule and not in_cooldown
                if should_notify:
                    self.last_unknown_alert_at[all_invalid] = now_mono

                # Melhor score entre os votos de desconhecido (não mistura votos reconhecidos).
                best_score = max((v.score for v in unk_votes), default=match_score)
                confirmed.append(
                    ConfirmedEvent(
                        tipo="desconhecido",
                        pessoa_id=None,
                        pessoa_nome="Não identificado" if all_invalid else None,
                        score=best_score,
                        modo=mode,
                        should_notify=should_notify,
                        best_face=track.best_face or face,
                        best_frame=track.best_frame if track.best_frame is not None else frame.copy(),
                        estado_anterior=estado_anterior,
                    )
                )
            elif person_counts:
                top_pid, top_count = person_counts.most_common(1)[0]
                if top_count >= min_votes:
                    track.decided = True
                    if not registrar_reconhecidos:
                        continue
                    last_rec = self.last_recognized_at.get(top_pid)
                    if last_rec is not None and (now_mono - last_rec) < self.recognized_cooldown_seconds:
                        continue
                    self.last_recognized_at[top_pid] = now_mono

                    matching_votes = [v for v in track.votes if v.pessoa_id == top_pid]
                    best_score = max(v.score for v in matching_votes)
                    top_name = matching_votes[-1].pessoa_nome
                    confirmed.append(
                        ConfirmedEvent(
                            tipo="reconhecido",
                            pessoa_id=top_pid,
                            pessoa_nome=top_name,
                            score=best_score,
                            modo=mode,
                            should_notify=False,
                            best_face=track.best_face or face,
                            best_frame=track.best_frame if track.best_frame is not None else frame.copy(),
                        )
                    )

        return confirmed, annotations
