"""Телефон, мессенджеры и другие контакты соискателя

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-13 23:00:00
"""
from alembic import op
import sqlalchemy as sa


revision = '0010'
down_revision = '0009'
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table('seekers', schema=None) as batch_op:
        batch_op.add_column(sa.Column('phone', sa.String(length=20), nullable=True))
        batch_op.add_column(sa.Column('phone_apps', sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column('other_contacts', sa.JSON(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table('seekers', schema=None) as batch_op:
        batch_op.drop_column('other_contacts')
        batch_op.drop_column('phone_apps')
        batch_op.drop_column('phone')
