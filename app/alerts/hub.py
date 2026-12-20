"""EventHub: ponte thread-safe entre câmeras/sync e WebSockets (filtrado por câmera) + Telegram."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Optional

from fastapi import WebSocket
from sqlalchemy.engine import Engine
from sqlmodel import Session

from app.alerts.telegram import TelegramNotifier
from app.config import Settings
from app.models.entities import Usuario
from app.security.deps import cameras_permitidas
from app.services.config_service import get_effective_config

logger = logging.getLogger(__name__)


class EventHub:
    """Gerencia conexões WebSocket autenticadas, filtrando mensagens por câmera permitida (§7)."""

    def __init__(self, settings: Settings, engine: Engine) -> None:
        self.settings = settings
        self.engine = engine
        self.telegram = TelegramNotifier(settings)
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._queue: Optional[asyncio.Queue[dict[str, Any]]] = None
        self._connections: dict[WebSocket, int] = {}  # websocket -> user_id
        self._dispatcher_task: Optional[asyncio.Task[None]] = None

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        self._queue = asyncio.Queue()
        self._dispatcher_task = loop.create_task(self._dispatch_loop())

    async def stop(self) -> None:
        if self._dispatcher_task is not None:
            self._dispatcher_task.cancel()
            try:
                await self._dispatcher_task
            except asyncio.CancelledError:
                pass
            self._dispatcher_task = None
        for ws in list(self._connections.keys()):
            try:
                await ws.close()
            except Exception:
                pass
        self._connections.clear()

    async def connect(self, websocket: WebSocket, user_id: int) -> None:
        await websocket.accept()
        self._connections[websocket] = user_id

    def disconnect(self, websocket: WebSocket) -> None:
        self._connections.pop(websocket, None)

    def publish_from_thread(self, msg: dict[str, Any]) -> None:
        if self._loop is None or self._queue is None or self._loop.is_closed():
            return
        self._loop.call_soon_threadsafe(self._queue.put_nowait, msg)

    async def publish_async(self, msg: dict[str, Any]) -> None:
        if self._queue is not None:
            await self._queue.put(msg)

    async def _dispatch_loop(self) -> None:
        assert self._queue is not None
        while True:
            msg = await self._queue.get()
            try:
                await self._broadcast(msg)
                if (
                    msg.get("type") == "evento"
                    and msg.get("tipo") == "desconhecido"
                    and msg.get("should_notify")
                ):
                    await self._maybe_send_telegram_event(msg)
                elif msg.get("type") == "camera_offline_long":
                    cam_nome = msg.get("camera_nome") or "Câmera"
                    await self._maybe_send_telegram_text(
                        f"⚠️ {cam_nome} sem sinal há mais de 10 minutos."
                    )
            except Exception as exc:
                logger.warning("Erro ao despachar evento no EventHub: %s", exc)

    def _user_can_see(self, user_id: int, camera_id: Optional[int]) -> bool:
        if camera_id is None:
            return True
        with Session(self.engine) as session:
            user = session.get(Usuario, user_id)
            if user is None or not user.ativo:
                return False
            allowed = cameras_permitidas(user, session)
            return allowed is None or camera_id in allowed

    async def _broadcast(self, msg: dict[str, Any]) -> None:
        camera_id = msg.get("camera_id")
        dead: list[WebSocket] = []
        for ws, uid in list(self._connections.items()):
            try:
                if not self._user_can_see(uid, camera_id):
                    continue
                await ws.send_json(msg)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self._connections.pop(ws, None)

    def _is_telegram_enabled(self) -> bool:
        with Session(self.engine) as session:
            cfg = get_effective_config(session, self.settings)
            return bool(cfg.get("telegram_enabled", False))

    async def _maybe_send_telegram_event(self, payload: dict[str, Any]) -> None:
        if self._is_telegram_enabled():
            await self.telegram.send_unknown_event(payload)

    async def _maybe_send_telegram_text(self, text: str) -> None:
        if self._is_telegram_enabled():
            await self.telegram.send_message(text)
