"""Контакты соискателя, CV и отклики

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-11 22:50:18.287925
"""
from alembic import op
import sqlalchemy as sa


revision = '0003'
down_revision = '0002'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table('cv_files',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('seeker_id', sa.BigInteger(), nullable=False),
    sa.Column('file_id', sa.String(length=256), nullable=False),
    sa.Column('file_unique_id', sa.String(length=128), nullable=False),
    sa.Column('file_name', sa.String(length=256), nullable=True),
    sa.Column('mime_type', sa.String(length=128), nullable=True),
    sa.Column('file_size', sa.Integer(), nullable=True),
    sa.Column('uploaded_at', sa.DateTime(), nullable=False),
    sa.Column('is_current', sa.Boolean(), nullable=False),
    sa.ForeignKeyConstraint(['seeker_id'], ['seekers.tg_id'], ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id')
    )
    with op.batch_alter_table('cv_files', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_cv_files_is_current'), ['is_current'], unique=False)
        batch_op.create_index(batch_op.f('ix_cv_files_seeker_id'), ['seeker_id'], unique=False)

    op.create_table('applications',
    sa.Column('id', sa.Integer(), nullable=False),
    sa.Column('seeker_id', sa.BigInteger(), nullable=False),
    sa.Column('vacancy_id', sa.Integer(), nullable=True),
    sa.Column('title', sa.String(length=512), nullable=False),
    sa.Column('company', sa.String(length=256), nullable=True),
    sa.Column('url', sa.Text(), nullable=True),
    sa.Column('cv_file_id', sa.Integer(), nullable=True),
    sa.Column('status', sa.String(length=16), nullable=False),
    sa.Column('created_at', sa.DateTime(), nullable=False),
    sa.ForeignKeyConstraint(['cv_file_id'], ['cv_files.id'], ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['seeker_id'], ['seekers.tg_id'], ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['vacancy_id'], ['vacancies.id'], ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('seeker_id', 'vacancy_id')
    )
    with op.batch_alter_table('applications', schema=None) as batch_op:
        batch_op.create_index(batch_op.f('ix_applications_created_at'), ['created_at'], unique=False)
        batch_op.create_index(batch_op.f('ix_applications_seeker_id'), ['seeker_id'], unique=False)
        batch_op.create_index(batch_op.f('ix_applications_vacancy_id'), ['vacancy_id'], unique=False)

    with op.batch_alter_table('seekers', schema=None) as batch_op:
        batch_op.add_column(sa.Column('email', sa.String(length=256), nullable=True))
        batch_op.add_column(sa.Column('contact_telegram', sa.String(length=64), nullable=True))



def downgrade() -> None:
    with op.batch_alter_table('seekers', schema=None) as batch_op:
        batch_op.drop_column('contact_telegram')
        batch_op.drop_column('email')

    with op.batch_alter_table('applications', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_applications_vacancy_id'))
        batch_op.drop_index(batch_op.f('ix_applications_seeker_id'))
        batch_op.drop_index(batch_op.f('ix_applications_created_at'))

    op.drop_table('applications')
    with op.batch_alter_table('cv_files', schema=None) as batch_op:
        batch_op.drop_index(batch_op.f('ix_cv_files_seeker_id'))
        batch_op.drop_index(batch_op.f('ix_cv_files_is_current'))

    op.drop_table('cv_files')
