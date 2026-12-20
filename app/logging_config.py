"""Configuração de logging com rotação diária e mascaramento de segredos."""

from __future__ import annotations

import logging
from datetime import date, timedelta
from pathlib import Path
from typing import Callable, Optional, TextIO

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


PREFIXO_LOG = "app-"
DIAS_LOG = 14


class DailyFileHandler(logging.Handler):
    """Um arquivo por dia (app-AAAA-MM-DD.log), sem renomear nada.

    O TimedRotatingFileHandler renomeia app.log à meia-noite; no Windows isso falha quando outro
    processo mantém o arquivo aberto (ex.: o supervisor do --reload) e, a partir daí, nenhuma linha
    é gravada. Aqui cada dia tem o seu arquivo, aberto em modo append, e os antigos são apagados.
    """

    def __init__(
        self,
        logs_dir: Path,
        dias: int = DIAS_LOG,
        hoje: Callable[[], date] = date.today,
    ) -> None:
        super().__init__()
        self.logs_dir = Path(logs_dir)
        self.dias = dias
        self._hoje = hoje
        self._data: Optional[date] = None
        self._stream: Optional[TextIO] = None

    def caminho(self, dia: date) -> Path:
        return self.logs_dir / f"{PREFIXO_LOG}{dia.isoformat()}.log"

    def _abrir_do_dia(self) -> TextIO:
        dia = self._hoje()
        if self._stream is None or dia != self._data:
            if self._stream is not None:
                self._stream.close()
            self.logs_dir.mkdir(parents=True, exist_ok=True)
            self._stream = open(self.caminho(dia), "a", encoding="utf-8")
            self._data = dia
            self._apagar_antigos(dia)
        return self._stream

    def _apagar_antigos(self, dia: date) -> None:
        limite = dia - timedelta(days=self.dias)
        for arq in self.logs_dir.glob(f"{PREFIXO_LOG}*.log"):
            try:
                d = date.fromisoformat(arq.stem[len(PREFIXO_LOG):])
            except ValueError:
                continue
            if d < limite:
                try:
                    arq.unlink()
                except OSError:
                    pass  # aberto por outro processo: tenta de novo amanhã

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record)
            stream = self._abrir_do_dia()
            stream.write(msg + "\n")
            stream.flush()
        except Exception:
            self.handleError(record)

    def close(self) -> None:
        self.acquire()
        try:
            if self._stream is not None:
                self._stream.close()
                self._stream = None
        finally:
            self.release()
        super().close()


def arquivos_de_log(logs_dir: Path) -> list[Path]:
    """Arquivos de log do mais antigo ao mais recente (inclui o app.log legado, se existir)."""
    diarios = sorted(Path(logs_dir).glob(f"{PREFIXO_LOG}*.log"))
    legado = Path(logs_dir) / "app.log"
    return ([legado] if legado.exists() and legado.stat().st_size > 0 else []) + diarios


def setup_logging(logs_dir: Path, level: str = "INFO") -> None:
    """Inicializa logger raiz com um arquivo por dia (14 dias) e console."""
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_level = getattr(logging, level.upper(), logging.INFO)

    root_logger = logging.getLogger()
    root_logger.setLevel(log_level)

    # Evitar duplicação ao recarregar em testes
    for handler in list(root_logger.handlers):
        root_logger.removeHandler(handler)
        try:
            handler.close()
        except Exception:
            pass

    formatter = SecretMaskingFormatter(
        fmt="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    mask_filter = SecretMaskingFilter()

    file_handler = DailyFileHandler(logs_dir)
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
