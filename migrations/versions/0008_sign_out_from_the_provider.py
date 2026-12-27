"""sign-out from the provider

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-27 12:00:00

players.signed_out_at: when the sign-in provider last said this person signed out (back-channel logout).
A nullable ADD COLUMN (no table rebuild on SQLite; see 0005).
"""
from alembic import op
import sqlalchemy as sa


revision = '0008'
down_revision = '0007'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column('players', sa.Column('signed_out_at', sa.Float(), nullable=True))


def downgrade() -> None:
    op.drop_column('players', 'signed_out_at')
