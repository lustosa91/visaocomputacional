"""Add pessoa_prevista_id to evento and sqlite_autoincrement to pessoa

Revision ID: 0003_revisao_tecnica
Revises: 0002_admin_cameras
Create Date: 2026-12-20 15:20:00

"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0003_revisao_tecnica"
down_revision: Union[str, Sequence[str], None] = "0002_admin_cameras"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    conn = op.get_bind()
    conn.execute(sa.text("PRAGMA foreign_keys=OFF"))

    # 1. evento.pessoa_prevista_id
    with op.batch_alter_table("evento") as batch_op:
        batch_op.add_column(
            sa.Column("pessoa_prevista_id", sa.Integer(), nullable=True)
        )
        batch_op.create_foreign_key(
            "fk_evento_pessoa_prevista",
            "pessoa",
            ["pessoa_prevista_id"],
            ["id"],
        )

    conn.execute(
        sa.text(
            "UPDATE evento SET pessoa_prevista_id = pessoa_id "
            "WHERE tipo = 'reconhecido' AND revisado = 0"
        )
    )

    # 2. pessoa com INTEGER PRIMARY KEY AUTOINCREMENT (evita reuso de IDs excluídos)
    with op.batch_alter_table(
        "pessoa",
        table_kwargs={"sqlite_autoincrement": True},
    ) as batch_op:
        batch_op.alter_column(
            "id",
            existing_type=sa.Integer(),
            nullable=False,
            autoincrement=True,
        )

    conn.execute(sa.text("PRAGMA foreign_keys=ON"))


def downgrade() -> None:
    conn = op.get_bind()
    conn.execute(sa.text("PRAGMA foreign_keys=OFF"))
    with op.batch_alter_table("evento") as batch_op:
        batch_op.drop_constraint("fk_evento_pessoa_prevista", type_="foreignkey")
        batch_op.drop_column("pessoa_prevista_id")
    conn.execute(sa.text("PRAGMA foreign_keys=ON"))
