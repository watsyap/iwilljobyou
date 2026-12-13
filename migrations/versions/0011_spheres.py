"""Сферы и должности соискателя, сфера вакансии

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-14 10:00:00
"""
from alembic import op
import sqlalchemy as sa


revision = '0011'
down_revision = '0010'
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        'spheres',
        sa.Column('id', sa.Integer(), nullable=False),
        sa.Column('key', sa.String(length=32), nullable=True),
        sa.Column('title', sa.String(length=128), nullable=False),
        sa.Column('positions', sa.JSON(), nullable=False),
        sa.Column('builtin', sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column('hidden', sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column('created_by', sa.BigInteger(), nullable=True),
        sa.Column('created_at', sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('key', name='uq_spheres_key'),
        sa.UniqueConstraint('title', name='uq_spheres_title'),
    )
    with op.batch_alter_table('seekers', schema=None) as batch_op:
        batch_op.add_column(sa.Column('spheres', sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column('positions', sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column('ai_checks_date', sa.String(length=10), nullable=True))
        batch_op.add_column(sa.Column('ai_checks_count', sa.Integer(), server_default='0', nullable=False))
    with op.batch_alter_table('vacancies', schema=None) as batch_op:
        batch_op.add_column(sa.Column('sphere_id', sa.Integer(), nullable=True))
        batch_op.create_index('ix_vacancies_sphere_id', ['sphere_id'], unique=False)
        batch_op.create_foreign_key('fk_vacancies_sphere_id_spheres', 'spheres', ['sphere_id'], ['id'], ondelete='SET NULL')


def downgrade() -> None:
    with op.batch_alter_table('vacancies', schema=None) as batch_op:
        batch_op.drop_constraint('fk_vacancies_sphere_id_spheres', type_='foreignkey')
        batch_op.drop_index('ix_vacancies_sphere_id')
        batch_op.drop_column('sphere_id')
    with op.batch_alter_table('seekers', schema=None) as batch_op:
        batch_op.drop_column('ai_checks_count')
        batch_op.drop_column('ai_checks_date')
        batch_op.drop_column('positions')
        batch_op.drop_column('spheres')
    op.drop_table('spheres')
