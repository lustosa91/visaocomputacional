"""Ponto de entrada: python -m app (sempre com workers=1, §4.1)."""

from __future__ import annotations

from pathlib import Path

import uvicorn

from app.config import Settings, get_settings


def uvicorn_kwargs(settings: Settings) -> dict:
    kwargs: dict = {
        "host": settings.host,
        "port": settings.port,
        "workers": 1,
        "log_level": settings.log_level.lower(),
    }
    cert, key = settings.ssl_certfile.strip(), settings.ssl_keyfile.strip()
    if cert or key:
        if not (cert and key):
            raise SystemExit("Defina SSL_CERTFILE e SSL_KEYFILE juntos (ou nenhum dos dois).")
        for nome, caminho in (("SSL_CERTFILE", cert), ("SSL_KEYFILE", key)):
            if not Path(caminho).is_file():
                raise SystemExit(f"{nome} não encontrado: {caminho}")
        kwargs["ssl_certfile"] = cert
        kwargs["ssl_keyfile"] = key
    return kwargs


def main() -> None:
    uvicorn.run("app.main:app", **uvicorn_kwargs(get_settings()))


if __name__ == "__main__":
    main()
