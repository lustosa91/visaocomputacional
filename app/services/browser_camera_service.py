"""Câmera do navegador: reconhece rostos num quadro JPEG enviado pelo celular/PC.

Não grava eventos nem dispara alertas: serve para o usuário ver, ao vivo, quem o sistema
identifica. Usa uma instância própria do FaceEngine (spec §4.2: não compartilhar o modelo
entre threads), carregada só no primeiro quadro, e a mesma galeria dia/noite do worker.
"""

from __future__ import annotations

import threading
import time
from contextlib import contextmanager
from typing import Any, Callable, Generator, Optional

import cv2
import numpy as np
from sqlalchemy.engine import Engine
from sqlmodel import Session

from app.config import Settings
from app.imageio import compute_color_diff
from app.services.config_service import get_effective_config
from app.vision.face_engine import FaceEngineProtocol
from app.vision.gallery import FaceGallery

MAX_FRAME_BYTES = 3 * 1024 * 1024


def load_ca_certificate_der(settings: Settings) -> Optional[bytes]:
    """Certificado PÚBLICO da CA local (gerado por scripts/gerar_certificado.py) em DER.

    Só lê o arquivo fixo secrets/tls/ca.crt; não expõe chaves nem outros arquivos.
    """
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization

    path = settings.secrets_dir / "tls" / "ca.crt"
    if not path.is_file():
        return None
    cert = x509.load_pem_x509_certificate(path.read_bytes())
    return cert.public_bytes(serialization.Encoding.DER)


class InvalidFrameError(ValueError):
    """Quadro vazio ou que não decodifica como imagem."""


class BrowserRecognizer:
    def __init__(
        self,
        settings: Settings,
        engine: Engine,
        face_engine_factory: Optional[Callable[[Settings], FaceEngineProtocol]] = None,
    ) -> None:
        self.settings = settings
        self.engine = engine
        self._factory = face_engine_factory
        self._face_engine: Optional[FaceEngineProtocol] = None
        self._gallery = FaceGallery()
        self._lock = threading.Lock()

    def _get_face_engine(self) -> FaceEngineProtocol:
        if self._face_engine is None:
            if self._factory is None:
                from app.vision.face_engine import InsightFaceEngine

                self._factory = InsightFaceEngine
            self._face_engine = self._factory(self.settings)
        return self._face_engine

    @contextmanager
    def engine_exclusivo(self) -> Generator[FaceEngineProtocol, None, None]:
        """Empresta o modelo (carregado sob demanda) com exclusividade: usado pelo cadastro guiado."""
        with self._lock:
            yield self._get_face_engine()

    def recognize_jpeg(self, data: bytes) -> dict[str, Any]:
        if not data:
            raise InvalidFrameError("Quadro vazio.")
        try:
            import io

            from PIL import Image

            with Image.open(io.BytesIO(data)) as img:
                w_px, h_px = img.size
                if w_px <= 0 or h_px <= 0 or w_px > 8000 or h_px > 8000 or (w_px * h_px) > 40_000_000:
                    raise InvalidFrameError("Dimensões da imagem fora do limite permitido.")
        except InvalidFrameError:
            raise
        except Exception as exc:
            raise InvalidFrameError("O quadro enviado não é uma imagem válida.") from exc
        bgr = cv2.imdecode(np.frombuffer(data, dtype=np.uint8), cv2.IMREAD_COLOR)
        if bgr is None or bgr.size == 0:
            raise InvalidFrameError("O quadro enviado não é uma imagem válida.")

        t0 = time.perf_counter()
        h, w = bgr.shape[:2]
        modo = "noite" if compute_color_diff(bgr) < self.settings.ir_color_diff_max else "dia"

        with self._lock:  # uma inferência por vez nesta instância do modelo
            face_engine = self._get_face_engine()
            with Session(self.engine) as session:
                self._gallery.check_and_reload(session, face_engine.model_name)
                cfg = get_effective_config(session, self.settings)
            limiar = float(
                cfg["recognition_threshold_night"] if modo == "noite" else cfg["recognition_threshold"]
            )
            faces = face_engine.detect_faces(bgr, mode=modo)
            rostos = []
            for f in faces:
                m = self._gallery.match(f.embedding, mode=modo, threshold=limiar)
                x1, y1, x2, y2 = f.bbox
                rostos.append(
                    {
                        "bbox": [
                            max(0.0, x1 / w), max(0.0, y1 / h), min(1.0, x2 / w), min(1.0, y2 / h)
                        ],
                        "nome": m.pessoa_nome if m.recognized else None,
                        "reconhecido": bool(m.recognized),
                        "score": round(float(m.score), 3),
                        "valido": bool(f.is_valid),
                        "motivos": list(f.invalid_reasons),
                    }
                )
            galeria_vazia = self._gallery.total_faces(modo) == 0

        return {
            "largura": w,
            "altura": h,
            "modo": modo,
            "limiar": limiar,
            "galeria_vazia": galeria_vazia,
            "rostos": rostos,
            "ms": int((time.perf_counter() - t0) * 1000),
        }


def obter_recognizer(app: Any) -> BrowserRecognizer:
    """Instância única por app: o modelo é compartilhado pela câmera do navegador e pelo cadastro guiado."""
    rec = getattr(app.state, "browser_recognizer", None)
    if rec is None:
        rec = BrowserRecognizer(app.state.settings, app.state.engine)
        app.state.browser_recognizer = rec
    return rec
