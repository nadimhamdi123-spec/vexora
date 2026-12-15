
"""add project user ownership

Revision ID: 2c6d7326eb8d
Revises: 6981cada6200
Create Date: 2026-12-14 15:50:30.346029
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "2c6d7326eb8d"
down_revision: Union[str, Sequence[str], None] = "6981cada6200"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table(
        "projects",
        recreate="always",
    ) as batch_op:
        batch_op.add_column(
            sa.Column("user_id", sa.String(length=36), nullable=True)
        )
        batch_op.create_foreign_key(
            "fk_projects_user_id_users",
            "users",
            ["user_id"],
            ["id"],
            ondelete="CASCADE",
        )
        batch_op.create_index(
            "ix_projects_user_id",
            ["user_id"],
            unique=False,
        )


def downgrade() -> None:
    with op.batch_alter_table(
        "projects",
        recreate="always",
    ) as batch_op:
        batch_op.drop_index("ix_projects_user_id")
        batch_op.drop_constraint(
            "fk_projects_user_id_users",
            type_="foreignkey",
        )
        batch_op.drop_column("user_id")
