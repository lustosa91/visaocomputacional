"""Descoberta ONVIF (WS-Discovery) e varredura RTSP na rede local (§4.11, §4.10.5)."""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import socket
import threading
import uuid
from typing import Any, Optional
from urllib.parse import unquote, urlparse

from sqlalchemy.engine import Engine
from sqlmodel import Session, select

from app.cameras.rtsp_probe import probe_rtsp_describe
from app.models.entities import Camera
from app.timeutil import utc_now

logger = logging.getLogger(__name__)


PORTA_XIONGMAI = 34567  # porta proprietária (DVRIP/Sofia) das câmeras iCSee/XMEye


def _porta_aberta(ip: str, port: int, timeout: float = 0.6) -> bool:
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return True
    except OSError:
        return False


def _suggest_driver_from_scopes(scopes_text: str, ip: str, port_rtsp: int = 554) -> str:
    low = scopes_text.lower()
    if any(m in low for m in ("icsee", "xmeye", "xiongmai")):
        return "icsee"
    if "yoosee" in low or "gwell" in low:
        return "yoosee"
    if "intelbras" in low:
        return "intelbras"
    if "dahua" in low or "imou" in low:
        return "dahua"
    if "hikvision" in low:
        return "hikvision"
    if "ezviz" in low:
        return "ezviz"
    if "tapo" in low or "tp-link" in low:
        return "tapo"
    if "reolink" in low:
        return "reolink"
    # iCSee antes da heurística Yoosee: elas respondem 401 a qualquer caminho, inclusive /onvif1.
    if _porta_aberta(ip, PORTA_XIONGMAI):
        return "icsee"
    # Testar /onvif1 para Yoosee que não se identifica via scope
    desc = probe_rtsp_describe(ip, port_rtsp, "/onvif1", timeout=0.8)
    if desc.status_code in (200, 401):
        return "yoosee"
    return "onvif"


def _parse_manufacturer_model(scopes: list[str]) -> tuple[Optional[str], Optional[str]]:
    fabricante = None
    modelo = None
    for s in scopes:
        if "/hardware/" in s.lower():
            modelo = unquote(s.split("/")[-1])
        elif "/name/" in s.lower():
            fabricante = unquote(s.split("/")[-1])
    return fabricante, modelo


def _get_local_ipv4_subnets() -> list[ipaddress.IPv4Network]:
    nets: list[ipaddress.IPv4Network] = []
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            ip_str = info[4][0]
            ip = ipaddress.IPv4Address(ip_str)
            if ip.is_private and not ip.is_loopback:
                net = ipaddress.IPv4Network(f"{ip_str}/24", strict=False)
                if net not in nets:
                    nets.append(net)
    except Exception:
        pass
    return nets


class DiscoveryManager:
    """Executa descoberta ONVIF ou varredura RTSP em background (uma por vez, 409)."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self._lock = threading.Lock()
        self._tasks: dict[str, dict[str, Any]] = {}
        self._active_task_id: Optional[str] = None

    def get_task(self, task_id: str) -> Optional[dict[str, Any]]:
        return self._tasks.get(task_id)

    def start_discovery(self, tipo: str) -> str:
        if not self._lock.acquire(blocking=False):
            raise RuntimeError(self._active_task_id or "busy")

        task_id = str(uuid.uuid4())
        self._active_task_id = task_id
        self._tasks[task_id] = {
            "tarefa_id": task_id,
            "tipo": tipo,
            "status": "rodando",
            "resultados": [],
            "erro": None,
            "iniciado_em": utc_now().isoformat(),
        }
        return task_id

    def cancel_discovery(self, task_id: str) -> None:
        """Libera o lock caso ocorra erro antes de iniciar a tarefa em background."""
        if task_id in self._tasks:
            self._tasks[task_id]["status"] = "erro"
            self._tasks[task_id]["erro"] = "Cancelada antes de iniciar."
        self._active_task_id = None
        if self._lock.locked():
            self._lock.release()

    async def run_task(self, task_id: str, tipo: str) -> None:
        try:
            if tipo == "onvif":
                results = await asyncio.to_thread(self._run_onvif_ws_discovery)
            else:
                results = await self._run_rtsp_scan()

            await asyncio.to_thread(self._mark_registered_cameras, results)

            self._tasks[task_id]["status"] = "ok"
            self._tasks[task_id]["resultados"] = results
        except Exception as exc:
            logger.exception("Erro na descoberta (%s): %s", tipo, exc)
            self._tasks[task_id]["status"] = "erro"
            self._tasks[task_id]["erro"] = str(exc)
        finally:
            self._active_task_id = None
            if self._lock.locked():
                self._lock.release()

    def _mark_registered_cameras(self, results: list[dict[str, Any]]) -> None:
        with Session(self.engine) as session:
            cams = session.exec(select(Camera).where(Camera.arquivada.is_(False))).all()
            registered_hosts = {c.host for c in cams if c.host}
            registered_eps = {c.onvif_endpoint for c in cams if c.onvif_endpoint}

        for item in results:
            item["ja_cadastrada"] = (
                item.get("ip") in registered_hosts
                or (item.get("endpoint") and item.get("endpoint") in registered_eps)
            )

    def _run_onvif_ws_discovery(self) -> list[dict[str, Any]]:
        from wsdiscovery.discovery import ThreadedWSDiscovery as WSDiscovery

        wsd = WSDiscovery()
        wsd.start()
        try:
            services = wsd.searchServices(timeout=5)
        finally:
            wsd.stop()

        found: list[dict[str, Any]] = []
        seen_ips: set[str] = set()
        for svc in services:
            xaddrs = svc.getXAddrs() or []
            if not xaddrs:
                continue
            parsed = urlparse(xaddrs[0])
            ip = parsed.hostname
            if not ip or ip in seen_ips:
                continue
            seen_ips.add(ip)

            scopes = [str(s) for s in (svc.getScopes() or [])]
            scopes_text = " ".join(scopes)
            fab, mod = _parse_manufacturer_model(scopes)
            endpoint = str(svc.getEPR() or "")
            driver_sug = _suggest_driver_from_scopes(scopes_text, ip)
            found.append(
                {
                    "ip": ip,
                    "porta_onvif": parsed.port or 80,
                    "endpoint": endpoint,
                    "fabricante": fab,
                    "modelo": mod,
                    "driver_sugerido": driver_sug,
                }
            )
        return found

    async def _run_rtsp_scan(self) -> list[dict[str, Any]]:
        subnets = await asyncio.to_thread(_get_local_ipv4_subnets)
        if not subnets:
            return []

        sem = asyncio.Semaphore(50)
        found: list[dict[str, Any]] = []

        async def _probe_ip_port(ip: str, port: int) -> Optional[dict[str, Any]]:
            async with sem:
                try:
                    _, writer = await asyncio.wait_for(
                        asyncio.open_connection(ip, port),
                        timeout=0.5,
                    )
                    writer.close()
                    await writer.wait_closed()
                except Exception:
                    return None

                if await asyncio.to_thread(_porta_aberta, ip, PORTA_XIONGMAI):
                    driver_sug = "icsee"
                else:
                    desc = await asyncio.to_thread(
                        probe_rtsp_describe, ip, port, "/onvif1", timeout=0.8
                    )
                    driver_sug = (
                        "yoosee" if desc.status_code in (200, 401) else "rtsp_personalizado"
                    )
                return {
                    "ip": ip,
                    "porta_rtsp": port,
                    "endpoint": None,
                    "fabricante": None,
                    "modelo": None,
                    "driver_sugerido": driver_sug,
                }

        tasks = []
        for net in subnets[:2]:
            for host in net.hosts():
                ip_str = str(host)
                for port in (554, 8554):
                    tasks.append(_probe_ip_port(ip_str, port))

        results = await asyncio.gather(*tasks)
        seen_ips: set[str] = set()
        for r in results:
            if r is not None and r["ip"] not in seen_ips:
                seen_ips.add(r["ip"])
                found.append(r)
        return found

    def check_ip_change_for_endpoint(self, onvif_endpoint: str, current_host: Optional[str]) -> Optional[str]:
        """Roda descoberta ONVIF rápida e retorna novo IP se o mesmo endpoint mudou de IP (§4.10.5)."""
        if not onvif_endpoint:
            return None
        try:
            items = self._run_onvif_ws_discovery()
        except Exception:
            return None
        for item in items:
            if item.get("endpoint") == onvif_endpoint and item.get("ip") and item.get("ip") != current_host:
                return str(item["ip"])
        return None
