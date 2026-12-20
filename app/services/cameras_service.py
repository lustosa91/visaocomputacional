"""Serviço de gerenciamento de câmeras, criptografia de senhas e bootstrap inicial."""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any, Optional
from urllib.parse import urlparse

from fastapi import HTTPException
from sqlmodel import Session, select

from app.cameras.drivers import get_driver
from app.cameras.drivers.base import CameraConfig
from app.cameras.rtsp_probe import SsrfBlockedError, validate_camera_host
from app.config import Settings
from app.models.entities import Camera, Evento
from app.models.schemas import CameraPayload, CameraUpdatePayload
from app.security.crypto import CredentialDecryptError, cifrar, decifrar
from app.services.audit_service import log_audit
from app.timeutil import utc_now

logger = logging.getLogger(__name__)


def build_camera_config(cam: Camera, secrets_dir) -> tuple[CameraConfig, bool]:
    """Monta CameraConfig decifrando a senha em memória. Retorna (config, erro_credencial)."""
    pwd: Optional[str] = None
    cred_err = False
    if cam.senha_cifrada:
        try:
            pwd = decifrar(cam.senha_cifrada, secrets_dir)
        except CredentialDecryptError:
            cred_err = True

    resolved = None
    if cam.urls_resolvidas:
        try:
            resolved = json.loads(cam.urls_resolvidas)
        except json.JSONDecodeError:
            resolved = None

    return (
        CameraConfig(
            driver=cam.driver,
            host=cam.host,
            porta_rtsp=cam.porta_rtsp,
            porta_onvif=cam.porta_onvif,
            usuario=cam.usuario,
            senha=pwd,
            canal=cam.canal,
            caminho_personalizado=cam.caminho_personalizado,
            caminho_principal_override=cam.caminho_principal_override,
            caminho_secundario_override=cam.caminho_secundario_override,
            urls_resolvidas=resolved,
        ),
        cred_err,
    )


def get_masked_url(cam: Camera, settings: Settings) -> str:
    try:
        drv = get_driver(cam.driver)
        cfg, _ = build_camera_config(cam, settings.secrets_dir)
        # Para máscara, basta ter um placeholder de senha se existir senha_cifrada
        if cam.senha_cifrada and not cfg.senha:
            cfg.senha = "x"
        urls = drv.montar_urls(cfg)
        return urls.mascarada_principal
    except Exception:
        return cam.caminho_personalizado or cam.host or "—"


def serialize_camera(
    cam: Camera,
    settings: Settings,
    runtime_status: Optional[dict[str, Any]] = None,
    include_network: bool = True,
) -> dict[str, Any]:
    rt = runtime_status or {}
    data: dict[str, Any] = {
        "id": cam.id,
        "uuid": cam.uuid,
        "nome": cam.nome,
        "local": cam.local,
        "driver": cam.driver,
        "senha_definida": bool(cam.senha_cifrada),
        "canal": cam.canal,
        "transporte": cam.transporte,
        "transporte_detectado": cam.transporte_detectado,
        "stream_analise": cam.stream_analise,
        "stream_analise_efetivo": cam.stream_analise_efetivo,
        "habilitada": cam.habilitada,
        "analisar_rostos": cam.analisar_rostos,
        "analise_fps": cam.analise_fps,
        "movimento_ativo": cam.movimento_ativo,
        "movimento_sensibilidade": cam.movimento_sensibilidade,
        "modo_noturno": cam.modo_noturno,
        "alertas_ativos": cam.alertas_ativos,
        "agenda_alertas": cam.agenda_alertas,
        "zonas": cam.zonas,
        "ordem": cam.ordem,
        "resolucao_principal": cam.resolucao_principal,
        "resolucao_secundaria": cam.resolucao_secundaria,
        "ultimo_teste_em": cam.ultimo_teste_em,
        "ultimo_teste_ok": cam.ultimo_teste_ok,
        "arquivada": cam.arquivada,
        "status": rt.get("status", "desabilitada" if not cam.habilitada else "offline"),
        "modo": rt.get("modo", "dia"),
        "analisando": rt.get("analisando", False),
        "fps_captura": rt.get("fps_captura", 0.0),
        "fps_analise": rt.get("fps_analise", 0.0),
        "resolucao": rt.get("resolucao", cam.resolucao_principal or "—"),
        "ultimo_quadro_em": rt.get("ultimo_quadro_em"),
    }
    if include_network:
        data.update(
            {
                "host": cam.host,
                "porta_rtsp": cam.porta_rtsp,
                "porta_onvif": cam.porta_onvif,
                "usuario": cam.usuario,
                "caminho_personalizado": cam.caminho_personalizado,
                "caminho_principal_override": cam.caminho_principal_override,
                "caminho_secundario_override": cam.caminho_secundario_override,
                "onvif_endpoint": cam.onvif_endpoint,
                "url_mascarada": get_masked_url(cam, settings),
                "ip_sugerido": rt.get("ip_sugerido"),
            }
        )
    return data


def list_cameras(
    session: Session,
    include_archived: bool = False,
    allowed_ids: Optional[set[int]] = None,
) -> list[Camera]:
    stmt = select(Camera)
    if not include_archived:
        stmt = stmt.where(Camera.arquivada.is_(False))
    if allowed_ids is not None:
        if not allowed_ids:
            return []
        stmt = stmt.where(Camera.id.in_(allowed_ids))
    stmt = stmt.order_by(Camera.ordem.asc(), Camera.id.asc())
    return list(session.exec(stmt).all())


def _validate_camera_driver_and_host(
    driver: str,
    host: str | None,
    caminho_personalizado: str | None,
    settings: Settings,
    *,
    debug_status: int = 422,
) -> None:
    if driver == "arquivo" and not settings.debug:
        raise HTTPException(status_code=debug_status, detail="O driver 'arquivo' exige DEBUG=true.")
    if driver in {"webcam", "arquivo"}:
        return

    hosts_to_check: list[str] = []
    if (host or "").strip():
        hosts_to_check.append((host or "").strip())

    custom = (caminho_personalizado or "").strip()
    if custom and "://" in custom:
        parsed = urlparse(custom)
        if driver == "mjpeg_http" and parsed.scheme.lower() not in {"http", "https"}:
            raise HTTPException(status_code=422, detail="A URL MJPEG deve usar protocolo http:// ou https://.")
        if driver == "rtsp_personalizado" and parsed.scheme.lower() not in {"rtsp", "rtsps"}:
            raise HTTPException(status_code=422, detail="Esquema inválido para driver RTSP personalizado.")
        if parsed.hostname:
            hosts_to_check.append(parsed.hostname)

    for h in hosts_to_check:
        try:
            validate_camera_host(h, allow_public=settings.camera_allow_public_hosts)
        except (SsrfBlockedError, ValueError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc


def create_camera(
    session: Session,
    settings: Settings,
    payload: CameraPayload,
    admin_id: Optional[int] = None,
) -> Camera:
    try:
        drv = get_driver(payload.driver)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    _validate_camera_driver_and_host(
        payload.driver,
        payload.host,
        payload.caminho_personalizado,
        settings,
        debug_status=400,
    )

    nome = payload.nome.strip()
    if session.exec(select(Camera).where(Camera.nome == nome)).first() is not None:
        raise HTTPException(status_code=400, detail=f"Já existe uma câmera chamada '{nome}'.")

    spec = drv.spec
    host = payload.host.strip() if payload.host else None
    porta_rtsp = payload.porta_rtsp if payload.porta_rtsp is not None else spec.porta_rtsp_padrao
    porta_onvif = payload.porta_onvif if payload.porta_onvif is not None else spec.porta_onvif_padrao

    if host and porta_rtsp:
        dup_addr = session.exec(
            select(Camera).where(
                Camera.arquivada.is_(False),
                Camera.host == host,
                Camera.porta_rtsp == porta_rtsp,
                Camera.canal == payload.canal,
                Camera.driver == payload.driver,
            )
        ).first()
        if dup_addr is not None:
            raise HTTPException(
                status_code=400,
                detail="Já existe uma câmera ativa cadastrada com este endereço, porta, canal e driver.",
            )

    max_ordem = max(
        (c.ordem for c in session.exec(select(Camera)).all()),
        default=-1,
    )
    now = utc_now()
    cam = Camera(
        uuid=str(uuid.uuid4()),
        nome=nome,
        local=payload.local.strip() if payload.local else None,
        driver=payload.driver,
        host=host,
        porta_rtsp=porta_rtsp,
        porta_onvif=porta_onvif,
        usuario=payload.usuario if payload.usuario is not None else spec.usuario_padrao,
        senha_cifrada=cifrar(payload.senha, settings.secrets_dir) if payload.senha else None,
        canal=payload.canal,
        caminho_personalizado=payload.caminho_personalizado,
        caminho_principal_override=payload.caminho_principal_override,
        caminho_secundario_override=payload.caminho_secundario_override,
        transporte=payload.transporte,
        stream_analise=payload.stream_analise,
        habilitada=payload.habilitada,
        analisar_rostos=payload.analisar_rostos,
        analise_fps=payload.analise_fps,
        movimento_ativo=payload.movimento_ativo,
        movimento_sensibilidade=payload.movimento_sensibilidade,
        modo_noturno=payload.modo_noturno,
        alertas_ativos=payload.alertas_ativos,
        agenda_alertas=payload.agenda_alertas,
        zonas=payload.zonas,
        ordem=max_ordem + 1,
        arquivada=False,
        criado_em=now,
        atualizado_em=now,
    )
    session.add(cam)
    session.flush()
    log_audit(
        session,
        acao="criar_camera",
        usuario_id=admin_id,
        detalhe={"camera_id": cam.id, "nome": cam.nome, "driver": cam.driver},
    )
    session.commit()
    session.refresh(cam)
    return cam


def update_camera(
    session: Session,
    settings: Settings,
    camera_id: int,
    payload: CameraUpdatePayload,
    admin_id: int,
) -> tuple[Camera, bool]:
    """Atualiza câmera e retorna (Camera, precisa_reconectar)."""
    cam = session.get(Camera, camera_id)
    if cam is None:
        raise HTTPException(status_code=404, detail="Câmera não encontrada.")

    network_fields = {
        "driver",
        "host",
        "porta_rtsp",
        "porta_onvif",
        "usuario",
        "canal",
        "caminho_personalizado",
        "caminho_principal_override",
        "caminho_secundario_override",
        "transporte",
        "stream_analise",
        "habilitada",
    }
    needs_reconnect = False
    data = payload.model_dump(exclude_unset=True)

    if "driver" in data:
        try:
            get_driver(data["driver"])
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    eff_driver = data.get("driver", cam.driver)
    eff_host = data.get("host", cam.host)
    eff_custom = data.get("caminho_personalizado", cam.caminho_personalizado)
    _validate_camera_driver_and_host(
        eff_driver,
        eff_host,
        eff_custom,
        settings,
        debug_status=422,
    )

    if "nome" in data and data["nome"]:
        new_name = data["nome"].strip()
        dup = session.exec(
            select(Camera).where(Camera.nome == new_name, Camera.id != camera_id)
        ).first()
        if dup is not None:
            raise HTTPException(status_code=400, detail=f"Já existe uma câmera chamada '{new_name}'.")
        cam.nome = new_name

    senha_plain = data.pop("senha", None)
    if senha_plain:
        cam.senha_cifrada = cifrar(senha_plain, settings.secrets_dir)
        needs_reconnect = True

    for key, val in data.items():
        if key == "nome":
            continue
        if getattr(cam, key) != val:
            setattr(cam, key, val)
            if key in network_fields:
                needs_reconnect = True

    cam.atualizado_em = utc_now()
    session.add(cam)
    log_audit(
        session,
        acao="editar_camera",
        usuario_id=admin_id,
        detalhe={"camera_id": cam.id, "nome": cam.nome, "reconectar": needs_reconnect},
    )
    session.commit()
    session.refresh(cam)
    return cam, needs_reconnect


def archive_camera(session: Session, camera_id: int, admin_id: int) -> Camera:
    cam = session.get(Camera, camera_id)
    if cam is None:
        raise HTTPException(status_code=404, detail="Câmera não encontrada.")
    cam.arquivada = True
    cam.habilitada = False
    cam.atualizado_em = utc_now()
    session.add(cam)
    log_audit(session, acao="arquivar_camera", usuario_id=admin_id, detalhe={"camera_id": cam.id})
    session.commit()
    session.refresh(cam)
    return cam


def restore_camera(session: Session, camera_id: int, admin_id: int) -> Camera:
    cam = session.get(Camera, camera_id)
    if cam is None:
        raise HTTPException(status_code=404, detail="Câmera não encontrada.")
    cam.arquivada = False
    cam.atualizado_em = utc_now()
    session.add(cam)
    log_audit(session, acao="restaurar_camera", usuario_id=admin_id, detalhe={"camera_id": cam.id})
    session.commit()
    session.refresh(cam)
    return cam


def delete_camera(session: Session, camera_id: int, admin_id: int) -> None:
    cam = session.get(Camera, camera_id)
    if cam is None:
        raise HTTPException(status_code=404, detail="Câmera não encontrada.")
    has_events = session.exec(
        select(Evento.id).where(Evento.camera_id == camera_id)
    ).first()
    if has_events is not None:
        raise HTTPException(
            status_code=409,
            detail="Câmera possui eventos registrados e não pode ser excluída; use Arquivar.",
        )
    nome = cam.nome
    session.delete(cam)
    log_audit(session, acao="excluir_camera", usuario_id=admin_id, detalhe={"camera_id": camera_id, "nome": nome})
    session.commit()


def reorder_cameras(session: Session, camera_ids: list[int], admin_id: int) -> None:
    for idx, cid in enumerate(camera_ids):
        cam = session.get(Camera, cid)
        if cam is not None:
            cam.ordem = idx
            session.add(cam)
    log_audit(session, acao="editar_camera", usuario_id=admin_id, detalhe={"ordem": camera_ids})
    session.commit()


def bootstrap_camera_if_empty(session: Session, settings: Settings) -> Optional[Camera]:
    """Cria câmera inicial a partir de BOOTSTRAP_CAMERA_* ou VIDEO_SOURCE legado se não houver nenhuma."""
    existing = session.exec(select(Camera.id)).first()
    if existing is not None:
        return None

    if settings.bootstrap_camera_driver and settings.bootstrap_camera_host:
        payload = CameraPayload(
            nome="Câmera principal",
            driver=settings.bootstrap_camera_driver.strip(),
            host=settings.bootstrap_camera_host.strip(),
            usuario=settings.bootstrap_camera_user.strip() or None,
            senha=settings.bootstrap_camera_password or None,
        )
        return create_camera(session, settings, payload, admin_id=None)

    if settings.video_source and settings.video_source.strip():
        vs = settings.video_source.strip()
        if vs != "rtsp://admin:SENHA@192.168.1.65:554/onvif2":
            from importlib import import_module

            mig = import_module("alembic.versions.0002_admin_cameras")
            cam_dict = mig._parse_legacy_video_source(
                vs, settings.camera_name, settings.rtsp_transport, settings.secrets_dir
            )
            cam = Camera(**cam_dict)
            session.add(cam)
            session.commit()
            session.refresh(cam)
            logger.warning(
                "Câmera criada a partir de VIDEO_SOURCE legado do .env. "
                "Remova VIDEO_SOURCE, RTSP_TRANSPORT e CAMERA_NAME do .env."
            )
            return cam

    return None
