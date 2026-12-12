"""Состояния диалогов в базе

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-12 17:04:36.678814
"""
from alembic import op
import sqlalchemy as sa


revision = '0004'
down_revision = '0003'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('fsm_states',
    sa.Column('key', sa.String(length=256), nullable=False),
    sa.Column('state', sa.String(length=256), nullable=True),
    sa.Column('data', sa.JSON(), nullable=False),
    sa.Column('updated_at', sa.DateTime(), nullable=False),
    sa.PrimaryKeyConstraint('key')
    )


def downgrade() -> None:
    op.drop_table('fsm_states')
