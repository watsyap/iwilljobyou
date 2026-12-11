"""Таблицы этапа 1 и перенос пользователей из старой таблицы users

Revision ID: 0001
Revises:
Create Date: 2026-12-11
"""
import os
from datetime import datetime, timedelta, timezone

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def _user_columns() -> list[sa.Column]:
    return [
        sa.Column("tg_id", sa.BigInteger(), primary_key=True, autoincrement=False),
        sa.Column("username", sa.String(64)),
        sa.Column("full_name", sa.String(256)),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(), nullable=False),
        sa.Column("blocked_at", sa.DateTime()),
        sa.Column("blocked_by", sa.BigInteger()),
        sa.Column("deleted_at", sa.DateTime()),
    ]


def upgrade() -> None:
    seekers = op.create_table(
        "seekers", *_user_columns(), sa.Column("trial_until", sa.DateTime(), nullable=False)
    )
    op.create_table("employers", *_user_columns())
    op.create_table(
        "admin_sessions",
        sa.Column("tg_id", sa.BigInteger(), primary_key=True, autoincrement=False),
        sa.Column("bot_kind", sa.String(16), primary_key=True),
        sa.Column("expires_at", sa.DateTime()),
        sa.Column("failed_attempts", sa.Integer(), nullable=False),
        sa.Column("locked_until", sa.DateTime()),
    )
    op.create_table(
        "tasks",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("kind", sa.String(64), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("error", sa.Text()),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("started_at", sa.DateTime()),
        sa.Column("finished_at", sa.DateTime()),
    )
    op.create_index("ix_tasks_status", "tasks", ["status"])
    op.create_table(
        "kv",
        sa.Column("key", sa.String(64), primary_key=True),
        sa.Column("value", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )

    # Первая версия бота хранила пользователей в users (id, username, full_name, created_at ISO)
    conn = op.get_bind()
    if "users" in sa.inspect(conn).get_table_names():
        trial_days = int(os.getenv("TRIAL_DAYS", "3"))
        rows = conn.execute(sa.text("SELECT id, username, full_name, created_at FROM users")).fetchall()
        migrated = []
        for row in rows:
            created = datetime.fromisoformat(row.created_at).astimezone(timezone.utc).replace(tzinfo=None)
            migrated.append(
                {
                    "tg_id": row.id,
                    "username": row.username,
                    "full_name": row.full_name,
                    "created_at": created,
                    "last_seen_at": created,
                    "trial_until": created + timedelta(days=trial_days),
                }
            )
        if migrated:
            op.bulk_insert(seekers, migrated)
        op.drop_table("users")


def downgrade() -> None:
    op.drop_table("kv")
    op.drop_index("ix_tasks_status", table_name="tasks")
    op.drop_table("tasks")
    op.drop_table("admin_sessions")
    op.drop_table("employers")
    op.drop_table("seekers")
