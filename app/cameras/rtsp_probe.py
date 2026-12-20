"""Sonda RTSP (TCP, OPTIONS, DESCRIBE com Digest/Basic) e proteção SSRF (§4.7)."""

from __future__ import annotations

import base64
import hashlib
import ipaddress
import re
import secrets
import socket
from dataclasses import dataclass
from typing import Optional


class SsrfBlockedError(PermissionError):
    """Host da câmera aponta para endereço público quando CAMERA_ALLOW_PUBLIC_HOSTS=false."""


def _is_allowed_private_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return bool(
        ip.is_loopback
        or (
            ip.is_private
            and not ip.is_link_local
            and not ip.is_unspecified
            and not ip.is_multicast
            and not ip.is_reserved
        )
    )


def validate_camera_host(host: str, allow_public: bool = False) -> str:
    """Resolve DNS e garante IP privado/loopback salvo se CAMERA_ALLOW_PUBLIC_HOSTS=true (§4.7)."""
    clean = (host or "").strip()
    if not clean:
        raise ValueError("Informe o host/IP da câmera.")

    if allow_public:
        return clean

    try:
        infos = socket.getaddrinfo(clean, None)
    except socket.gaierror:
        # Se não resolveu DNS, verifica se já é IP literal
        try:
            ip = ipaddress.ip_address(clean.strip("[]"))
            if not _is_allowed_private_ip(ip):
                raise SsrfBlockedError(
                    f"Host '{clean}' não é um endereço privado ou local permitido. "
                    "Habilite CAMERA_ALLOW_PUBLIC_HOSTS=true se for câmera externa."
                )
            return clean
        except ValueError:
            return clean  # Deixa etapa de rede reportar falha de conexão

    for info in infos:
        addr_str = info[4][0].split("%", 1)[0]
        ip = ipaddress.ip_address(addr_str)
        if not _is_allowed_private_ip(ip):
            raise SsrfBlockedError(
                f"Host '{clean}' resolveu para IP não permitido ({addr_str}). "
                "Por segurança, apenas IPs privados/locais são permitidos."
            )
    return clean


@dataclass
class RtspProbeResult:
    ok: bool
    status_code: Optional[int] = None
    status_line: str = ""
    error: Optional[str] = None


def probe_rtsp_tcp(host: str, port: int, timeout: float = 3.0) -> tuple[bool, str | None]:
    """Etapa 1: testa abertura TCP em host:porta."""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True, None
    except OSError:
        return False, (
            f"A câmera não respondeu em {host}:{port}. "
            "Confira o IP, se ela está ligada e na mesma rede."
        )


def _send_rtsp_request(
    sock: socket.socket,
    method: str,
    url: str,
    cseq: int,
    auth_header: Optional[str] = None,
) -> tuple[int, dict[str, str], str]:
    for val in (method, url, auth_header or ""):
        if any(ch in val for ch in ("\r", "\n", "\x00")):
            raise ValueError("Caractere de controle inválido na requisição RTSP.")
    lines = [
        f"{method} {url} RTSP/1.0",
        f"CSeq: {cseq}",
        "User-Agent: VisaoCasaProbe/2.0",
    ]
    if method == "DESCRIBE":
        lines.append("Accept: application/sdp")
    if auth_header:
        lines.append(f"Authorization: {auth_header}")
    payload = ("\r\n".join(lines) + "\r\n\r\n").encode("ascii")
    sock.sendall(payload)

    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(4096)
        if not chunk:
            break
        buf += chunk
        if len(buf) > 32768:
            break

    header_block = buf.split(b"\r\n\r\n", 1)[0].decode("latin-1", errors="replace")
    raw_lines = header_block.split("\r\n")
    status_line = raw_lines[0] if raw_lines else ""
    m = re.match(r"^RTSP/\d+\.\d+\s+(\d{3})", status_line)
    if not m:
        raise ValueError(f"Resposta não é RTSP: {status_line[:80]}")

    status_code = int(m.group(1))
    headers: dict[str, str] = {}
    for line in raw_lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    return status_code, headers, status_line


def probe_rtsp_options(host: str, port: int, timeout: float = 3.0) -> RtspProbeResult:
    """Etapa 2: envia OPTIONS e confirma que a porta fala RTSP."""
    url = f"rtsp://{host}:{port}/"
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            sock.settimeout(timeout)
            code, _, line = _send_rtsp_request(sock, "OPTIONS", url, cseq=1)
            return RtspProbeResult(ok=True, status_code=code, status_line=line)
    except Exception:
        return RtspProbeResult(
            ok=False,
            error=(
                "A porta responde, mas não é RTSP. "
                "O RTSP pode estar desativado na câmera ou em outra porta."
            ),
        )


def _parse_digest_params(header_val: str) -> dict[str, str]:
    params: dict[str, str] = {}
    for m in re.finditer(r'(\w+)=(?:"([^"]*)"|([^,\s]+))', header_val):
        params[m.group(1).lower()] = m.group(2) if m.group(2) is not None else m.group(3)
    return params


def _build_digest_header(
    method: str,
    uri: str,
    username: str,
    password: str,
    www_auth: str,
) -> str:
    params = _parse_digest_params(www_auth)
    realm = params.get("realm", "")
    nonce = params.get("nonce", "")
    qop = params.get("qop", "")
    opaque = params.get("opaque")

    ha1 = hashlib.md5(f"{username}:{realm}:{password}".encode("utf-8")).hexdigest()
    ha2 = hashlib.md5(f"{method}:{uri}".encode("utf-8")).hexdigest()

    if qop:
        qop_choice = "auth" if "auth" in qop.split(",") else qop.split(",")[0].strip()
        nc = "00000001"
        cnonce = secrets.token_hex(8)
        response = hashlib.md5(
            f"{ha1}:{nonce}:{nc}:{cnonce}:{qop_choice}:{ha2}".encode("utf-8")
        ).hexdigest()
        parts = [
            f'username="{username}"',
            f'realm="{realm}"',
            f'nonce="{nonce}"',
            f'uri="{uri}"',
            f"qop={qop_choice}",
            f"nc={nc}",
            f'cnonce="{cnonce}"',
            f'response="{response}"',
        ]
    else:
        response = hashlib.md5(f"{ha1}:{nonce}:{ha2}".encode("utf-8")).hexdigest()
        parts = [
            f'username="{username}"',
            f'realm="{realm}"',
            f'nonce="{nonce}"',
            f'uri="{uri}"',
            f'response="{response}"',
        ]

    if opaque:
        parts.append(f'opaque="{opaque}"')
    return "Digest " + ", ".join(parts)


def _build_basic_header(username: str, password: str) -> str:
    raw = f"{username}:{password}".encode("utf-8")
    return "Basic " + base64.b64encode(raw).decode("ascii")


def probe_rtsp_describe(
    host: str,
    port: int,
    path: str,
    usuario: str | None = None,
    senha: str | None = None,
    timeout: float = 4.0,
) -> RtspProbeResult:
    """Etapa 3: envia DESCRIBE com suporte a Digest e Basic Auth (§4.7)."""
    from app.cameras.drivers.base import expand_path_credentials

    clean_path = path if path.startswith("/") else f"/{path}"
    # iCSee/XMEye: credenciais também vão no caminho ({usuario}/{senha} do template).
    clean_path = expand_path_credentials(clean_path, usuario, senha)
    uri = f"rtsp://{host}:{port}{clean_path}"
    user = usuario or ""
    pwd = senha or ""

    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            sock.settimeout(timeout)
            code, headers, line = _send_rtsp_request(sock, "DESCRIBE", uri, cseq=2)
            if code == 401:
                www_auth = headers.get("www-authenticate", "")
                if www_auth.lower().startswith("digest"):
                    auth_hdr = _build_digest_header("DESCRIBE", uri, user, pwd, www_auth)
                else:
                    auth_hdr = _build_basic_header(user, pwd)
                code, _, line = _send_rtsp_request(
                    sock, "DESCRIBE", uri, cseq=3, auth_header=auth_hdr
                )

            return RtspProbeResult(ok=(code == 200), status_code=code, status_line=line)
    except Exception as exc:
        return RtspProbeResult(ok=False, error=str(exc))
