"""Envia uma mensagem de teste pelo Telegram usando TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID do .env."""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.alerts.telegram import TelegramNotifier  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.timeutil import format_br, utc_now  # noqa: E402


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Envia um alerta de teste pelo Telegram.")
    parser.add_argument("--foto", type=Path, help="Imagem JPEG opcional para testar o envio de foto")
    return parser.parse_args()


async def _run(foto: Path | None) -> int:
    settings = get_settings()
    notifier = TelegramNotifier(settings)
    if not notifier.is_configured():
        print("Erro: defina TELEGRAM_BOT_TOKEN e TELEGRAM_CHAT_ID no .env.")
        return 1

    if foto is not None:
        if not foto.is_file():
            print(f"Erro: arquivo '{foto}' não encontrado.")
            return 1
        ok = await notifier.send_unknown_event(
            {
                "id": 0,
                "modo": "dia",
                "camera_nome": "Teste",
                "snapshot_path": str(foto),
            },
            tentativas=1,
        )
        erro = None if ok else "Falha ao enviar a foto (veja o log)."
    else:
        texto = f"✅ Teste do alerta de reconhecimento facial ({format_br(utc_now(), settings.timezone)})"
        ok, erro = await notifier.send_message(texto)

    if ok:
        print("Mensagem enviada com sucesso.")
        return 0
    print(f"Erro: {erro}")
    return 1


def main() -> int:
    args = parse_args()
    return asyncio.run(_run(args.foto))


if __name__ == "__main__":
    raise SystemExit(main())
