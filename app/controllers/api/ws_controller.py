"""Controller WebSocket autenticado via sessão no servidor e filtrado por câmera (§7)."""

from __future__ import annotations

import asyncio
from urllib.parse import urlparse

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from sqlmodel import Session

from app.security.sessions import SESSION_COOKIE_NAME, validate_session_token

router = APIRouter(tags=["websocket"])


def _origin_matches_host(websocket: WebSocket) -> bool:
    origin = websocket.headers.get("origin")
    if not origin:
        return True
    host = (websocket.headers.get("host") or "").lower()
    if not host:
        return False
    return urlparse(origin).netloc.lower() == host


@router.websocket("/ws/eventos")
async def ws_events(websocket: WebSocket) -> None:
    if not _origin_matches_host(websocket):
        await websocket.close(code=1008)
        return

    engine = websocket.app.state.engine
    settings = websocket.app.state.settings
    raw_token = websocket.cookies.get(SESSION_COOKIE_NAME)

    user_id = None
    session_id = None
    with Session(engine) as session:
        auth = validate_session_token(session, raw_token, settings)
        if auth is not None:
            sess, user = auth
            if not user.trocar_senha:
                user_id = user.id
                session_id = sess.id

    if user_id is None:
        await websocket.close(code=1008)
        return

    hub = websocket.app.state.event_hub
    await hub.connect(websocket, user_id, session_id=session_id)
    try:
        while True:
            try:
                await asyncio.wait_for(websocket.receive_text(), timeout=5.0)
            except asyncio.TimeoutError:
                with Session(engine) as session:
                    auth = validate_session_token(session, raw_token, settings)
                    if auth is None or auth[1].trocar_senha:
                        await websocket.close(code=1008)
                        break
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        hub.disconnect(websocket)
