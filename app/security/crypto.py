"""Cifra simétrica Fernet para senhas das câmeras (§6.4)."""

from __future__ import annotations

import os
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken


class CredentialDecryptError(RuntimeError):
    """Falha ao decifrar senha da câmera (chave ausente ou diferente)."""


def get_or_create_app_key(secrets_dir: Path) -> bytes:
    """Carrega DATA_DIR/secrets/app.key ou gera automaticamente na primeira execução."""
    secrets_dir.mkdir(parents=True, exist_ok=True)
    key_path = secrets_dir / "app.key"
    if key_path.exists():
        return key_path.read_bytes().strip()
    key = Fernet.generate_key()
    key_path.write_bytes(key)
    if os.name != "nt":
        os.chmod(key_path, 0o600)
    return key


def cifrar(senha: str, secrets_dir: Path) -> bytes:
    """Cifra uma senha em texto plano usando Fernet."""
    key = get_or_create_app_key(secrets_dir)
    return Fernet(key).encrypt(senha.encode("utf-8"))


def decifrar(token: bytes, secrets_dir: Path) -> str:
    """Decifra uma senha armazenada no banco. Lança CredentialDecryptError se inválida."""
    key = get_or_create_app_key(secrets_dir)
    try:
        return Fernet(key).decrypt(bytes(token)).decode("utf-8")
    except InvalidToken as exc:
        raise CredentialDecryptError(
            "Não foi possível decifrar a senha da câmera com app.key atual."
        ) from exc
