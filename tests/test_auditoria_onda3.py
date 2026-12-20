"""Testes de regressão da Onda 3 da auditoria técnica."""

from __future__ import annotations

import inspect


def test_b05_sync_handlers_and_offloaded_async_routes():
    from app.controllers.api import faces_controller

    # Rotas de rotulagem em lote são síncronas (def) para não bloquear o event loop com SQLite
    for fn_name in ("api_label_faces", "api_accept_suggestions", "api_ignore_faces", "api_undo_faces"):
        fn = getattr(faces_controller, fn_name)
        assert not inspect.iscoroutinefunction(fn), f"{fn_name} não deve ser async def"
