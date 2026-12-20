"""Testes da Ordem 5: rename preserva rótulos, retry em erro, lock de upload/cadastro."""

from __future__ import annotations

import shutil
from pathlib import Path

from sqlmodel import Session, select

from app.models.entities import FonteFotos, Foto, Pessoa, Rosto
from app.sources.base import SourceFile
from app.sources.local import LocalPhotoSource
from app.sources.sync import PhotoSyncService
from tests.conftest import FakeFaceEngine, create_synthetic_face_image


def _login(client, email: str, senha: str) -> str:
    client.cookies.clear()
    r = client.post("/api/auth/login", json={"email": email, "senha": senha})
    assert r.status_code == 200
    return r.json()["csrf_token"]


def test_rename_folder_preserves_labeled_faces(temp_settings, db_session: Session):
    root = Path(temp_settings.allowed_local_roots[0]) / "album"
    maria_dir = root / "Maria"
    maria_dir.mkdir(parents=True, exist_ok=True)
    create_synthetic_face_image(maria_dir / "foto1.jpg", marker_r=11)

    p = Pessoa(nome="Maria", nome_normalizado="maria", tipo="morador")
    fonte = FonteFotos(tipo="local", nome="Album", caminho_local=str(root), ativo=True)
    db_session.add_all([p, fonte])
    db_session.commit()
    db_session.refresh(p)
    db_session.refresh(fonte)

    svc = PhotoSyncService(
        settings=temp_settings,
        engine=db_session.get_bind(),
        face_engine_factory=lambda s: FakeFaceEngine(),
    )
    svc.run_sync(fonte_id=fonte.id)

    rosto = db_session.exec(select(Rosto)).first()
    assert rosto is not None
    rosto.status = "rotulado"
    rosto.pessoa_id = p.id
    db_session.add(rosto)
    db_session.commit()
    rosto_id = rosto.id

    # Renomeia pasta Maria -> Mariana
    mariana_dir = root / "Mariana"
    shutil.move(str(maria_dir), str(mariana_dir))

    svc.run_sync(fonte_id=fonte.id)

    db_session.expire_all()
    fotos = db_session.exec(select(Foto).where(Foto.fonte_id == fonte.id)).all()
    assert len(fotos) == 1
    assert fotos[0].status == "ok"
    assert "Mariana" in fotos[0].id_externo

    rosto_after = db_session.get(Rosto, rosto_id)
    assert rosto_after is not None
    assert rosto_after.status == "rotulado"
    assert rosto_after.pessoa_id == p.id


def test_sync_retry_on_error_and_preserves_existing_labels(temp_settings, db_session: Session):
    root = Path(temp_settings.allowed_local_roots[0]) / "retry_src"
    root.mkdir(parents=True, exist_ok=True)
    img_path = create_synthetic_face_image(root / "a.jpg", marker_r=15)

    p = Pessoa(nome="Joao", nome_normalizado="joao", tipo="morador")
    fonte = FonteFotos(tipo="local", nome="RetrySrc", caminho_local=str(root), ativo=True)
    db_session.add_all([p, fonte])
    db_session.commit()
    db_session.refresh(p)
    db_session.refresh(fonte)

    svc = PhotoSyncService(
        settings=temp_settings,
        engine=db_session.get_bind(),
        face_engine_factory=lambda s: FakeFaceEngine(),
    )
    svc.run_sync(fonte_id=fonte.id)

    rosto = db_session.exec(select(Rosto)).first()
    rosto.status = "rotulado"
    rosto.pessoa_id = p.id
    db_session.add(rosto)
    db_session.commit()

    # Altera arquivo no disco, mas adapter falha no materialize_file
    create_synthetic_face_image(img_path, color_bgr=(10, 20, 30), marker_r=16)

    class _FailingAdapter(LocalPhotoSource):
        def materialize_file(self, item: SourceFile) -> Path:
            raise OSError("Drive 503 temporário")

    res_err = svc.run_sync(fonte_id=fonte.id, source_overrides={fonte.id: _FailingAdapter(root)})
    assert res_err.erros == 1

    db_session.expire_all()
    rosto_keep = db_session.get(Rosto, rosto.id)
    assert rosto_keep is not None and rosto_keep.status == "rotulado" and rosto_keep.pessoa_id == p.id

    # Agora sem falha: retry automático porque foto.erro estava preenchido
    res_ok = svc.run_sync(fonte_id=fonte.id)
    assert res_ok.erros == 0
    db_session.expire_all()
    foto_ok = db_session.exec(select(Foto).where(Foto.fonte_id == fonte.id)).first()
    assert foto_ok.erro is None and foto_ok.status == "ok"


def test_upload_and_enrollment_return_409_during_active_sync(app_client):
    client, settings, engine = app_client
    csrf = _login(client, "admin@casa.local", "SenhaForte123!")

    with Session(engine) as s:
        p = Pessoa(nome="Ana", nome_normalizado="ana", tipo="morador")
        s.add(p)
        s.commit()
        s.refresh(p)
        pid = p.id

    sync_svc = client.app.state.sync_service
    sync_svc._lock.acquire()
    sync_svc._active_execucao_id = 77
    try:
        r_up = client.post(
            "/api/fontes/upload/fotos",
            files={"arquivos": ("foto.jpg", b"fake-jpeg-bytes", "image/jpeg")},
            headers={"X-CSRF-Token": csrf},
        )
        assert r_up.status_code == 409
        assert list(settings.uploads_dir.glob("*")) == []

        r_enr = client.post(
            "/api/cadastro-guiado/concluir",
            data={"pessoa_id": str(pid), "angulos": ["frente"]},
            files={"arquivos": ("cap.jpg", b"fake-jpeg-bytes", "image/jpeg")},
            headers={"X-CSRF-Token": csrf},
        )
        assert r_enr.status_code == 409
    finally:
        sync_svc._active_execucao_id = None
        sync_svc._lock.release()
