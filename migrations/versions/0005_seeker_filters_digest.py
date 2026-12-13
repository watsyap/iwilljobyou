"""Фильтры соискателя и подборки

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-13 13:08:53.212981
"""
from alembic import op
import sqlalchemy as sa


revision = '0005'
down_revision = '0004'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('deliveries',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('seeker_id', sa.BigInteger(), nullable=False),
    sa.Column('vacancy_id', sa.Integer(), nullable=False),
    sa.Column('sent_at', sa.DateTime(), nullable=False),
    sa.ForeignKeyConstraint(['seeker_id'], ['seekers.tg_id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['vacancy_id'], ['vacancies.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('seeker_id', 'vacancy_id')
    )
    with op.batch_alter_table('deliveries', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_deliveries_seeker_id'), ['seeker_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_deliveries_vacancy_id'), ['vacancy_id'], unique=False)

    with op.batch_alter_table('seekers', schema=None) as batch_op:
        batch_op.add_column(sa.Column('categories', sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column('work_formats', sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column('city', sa.String(length=128), nullable=True))
        batch_op.add_column(sa.Column('salary_min', sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column('salary_currency', sa.String(length=8), nullable=True))
        batch_op.add_column(sa.Column('seniorities', sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column('keywords', sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column('digest_hour', sa.Integer(), server_default='10', nullable=True))
        batch_op.add_column(sa.Column('last_digest_at', sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column('onboarded_at', sa.DateTime(), nullable=True))



def downgrade() -> None:
    with op.batch_alter_table('seekers', schema=None) as batch_op:
        batch_op.drop_column('onboarded_at')
        batch_op.drop_column('last_digest_at')
        batch_op.drop_column('digest_hour')
        batch_op.drop_column('keywords')
        batch_op.drop_column('seniorities')
        batch_op.drop_column('salary_currency')
        batch_op.drop_column('salary_min')
        batch_op.drop_column('city')
        batch_op.drop_column('work_formats')
        batch_op.drop_column('categories')

    with op.batch_alter_table('deliveries', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_deliveries_vacancy_id'))
        batch_op.drop_index(batch_op.f('ix_deliveries_seeker_id'))

    op.drop_table('deliveries')
