"""Interface base dos drivers de câmera, montagem de URLs e mascaramento (§4.2)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional, Protocol
from urllib.parse import quote


@dataclass(frozen=True)
class DriverSpec:
    id: str
    nome: str
    porta_rtsp_padrao: int | None
    porta_onvif_padrao: int | None
    usuario_padrao: str | None
    transporte_padrao: str  # 'udp' | 'tcp' | ''
    suporta_canal: bool
    caminhos_principal: list[str]
    caminhos_secundario: list[str]
    campos: list[str]
    rotulo_senha: str = "Senha"
    instrucoes: str = ""
    visivel: bool = True


@dataclass
class CameraConfig:
    driver: str
    host: str | None = None
    porta_rtsp: int | None = None
    porta_onvif: int | None = None
    usuario: str | None = None
    senha: str | None = None
    canal: int = 1
    caminho_personalizado: str | None = None
    caminho_principal_override: str | None = None
    caminho_secundario_override: str | None = None
    urls_resolvidas: dict | None = None


@dataclass
class StreamUrls:
    principal: str
    secundario: Optional[str] = None
    mascarada_principal: str = ""
    mascarada_secundario: Optional[str] = None
    perfis: list[dict] = field(default_factory=list)


class CameraDriver(Protocol):
    spec: DriverSpec

    def montar_urls(
        self,
        cam: CameraConfig,
        caminho_principal: str | None = None,
        caminho_secundario: str | None = None,
    ) -> StreamUrls:
        ...

    async def resolver(self, cam: CameraConfig) -> StreamUrls:
        ...


class _PreservaPlaceholders(dict):
    """Mapa para str.format_map que mantém intactos placeholders desconhecidos."""

    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def format_channel_path(template: str, canal: int) -> str:
    """Expande placeholders {canal}, {canal2d}, {canal_hik_p}, {canal_hik_s} (§4.2).

    Placeholders de credencial ({usuario}, {senha}) são preservados: só são preenchidos
    em `expand_path_credentials`, no momento de montar a URL (e mascarados quando preciso).
    """
    c = max(1, int(canal or 1))
    return template.format_map(
        _PreservaPlaceholders(
            canal=c,
            canal2d=f"{c:02d}",
            canal_hik_p=c * 100 + 1,
            canal_hik_s=c * 100 + 2,
        )
    )


def expand_path_credentials(
    path: str,
    usuario: str | None,
    senha: str | None,
    mask: bool = False,
) -> str:
    """Preenche {usuario}/{senha} no caminho (câmeras iCSee/XMEye levam credenciais na URL).

    Os valores são codificados com quote(safe='') e a senha vira '••••' quando `mask=True`.
    """
    if "{usuario}" not in path and "{senha}" not in path:
        return path
    u = quote(usuario or "", safe="")
    if mask and senha:
        p = "••••"
    else:
        p = quote(senha or "", safe="")
    return path.replace("{usuario}", u).replace("{senha}", p)


def build_rtsp_url(
    host: str,
    port: int,
    path: str,
    usuario: str | None = None,
    senha: str | None = None,
    mask_password: bool = False,
) -> str:
    """Monta URL RTSP codificando usuário e senha via urllib.parse.quote(safe='') (§4.2)."""
    clean_path = path if path.startswith("/") else f"/{path}"
    clean_path = expand_path_credentials(clean_path, usuario, senha, mask=mask_password)
    if usuario:
        u_enc = quote(usuario, safe="")
        if senha:
            p_enc = "••••" if mask_password else quote(senha, safe="")
            auth = f"{u_enc}:{p_enc}@"
        else:
            auth = f"{u_enc}@"
    else:
        auth = ""

    host_fmt = f"[{host}]" if ":" in host and not host.startswith("[") else host
    return f"rtsp://{auth}{host_fmt}:{port}{clean_path}"


def build_masked_and_real(
    host: str,
    port: int,
    main_path: str,
    sub_path: str | None,
    usuario: str | None,
    senha: str | None,
) -> StreamUrls:
    real_p = build_rtsp_url(host, port, main_path, usuario, senha, mask_password=False)
    mask_p = build_rtsp_url(host, port, main_path, usuario, senha, mask_password=True)
    real_s = (
        build_rtsp_url(host, port, sub_path, usuario, senha, mask_password=False)
        if sub_path
        else None
    )
    mask_s = (
        build_rtsp_url(host, port, sub_path, usuario, senha, mask_password=True)
        if sub_path
        else None
    )
    return StreamUrls(
        principal=real_p,
        secundario=real_s,
        mascarada_principal=mask_p,
        mascarada_secundario=mask_s,
    )
