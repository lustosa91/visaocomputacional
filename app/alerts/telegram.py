"""Notificações via Telegram Bot API usando httpx (§5.7, §10.2)."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime
from pathlib import Path

import httpx

from app.config import Settings, mask_secret_url
from app.timeutil import ensure_utc, format_br, utc_now
from app.vision.realce import recorte_realcado_jpeg

logger = logging.getLogger(__name__)


class TelegramNotifier:
    """Envia fotos de desconhecidos, alertas de câmera offline e mensagens de teste."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def _base_url(self) -> str:
        return f"https://api.telegram.org/bot{self.settings.telegram_bot_token.strip()}"

    def is_configured(self) -> bool:
        return bool(
            self.settings.telegram_bot_token.strip()
            and self.settings.telegram_chat_id.strip()
        )

    async def send_unknown_event(self, payload: dict, tentativas: int = 3) -> bool:
        """Envia o alerta com novas tentativas (rede doméstica oscila)."""
        for n in range(1, tentativas + 1):
            if await self._send_unknown_event_once(payload):
                return True
            if n < tentativas:
                await asyncio.sleep(2.0 * n)
        logger.error("Alerta do Telegram não entregue após %d tentativas.", tentativas)
        return False

    async def _send_unknown_event_once(self, payload: dict) -> bool:
        if not self.is_configured():
            return False

        event_id = payload.get("id")
        modo = payload.get("modo", "dia")
        cam_nome = payload.get("camera_nome") or payload.get("camera") or "Câmera"
        raw_dt = payload.get("ocorrido_em")
        event_dt = utc_now()
        if isinstance(raw_dt, datetime):
            event_dt = ensure_utc(raw_dt)
        elif isinstance(raw_dt, str) and raw_dt.strip():
            try:
                event_dt = ensure_utc(datetime.fromisoformat(raw_dt.strip()))
            except ValueError:
                pass
        data_br = format_br(event_dt, self.settings.timezone)
        link = f"{self.settings.public_base_url.rstrip('/')}/eventos/{event_id}"
        caption = (
            f"🚨 Pessoa não reconhecida em {cam_nome} ({modo})\n"
            f"Data/hora: {data_br}\n"
            f"Detalhes: {link}"
        )

        snapshot_path = Path(payload.get("snapshot_path", ""))
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                if snapshot_path.exists() and snapshot_path.is_file():
                    with snapshot_path.open("rb") as fh:
                        resp = await client.post(
                            f"{self._base_url()}/sendPhoto",
                            data={
                                "chat_id": self.settings.telegram_chat_id.strip(),
                                "caption": caption,
                            },
                            files={"photo": (snapshot_path.name, fh, "image/jpeg")},
                        )
                else:
                    resp = await client.post(
                        f"{self._base_url()}/sendMessage",
                        json={
                            "chat_id": self.settings.telegram_chat_id.strip(),
                            "text": caption,
                        },
                    )
                resp.raise_for_status()
                # Segundo envio, só com o rosto ampliado e realçado (o quadro inteiro deixa o rosto pequeno).
                # Se falhar não refaz o alerta principal: ele já foi entregue.
                recorte = Path(payload.get("recorte_path", "") or "")
                rosto_enviado = False
                if recorte.is_file():
                    try:
                        # Realce (amplia, contraste, nitidez) fora do loop: é CPU.
                        realcado = await asyncio.to_thread(recorte_realcado_jpeg, recorte)
                        legenda = f"Rosto detectado em {cam_nome}"
                        if realcado is not None:
                            legenda += " (ampliado e realçado)"
                        foto = realcado if realcado is not None else recorte.read_bytes()
                        r2 = await client.post(
                            f"{self._base_url()}/sendPhoto",
                            data={
                                "chat_id": self.settings.telegram_chat_id.strip(),
                                "caption": legenda,
                            },
                            files={"photo": (recorte.name, foto, "image/jpeg")},
                        )
                        r2.raise_for_status()
                        rosto_enviado = True
                    except Exception as exc:
                        logger.warning("Rosto não enviado ao Telegram: %s", mask_secret_url(str(exc)))
                else:
                    logger.warning("Alerta sem recorte do rosto (arquivo ausente) no evento %s", event_id)
                logger.info(
                    "Alerta do Telegram entregue: evento %s, cena=%s, rosto=%s",
                    event_id,
                    "foto" if snapshot_path.is_file() else "texto",
                    "sim" if rosto_enviado else "não",
                )
                return True
        except Exception as exc:
            logger.error("Falha ao enviar alerta no Telegram: %s", mask_secret_url(str(exc)))
            return False

    async def send_message(self, text: str) -> tuple[bool, str | None]:
        if not self.is_configured():
            faltando = []
            if not self.settings.telegram_bot_token.strip():
                faltando.append("TELEGRAM_BOT_TOKEN")
            if not self.settings.telegram_chat_id.strip():
                faltando.append("TELEGRAM_CHAT_ID")
            return False, (
                f"Não configurado no servidor: {', '.join(faltando)}. "
                "Se já está no .env, reinicie o serviço (o .env só é lido na inicialização)."
            )
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.post(
                    f"{self._base_url()}/sendMessage",
                    json={
                        "chat_id": self.settings.telegram_chat_id.strip(),
                        "text": text,
                    },
                )
                resp.raise_for_status()
                return True, None
        except httpx.HTTPStatusError as exc:
            logger.error("Erro ao enviar mensagem no Telegram: %s", mask_secret_url(str(exc)))
            return False, f"Falha ao enviar mensagem pelo Telegram (HTTP {exc.response.status_code})."
        except Exception as exc:
            logger.error("Erro ao enviar mensagem no Telegram: %s", mask_secret_url(str(exc)))
            return False, "Falha de conexão ao enviar mensagem pelo Telegram."
