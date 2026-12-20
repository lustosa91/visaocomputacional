"""Controller WebSocket autenticado via sessão no servidor e filtrado por câmera (§7)."""

from __future__ import annotations

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from sqlmodel import Session

from app.security.sessions import SESSION_COOKIE_NAME, validate_session_token

router = APIRouter(tags=["websocket"])


@router.websocket("/ws/eventos")
async def ws_events(websocket: WebSocket) -> None:
    engine = websocket.app.state.engine
    settings = websocket.app.state.settings
    raw_token = websocket.cookies.get(SESSION_COOKIE_NAME)

    user_id = None
    with Session(engine) as session:
        auth = validate_session_token(session, raw_token, settings)
        if auth is not None:
            _, user = auth
            if not user.trocar_senha:
                user_id = user.id

    if user_id is None:
        await websocket.close(code=1008)
        return

    hub = websocket.app.state.event_hub
    await hub.connect(websocket, user_id)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        hub.disconnect(websocket)
    except Exception:
        hub.disconnect(websocket)
