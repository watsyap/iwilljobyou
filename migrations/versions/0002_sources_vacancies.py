"""Источники, сырые посты и вакансии

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-11 22:29:29.577828
"""
from alembic import op
import sqlalchemy as sa


revision = '0002'
down_revision = '0001'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('sources',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('kind', sa.String(length=16), nullable=False),
    sa.Column('title', sa.String(length=256), nullable=False),
    sa.Column('params', sa.JSON(), nullable=False),
    sa.Column('enabled', sa.Boolean(), nullable=False),
    sa.Column('publish_to_channel', sa.Boolean(), nullable=False),
    sa.Column('interval_minutes', sa.Integer(), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('created_by', sa.BigInteger(), nullable=True),
    sa.Column('last_run_at', sa.DateTime(), nullable=True),
    sa.Column('last_ok_at', sa.DateTime(), nullable=True),
    sa.Column('last_new', sa.Integer(), nullable=False),
    sa.Column('last_error', sa.Text(), nullable=True),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_table('raw_posts',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('source_id', sa.Integer(), nullable=False),
    sa.Column('external_id', sa.String(length=256), nullable=False),
    sa.Column('url', sa.Text(), nullable=True),
    sa.Column('text', sa.Text(), nullable=False),
    sa.Column('payload', sa.JSON(), nullable=False),
    sa.Column('posted_at', sa.DateTime(), nullable=True),
    sa.Column('collected_at', sa.DateTime(), nullable=False),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('note', sa.Text(), nullable=True),
    sa.Column('model', sa.String(length=64), nullable=True),
    sa.Column('input_tokens', sa.Integer(), nullable=True),
    sa.Column('output_tokens', sa.Integer(), nullable=True),
    sa.Column('cost_usd', sa.Float(), nullable=True),
    sa.Column('normalized_at', sa.DateTime(), nullable=True),
    sa.ForeignKeyConstraint(['source_id'], ['sources.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('source_id', 'external_id')
    )
    with op.batch_alter_table('raw_posts', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_raw_posts_normalized_at'), ['normalized_at'], unique=False)
        batch_op.create_index(batch_op.f('ix_raw_posts_source_id'), ['source_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_raw_posts_status'), ['status'], unique=False)

    op.create_table('vacancies',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('raw_post_id', sa.Integer(), nullable=False),
    sa.Column('idx', sa.Integer(), nullable=False),
    sa.Column('source_id', sa.Integer(), nullable=False),
    sa.Column('url', sa.Text(), nullable=True),
    sa.Column('posted_at', sa.DateTime(), nullable=True),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.Column('title', sa.String(length=512), nullable=False),
    sa.Column('category', sa.String(length=32), nullable=False),
    sa.Column('seniority', sa.String(length=16), nullable=False),
    sa.Column('company', sa.String(length=256), nullable=True),
    sa.Column('country', sa.String(length=128), nullable=True),
    sa.Column('city', sa.String(length=128), nullable=True),
    sa.Column('work_format', sa.String(length=16), nullable=False),
    sa.Column('geo_restrictions', sa.Text(), nullable=True),
    sa.Column('employment_type', sa.String(length=16), nullable=False),
    sa.Column('salary_min', sa.Integer(), nullable=True),
    sa.Column('salary_max', sa.Integer(), nullable=True),
    sa.Column('salary_currency', sa.String(length=8), nullable=True),
    sa.Column('salary_period', sa.String(length=16), nullable=False),
    sa.Column('experience_years_min', sa.Float(), nullable=True),
    sa.Column('skills', sa.JSON(), nullable=False),
    sa.Column('responsibilities', sa.Text(), nullable=True),
    sa.Column('requirements', sa.Text(), nullable=True),
    sa.Column('perks', sa.Text(), nullable=True),
    sa.Column('emails', sa.JSON(), nullable=False),
    sa.Column('telegram_contacts', sa.JSON(), nullable=False),
    sa.Column('apply_urls', sa.JSON(), nullable=False),
    sa.Column('apply_method', sa.String(length=16), nullable=False),
    sa.Column('summary', sa.Text(), nullable=False),
    sa.Column('duplicate_of', sa.Integer(), nullable=True),
    sa.Column('dedup_checked', sa.Boolean(), nullable=False),
    sa.ForeignKeyConstraint(['duplicate_of'], ['vacancies.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['raw_post_id'], ['raw_posts.id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['source_id'], ['sources.id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('raw_post_id', 'idx')
    )
    with op.batch_alter_table('vacancies', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_vacancies_category'), ['category'], unique=False)
        batch_op.create_index(batch_op.f('ix_vacancies_dedup_checked'), ['dedup_checked'], unique=False)
        batch_op.create_index(batch_op.f('ix_vacancies_duplicate_of'), ['duplicate_of'], unique=False)
        batch_op.create_index(batch_op.f('ix_vacancies_posted_at'), ['posted_at'], unique=False)
        batch_op.create_index(batch_op.f('ix_vacancies_raw_post_id'), ['raw_post_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_vacancies_source_id'), ['source_id'], unique=False)



def downgrade() -> None:
    with op.batch_alter_table('vacancies', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_vacancies_source_id'))
        batch_op.drop_index(batch_op.f('ix_vacancies_raw_post_id'))
        batch_op.drop_index(batch_op.f('ix_vacancies_posted_at'))
        batch_op.drop_index(batch_op.f('ix_vacancies_duplicate_of'))
        batch_op.drop_index(batch_op.f('ix_vacancies_dedup_checked'))
        batch_op.drop_index(batch_op.f('ix_vacancies_category'))

    op.drop_table('vacancies')
    with op.batch_alter_table('raw_posts', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_raw_posts_status'))
        batch_op.drop_index(batch_op.f('ix_raw_posts_source_id'))
        batch_op.drop_index(batch_op.f('ix_raw_posts_normalized_at'))

    op.drop_table('raw_posts')
    op.drop_table('sources')
