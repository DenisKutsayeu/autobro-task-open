"""Сделать идентификатор пользователя Bitrix уникальным в пределах портала.

Revision ID: c3a1d8e2f4b7
Revises: 9b853c175877
Create Date: 2026-07-15 15:20:00.000000
"""

from typing import Sequence, Union

from alembic import op


revision: str = "c3a1d8e2f4b7"
down_revision: Union[str, Sequence[str], None] = "9b853c175877"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Заменяет глобальный ключ пользователя составным ключом портала."""
    op.drop_constraint("bitrix_users_pkey", "bitrix_users", type_="primary")
    op.create_primary_key("bitrix_users_pkey", "bitrix_users", ["portal_id", "id"])


def downgrade() -> None:
    """Возвращает глобальный идентификатор пользователя Bitrix."""
    op.drop_constraint("bitrix_users_pkey", "bitrix_users", type_="primary")
    op.create_primary_key("bitrix_users_pkey", "bitrix_users", ["id"])
