"""Script CLI para redefinir senha de um usuário pelo terminal (§2.2)."""

from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

from sqlmodel import Session, select

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.config import get_settings  # noqa: E402
from app.db.session import get_engine, run_migrations  # noqa: E402
from app.models.entities import Usuario  # noqa: E402
from app.security.passwords import hash_password, validate_password_policy  # noqa: E402
from app.security.sessions import revoke_user_sessions  # noqa: E402
from app.services.audit_service import log_audit  # noqa: E402
from app.timeutil import utc_now  # noqa: E402


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Redefine a senha de um usuário via CLI.")
    parser.add_argument("--email", type=str, required=True, help="E-mail/identificador do usuário")
    parser.add_argument("--forcar", action="store_true", help="Ignora política forte de senha")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    settings = get_settings()
    settings.ensure_data_dirs()
    run_migrations(settings)

    norm_email = args.email.strip().lower()
    engine = get_engine(settings)

    with Session(engine) as session:
        user = session.exec(select(Usuario).where(Usuario.email == norm_email)).first()
        if user is None:
            print(f"Erro: usuário '{norm_email}' não encontrado.")
            return 1

        senha = getpass.getpass("Nova senha (mínimo 10 caracteres): ")
        confirm = getpass.getpass("Confirme a nova senha: ")
        if senha != confirm:
            print("Erro: as senhas não conferem.")
            return 1

        if not args.forcar:
            try:
                validate_password_policy(senha, user.email, current_hash=user.senha_hash)
            except ValueError as exc:
                print(f"Erro: {exc}")
                return 1

        now = utc_now()
        user.senha_hash = hash_password(senha)
        user.trocar_senha = False
        user.desbloqueado_em = now
        user.senha_alterada_em = now
        user.atualizado_em = now
        session.add(user)

        revoked = revoke_user_sessions(session, user.id)
        log_audit(
            session,
            acao="redefinir_senha",
            usuario_id=None,
            detalhe={"usuario_id": user.id, "via": "cli", "sessoes_revogadas": revoked},
        )
        session.commit()
        print(f"Senha redefinida para '{user.email}' ({revoked} sessões encerradas).")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
