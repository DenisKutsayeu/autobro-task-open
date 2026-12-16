from collections.abc import Sequence
from datetime import datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import Row
from sqlalchemy.ext.asyncio import AsyncSession

from db.models import BizprocTaskCommand


COMMAND_TTL = timedelta(seconds=60)
_commands = BizprocTaskCommand.__table__
_command_fields = (
    _commands.c.task_id,
    _commands.c.workflow_id,
    _commands.c.received_at,
)


async def create_command(
    db: AsyncSession,
    *,
    portal_id: int,
    user_id: int,
    task_id: int,
    workflow_id: str,
    received_at: datetime,
) -> Row[tuple[int, str, datetime]] | None:
    """Сохраняет первый сигнал и возвращает данные созданной команды."""
    statement = (
        insert(_commands)
        .values(
            portal_id=portal_id,
            user_id=user_id,
            task_id=task_id,
            workflow_id=workflow_id,
            received_at=received_at,
        )
        .on_conflict_do_nothing(index_elements=_commands.primary_key.columns)
        .returning(*_command_fields)
    )
    async with db.begin():
        return (await db.execute(statement)).one_or_none()


async def list_open_commands(
    db: AsyncSession,
    *,
    portal_id: int,
    user_id: int,
    now: datetime,
    shown_task_ids: Sequence[int] = (),
) -> Sequence[Row[tuple[int, str, datetime]]]:
    """Возвращает актуальные команды сотрудника в порядке получения."""
    cutoff = now - COMMAND_TTL
    statement = (
        select(*_command_fields)
        .where(
            _commands.c.portal_id == portal_id,
            _commands.c.user_id == user_id,
            _commands.c.closed_at.is_(None),
            _commands.c.received_at > cutoff,
        )
        .order_by(_commands.c.received_at, _commands.c.task_id)
    )
    if shown_task_ids:
        statement = statement.where(_commands.c.task_id.not_in(shown_task_ids))
    return (await db.execute(statement)).all()


async def close_command(
    db: AsyncSession,
    *,
    portal_id: int,
    user_id: int,
    task_id: int,
    closed_at: datetime,
) -> bool:
    """Фиксирует первое закрытие команды сотрудником."""
    statement = (
        update(_commands)
        .where(
            _commands.c.portal_id == portal_id,
            _commands.c.user_id == user_id,
            _commands.c.task_id == task_id,
            _commands.c.closed_at.is_(None),
        )
        .values(closed_at=closed_at)
        .returning(_commands.c.task_id)
    )
    async with db.begin():
        return (await db.scalar(statement)) is not None
