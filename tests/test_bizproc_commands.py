import asyncio
import os
import unittest
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

from crud.bizproc_commands import (
    close_command,
    create_command,
    list_open_commands,
)
from crud.portal import portal_crud
from db.models import BizprocTaskCommand, Credential, Portal


PREVIOUS_REVISION = "c3a1d8e2f4b7"
COMMANDS_REVISION = "2b7183e7769d"
TEST_DATABASE_URL = os.getenv("BIZPROC_TEST_DATABASE_URL", "")
WORKFLOW_ID = "6b1bd6896dcb66.11240982"
RECEIVED_AT = datetime(2026, 12, 15, 9, tzinfo=timezone.utc)
USER_ID = 246
OTHER_USER_ID = 247


class BizprocCommandModelTest(unittest.TestCase):
    def test_command_model_matches_the_storage_contract(self):
        table = BizprocTaskCommand.__table__
        self.assertTrue(Portal.__table__.c.installer_user_id.nullable)
        self.assertEqual(
            list(table.primary_key.columns.keys()),
            ["portal_id", "user_id", "task_id"],
        )
        foreign_key, = table.foreign_keys
        self.assertEqual(foreign_key.target_fullname, "portals.id")
        self.assertFalse(table.c.received_at.nullable)
        self.assertTrue(table.c.received_at.type.timezone)
        self.assertTrue(table.c.closed_at.nullable)
        self.assertTrue(table.c.closed_at.type.timezone)

        index, = table.indexes
        self.assertEqual(
            list(index.columns.keys()),
            ["portal_id", "user_id", "received_at"],
        )
        predicate = index.dialect_options["postgresql"]["where"]
        self.assertTrue(predicate.compare(table.c.closed_at.is_(None)))


@unittest.skipUnless(
    TEST_DATABASE_URL,
    "Нужен BIZPROC_TEST_DATABASE_URL пустой временной БД PostgreSQL",
)
class BizprocCommandsDatabaseTest(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if os.getenv("PYTHON_DOTENV_DISABLED") != "1":
            raise RuntimeError("Для тестов нужно PYTHON_DOTENV_DISABLED=1")

        try:
            sync_url = make_url(TEST_DATABASE_URL)
            cls.async_url = make_url(os.getenv("ASYNC_DATABASE_URI", ""))
        except ArgumentError:
            raise RuntimeError("Некорректный URL временной БД") from None

        if (
            sync_url.get_backend_name() != "postgresql"
            or not sync_url.database
            or not (sync_url.host or sync_url.query.get("host"))
            or cls.async_url.set(drivername=sync_url.drivername) != sync_url
            or sync_url.get_dialect().is_async
            or not cls.async_url.get_dialect().is_async
        ):
            raise RuntimeError(
                "Синхронный и асинхронный URL должны указывать на одну "
                "временную PostgreSQL с явно заданным адресом и именем базы",
            )

        config = Config()
        script_location = Path(__file__).resolve().parents[1] / "alembic"
        config.set_main_option("script_location", str(script_location))
        config.set_main_option(
            "sqlalchemy.url", TEST_DATABASE_URL.replace("%", "%%"),
        )

        cls.sync_engine = create_engine(sync_url, hide_parameters=True)
        cls.addClassCleanup(cls.sync_engine.dispose)
        with cls.sync_engine.connect() as connection:
            if inspect(connection).get_table_names():
                raise RuntimeError("Для миграций нужна пустая временная БД")

        command.upgrade(config, PREVIOUS_REVISION)
        with cls.sync_engine.begin() as connection:
            cls.legacy_portal_id = connection.execute(text("""
                INSERT INTO portals (member_id, domain)
                VALUES ('legacy-member', 'legacy.example') RETURNING id
            """)).scalar_one()
            connection.execute(text("""
                INSERT INTO credentials
                    (portal_id, user_id, access_token, refresh_token)
                VALUES
                    (:portal_id, :installer_id, 'installer-access', 'installer-refresh'),
                    (:portal_id, :employee_id, 'employee-access', 'employee-refresh')
            """), {
                "portal_id": cls.legacy_portal_id,
                "installer_id": USER_ID,
                "employee_id": OTHER_USER_ID,
            })

        command.upgrade(config, COMMANDS_REVISION)
        with cls.sync_engine.connect() as connection:
            cls.legacy_installer_after_upgrade = connection.execute(text("""
                SELECT installer_user_id FROM portals WHERE id = :portal_id
            """), {"portal_id": cls.legacy_portal_id}).scalar_one()

        command.downgrade(config, PREVIOUS_REVISION)
        with cls.sync_engine.connect() as connection:
            inspector = inspect(connection)
            cls.has_command_table_after_downgrade = inspector.has_table(
                "bizproc_task_commands",
            )
            cls.portal_columns_after_downgrade = {
                column["name"] for column in inspector.get_columns("portals")
            }
        command.upgrade(config, COMMANDS_REVISION)

    async def asyncSetUp(self) -> None:
        from db.database import engine
        from helpers.db_utils import short_session

        if engine.url != self.async_url:
            raise RuntimeError("Приложение настроено на другую БД")
        self.short_session = short_session
        self.addAsyncCleanup(engine.dispose)

    async def _add_portal(
        self,
        member_id: str,
        domain: str | None = None,
        installer_user_id: int | None = None,
    ) -> int:
        async with self.short_session() as db, db.begin():
            portal = Portal(
                member_id=member_id,
                domain=domain or f"{member_id}.example",
                installer_user_id=installer_user_id,
            )
            db.add(portal)
            await db.flush()
            return portal.id

    async def _send_command(
        self,
        portal_id: int,
        user_id: int = USER_ID,
        *,
        task_id: int = 58,
        received_at: datetime = RECEIVED_AT,
    ):
        async with self.short_session() as db:
            return await create_command(
                db,
                portal_id=portal_id,
                user_id=user_id,
                task_id=task_id,
                workflow_id=WORKFLOW_ID,
                received_at=received_at,
            )

    async def _open_task_ids(
        self,
        portal_id: int,
        user_id: int = USER_ID,
        *,
        now: datetime = RECEIVED_AT,
        shown_task_ids: Sequence[int] = (),
    ) -> list[int]:
        async with self.short_session() as db:
            rows = await list_open_commands(
                db, portal_id=portal_id, user_id=user_id, now=now,
                shown_task_ids=shown_task_ids,
            )
            return [row.task_id for row in rows]

    def test_migration_round_trip_preserves_legacy_portal(self):
        self.assertIsNone(self.legacy_installer_after_upgrade)
        self.assertFalse(self.has_command_table_after_downgrade)
        previous_columns = self.portal_columns_after_downgrade
        self.assertNotIn("installer_user_id", previous_columns)

        table = BizprocTaskCommand.__table__
        with self.sync_engine.connect() as connection:
            inspector = inspect(connection)
            portal_columns = {
                column["name"]: column
                for column in inspector.get_columns("portals")
            }
            self.assertTrue(portal_columns["installer_user_id"]["nullable"])
            self.assertEqual(
                connection.execute(text("""
                    SELECT member_id, domain FROM portals WHERE id = :portal_id
                """), {"portal_id": self.legacy_portal_id}).one(),
                ("legacy-member", "legacy.example"),
            )

            dialect = connection.dialect
            columns = inspector.get_columns(table.name)
            self.assertEqual(
                {
                    col["name"]: (
                        col["type"].compile(dialect), col["nullable"],
                    ) for col in columns
                },
                {
                    column.name: (column.type.compile(dialect), column.nullable)
                    for column in table.c
                },
            )

            self.assertEqual(
                inspector.get_pk_constraint(table.name)["constrained_columns"],
                list(table.primary_key.columns.keys()),
            )
            foreign_key, = inspector.get_foreign_keys(table.name)
            self.assertEqual(foreign_key["constrained_columns"], ["portal_id"])
            self.assertEqual(foreign_key["referred_table"], "portals")
            self.assertEqual(foreign_key["referred_columns"], ["id"])

            index, = inspector.get_indexes(table.name)
            self.assertEqual(
                index["column_names"], ["portal_id", "user_id", "received_at"],
            )
            predicate = index["dialect_options"]["postgresql_where"]
            self.assertEqual(predicate.strip("()"), "closed_at IS NULL")

    async def test_selects_credentials_only_after_setting_the_installer(self):
        async with self.short_session() as db:
            self.assertIsNone(
                await portal_crud.get_installer_context(db, "legacy.example"),
            )
        async with self.short_session() as db, db.begin():
            await db.execute(
                update(Portal).where(Portal.id == self.legacy_portal_id)
                .values(installer_user_id=USER_ID),
            )
        async with self.short_session() as db:
            portal, credential = await portal_crud.get_installer_context(
                db, "legacy.example",
            )

        self.assertEqual(portal.id, self.legacy_portal_id)
        self.assertEqual(credential.portal_id, self.legacy_portal_id)
        self.assertEqual(credential.user_id, USER_ID)
        self.assertEqual(credential.access_token, "installer-access")
        self.assertEqual(credential.refresh_token, "installer-refresh")

    async def test_rejects_missing_or_ambiguous_installer(self):
        domain = "ambiguous.example"
        portal_id = await self._add_portal("matching", domain, USER_ID)
        await self._add_portal("missing-credentials", domain, USER_ID)
        no_installer_portal_id = await self._add_portal(
            "no-credentials", installer_user_id=USER_ID,
        )
        async with self.short_session() as db, db.begin():
            db.add_all([
                Credential(
                    portal_id=credential_portal_id,
                    user_id=user_id,
                    access_token="candidate-access",
                    refresh_token="candidate-refresh",
                )
                for credential_portal_id, user_id in [
                    (portal_id, USER_ID),
                    (no_installer_portal_id, OTHER_USER_ID),
                ]
            ])

        async with self.short_session() as db:
            for target in ("absent.example", "no-credentials.example", domain):
                with self.subTest(domain=target):
                    context = await portal_crud.get_installer_context(db, target)
                    self.assertIsNone(context)

    async def test_repeats_keep_original_expiry_at_60_seconds(self):
        portal_id = await self._add_portal("retry-member")
        attempts = await asyncio.gather(
            self._send_command(portal_id), self._send_command(portal_id),
        )
        created = [result for result in attempts if result is not None]
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0].task_id, 58)
        self.assertEqual(created[0].workflow_id, WORKFLOW_ID)
        self.assertEqual(created[0].received_at, RECEIVED_AT)
        for seconds, expected in ((30, [58]), (59, [58]), (60, []), (61, [])):
            with self.subTest(seconds=seconds):
                now = RECEIVED_AT + timedelta(seconds=seconds)
                if seconds in (30, 61):
                    self.assertIsNone(
                        await self._send_command(portal_id, received_at=now),
                    )
                self.assertEqual(
                    await self._open_task_ids(portal_id, now=now), expected,
                )

        async with self.short_session() as db:
            statement = select(BizprocTaskCommand).where(
                BizprocTaskCommand.portal_id == portal_id,
            )
            saved = (await db.scalars(statement)).one()
            self.assertEqual(saved.workflow_id, WORKFLOW_ID)
            self.assertEqual(saved.received_at, RECEIVED_AT)

    async def test_orders_open_commands_and_excludes_shown_ids(self):
        portal_id = await self._add_portal("order-member")
        later = RECEIVED_AT + timedelta(seconds=10)
        commands = [(60, RECEIVED_AT), (59, RECEIVED_AT), (58, later)]
        for task_id, received_at in commands:
            self.assertIsNotNone(await self._send_command(
                portal_id, task_id=task_id, received_at=received_at,
            ))

        async with self.short_session() as db:
            rows = await list_open_commands(
                db, portal_id=portal_id, user_id=USER_ID, now=later,
            )
        self.assertEqual(
            [(row.task_id, row.workflow_id, row.received_at) for row in rows],
            [
                (59, WORKFLOW_ID, RECEIVED_AT),
                (60, WORKFLOW_ID, RECEIVED_AT),
                (58, WORKFLOW_ID, later),
            ],
        )
        new_ids = await self._open_task_ids(
            portal_id, now=later, shown_task_ids=[60],
        )
        self.assertEqual(new_ids, [59, 58])

    async def test_close_affects_only_matching_portal_and_user(self):
        portal_id = await self._add_portal("close-member")
        other_portal_id = await self._add_portal("other-close-member")
        others = [(portal_id, OTHER_USER_ID), (other_portal_id, USER_ID)]
        closed_at = RECEIVED_AT + timedelta(seconds=20)

        async def close(target_portal: int, user_id: int, timestamp: datetime):
            async with self.short_session() as db:
                return await close_command(
                    db, portal_id=target_portal, user_id=user_id,
                    task_id=58, closed_at=timestamp,
                )

        self.assertIsNotNone(await self._send_command(portal_id))
        for recipient in others:
            with self.subTest(recipient=recipient):
                self.assertFalse(await close(*recipient, closed_at))
                self.assertEqual(await self._open_task_ids(*recipient), [])
                self.assertIsNotNone(await self._send_command(*recipient))

        self.assertTrue(await close(portal_id, USER_ID, closed_at))
        again = closed_at + timedelta(seconds=1)
        self.assertFalse(await close(portal_id, USER_ID, again))
        self.assertIsNone(await self._send_command(portal_id, received_at=again))
        self.assertEqual(await self._open_task_ids(portal_id), [])
        for recipient in others:
            self.assertEqual(await self._open_task_ids(*recipient), [58])

        async with self.short_session() as db:
            saved = await db.get(BizprocTaskCommand, (portal_id, USER_ID, 58))
            self.assertEqual(saved.closed_at, closed_at)
