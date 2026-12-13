"""График вакансии и фильтр графика соискателя

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-14 12:00:00
"""
from alembic import op
import sqlalchemy as sa


revision = '0012'
down_revision = '0011'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('vacancies', schema=None) as batch_op:
        batch_op.add_column(sa.Column('schedule', sa.String(length=16), server_default='unknown', nullable=False))
    with op.batch_alter_table('seekers', schema=None) as batch_op:
        batch_op.add_column(sa.Column('schedules', sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('seekers', schema=None) as batch_op:
        batch_op.drop_column('schedules')
    with op.batch_alter_table('vacancies', schema=None) as batch_op:
        batch_op.drop_column('schedule')
