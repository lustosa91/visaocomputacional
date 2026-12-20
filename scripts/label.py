"""Fase 1 — Rotulagem de pessoas e clusters por linha de comando (§15)."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from sqlmodel import Session, select

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.config import get_settings  # noqa: E402
from app.db.session import get_engine, run_migrations  # noqa: E402
from app.models.entities import Pessoa, Rosto, normalize_person_name  # noqa: E402
from app.services.config_service import increment_gallery_version  # noqa: E402
from app.timeutil import utc_now  # noqa: E402


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Rotulagem CLI (Fase 1).")
    parser.add_argument("--criar-pessoa", type=str, help="Cria uma pessoa com o nome informado")
    parser.add_argument(
        "--tipo",
        choices=["morador", "visitante_frequente"],
        default="morador",
        help="Tipo da pessoa (usado com --criar-pessoa)",
    )
    parser.add_argument("--cluster", type=int, help="ID do cluster a rotular")
    parser.add_argument("--rostos", type=str, help="Lista de IDs de rostos separados por vírgula")
    parser.add_argument("--pessoa", type=str, help="Nome da pessoa de destino")
    parser.add_argument("--ignorar-cluster", type=int, help="Ignora todos os rostos de um cluster")
    parser.add_argument("--listar", action="store_true", help="Lista pessoas e clusters pendentes")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    settings = get_settings()
    settings.ensure_data_dirs()
    run_migrations(settings)
    engine = get_engine(settings)

    with Session(engine) as session:
        if args.listar:
            people = session.exec(select(Pessoa).order_by(Pessoa.nome)).all()
            print("=== Pessoas ===")
            for p in people:
                cnt = len(
                    session.exec(
                        select(Rosto.id).where(
                            Rosto.pessoa_id == p.id, Rosto.status == "rotulado"
                        )
                    ).all()
                )
                print(f"  [{p.id}] {p.nome} ({p.tipo}) - {cnt} rostos rotulados")

            pending = session.exec(
                select(Rosto).where(Rosto.status.in_(["pendente", "baixa_qualidade"]))
            ).all()
            clusters: dict[int | None, int] = {}
            for r in pending:
                clusters[r.cluster_id] = clusters.get(r.cluster_id, 0) + 1
            print("=== Clusters pendentes ===")
            for cid, cnt in sorted(clusters.items(), key=lambda kv: (kv[0] is None, -kv[1])):
                label = f"Cluster {cid}" if cid is not None else "Sem grupo"
                print(f"  {label}: {cnt} rostos")
            return 0

        if args.criar_pessoa:
            norm = normalize_person_name(args.criar_pessoa)
            existing = session.exec(
                select(Pessoa).where(Pessoa.nome_normalizado == norm)
            ).first()
            if existing is not None:
                print(f"Pessoa já existe: [{existing.id}] {existing.nome}")
                return 0
            p = Pessoa(
                nome=args.criar_pessoa.strip(),
                nome_normalizado=norm,
                tipo=args.tipo,
                ativo=True,
            )
            session.add(p)
            session.commit()
            session.refresh(p)
            print(f"Pessoa criada: [{p.id}] {p.nome} ({p.tipo})")
            return 0

        if args.ignorar_cluster is not None:
            rostos = session.exec(
                select(Rosto).where(
                    Rosto.cluster_id == args.ignorar_cluster,
                    Rosto.status.in_(["pendente", "baixa_qualidade"]),
                )
            ).all()
            for r in rostos:
                r.status = "ignorado"
                r.pessoa_id = None
                r.cluster_id = None
                session.add(r)
            session.commit()
            print(f"{len(rostos)} rostos do cluster {args.ignorar_cluster} marcados como ignorados.")
            return 0

        if (args.cluster is not None or args.rostos) and not args.pessoa:
            print("Erro: informe --pessoa <nome>.")
            return 1

        if args.pessoa:
            norm = normalize_person_name(args.pessoa)
            person = session.exec(
                select(Pessoa).where(Pessoa.nome_normalizado == norm)
            ).first()
            if person is None:
                print(f"Erro: pessoa '{args.pessoa}' não encontrada.")
                return 1

            targets: list[Rosto] = []
            if args.cluster is not None:
                targets = session.exec(
                    select(Rosto).where(
                        Rosto.cluster_id == args.cluster,
                        Rosto.status.in_(["pendente", "baixa_qualidade"]),
                    )
                ).all()
            elif args.rostos:
                ids = [int(x.strip()) for x in args.rostos.split(",") if x.strip()]
                targets = session.exec(select(Rosto).where(Rosto.id.in_(ids))).all()

            now = utc_now()
            for r in targets:
                r.status = "rotulado"
                r.pessoa_id = person.id
                r.cluster_id = None
                r.rotulado_em = now
                session.add(r)
            increment_gallery_version(session)
            session.commit()
            print(f"{len(targets)} rostos rotulados como '{person.nome}'.")
            return 0

    print("Nenhuma ação informada. Use --help.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
