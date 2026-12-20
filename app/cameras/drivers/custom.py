"""Drivers personalizados: rtsp_personalizado e mjpeg_http (§4.3)."""

from __future__ import annotations

from urllib.parse import quote, urlparse

from app.cameras.drivers.base import (
    CameraConfig,
    DriverSpec,
    StreamUrls,
    build_masked_and_real,
)


class CustomRtspDriver:
    spec = DriverSpec(
        id="rtsp_personalizado",
        nome="URL RTSP personalizada",
        porta_rtsp_padrao=554,
        porta_onvif_padrao=None,
        usuario_padrao=None,
        transporte_padrao="tcp",
        suporta_canal=False,
        caminhos_principal=["/"],
        caminhos_secundario=[],
        campos=[
            "host",
            "porta_rtsp",
            "usuario",
            "senha",
            "caminho_personalizado",
            "caminho_secundario_override",
            "transporte",
        ],
        rotulo_senha="Senha",
        instrucoes=(
            "Informe o caminho RTSP (ex.: `/live/ch0`) sem usuário e senha na URL; "
            "as credenciais são inseridas automaticamente a partir dos campos próprios."
        ),
    )

    def montar_urls(
        self,
        cam: CameraConfig,
        caminho_principal: str | None = None,
        caminho_secundario: str | None = None,
    ) -> StreamUrls:
        host = (cam.host or "").strip()
        port = cam.porta_rtsp or 554
        raw_main = (
            caminho_principal
            or cam.caminho_principal_override
            or cam.caminho_personalizado
            or "/"
        )
        # Se o admin colou uma URL rtsp:// completa sem credenciais, extrair o caminho
        if "://" in raw_main:
            p = urlparse(raw_main)
            if p.scheme.lower() not in {"rtsp", "rtsps"}:
                raise ValueError("Esquema inválido para driver RTSP personalizado (use rtsp://).")
            if not host and p.hostname:
                host = p.hostname
            if p.port and not cam.porta_rtsp:
                port = p.port
            raw_main = p.path or "/"
            if p.query:
                raw_main = f"{raw_main}?{p.query}"

        raw_sub = caminho_secundario or cam.caminho_secundario_override
        if raw_sub and "://" in raw_sub:
            ps = urlparse(raw_sub)
            if ps.scheme.lower() not in {"rtsp", "rtsps"}:
                raise ValueError("Esquema inválido para stream secundário RTSP.")
            raw_sub = ps.path or "/"
            if ps.query:
                raw_sub = f"{raw_sub}?{ps.query}"

        return build_masked_and_real(
            host=host,
            port=port,
            main_path=raw_main,
            sub_path=raw_sub,
            usuario=cam.usuario,
            senha=cam.senha,
        )

    async def resolver(self, cam: CameraConfig) -> StreamUrls:
        return self.montar_urls(cam)


class MjpegHttpDriver:
    spec = DriverSpec(
        id="mjpeg_http",
        nome="HTTP / MJPEG",
        porta_rtsp_padrao=None,
        porta_onvif_padrao=None,
        usuario_padrao=None,
        transporte_padrao="",
        suporta_canal=False,
        caminhos_principal=[],
        caminhos_secundario=[],
        campos=["caminho_personalizado", "usuario", "senha"],
        rotulo_senha="Senha (opcional)",
        instrucoes="Informe a URL `http://` ou `https://` completa do stream MJPEG.",
    )

    def montar_urls(
        self,
        cam: CameraConfig,
        caminho_principal: str | None = None,
        caminho_secundario: str | None = None,
    ) -> StreamUrls:
        raw_url = (caminho_principal or cam.caminho_personalizado or "").strip()
        if not raw_url:
            return StreamUrls(principal="", mascarada_principal="")

        parsed = urlparse(raw_url)
        scheme = (parsed.scheme or "http").lower()
        if scheme not in {"http", "https"}:
            raise ValueError("A URL MJPEG deve usar protocolo http:// ou https://.")
        host = parsed.hostname or cam.host or ""
        port_part = f":{parsed.port}" if parsed.port else ""
        path_q = parsed.path or ""
        if parsed.query:
            path_q += f"?{parsed.query}"

        if cam.usuario:
            u_enc = quote(cam.usuario, safe="")
            if cam.senha:
                real_auth = f"{u_enc}:{quote(cam.senha, safe='')}@"
                mask_auth = f"{u_enc}:••••@"
            else:
                real_auth = f"{u_enc}@"
                mask_auth = real_auth
        else:
            real_auth = ""
            mask_auth = ""

        real = f"{scheme}://{real_auth}{host}{port_part}{path_q}"
        masked = f"{scheme}://{mask_auth}{host}{port_part}{path_q}"
        return StreamUrls(principal=real, mascarada_principal=masked)

    async def resolver(self, cam: CameraConfig) -> StreamUrls:
        return self.montar_urls(cam)
