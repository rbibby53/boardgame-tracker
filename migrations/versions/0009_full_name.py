"""full name beside the preferred name

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-27 18:00:00

players.full_name: the full name from sign-in or the Authentik sync, kept so someone shown by their nickname can still
be found by it. A nullable ADD COLUMN (no table rebuild on SQLite; see 0005).
"""
from alembic import op
import sqlalchemy as sa


revision = '0009'
down_revision = '0008'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('players', sa.Column('full_name', sa.String(length=150), nullable=True))


def downgrade() -> None:
    op.drop_column('players', 'full_name')
