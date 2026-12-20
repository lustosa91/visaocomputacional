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
from app.models.entities import Sessao, Usuario
from app.security.deps import cameras_permitidas
from app.services.config_service import get_effective_config
from app.timeutil import ensure_utc, utc_now

logger = logging.getLogger(__name__)


class EventHub:
    """Gerencia conexões WebSocket autenticadas, filtrando mensagens por câmera permitida (§7)."""

    def __init__(self, settings: Settings, engine: Engine) -> None:
        self.settings = settings
        self.engine = engine
        self.telegram = TelegramNotifier(settings)
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._queue: Optional[asyncio.Queue[dict[str, Any]]] = None
        self._telegram_queue: Optional[asyncio.Queue[tuple[str, Any]]] = None
        self._connections: dict[WebSocket, tuple[int, Optional[int]]] = {}  # ws -> (user_id, session_id)
        self._dispatcher_task: Optional[asyncio.Task[None]] = None
        self._telegram_task: Optional[asyncio.Task[None]] = None

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        self._loop = loop
        self._queue = asyncio.Queue(maxsize=500)
        self._telegram_queue = asyncio.Queue(maxsize=200)
        self._dispatcher_task = loop.create_task(self._dispatch_loop())
        self._telegram_task = loop.create_task(self._telegram_loop())

    async def stop(self) -> None:
        for task in (self._dispatcher_task, self._telegram_task):
            if task is not None:
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        self._dispatcher_task = None
        self._telegram_task = None
        for ws in list(self._connections.keys()):
            try:
                await ws.close()
            except Exception:
                pass
        self._connections.clear()

    async def connect(
        self,
        websocket: WebSocket,
        user_id: int,
        session_id: Optional[int] = None,
    ) -> None:
        await websocket.accept()
        self._connections[websocket] = (user_id, session_id)

    def disconnect(self, websocket: WebSocket) -> None:
        self._connections.pop(websocket, None)

    @staticmethod
    def _enqueue_nowait(queue: asyncio.Queue[Any], item: Any) -> None:
        if queue.full():
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            queue.put_nowait(item)
        except asyncio.QueueFull:
            logger.warning("Fila de eventos do EventHub cheia; item descartado.")

    def publish_from_thread(self, msg: dict[str, Any]) -> None:
        if self._loop is None or self._queue is None or self._loop.is_closed():
            return
        self._loop.call_soon_threadsafe(self._enqueue_nowait, self._queue, msg)

    async def publish_async(self, msg: dict[str, Any]) -> None:
        if self._queue is not None:
            await self._queue.put(msg)

    async def _dispatch_loop(self) -> None:
        assert self._queue is not None
        while True:
            msg = await self._queue.get()
            try:
                await self._broadcast(msg)
                if self._telegram_queue is not None:
                    if (
                        msg.get("type") == "evento"
                        and msg.get("tipo") == "desconhecido"
                        and msg.get("should_notify")
                    ):
                        self._enqueue_nowait(self._telegram_queue, ("event", msg))
                    elif msg.get("type") == "camera_offline_long":
                        cam_nome = msg.get("camera_nome") or "Câmera"
                        self._enqueue_nowait(
                            self._telegram_queue,
                            ("text", f"⚠️ {cam_nome} sem sinal há mais de 10 minutos."),
                        )
            except Exception as exc:
                logger.warning("Erro ao despachar evento no EventHub: %s", exc)

    async def _telegram_loop(self) -> None:
        assert self._telegram_queue is not None
        while True:
            kind, payload = await self._telegram_queue.get()
            try:
                if kind == "event":
                    await self._maybe_send_telegram_event(payload)
                elif kind == "text":
                    await self._maybe_send_telegram_text(str(payload))
            except Exception as exc:
                logger.warning("Erro ao enviar notificação Telegram: %s", exc)

    def _session_is_active(self, user_id: int, session_id: Optional[int]) -> bool:
        if session_id is None:
            return True
        with Session(self.engine) as session:
            sess = session.get(Sessao, session_id)
            if sess is None or sess.revogada or sess.usuario_id != user_id:
                return False
            if ensure_utc(sess.expira_em) <= utc_now():
                return False
            user = session.get(Usuario, user_id)
            return user is not None and user.ativo and not user.trocar_senha

    def _user_can_see(self, user_id: int, camera_id: Optional[int]) -> bool:
        with Session(self.engine) as session:
            user = session.get(Usuario, user_id)
            if user is None or not user.ativo:
                return False
            if camera_id is None:
                return user.papel == "admin"
            allowed = cameras_permitidas(user, session)
            return allowed is None or camera_id in allowed

    def _filter_recipients(
        self,
        snapshot: list[tuple[WebSocket, tuple[int, Optional[int]]]],
        camera_id: Optional[int],
    ) -> tuple[list[WebSocket], list[WebSocket]]:
        allowed_ws: list[WebSocket] = []
        expired_ws: list[WebSocket] = []
        for ws, (uid, sid) in snapshot:
            if not self._session_is_active(uid, sid):
                expired_ws.append(ws)
            elif self._user_can_see(uid, camera_id):
                allowed_ws.append(ws)
        return allowed_ws, expired_ws

    async def _broadcast(self, msg: dict[str, Any]) -> None:
        camera_id = msg.get("camera_id")
        ws_msg = {k: v for k, v in msg.items() if k not in ("snapshot_path", "recorte_path")}
        snapshot = list(self._connections.items())
        if not snapshot:
            return
        allowed_ws, expired_ws = await asyncio.to_thread(
            self._filter_recipients, snapshot, camera_id
        )
        dead: list[WebSocket] = []
        for ws in expired_ws:
            dead.append(ws)
            try:
                await ws.close(code=1008)
            except Exception:
                pass
        for ws in allowed_ws:
            try:
                await ws.send_json(ws_msg)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self._connections.pop(ws, None)

    def _is_telegram_enabled(self) -> bool:
        with Session(self.engine) as session:
            cfg = get_effective_config(session, self.settings)
            return bool(cfg.get("telegram_enabled", False))

    async def _maybe_send_telegram_event(self, payload: dict[str, Any]) -> None:
        if await asyncio.to_thread(self._is_telegram_enabled):
            await self.telegram.send_unknown_event(payload)

    async def _maybe_send_telegram_text(self, text: str) -> None:
        if await asyncio.to_thread(self._is_telegram_enabled):
            await self.telegram.send_message(text)
