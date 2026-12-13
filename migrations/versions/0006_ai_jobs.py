"""Адаптация CV: профиль резюме и AI-задачи

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-13 16:19:11.119258
"""
from alembic import op
import sqlalchemy as sa


revision = '0006'
down_revision = '0005'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('ai_jobs',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('seeker_id', sa.BigInteger(), nullable=False),
    sa.Column('vacancy_id', sa.Integer(), nullable=True),
    sa.Column('cv_file_id', sa.Integer(), nullable=True),
    sa.Column('kind', sa.String(length=32), nullable=False),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('model', sa.String(length=64), nullable=True),
    sa.Column('input_tokens', sa.Integer(), nullable=False),
    sa.Column('output_tokens', sa.Integer(), nullable=False),
    sa.Column('cost_usd', sa.Float(), nullable=False),
    sa.Column('result', sa.JSON(), nullable=True),
    sa.Column('error', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('finished_at', sa.DateTime(), nullable=True),
    sa.ForeignKeyConstraint(['cv_file_id'], ['cv_files.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['seeker_id'], ['seekers.tg_id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['vacancy_id'], ['vacancies.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('ai_jobs', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_ai_jobs_created_at'), ['created_at'], unique=False)
        batch_op.create_index(batch_op.f('ix_ai_jobs_seeker_id'), ['seeker_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_ai_jobs_status'), ['status'], unique=False)

    with op.batch_alter_table('cv_files', schema=None) as batch_op:
        batch_op.add_column(sa.Column('profile', sa.JSON(), nullable=True))



def downgrade() -> None:
    with op.batch_alter_table('cv_files', schema=None) as batch_op:
        batch_op.drop_column('profile')

    with op.batch_alter_table('ai_jobs', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_ai_jobs_status'))
        batch_op.drop_index(batch_op.f('ix_ai_jobs_seeker_id'))
        batch_op.drop_index(batch_op.f('ix_ai_jobs_created_at'))

    op.drop_table('ai_jobs')
