"""Бот работодателей: профиль компании, модерация вакансий

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-13 17:16:09.791630
"""
from alembic import op
import sqlalchemy as sa


revision = '0007'
down_revision = '0006'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('employers', schema=None) as batch_op:
        batch_op.add_column(sa.Column('org_type', sa.String(length=16), nullable=True))
        batch_op.add_column(sa.Column('company', sa.String(length=256), nullable=True))
        batch_op.add_column(sa.Column('contact_name', sa.String(length=256), nullable=True))
        batch_op.add_column(sa.Column('contact', sa.String(length=256), nullable=True))
        batch_op.add_column(sa.Column('website', sa.String(length=512), nullable=True))
        batch_op.add_column(sa.Column('registered_at', sa.DateTime(), nullable=True))

    with op.batch_alter_table('vacancies', schema=None) as batch_op:
        batch_op.add_column(sa.Column('employer_id', sa.BigInteger(), nullable=True))
        batch_op.add_column(sa.Column('status', sa.String(length=16), server_default='published', nullable=False))
        batch_op.add_column(sa.Column('original_text', sa.Text(), nullable=True))
        batch_op.add_column(sa.Column('reject_reason', sa.Text(), nullable=True))
        batch_op.add_column(sa.Column('moderated_by', sa.BigInteger(), nullable=True))
        batch_op.add_column(sa.Column('channel_message_id', sa.BigInteger(), nullable=True))
        batch_op.add_column(sa.Column('published_at', sa.DateTime(), nullable=True))
        batch_op.add_column(sa.Column('expires_at', sa.DateTime(), nullable=True))
        batch_op.alter_column('raw_post_id',
               existing_type=sa.INTEGER(),
               nullable=True)
        batch_op.alter_column('source_id',
               existing_type=sa.INTEGER(),
               nullable=True)
        batch_op.create_index(batch_op.f('ix_vacancies_employer_id'), ['employer_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_vacancies_expires_at'), ['expires_at'], unique=False)
        batch_op.create_index(batch_op.f('ix_vacancies_status'), ['status'], unique=False)
        batch_op.create_foreign_key('fk_vacancies_employer_id_employers', 'employers', ['employer_id'], ['tg_id'], ondelete='CASCADE')



def downgrade() -> None:
    with op.batch_alter_table('vacancies', schema=None) as batch_op:
        # WARNING: constraint name is None; this directive will fail as
        # rendered.  Add a name, or use a naming convention; see
        # https://alembic.sqlalchemy.org/en/latest/naming.html
        batch_op.drop_constraint('fk_vacancies_employer_id_employers', type_='foreignkey')
        batch_op.drop_index(batch_op.f('ix_vacancies_status'))
        batch_op.drop_index(batch_op.f('ix_vacancies_expires_at'))
        batch_op.drop_index(batch_op.f('ix_vacancies_employer_id'))
        batch_op.alter_column('source_id',
               existing_type=sa.INTEGER(),
               nullable=False)
        batch_op.alter_column('raw_post_id',
               existing_type=sa.INTEGER(),
               nullable=False)
        batch_op.drop_column('expires_at')
        batch_op.drop_column('published_at')
        batch_op.drop_column('channel_message_id')
        batch_op.drop_column('moderated_by')
        batch_op.drop_column('reject_reason')
        batch_op.drop_column('original_text')
        batch_op.drop_column('status')
        batch_op.drop_column('employer_id')

    with op.batch_alter_table('employers', schema=None) as batch_op:
        batch_op.drop_column('registered_at')
        batch_op.drop_column('website')
        batch_op.drop_column('contact')
        batch_op.drop_column('contact_name')
        batch_op.drop_column('company')
        batch_op.drop_column('org_type')

