"""Configuração de logging com rotação diária e mascaramento de segredos."""

from __future__ import annotations

import logging
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path

from app.config import mask_secret_url


class SecretMaskingFilter(logging.Filter):
    """Mascara senhas RTSP e tokens do Telegram antes de gravar logs."""

    @staticmethod
    def _mask_val(val):
        if isinstance(val, str):
            return mask_secret_url(val)
        if isinstance(val, (int, float, bool)) or val is None:
            return val
        return mask_secret_url(str(val))

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = mask_secret_url(record.msg)
        if record.args:
            if isinstance(record.args, dict):
                record.args = {k: self._mask_val(v) for k, v in record.args.items()}
            elif isinstance(record.args, tuple):
                record.args = tuple(self._mask_val(a) for a in record.args)
        if record.exc_text:
            record.exc_text = mask_secret_url(record.exc_text)
        return True


class SecretMaskingFormatter(logging.Formatter):
    """Garante mascaramento sobre mensagem formatada e stack traces."""

    def format(self, record: logging.LogRecord) -> str:
        return mask_secret_url(super().format(record))


def setup_logging(logs_dir: Path, level: str = "INFO") -> None:
    """Inicializa logger raiz com arquivo rotativo (14 dias) e console."""
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_level = getattr(logging, level.upper(), logging.INFO)

    root_logger = logging.getLogger()
    root_logger.setLevel(log_level)

    # Evitar duplicação ao recarregar em testes
    for handler in list(root_logger.handlers):
        root_logger.removeHandler(handler)

    formatter = SecretMaskingFormatter(
        fmt="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    mask_filter = SecretMaskingFilter()

    file_handler = TimedRotatingFileHandler(
        filename=str(logs_dir / "app.log"),
        when="midnight",
        interval=1,
        backupCount=14,
        encoding="utf-8",
    )
    file_handler.setLevel(log_level)
    file_handler.setFormatter(formatter)
    file_handler.addFilter(mask_filter)

    console_handler = logging.StreamHandler()
    console_handler.setLevel(log_level)
    console_handler.setFormatter(formatter)
    console_handler.addFilter(mask_filter)

    root_logger.addHandler(file_handler)
    root_logger.addHandler(console_handler)

    # Evita que bibliotecas HTTP loguem URL completa do bot Telegram em INFO.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
