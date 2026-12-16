"""Добавить установщика и команды открытия заданий БП.

Revision ID: 2b7183e7769d
Revises: c3a1d8e2f4b7
Create Date: 2026-12-15 16:32:43.601267

"""

import sqlalchemy as sa
from alembic import op


revision = "2b7183e7769d"
down_revision = "c3a1d8e2f4b7"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Создаёт хранилище команд без заполнения установщика старых порталов."""
    op.add_column("portals", sa.Column("installer_user_id", sa.Integer()))
    op.create_table(
        "bizproc_task_commands",
        sa.Column(
            "portal_id",
            sa.Integer(),
            sa.ForeignKey("portals.id"),
            primary_key=True,
        ),
        sa.Column("user_id", sa.Integer(), primary_key=True),
        sa.Column("task_id", sa.Integer(), primary_key=True),
        sa.Column("workflow_id", sa.String(), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_bizproc_task_commands_open_by_recipient",
        "bizproc_task_commands",
        ["portal_id", "user_id", "received_at"],
        postgresql_where=sa.text("closed_at IS NULL"),
    )


def downgrade() -> None:
    """Удаляет хранилище команд и привязку установщика."""
    op.drop_table("bizproc_task_commands")
    op.drop_column("portals", "installer_user_id")
