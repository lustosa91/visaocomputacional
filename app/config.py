"""Configurações da aplicação (pydantic-settings + configuração dinâmica)."""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_INSECURE_SECRET = "troque-por-um-valor-aleatorio-longo"


class Settings(BaseSettings):
    """Configurações carregadas de variáveis de ambiente e arquivo .env."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Geral
    data_dir: Path = Path(r"C:\VisaoData")
    secret_key: str = DEFAULT_INSECURE_SECRET
    host: str = "0.0.0.0"
    port: int = 8000
    public_base_url: str = "http://localhost:8000"
    timezone: str = "America/Sao_Paulo"
    log_level: str = "INFO"
    debug: bool = False

    # Sessões e segurança (§8 do ESPECIFICACAO_ADMIN_CAMERAS.md)
    cookie_secure: bool = False
    session_hours: int = 12
    remember_days: int = 30
    login_max_fails_account: int = 5
    login_max_fails_ip: int = 20
    login_lock_minutes: int = 15
    camera_allow_public_hosts: bool = False
    # IPs de proxies reversos confiáveis (vírgula). Vazio = nunca confiar em X-Forwarded-For.
    trusted_proxies: str = ""
    # HTTPS direto no uvicorn (necessário para a câmera do navegador no celular).
    # Gere com scripts/gerar_certificado.py; vazio = HTTP.
    ssl_certfile: str = ""
    ssl_keyfile: str = ""

    # Câmeras
    analysis_fps: float = 5.0
    live_fps: float = 10.0
    live_max_width: int = 960
    rtsp_timeout_seconds: int = 10
    max_analysis_fps_total: str = "auto"
    motion_hold_seconds: float = 3.0
    camera_test_timeout_seconds: int = 25

    # Bootstrap opcional de câmera via .env
    bootstrap_camera_driver: str = ""
    bootstrap_camera_host: str = ""
    bootstrap_camera_user: str = ""
    bootstrap_camera_password: str = ""

    # Compatibilidade legada (removidas do .env.example; lidas só se ainda existirem no .env)
    video_source: Optional[str] = None
    rtsp_transport: str = "udp"
    camera_name: Optional[str] = None

    # Reconhecimento
    face_model: str = "buffalo_l"
    det_size: int = 640
    max_image_side: int = 1920
    min_face_px: int = 60
    min_det_score: float = 0.6
    min_sharpness: float = 50.0
    yaw_ratio_min: float = 0.25
    yaw_ratio_max: float = 0.75
    recognition_threshold: float = 0.45
    track_iou_min: float = 0.3
    track_max_age_seconds: float = 2.0
    confirm_window: int = 8
    confirm_min_votes: int = 5

    # Visão noturna (infravermelho)
    recognition_threshold_night: float = 0.40
    min_sharpness_night: float = 30.0
    confirm_min_votes_night: int = 6
    ir_color_diff_max: float = 6.0
    mode_switch_frames: int = 10
    mode_switch_grace_seconds: float = 5.0
    night_clahe: bool = True

    # Avaliação
    target_far: float = 0.01
    eval_debounce_seconds: int = 30

    # Alertas
    alerts_enabled: bool = True
    alert_cooldown_seconds: int = 120
    alert_schedule: str = ""
    registrar_reconhecidos: bool = True
    retencao_dias: int = 90

    # Google Drive
    gdrive_service_account_file: Path = Path(r"C:\VisaoData\secrets\gdrive-sa.json")
    drive_sync_minutes: int = 30
    dbscan_eps: float = 0.45

    # Pasta local e upload
    local_photo_roots: str = Field(default_factory=lambda: str(Path.home() / "Pictures"))
    local_scan_minutes: int = 10
    upload_max_mb: int = 20
    upload_max_files: int = 100

    # Telegram
    telegram_enabled: bool = False
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""

    # Runtime flags (úteis em testes)
    enable_vision_worker: bool = True
    enable_scheduler: bool = True

    @property
    def effective_cookie_secure(self) -> bool:
        return bool(
            self.cookie_secure
            or (self.ssl_certfile.strip() and self.ssl_keyfile.strip())
            or self.public_base_url.strip().lower().startswith("https://")
        )

    @property
    def db_dir(self) -> Path:
        return self.data_dir / "db"

    @property
    def db_path(self) -> Path:
        return self.db_dir / "visao.sqlite3"

    @property
    def sqlalchemy_database_url(self) -> str:
        return f"sqlite:///{self.db_path.as_posix()}"

    @property
    def backups_dir(self) -> Path:
        return self.data_dir / "backups"

    @property
    def models_dir(self) -> Path:
        return self.data_dir / "models"

    @property
    def secrets_dir(self) -> Path:
        return self.data_dir / "secrets"

    @property
    def drive_cache_dir(self) -> Path:
        return self.data_dir / "cache" / "drive"

    @property
    def uploads_dir(self) -> Path:
        return self.data_dir / "uploads"

    @property
    def review_dir(self) -> Path:
        return self.data_dir / "review"

    @property
    def clips_dir(self) -> Path:
        return self.review_dir / "clips"

    @property
    def faces_dir(self) -> Path:
        return self.data_dir / "faces"

    @property
    def events_dir(self) -> Path:
        return self.data_dir / "events"

    @property
    def logs_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def allowed_local_roots(self) -> list[Path]:
        roots: list[Path] = []
        for raw in self.local_photo_roots.split(";"):
            cleaned = raw.strip()
            if cleaned:
                roots.append(Path(cleaned).expanduser().resolve())
        return roots

    def ensure_data_dirs(self) -> None:
        """Cria toda a estrutura de diretórios dentro de DATA_DIR."""
        for directory in (
            self.db_dir,
            self.backups_dir,
            self.models_dir,
            self.secrets_dir,
            self.drive_cache_dir,
            self.uploads_dir,
            self.review_dir,
            self.clips_dir,
            self.faces_dir,
            self.events_dir,
            self.logs_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)

    def validate_secret_key(self) -> None:
        """Impede inicialização com SECRET_KEY ausente ou insegura."""
        key = (self.secret_key or "").strip()
        if not key or key == DEFAULT_INSECURE_SECRET or len(key) < 16:
            raise RuntimeError(
                "SECRET_KEY inválida ou padrão de exemplo. Defina uma chave longa e aleatória no .env."
            )


def mask_secret_url(text: str) -> str:
    """Mascara senhas em URLs RTSP/HTTP e tokens de bot em textos de log."""
    masked = re.sub(r"(rtsps?://[^:/@\s]+:)([^@/\s]+)(@)", r"\1••••\3", text, flags=re.IGNORECASE)
    masked = re.sub(r"(https?://[^:/@\s]+:)([^@/\s]+)(@)", r"\1••••\3", masked, flags=re.IGNORECASE)
    # Câmeras iCSee/XMEye levam a senha no caminho: .../user=admin&password=SENHA ou _password=SENHA
    masked = re.sub(
        r"((?:^|[?&/_])(?:[a-z0-9_]*?(?:password|passwd|pwd))=)([^&\s\"']+)",
        r"\1••••",
        masked,
        flags=re.IGNORECASE,
    )
    masked = re.sub(r"(bot\d+:)([A-Za-z0-9_-]{10,})", r"\1***", masked)
    return masked


# Definição das chaves dinâmicas editáveis via Configurações
DYNAMIC_CONFIG_SPECS: dict[str, dict[str, Any]] = {
    "nome_sistema": {"type": str, "default": "Visão Casa"},
    "recognition_threshold": {"type": float, "min": 0.2, "max": 0.8},
    "recognition_threshold_night": {"type": float, "min": 0.2, "max": 0.8},
    "confirm_window": {"type": int, "min": 3, "max": 30},
    "confirm_min_votes": {"type": int, "min": 1, "max": 30},
    "confirm_min_votes_night": {"type": int, "min": 1, "max": 30},
    "alert_cooldown_seconds": {"type": int, "min": 0, "max": 86400},
    "alert_schedule": {"type": str},
    "agenda_alertas_global": {"type": str, "default": ""},
    "alerts_enabled": {"type": bool},
    "registrar_reconhecidos": {"type": bool},
    "telegram_enabled": {"type": bool},
    "retencao_dias": {"type": int, "min": 1, "max": 3650},
    "drive_sync_minutes": {"type": int, "min": 1, "max": 1440},
    "local_scan_minutes": {"type": int, "min": 1, "max": 1440},
    "target_far": {"type": float, "min": 0.001, "max": 0.5},
    "max_analysis_fps_total": {"type": str, "default": "auto"},
}


def validate_dynamic_config_value(key: str, raw_value: Any) -> Any:
    """Valida tipo e faixa de uma chave de configuração dinâmica."""
    if key not in DYNAMIC_CONFIG_SPECS:
        raise ValueError(f"Chave de configuração inválida ou protegida: {key}")

    spec = DYNAMIC_CONFIG_SPECS[key]
    expected_type = spec["type"]

    if expected_type is bool:
        if isinstance(raw_value, bool):
            val = raw_value
        elif isinstance(raw_value, str):
            lowered = raw_value.strip().lower()
            if lowered in {"true", "1", "sim", "on"}:
                val = True
            elif lowered in {"false", "0", "nao", "não", "off", ""}:
                val = False
            else:
                raise ValueError(f"Valor booleano inválido para {key}: {raw_value}")
        else:
            val = bool(raw_value)
        return val

    if expected_type is int:
        try:
            val = int(raw_value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Valor inteiro inválido para {key}: {raw_value}") from exc
        if val < spec["min"] or val > spec["max"]:
            raise ValueError(f"{key} deve estar entre {spec['min']} e {spec['max']}")
        return val

    if expected_type is float:
        try:
            val = float(raw_value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Valor numérico inválido para {key}: {raw_value}") from exc
        if val < spec["min"] or val > spec["max"]:
            raise ValueError(f"{key} deve estar entre {spec['min']} e {spec['max']}")
        return val

    if expected_type is str:
        val = str(raw_value or "").strip()
        if key in {"alert_schedule", "agenda_alertas_global"} and val:
            _validate_schedule_format(val)
        if key == "max_analysis_fps_total" and val and val != "auto":
            try:
                num = float(val)
                if num < 1 or num > 60:
                    raise ValueError("max_analysis_fps_total deve ser 'auto' ou entre 1 e 60.")
            except ValueError as exc:
                raise ValueError("max_analysis_fps_total deve ser 'auto' ou um número válido.") from exc
        return val

    return raw_value


def _validate_schedule_format(schedule_str: str) -> None:
    pattern = re.compile(r"^([01]\d|2[0-3]):[0-5]\d-([01]\d|2[0-3]):[0-5]\d$")
    for part in schedule_str.split(","):
        item = part.strip()
        if not item:
            continue
        if not pattern.match(item):
            raise ValueError(
                f"Faixa de horário inválida: '{item}'. Use o formato HH:MM-HH:MM (ex.: 22:00-06:00)."
            )


def get_dynamic_defaults(settings: Settings) -> dict[str, Any]:
    """Retorna os valores padrão de configuração dinâmica vindos do Settings (.env/código)."""
    out: dict[str, Any] = {}
    for key, spec in DYNAMIC_CONFIG_SPECS.items():
        if hasattr(settings, key):
            out[key] = getattr(settings, key)
        else:
            out[key] = spec.get("default")
    return out


def parse_config_json(raw: str) -> Any:
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw


@lru_cache
def get_settings() -> Settings:
    """Retorna instância singleton de Settings."""
    return Settings()
