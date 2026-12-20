"""Testes de backup SQLite e retenção de eventos/rostos (§14)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlmodel import Session, select

from app.config import Settings
from app.db.maintenance import run_daily_backup, run_daily_retention, run_maintenance_if_due
from app.db.session import get_engine
from app.models.entities import Camera, Evento, FonteFotos, Foto, Pessoa, Rosto, embedding_to_bytes
from app.services.people_service import delete_person
from app.services.sources_service import delete_source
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


def test_lgpd_delete_person_and_source_and_purge_removed_faces(
    temp_settings: Settings, db_session: Session
):
    engine = get_engine(temp_settings)

    p = Pessoa(nome="Fulano", nome_normalizado="fulano", tipo="morador")
    cam = Camera(uuid="cam-lgpd", nome="CamLGPD", driver="yoosee")
    db_session.add_all([p, cam])
    db_session.commit()
    db_session.refresh(p)
    db_session.refresh(cam)

    snap = temp_settings.events_dir / "snap_fulano.jpg"
    crop_ev = temp_settings.faces_dir / "crop_ev_fulano.jpg"
    snap.write_bytes(b"snap")
    crop_ev.write_bytes(b"crop")

    ev = Evento(
        uuid="ev-fulano",
        tipo="reconhecido",
        pessoa_id=p.id,
        pessoa_prevista_id=p.id,
        camera_id=cam.id,
        modo="dia",
        snapshot_path=str(snap),
    )
    db_session.add(ev)
    db_session.commit()
    db_session.refresh(ev)

    r_ev = Rosto(
        uuid="r-fulano-ev",
        origem="evento",
        evento_id=ev.id,
        bbox="[0,0,10,10]",
        recorte_path=str(crop_ev),
        embedding=embedding_to_bytes(make_unit_vec(1)),
        embedding_model="buffalo_l",
        modo="dia",
        det_score=0.9,
        quality_score=0.9,
        pessoa_id=p.id,
        status="rotulado",
    )
    db_session.add(r_ev)
    db_session.commit()

    delete_person(db_session, temp_settings, p.id, admin_id=None)
    assert not snap.exists()
    assert not crop_ev.exists()
    ev_id = ev.id
    db_session.expire_all()
    assert db_session.get(Evento, ev_id) is None  # evento da pessoa apagado junto

    # Excluir fonte apaga recorte e cache do disco; retenção purga linhas 'removido'
    src_dir = temp_settings.allowed_local_roots[0] / "src_lgpd"
    src_dir.mkdir(parents=True, exist_ok=True)
    fonte = FonteFotos(tipo="local", nome="SrcLGPD", caminho_local=str(src_dir), ativo=True)
    db_session.add(fonte)
    db_session.commit()
    db_session.refresh(fonte)

    foto = Foto(fonte_id=fonte.id, id_externo="x.jpg", nome_arquivo="x.jpg", status="ok")
    db_session.add(foto)
    db_session.commit()
    db_session.refresh(foto)

    crop_src = temp_settings.faces_dir / "crop_src.jpg"
    crop_src.write_bytes(b"cropsrc")
    r_src = Rosto(
        uuid="r-src-lgpd",
        origem="fonte",
        foto_id=foto.id,
        bbox="[0,0,10,10]",
        recorte_path=str(crop_src),
        embedding=embedding_to_bytes(make_unit_vec(2)),
        embedding_model="buffalo_l",
        embedding_cinza=embedding_to_bytes(make_unit_vec(2)),
        modo="dia",
        det_score=0.9,
        quality_score=0.9,
        status="pendente",
    )
    db_session.add(r_src)
    db_session.commit()

    delete_source(db_session, fonte.id, admin_id=None)
    assert not crop_src.exists()

    ret = run_daily_retention(temp_settings, engine, retencao_dias=90)
    assert ret["rostos_purgados"] >= 1
    assert db_session.exec(select(Rosto).where(Rosto.uuid == "r-src-lgpd")).first() is None


def test_maintenance_catchup_runs_after_3am_once_per_day(temp_settings: Settings):
    engine = get_engine(temp_settings)

    # 02:30 local (05:30 UTC em America/Sao_Paulo) -> ainda não roda
    early = datetime(2026, 12, 20, 5, 30, tzinfo=timezone.utc)
    res_early = run_maintenance_if_due(temp_settings, engine, now_utc=early)
    assert res_early == {"backup": False, "retencao": False}

    # 10:30 local (13:30 UTC) -> faz catch-up
    late = datetime(2026, 12, 20, 13, 30, tzinfo=timezone.utc)
    res_late = run_maintenance_if_due(temp_settings, engine, now_utc=late)
    assert res_late == {"backup": True, "retencao": True}

    # 11:00 local mesmo dia -> não repete
    again = datetime(2026, 12, 20, 14, 0, tzinfo=timezone.utc)
    res_again = run_maintenance_if_due(temp_settings, engine, now_utc=again)
    assert res_again == {"backup": False, "retencao": False}
