"""Статус и каталог источников

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-13 18:26:21.933340
"""
from alembic import op
import sqlalchemy as sa


revision = '0008'
down_revision = '0007'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('sources', schema=None) as batch_op:
        batch_op.add_column(sa.Column('catalog_key', sa.String(length=64), nullable=True))
        batch_op.add_column(sa.Column('experimental', sa.Boolean(), server_default=sa.false(), nullable=False))
        batch_op.add_column(sa.Column('health', sa.String(length=16), server_default='untested', nullable=False))
        batch_op.add_column(sa.Column('health_note', sa.Text(), nullable=True))
        batch_op.add_column(sa.Column('health_checked_at', sa.DateTime(), nullable=True))
        batch_op.create_unique_constraint('uq_sources_catalog_key', ['catalog_key'])



def downgrade() -> None:
    with op.batch_alter_table('sources', schema=None) as batch_op:
        batch_op.drop_constraint('uq_sources_catalog_key', type_='unique')
        batch_op.drop_column('health_checked_at')
        batch_op.drop_column('health_note')
        batch_op.drop_column('health')
        batch_op.drop_column('experimental')
        batch_op.drop_column('catalog_key')

