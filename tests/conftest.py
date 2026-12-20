"""Fixtures compartilhadas de teste (SQLite temporário migrado, FakeFaceEngine, clientes HTTP)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from app.config import Settings
from app.db.session import dispose_engine, get_engine, run_migrations
from app.imageio import write_image
from app.main import create_app
from app.models.entities import Usuario
from app.security.passwords import hash_password
from app.vision.face_engine import DetectedFace


def make_unit_vec(seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    vec = rng.normal(size=512).astype(np.float32)
    return vec / np.linalg.norm(vec)


def make_near_vec(base: np.ndarray, noise: float = 0.05, seed: int = 1) -> np.ndarray:
    rng = np.random.default_rng(seed)
    v = base + rng.normal(scale=noise, size=512).astype(np.float32)
    return v / np.linalg.norm(v)


class FakeFaceEngine:
    """Engine determinístico para testes unitários e de API sem modelo real."""

    provider_name = "FakeCPUProvider"
    model_name = "buffalo_l"

    def __init__(self, mapping: dict[int, list[DetectedFace]] | None = None, default_seed: int = 10) -> None:
        self.mapping = mapping or {}
        self.default_seed = default_seed

    def detect_faces(
        self,
        bgr: np.ndarray,
        mode: str = "dia",
        extract_gray_embedding: bool = False,
    ) -> list[DetectedFace]:
        key = int(bgr[0, 0, 2]) if bgr is not None and bgr.size > 0 else 0
        if key in self.mapping:
            return self.mapping[key]

        emb = make_unit_vec(self.default_seed + key)
        return [
            DetectedFace(
                bbox=[20.0, 20.0, 140.0, 140.0],
                det_score=0.95,
                kps=[[50.0, 60.0], [110.0, 60.0], [80.0, 85.0], [55.0, 115.0], [105.0, 115.0]],
                embedding=emb,
                embedding_cinza=emb.copy() if extract_gray_embedding else None,
                sharpness=120.0,
                yaw_ratio=0.5,
                quality_score=0.92,
                is_valid=True,
                invalid_reasons=[],
            )
        ]


@pytest.fixture()
def temp_settings(tmp_path: Path) -> Settings:
    data_dir = tmp_path / "VisaoData"
    roots_dir = tmp_path / "LocalRoots"
    roots_dir.mkdir(parents=True, exist_ok=True)
    settings = Settings(
        data_dir=data_dir,
        secret_key="chave-de-teste-muito-longa-e-segura-123456",
        local_photo_roots=str(roots_dir),
        enable_vision_worker=False,
        enable_scheduler=False,
        debug=True,
    )
    settings.ensure_data_dirs()
    run_migrations(settings)
    yield settings
    dispose_engine(settings.db_path)


@pytest.fixture()
def db_session(temp_settings: Settings) -> Session:
    engine = get_engine(temp_settings)
    with Session(engine) as session:
        yield session


@pytest.fixture()
def app_client(temp_settings: Settings):
    app = create_app(custom_settings=temp_settings)
    from app.db.session import get_session

    engine = get_engine(temp_settings)

    def _override_session():
        with Session(engine) as s:
            yield s

    app.dependency_overrides[get_session] = _override_session

    with Session(engine) as session:
        admin = Usuario(
            email="admin@casa.local",
            nome="Admin",
            senha_hash=hash_password("SenhaForte123!"),
            papel="admin",
            ativo=True,
            trocar_senha=False,
            acesso_todas_cameras=True,
        )
        viewer = Usuario(
            email="vis@casa.local",
            nome="Visitante",
            senha_hash=hash_password("SenhaForte123!"),
            papel="visualizador",
            ativo=True,
            trocar_senha=False,
            acesso_todas_cameras=True,
        )
        session.add(admin)
        session.add(viewer)
        session.commit()

    with TestClient(app) as client:
        yield client, temp_settings, engine


def create_synthetic_face_image(path: Path, color_bgr=(120, 160, 200), marker_r: int = 10) -> Path:
    img = np.full((240, 240, 3), color_bgr, dtype=np.uint8)
    img[0, 0, 2] = marker_r
    write_image(path, img)
    return path
