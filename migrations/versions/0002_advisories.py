"""advisories: предложения агента и решения операторов (пункт 8.4)

Revision ID: 0002_advisories
Revises: 0001_initial
Create Date: 2026-12-27
"""
from alembic import op
import sqlalchemy as sa

revision = "0002_advisories"
down_revision = "0001_initial"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "advisories",
        sa.Column("id", sa.String(length=36), primary_key=True),
        sa.Column("check_id", sa.String(length=36), sa.ForeignKey("checks.id", ondelete="CASCADE"), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("action", sa.String(length=64), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("evidence", sa.JSON(), nullable=False),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("check_id", name="uq_advisories_check_id"),
    )
    op.create_table(
        "advisory_decisions",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("advisory_id", sa.String(length=36), sa.ForeignKey("advisories.id", ondelete="CASCADE"), nullable=False),
        sa.Column("check_id", sa.String(length=36), sa.ForeignKey("checks.id", ondelete="CASCADE"), nullable=False),
        sa.Column("decision", sa.String(length=16), nullable=False),
        sa.Column("comment", sa.Text(), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("advisory_id", name="uq_decisions_advisory_id"),
    )


def downgrade() -> None:
    op.drop_table("advisory_decisions")
    op.drop_table("advisories")
