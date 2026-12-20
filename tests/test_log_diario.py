"""Log com um arquivo por dia (sem rename): não quebra no Windows com o arquivo aberto em outro processo."""

from __future__ import annotations

import logging
from datetime import date, timedelta

from app.config import Settings
from app.logging_config import DailyFileHandler, arquivos_de_log
from app.services.system_service import read_system_logs


def _log(handler: DailyFileHandler, texto: str) -> None:
    rec = logging.LogRecord("t", logging.INFO, __file__, 1, texto, None, None)
    handler.handle(rec)


def test_troca_de_arquivo_na_virada_do_dia_sem_renomear(tmp_path):
    dia = {"d": date(2026, 12, 19)}
    h = DailyFileHandler(tmp_path, hoje=lambda: dia["d"])
    h.setFormatter(logging.Formatter("%(levelname)s | %(message)s"))
    _log(h, "antes da meia-noite")
    # outro processo mantém o arquivo de ontem aberto (o que quebrava o rename no Windows)
    outro = open(tmp_path / "app-2026-12-19.log", encoding="utf-8")
    try:
        dia["d"] = date(2026, 12, 20)
        _log(h, "depois da meia-noite")
    finally:
        outro.close()
        h.close()
    assert "antes da meia-noite" in (tmp_path / "app-2026-12-19.log").read_text(encoding="utf-8")
    assert "depois da meia-noite" in (tmp_path / "app-2026-12-20.log").read_text(encoding="utf-8")


def test_apaga_arquivos_com_mais_de_14_dias(tmp_path):
    hoje = date(2026, 12, 20)
    velho = tmp_path / f"app-{(hoje - timedelta(days=15)).isoformat()}.log"
    recente = tmp_path / f"app-{(hoje - timedelta(days=3)).isoformat()}.log"
    velho.write_text("x", encoding="utf-8")
    recente.write_text("x", encoding="utf-8")
    h = DailyFileHandler(tmp_path, hoje=lambda: hoje)
    _log(h, "oi")
    h.close()
    assert not velho.exists() and recente.exists()


def test_tela_de_logs_le_os_arquivos_diarios(tmp_path):
    settings = Settings(data_dir=tmp_path, secret_key="chave-de-teste-muito-longa-e-segura-123456")
    settings.logs_dir.mkdir(parents=True, exist_ok=True)
    (settings.logs_dir / "app-2026-12-19.log").write_text("2026-12-19 | INFO     | x | ontem\n", encoding="utf-8")
    (settings.logs_dir / "app-2026-12-20.log").write_text(
        "2026-12-20 | WARNING  | x | hoje aviso\n2026-12-20 | INFO     | x | hoje info\n", encoding="utf-8"
    )
    linhas = read_system_logs(settings)
    assert [ln.rsplit("| ", 1)[-1] for ln in linhas] == ["ontem", "hoje aviso", "hoje info"]
    assert read_system_logs(settings, nivel="WARNING") == ["2026-12-20 | WARNING  | x | hoje aviso"]
    assert [p.name for p in arquivos_de_log(settings.logs_dir)] == ["app-2026-12-19.log", "app-2026-12-20.log"]


def test_migracoes_nao_derrubam_o_log_do_app(tmp_path):
    """alembic/env.py chamava fileConfig e apagava o handler de arquivo e os loggers do app."""
    from app.db.session import run_migrations
    from app.logging_config import setup_logging

    settings = Settings(data_dir=tmp_path, secret_key="chave-de-teste-muito-longa-e-segura-123456")
    app_logger = logging.getLogger("app.teste_migracao")  # criado antes, como os módulos do app
    try:
        setup_logging(settings.logs_dir, "INFO")
        run_migrations(settings)
        app_logger.warning("depois das migracoes")
        arquivos = arquivos_de_log(settings.logs_dir)
        assert arquivos, "nenhum arquivo de log criado"
        assert "depois das migracoes" in arquivos[-1].read_text(encoding="utf-8")
    finally:
        for h in list(logging.getLogger().handlers):
            if isinstance(h, DailyFileHandler):
                logging.getLogger().removeHandler(h)
                h.close()
