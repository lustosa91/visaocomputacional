"""Script CLI para criar o primeiro (ou novo) usuário administrador com Argon2id (§2.6)."""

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
from app.timeutil import utc_now  # noqa: E402


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Cria um usuário administrador.")
    parser.add_argument("--email", type=str, default=None, help="E-mail/login do admin")
    parser.add_argument("--nome", type=str, default=None, help="Nome completo")
    parser.add_argument("--senha", type=str, default=None, help="Senha (omita para digitar sem eco)")
    parser.add_argument(
        "--forcar",
        action="store_true",
        help="Ignora validação de política forte da senha (uso em desenvolvimento)",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    settings = get_settings()
    settings.ensure_data_dirs()
    run_migrations(settings)

    print("=== Criação de usuário administrador ===")
    email = (args.email if args.email is not None else input("E-mail: ")).strip().lower()
    if not email:
        print("Erro: informe um e-mail ou identificador válido.")
        return 1

    nome = (args.nome if args.nome is not None else input("Nome: ")).strip()
    if not nome:
        print("Erro: informe o nome.")
        return 1

    if args.senha is not None:
        senha = args.senha
    else:
        senha = getpass.getpass("Senha (mínimo 10 caracteres): ")
        confirm = getpass.getpass("Confirme a senha: ")
        if senha != confirm:
            print("Erro: as senhas não conferem.")
            return 1

    if not args.forcar:
        try:
            validate_password_policy(senha, email)
        except ValueError as exc:
            print(f"Erro: {exc}")
            return 1

    engine = get_engine(settings)
    with Session(engine) as session:
        existing = session.exec(select(Usuario).where(Usuario.email == email)).first()
        if existing is not None:
            print(f"Erro: já existe um usuário cadastrado com '{email}'.")
            return 1

        now = utc_now()
        user = Usuario(
            email=email,
            nome=nome,
            senha_hash=hash_password(senha),
            papel="admin",
            ativo=True,
            trocar_senha=False,
            acesso_todas_cameras=True,
            criado_em=now,
            atualizado_em=now,
            senha_alterada_em=now,
        )
        session.add(user)
        session.commit()
        session.refresh(user)
        print(f"Administrador criado com sucesso (id={user.id}, email={user.email}).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
