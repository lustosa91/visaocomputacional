"""Testes de galeria dia/noite, recarga por gallery_version e pessoa inativa (§14)."""

from __future__ import annotations

from sqlmodel import Session

from app.models.entities import Pessoa, Rosto, embedding_to_bytes, normalize_person_name
from app.services.config_service import increment_gallery_version
from app.vision.gallery import FaceGallery
from tests.conftest import make_unit_vec


def test_gallery_max_similarity_inactive_and_night_composition(db_session: Session):
    p1 = Pessoa(nome="Maria", nome_normalizado=normalize_person_name("Maria"), tipo="morador", ativo=True)
    p2 = Pessoa(nome="Inativo", nome_normalizado=normalize_person_name("Inativo"), tipo="morador", ativo=False)
    db_session.add(p1)
    db_session.add(p2)
    db_session.commit()
    db_session.refresh(p1)
    db_session.refresh(p2)

    from app.models.entities import FonteFotos, Foto

    fonte = db_session.exec(__import__("sqlmodel").select(FonteFotos)).first()
    foto = Foto(fonte_id=fonte.id, id_externo="f1.jpg", nome_arquivo="f1.jpg", status="ok")
    db_session.add(foto)
    db_session.commit()
    db_session.refresh(foto)

    emb_day = make_unit_vec(1)
    emb_gray = make_unit_vec(2)
    emb_night = make_unit_vec(3)
    emb_inactive = make_unit_vec(4)

    r1 = Rosto(
        uuid="r1", origem="fonte", foto_id=foto.id, bbox="[0,0,10,10]", recorte_path="r1.jpg",
        embedding=embedding_to_bytes(emb_day), embedding_model="buffalo_l",
        embedding_cinza=embedding_to_bytes(emb_gray), modo="dia",
        det_score=0.9, quality_score=0.9, pessoa_id=p1.id, status="rotulado",
    )
    r2 = Rosto(
        uuid="r2", origem="fonte", foto_id=foto.id, bbox="[0,0,10,10]", recorte_path="r2.jpg",
        embedding=embedding_to_bytes(emb_night), embedding_model="buffalo_l",
        embedding_cinza=embedding_to_bytes(emb_night), modo="noite",
        det_score=0.9, quality_score=0.9, pessoa_id=p1.id, status="rotulado",
    )
    r_inact = Rosto(
        uuid="r3", origem="fonte", foto_id=foto.id, bbox="[0,0,10,10]", recorte_path="r3.jpg",
        embedding=embedding_to_bytes(emb_inactive), embedding_model="buffalo_l",
        embedding_cinza=embedding_to_bytes(emb_inactive), modo="dia",
        det_score=0.9, quality_score=0.9, pessoa_id=p2.id, status="rotulado",
    )
    db_session.add_all([r1, r2, r_inact])
    increment_gallery_version(db_session)
    db_session.commit()

    gal = FaceGallery()
    assert gal.check_and_reload(db_session, "buffalo_l") is True
    assert gal.total_faces("dia") == 1
    assert gal.total_faces("noite") == 2  # embedding_cinza do dia + embedding da noite

    # Pessoa inativa não entra
    res_inact = gal.match(emb_inactive, mode="dia", threshold=0.45)
    assert res_inact.recognized is False

    # Match no modo noite reconhece tanto emb_gray quanto emb_night
    assert gal.match(emb_gray, mode="noite", threshold=0.40).pessoa_id == p1.id
    assert gal.match(emb_night, mode="noite", threshold=0.40).pessoa_id == p1.id

    # Sem mudança de versão -> não recarrega
    assert gal.check_and_reload(db_session, "buffalo_l") is False
