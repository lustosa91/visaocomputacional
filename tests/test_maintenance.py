"""Testes de backup SQLite e retenção de eventos/rostos (§14)."""

from __future__ import annotations

from datetime import timedelta

from sqlmodel import Session, select

from app.config import Settings
from app.db.maintenance import run_daily_backup, run_daily_retention
from app.db.session import get_engine
from app.models.entities import Camera, Evento, Pessoa, Rosto, embedding_to_bytes
from app.timeutil import utc_now
from tests.conftest import make_unit_vec


def test_backup_and_retention_preserves_labeled_face(temp_settings: Settings, db_session: Session):
    engine = get_engine(temp_settings)

    # Backup
    bkp = run_daily_backup(temp_settings)
    assert bkp is not None and bkp.exists()

    p = Pessoa(nome="Carlos", nome_normalizado="carlos", tipo="morador")
    cam = Camera(uuid="cam-ret-1", nome="CamRet", driver="yoosee")
    db_session.add(p)
    db_session.add(cam)
    db_session.commit()
    db_session.refresh(p)
    db_session.refresh(cam)

    old_dt = utc_now() - timedelta(days=120)

    snap_labeled = temp_settings.events_dir / "old_labeled.jpg"
    crop_labeled = temp_settings.faces_dir / "crop_labeled.jpg"
    snap_labeled.write_bytes(b"snap1")
    crop_labeled.write_bytes(b"crop1")

    snap_unlabeled = temp_settings.events_dir / "old_unlabeled.jpg"
    crop_unlabeled = temp_settings.faces_dir / "crop_unlabeled.jpg"
    snap_unlabeled.write_bytes(b"snap2")
    crop_unlabeled.write_bytes(b"crop2")

    ev_labeled = Evento(
        uuid="ev-lbl", tipo="desconhecido", pessoa_id=p.id, camera_id=cam.id, modo="dia",
        snapshot_path=str(snap_labeled), ocorrido_em=old_dt, revisado=True,
    )
    ev_unlabeled = Evento(
        uuid="ev-unl", tipo="desconhecido", pessoa_id=None, camera_id=cam.id, modo="dia",
        snapshot_path=str(snap_unlabeled), ocorrido_em=old_dt, revisado=False,
    )
    db_session.add_all([ev_labeled, ev_unlabeled])
    db_session.commit()
    db_session.refresh(ev_labeled)
    db_session.refresh(ev_unlabeled)

    r_lbl = Rosto(
        uuid="r-lbl", origem="evento", evento_id=ev_labeled.id, bbox="[0,0,10,10]",
        recorte_path=str(crop_labeled), embedding=embedding_to_bytes(make_unit_vec(1)),
        embedding_model="buffalo_l", modo="dia", det_score=0.9, quality_score=0.9,
        pessoa_id=p.id, status="rotulado",
    )
    r_unl = Rosto(
        uuid="r-unl", origem="evento", evento_id=ev_unlabeled.id, bbox="[0,0,10,10]",
        recorte_path=str(crop_unlabeled), embedding=embedding_to_bytes(make_unit_vec(2)),
        embedding_model="buffalo_l", modo="dia", det_score=0.9, quality_score=0.9,
        pessoa_id=None, status="pendente",
    )
    db_session.add_all([r_lbl, r_unl])
    db_session.commit()

    res = run_daily_retention(temp_settings, engine, retencao_dias=90)
    assert res["eventos_preservados"] == 1
    assert res["eventos_removidos"] == 1

    # Evento rotulado mantido, snapshot apagado, recorte mantido
    assert not snap_labeled.exists()
    assert crop_labeled.exists()
    assert not snap_unlabeled.exists()
    assert not crop_unlabeled.exists()

    with Session(engine) as s2:
        ev1 = s2.exec(select(Evento).where(Evento.uuid == "ev-lbl")).first()
        assert ev1 is not None and ev1.snapshot_path == ""
        ev2 = s2.exec(select(Evento).where(Evento.uuid == "ev-unl")).first()
        assert ev2 is None
