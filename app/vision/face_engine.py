"""Motor de detecção e reconhecimento facial (InsightFace) + filtro de qualidade (§5.2)."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Protocol

import cv2
import numpy as np

from app.config import Settings
from app.imageio import apply_night_clahe

logger = logging.getLogger(__name__)


@dataclass
class DetectedFace:
    bbox: list[float]  # [x1, y1, x2, y2] em coordenadas da imagem original
    det_score: float
    kps: list[list[float]]  # 5 pontos: olho esq, olho dir, nariz, boca esq, boca dir
    embedding: np.ndarray  # float32 (512,) normalizado L2
    embedding_cinza: np.ndarray | None
    sharpness: float
    yaw_ratio: float
    quality_score: float
    is_valid: bool
    invalid_reasons: list[str] = field(default_factory=list)


class FaceEngineProtocol(Protocol):
    """Interface injetável para facilitar testes unitários sem modelo real."""

    provider_name: str
    model_name: str

    def detect_faces(
        self,
        bgr: np.ndarray,
        mode: str = "dia",
        extract_gray_embedding: bool = False,
    ) -> list[DetectedFace]:
        ...


def evaluate_face_quality(
    bgr: np.ndarray,
    bbox: list[float],
    det_score: float,
    kps: list[list[float]],
    mode: str,
    settings: Settings,
) -> tuple[float, float, float, bool, list[str]]:
    """Aplica o filtro de qualidade (§5.2) e retorna (sharpness, yaw_ratio, quality_score, is_valid, reasons)."""
    h, w = bgr.shape[:2]
    x1, y1, x2, y2 = [float(v) for v in bbox]
    side = min(max(0.0, x2 - x1), max(0.0, y2 - y1))

    reasons: list[str] = []
    if side < settings.min_face_px:
        reasons.append("tamanho_pequeno")
    if det_score < settings.min_det_score:
        reasons.append("baixa_confianca")

    ix1 = max(0, int(round(x1)))
    iy1 = max(0, int(round(y1)))
    ix2 = min(w, int(round(x2)))
    iy2 = min(h, int(round(y2)))

    if ix2 <= ix1 or iy2 <= iy1:
        sharpness = 0.0
    else:
        crop = bgr[iy1:iy2, ix1:ix2]
        gray = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY)
        resized = cv2.resize(gray, (112, 112), interpolation=cv2.INTER_AREA)
        sharpness = float(cv2.Laplacian(resized, cv2.CV_64F).var())

    min_sharp = settings.min_sharpness_night if mode == "noite" else settings.min_sharpness
    if sharpness < min_sharp:
        reasons.append("borrado")

    # Pose (yaw): r = (nariz.x - olho_esq.x) / (olho_dir.x - olho_esq.x)
    left_eye_x = float(kps[0][0])
    right_eye_x = float(kps[1][0])
    nose_x = float(kps[2][0])
    denom = right_eye_x - left_eye_x
    if denom <= 0.0:
        yaw_ratio = 0.0
        reasons.append("pose_invalida")
    else:
        yaw_ratio = (nose_x - left_eye_x) / denom
        if not (settings.yaw_ratio_min <= yaw_ratio <= settings.yaw_ratio_max):
            reasons.append("pose_invalida")

    # quality_score (0 a 1) = média de 4 termos normalizados
    term_size = min(1.0, side / 120.0)
    term_det = max(0.0, min(1.0, float(det_score)))
    term_sharp = min(1.0, sharpness / 150.0)
    term_yaw = max(0.0, min(1.0, 1.0 - abs(yaw_ratio - 0.5) * 2.0))
    quality_score = float((term_size + term_det + term_sharp + term_yaw) / 4.0)

    return sharpness, float(yaw_ratio), quality_score, len(reasons) == 0, reasons


def _l2_normalize(vec: np.ndarray) -> np.ndarray:
    arr = np.asarray(vec, dtype=np.float32).reshape(-1)
    norm = float(np.linalg.norm(arr))
    if norm > 0.0:
        arr = arr / norm
    return arr


class InsightFaceEngine:
    """Wrapper do InsightFace buffalo_l com seleção automática CUDA/CPU e modo noturno."""

    def __init__(self, settings: Settings) -> None:
        import onnxruntime as ort
        from insightface.app import FaceAnalysis

        self.settings = settings
        self.model_name = settings.face_model

        available = ort.get_available_providers()
        if "CUDAExecutionProvider" in available:
            providers = ["CUDAExecutionProvider", "CPUExecutionProvider"]
            ctx_id = 0
            self.provider_name = "CUDAExecutionProvider"
        else:
            providers = ["CPUExecutionProvider"]
            ctx_id = -1
            self.provider_name = "CPUExecutionProvider"

        settings.models_dir.mkdir(parents=True, exist_ok=True)
        logger.info(
            "Inicializando InsightFace (%s) em %s com provider=%s",
            self.model_name,
            settings.models_dir,
            self.provider_name,
        )
        self._app = FaceAnalysis(
            name=self.model_name,
            root=str(settings.models_dir),
            allowed_modules=["detection", "recognition"],
            providers=providers,
        )
        self._app.prepare(ctx_id=ctx_id, det_size=(settings.det_size, settings.det_size))

    def detect_faces(
        self,
        bgr: np.ndarray,
        mode: str = "dia",
        extract_gray_embedding: bool = False,
    ) -> list[DetectedFace]:
        if bgr is None or bgr.size == 0:
            return []

        orig_h, orig_w = bgr.shape[:2]
        max_side = max(orig_h, orig_w)
        scale = 1.0
        work_img = bgr
        if max_side > self.settings.max_image_side:
            scale = self.settings.max_image_side / float(max_side)
            new_w = max(1, int(round(orig_w * scale)))
            new_h = max(1, int(round(orig_h * scale)))
            work_img = cv2.resize(bgr, (new_w, new_h), interpolation=cv2.INTER_AREA)

        if mode == "noite" and self.settings.night_clahe:
            detect_img = apply_night_clahe(work_img, use_clahe=True)
        elif mode == "noite":
            detect_img = apply_night_clahe(work_img, use_clahe=False)
        else:
            detect_img = work_img

        raw_faces = self._app.get(detect_img)
        if not raw_faces:
            return []

        gray_img: np.ndarray | None = None
        rec_model = self._app.models.get("recognition")
        if extract_gray_embedding and rec_model is not None:
            gray_img = apply_night_clahe(work_img, use_clahe=self.settings.night_clahe)

        results: list[DetectedFace] = []
        inv_scale = 1.0 / scale
        for face in raw_faces:
            bbox_scaled = [float(v) for v in face.bbox]
            kps_scaled = [[float(x), float(y)] for x, y in face.kps]

            bbox_orig = [v * inv_scale for v in bbox_scaled]
            kps_orig = [[x * inv_scale, y * inv_scale] for x, y in kps_scaled]
            det_score = float(face.det_score)
            emb = _l2_normalize(face.normed_embedding)

            emb_gray: np.ndarray | None = None
            if extract_gray_embedding:
                if gray_img is not None and rec_model is not None:
                    raw_gray_emb = rec_model.get(gray_img, face)
                    emb_gray = _l2_normalize(raw_gray_emb)
                else:
                    emb_gray = emb.copy()

            sharpness, yaw_ratio, quality_score, is_valid, reasons = evaluate_face_quality(
                bgr=bgr,
                bbox=bbox_orig,
                det_score=det_score,
                kps=kps_orig,
                mode=mode,
                settings=self.settings,
            )

            results.append(
                DetectedFace(
                    bbox=bbox_orig,
                    det_score=det_score,
                    kps=kps_orig,
                    embedding=emb,
                    embedding_cinza=emb_gray,
                    sharpness=sharpness,
                    yaw_ratio=yaw_ratio,
                    quality_score=quality_score,
                    is_valid=is_valid,
                    invalid_reasons=reasons,
                )
            )

        return results
