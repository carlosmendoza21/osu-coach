"""miss models: what the app keeps of each player's miss model (see osu_coach.miss)

Revision ID: b291ca5aba6d
Revises: 656c2b0ee3e6
Create Date: 2026-12-04 23:41:14.041829
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "b291ca5aba6d"
down_revision: str | None = "656c2b0ee3e6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "miss_models",
        sa.Column("player_id", sa.BigInteger(), nullable=False),
        sa.Column("replays", sa.Integer(), nullable=False),
        sa.Column("maps", sa.Integer(), nullable=False),
        sa.Column("notes", sa.Integer(), nullable=False),
        sa.Column("missed", sa.Integer(), nullable=False),
        sa.Column("auc", sa.Float(), nullable=False),
        sa.Column("auc_low", sa.Float(), nullable=False),
        sa.Column("auc_high", sa.Float(), nullable=False),
        sa.Column("effects", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["player_id"],
            ["players.osu_id"],
            name=op.f("miss_models_player_id_fkey"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("player_id", name=op.f("miss_models_pkey")),
    )


def downgrade() -> None:
    op.drop_table("miss_models")
