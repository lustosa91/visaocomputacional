"""Hash de senhas Argon2id, verificação legada bcrypt com rehash e política de senha (§2.2)."""

from __future__ import annotations

import secrets
import string

import bcrypt
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError

_PH = PasswordHasher()

# Hash fictício Argon2id para equalizar tempo de resposta quando e-mail não existe (§2.2)
DUMMY_ARGON2_HASH: str = _PH.hash("senha-ficticia-para-equalizacao-de-tempo-visao-casa")


def hash_password(plain_password: str) -> str:
    """Gera hash Argon2id."""
    return _PH.hash(plain_password)


def verify_dummy_password(plain_password: str) -> None:
    """Executa verificação contra o hash fictício para evitar enumeração por tempo."""
    try:
        _PH.verify(DUMMY_ARGON2_HASH, plain_password)
    except Exception:
        pass


def verify_and_check_rehash(plain_password: str, stored_hash: str) -> tuple[bool, bool]:
    """Verifica senha (Argon2id ou bcrypt legado) e retorna (valida, precisa_rehash)."""
    if not stored_hash:
        return False, False

    if stored_hash.startswith(("$2a$", "$2b$", "$2y$")):
        try:
            ok = bcrypt.checkpw(
                plain_password.encode("utf-8"),
                stored_hash.encode("utf-8"),
            )
            return ok, ok  # se válida em bcrypt, sempre migrar para Argon2id
        except Exception:
            return False, False

    try:
        ok = _PH.verify(stored_hash, plain_password)
        needs_rehash = _PH.check_needs_rehash(stored_hash) if ok else False
        return ok, needs_rehash
    except VerifyMismatchError:
        return False, False
    except Exception:
        return False, False


def validate_password_policy(
    password: str,
    email: str,
    current_hash: str | None = None,
) -> None:
    """Valida política: 10–128 chars, não contém parte local do e-mail, diferente da atual."""
    if len(password) < 10:
        raise ValueError("A senha deve ter pelo menos 10 caracteres.")
    if len(password) > 128:
        raise ValueError("A senha deve ter no máximo 128 caracteres.")

    local_part = (email or "").strip().lower().split("@", 1)[0]
    if local_part and len(local_part) >= 3 and local_part in password.lower():
        raise ValueError("A senha não pode conter o identificador/e-mail do usuário.")

    if current_hash:
        same, _ = verify_and_check_rehash(password, current_hash)
        if same:
            raise ValueError("A nova senha não pode ser igual à senha atual.")


def generate_temp_password(length: int = 14) -> str:
    """Gera senha temporária aleatória de 14 caracteres (§3.1)."""
    alphabet = string.ascii_letters + string.digits + "!@#$%&*-_"
    return "".join(secrets.choice(alphabet) for _ in range(length))
