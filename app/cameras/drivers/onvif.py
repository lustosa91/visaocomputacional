"""Driver ONVIF genérico usando onvif-zeep-async (§4.4)."""

from __future__ import annotations

import logging
from urllib.parse import urlparse, urlunparse

from app.cameras.drivers.base import (
    CameraConfig,
    DriverSpec,
    StreamUrls,
    build_masked_and_real,
)

logger = logging.getLogger(__name__)


class OnvifError(RuntimeError):
    """Erro amigável de consulta ONVIF."""


def strip_rtsp_credentials(url: str) -> str:
    """Remove usuario:senha@ de uma URL RTSP antes de persistir ou retornar em JSON."""
    if not url:
        return ""
    p = urlparse(url)
    if not p.hostname:
        return url
    host_part = f"[{p.hostname}]" if ":" in p.hostname else p.hostname
    netloc = f"{host_part}:{p.port}" if p.port else host_part
    return urlunparse((p.scheme, netloc, p.path, p.params, p.query, p.fragment))


class OnvifDriver:
    spec = DriverSpec(
        id="onvif",
        nome="ONVIF genérico",
        porta_rtsp_padrao=None,
        porta_onvif_padrao=80,
        usuario_padrao="admin",
        transporte_padrao="tcp",
        suporta_canal=False,
        caminhos_principal=[],
        caminhos_secundario=[],
        campos=["host", "porta_onvif", "usuario", "senha", "transporte"],
        rotulo_senha="Senha",
        instrucoes=(
            "Para qualquer câmera compatível com ONVIF. O sistema consulta os perfis e URLs "
            "diretamente na câmera pela porta ONVIF (padrão 80; na Yoosee costuma ser 5000)."
        ),
    )

    def montar_urls(
        self,
        cam: CameraConfig,
        caminho_principal: str | None = None,
        caminho_secundario: str | None = None,
    ) -> StreamUrls:
        resolved = cam.urls_resolvidas or {}
        main_url = resolved.get("principal")
        sub_url = resolved.get("secundario")
        if not main_url:
            raise OnvifError("URLs ONVIF ainda não foram resolvidas para esta câmera.")

        p_main = urlparse(main_url)
        host = (cam.host or p_main.hostname or "").strip()
        port_main = p_main.port or 554
        path_main = p_main.path or "/"
        if p_main.query:
            path_main = f"{path_main}?{p_main.query}"

        sub_path = None
        if sub_url:
            p_sub = urlparse(sub_url)
            sub_path = p_sub.path or "/"
            if p_sub.query:
                sub_path = f"{sub_path}?{p_sub.query}"

        return build_masked_and_real(
            host=host,
            port=port_main,
            main_path=caminho_principal or path_main,
            sub_path=caminho_secundario or sub_path,
            usuario=cam.usuario,
            senha=cam.senha,
        )

    async def resolver(self, cam: CameraConfig) -> StreamUrls:
        from onvif import ONVIFCamera

        host = (cam.host or "").strip()
        port_onvif = cam.porta_onvif or 80
        user = cam.usuario or ""
        pwd = cam.senha or ""

        if not host:
            raise OnvifError("Informe o host/IP da câmera ONVIF.")

        camera = ONVIFCamera(host, port_onvif, user, pwd)
        profile_infos: list[dict] = []
        try:
            try:
                await camera.update_xaddrs()
                media = await camera.create_media_service()
                profiles = await media.GetProfiles()
            except Exception as exc:
                msg = str(exc).lower()
                if "not authorized" in msg or "security" in msg or "timestamp" in msg or "401" in msg:
                    raise OnvifError(
                        "Falha na autenticação ONVIF (WS-Security). Confira usuário/senha ou acerte a data e hora da câmera."
                    ) from exc
                raise OnvifError(
                    f"ONVIF não respondeu na porta {port_onvif} em {host}."
                ) from exc

            if not profiles:
                raise OnvifError("Nenhum perfil de mídia retornado pela câmera ONVIF.")

            for prof in profiles:
                try:
                    req = media.create_type("GetStreamUri")
                    req.ProfileToken = prof.token
                    req.StreamSetup = {
                        "Stream": "RTP-Unicast",
                        "Transport": {"Protocol": "RTSP"},
                    }
                    uri_resp = await media.GetStreamUri(req)
                    uri = strip_rtsp_credentials(str(uri_resp.Uri))
                    width = 0
                    height = 0
                    if getattr(prof, "VideoEncoderConfiguration", None) and prof.VideoEncoderConfiguration.Resolution:
                        width = int(prof.VideoEncoderConfiguration.Resolution.Width or 0)
                        height = int(prof.VideoEncoderConfiguration.Resolution.Height or 0)
                    profile_infos.append(
                        {
                            "token": str(prof.token),
                            "nome": str(getattr(prof, "Name", prof.token)),
                            "uri": uri,
                            "pixels": width * height,
                            "resolucao": f"{width}x{height}" if width > 0 else "—",
                        }
                    )
                except Exception as exc:
                    logger.warning("Falha ao consultar GetStreamUri do perfil ONVIF %s: %s", getattr(prof, "token", "?"), exc)
                    continue
        finally:
            try:
                await camera.close()
            except Exception:
                pass

        if not profile_infos:
            raise OnvifError("Não foi possível obter URIs RTSP dos perfis ONVIF.")

        profile_infos.sort(key=lambda p: p["pixels"], reverse=True)
        main_info = profile_infos[0]
        sub_info = profile_infos[-1] if len(profile_infos) > 1 else None

        p_main = urlparse(main_info["uri"])
        port_rtsp = p_main.port or 554
        path_main = p_main.path or "/"
        if p_main.query:
            path_main = f"{path_main}?{p_main.query}"

        sub_path = None
        if sub_info:
            p_sub = urlparse(sub_info["uri"])
            sub_path = p_sub.path or "/"
            if p_sub.query:
                sub_path = f"{sub_path}?{p_sub.query}"

        urls = build_masked_and_real(
            host=host,
            port=port_rtsp,
            main_path=path_main,
            sub_path=sub_path,
            usuario=cam.usuario,
            senha=cam.senha,
        )
        urls.perfis = profile_infos
        return urls
