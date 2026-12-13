"""Страна, судно, виза и geo_ok у вакансий

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-13 21:00:00
"""
from alembic import op
import sqlalchemy as sa


revision = '0009'
down_revision = '0008'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('vacancies', schema=None) as batch_op:
        batch_op.add_column(sa.Column('country_code', sa.String(length=2), nullable=True))
        batch_op.add_column(sa.Column('on_ship', sa.Boolean(), server_default=sa.false(), nullable=False))
        batch_op.add_column(sa.Column('visa', sa.String(length=20), server_default='unknown', nullable=False))
        batch_op.add_column(sa.Column('geo_ok', sa.Boolean(), nullable=True))
        batch_op.create_index('ix_vacancies_geo_ok', ['geo_ok'], unique=False)


def downgrade() -> None:
    with op.batch_alter_table('vacancies', schema=None) as batch_op:
        batch_op.drop_index('ix_vacancies_geo_ok')
        batch_op.drop_column('geo_ok')
        batch_op.drop_column('visa')
        batch_op.drop_column('on_ship')
        batch_op.drop_column('country_code')
