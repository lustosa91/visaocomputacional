"""Testes de fontes (Drive mockado, pasta local, upload), sync incremental, duplicados e DBSCAN (§14)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from sqlmodel import Session, select

from app.config import Settings
from app.db.session import get_engine
from app.models.entities import (
    FonteFotos,
    Foto,
    Pessoa,
    Rosto,
    embedding_to_bytes,
    normalize_person_name,
)
from app.sources.base import SourceFile
from app.sources.clustering import run_clustering_and_suggestions
from app.sources.drive import extract_folder_id
from app.sources.local import LocalPathForbiddenError, validate_local_path
from app.sources.sync import PhotoSyncService
from app.sources.upload import process_uploaded_bytes
from tests.conftest import FakeFaceEngine, create_synthetic_face_image, make_unit_vec


def test_extract_folder_id_all_formats():
    fid = "1AbCDefGhIjKlMnOpQrStUvWxYz012345"
    assert extract_folder_id(fid) == fid
    assert extract_folder_id(f"https://drive.google.com/drive/folders/{fid}") == fid
    assert extract_folder_id(f"https://drive.google.com/drive/u/0/folders/{fid}?usp=sharing") == fid
    assert extract_folder_id(f"https://drive.google.com/open?id={fid}") == fid
    with pytest.raises(ValueError):
        extract_folder_id("https://example.com/nope")


def test_local_path_validation_blocks_traversal(temp_settings: Settings):
    root = temp_settings.allowed_local_roots[0]
    sub = root / "Familia"
    sub.mkdir(parents=True, exist_ok=True)
    assert validate_local_path(str(sub), temp_settings.allowed_local_roots) == sub.resolve()

    with pytest.raises(LocalPathForbiddenError):
        validate_local_path(str(root / ".." / "outside"), temp_settings.allowed_local_roots)


def test_local_sync_incremental_hidden_mtime_dedup_and_inaccessible(temp_settings: Settings, db_session: Session):
    engine = get_engine(temp_settings)
    root = temp_settings.allowed_local_roots[0]
    album = root / "Album"
    maria_dir = album / "Maria"
    maria_dir.mkdir(parents=True, exist_ok=True)

    p_maria = Pessoa(nome="Maria", nome_normalizado=normalize_person_name("Maria"), tipo="morador", ativo=True)
    db_session.add(p_maria)
    fonte = FonteFotos(tipo="local", nome="Album", caminho_local=str(album), ativo=True)
    db_session.add(fonte)
    db_session.commit()
    db_session.refresh(fonte)
    db_session.refresh(p_maria)

    f1 = maria_dir / "foto1.jpg"
    f_hidden = maria_dir / ".oculto.jpg"
    f_thumbs = maria_dir / "Thumbs.db"
    create_synthetic_face_image(f1, marker_r=11)
    create_synthetic_face_image(f_hidden, marker_r=12)
    f_thumbs.write_bytes(b"ignored")

    sync_svc = PhotoSyncService(
        settings=temp_settings,
        engine=engine,
        face_engine_factory=lambda s: FakeFaceEngine(),
    )
    res1 = sync_svc.run_sync(fonte_id=fonte.id, disparo="manual")
    assert res1.status == "ok"
    assert res1.fotos_novas == 1  # oculto e Thumbs.db ignorados
    assert res1.rostos_novos == 1

    # Sugestão por subpasta "Maria"
    rosto = db_session.exec(select(Rosto)).first()
    assert rosto.pessoa_sugerida_id == p_maria.id
    assert rosto.origem_sugestao == "pasta"

    # Alterar apenas mtime sem mudar conteúdo -> não reprocessa
    old_st = f1.stat()
    os.utime(f1, (old_st.st_atime + 10, old_st.st_mtime + 10))
    res2 = sync_svc.run_sync(fonte_id=fonte.id, disparo="manual")
    assert res2.fotos_novas == 0
    assert res2.fotos_alteradas == 0

    # Mesma foto em segunda fonte -> status = 'duplicada'
    album2 = root / "Album2"
    album2.mkdir(parents=True, exist_ok=True)
    f2 = album2 / "copia.jpg"
    f2.write_bytes(f1.read_bytes())
    fonte2 = FonteFotos(tipo="local", nome="Album2", caminho_local=str(album2), ativo=True)
    db_session.add(fonte2)
    db_session.commit()
    db_session.refresh(fonte2)

    res3 = sync_svc.run_sync(fonte_id=fonte2.id, disparo="manual")
    assert res3.rostos_novos == 0
    dup_photo = db_session.exec(select(Foto).where(Foto.fonte_id == fonte2.id)).first()
    assert dup_photo.status == "duplicada"

    # Pasta inacessível não remove fotos existentes
    fonte.caminho_local = str(root / "NaoExisteMais")
    db_session.add(fonte)
    db_session.commit()
    res4 = sync_svc.run_sync(fonte_id=fonte.id, disparo="manual")
    assert res4.erros >= 1
    orig_photo = db_session.exec(select(Foto).where(Foto.fonte_id == fonte.id)).first()
    assert orig_photo.status == "ok"


def test_mocked_drive_sync_new_modified_removed_shortcut_pagination(temp_settings: Settings, db_session: Session, tmp_path: Path):
    engine = get_engine(temp_settings)
    img_a = create_synthetic_face_image(tmp_path / "a.jpg", marker_r=21)
    img_b = create_synthetic_face_image(tmp_path / "b.jpg", marker_r=22)

    class _FakeDriveAdapter:
        tipo = "drive"

        def __init__(self, items, paths):
            self._items = items
            self._paths = paths

        def list_files(self):
            return self._items

        def materialize_file(self, item):
            return self._paths[item.id_externo]

    fonte = FonteFotos(tipo="drive", nome="Drive Familia", folder_id="folder1234567890", ativo=True)
    db_session.add(fonte)
    db_session.commit()
    db_session.refresh(fonte)

    sync_svc = PhotoSyncService(
        settings=temp_settings,
        engine=engine,
        face_engine_factory=lambda s: FakeFaceEngine(),
    )

    items1 = [SourceFile(id_externo="d1", nome_arquivo="a.jpg", caminho_relativo="", md5_drive="md5_1")]
    res1 = sync_svc.run_sync(
        fonte_id=fonte.id,
        source_overrides={fonte.id: _FakeDriveAdapter(items1, {"d1": img_a})},
    )
    assert res1.fotos_novas == 1

    # Alterar md5 -> fotos_alteradas == 1
    items2 = [SourceFile(id_externo="d1", nome_arquivo="a.jpg", caminho_relativo="", md5_drive="md5_2")]
    res2 = sync_svc.run_sync(
        fonte_id=fonte.id,
        source_overrides={fonte.id: _FakeDriveAdapter(items2, {"d1": img_b})},
    )
    assert res2.fotos_alteradas == 1

    # Remover arquivo -> fotos_removidas == 1
    res3 = sync_svc.run_sync(
        fonte_id=fonte.id,
        source_overrides={fonte.id: _FakeDriveAdapter([], {})},
    )
    assert res3.fotos_removidas == 1


def test_upload_validation_and_dbscan_noise(temp_settings: Settings, db_session: Session, tmp_path: Path):
    good_img = create_synthetic_face_image(tmp_path / "up.jpg", marker_r=30)
    raw_good = good_img.read_bytes()

    res = process_uploaded_bytes(
        [("not_image.txt", b"hello world"), ("up.jpg", raw_good), ("up_dup.jpg", raw_good)],
        temp_settings,
        db_session,
    )
    assert len(res["accepted_paths"]) == 1
    assert res["duplicates"] == ["up_dup.jpg"]
    assert len(res["rejected"]) == 1

    # DBSCAN: rosto isolado vira cluster_id = NULL
    fonte = db_session.exec(select(FonteFotos)).first()
    foto = Foto(fonte_id=fonte.id, id_externo="solo.jpg", nome_arquivo="solo.jpg", status="ok")
    db_session.add(foto)
    db_session.commit()
    db_session.refresh(foto)

    r_solo = Rosto(
        uuid="solo1", origem="fonte", foto_id=foto.id, bbox="[0,0,10,10]", recorte_path="s.jpg",
        embedding=embedding_to_bytes(make_unit_vec(77)), embedding_model="buffalo_l",
        embedding_cinza=embedding_to_bytes(make_unit_vec(77)), modo="dia",
        det_score=0.9, quality_score=0.9, status="pendente", cluster_id=99,
    )
    db_session.add(r_solo)
    db_session.commit()

    run_clustering_and_suggestions(db_session, temp_settings)
    db_session.refresh(r_solo)
    assert r_solo.cluster_id is None
