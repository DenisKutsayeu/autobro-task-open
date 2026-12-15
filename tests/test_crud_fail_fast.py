import unittest

from sqlalchemy.dialects import postgresql

from crud.credential import CredentialCRUD
from crud.user import user_crud
from schemas.credential import CredentialCreate
from schemas.users import BitrixUserCreate


class _FailingExecuteDb:
    def __init__(self):
        self.rollback_called = False

    async def execute(self, statement):
        raise RuntimeError("db execute failed")

    async def rollback(self):
        self.rollback_called = True


class _ScalarResult:
    def scalar_one_or_none(self):
        return None

    def scalars(self):
        return self

    def first(self):
        return None


class _FailingCommitDb:
    def __init__(self):
        self.rollback_called = False

    async def execute(self, statement):
        return _ScalarResult()

    async def commit(self):
        raise RuntimeError("db flush failed")

    async def rollback(self):
        self.rollback_called = True


class _RecordingDb:
    def __init__(self):
        self.statements = []
        self.commit_calls = 0

    async def execute(self, statement):
        self.statements.append(statement)

    async def commit(self):
        self.commit_calls += 1


class CrudFailFastTest(unittest.IsolatedAsyncioTestCase):
    async def test_save_credential_reraises_db_errors_after_rollback(self):
        db = _FailingExecuteDb()
        credential = CredentialCreate(
            access_token="access-token",
            refresh_token="refresh-token",
            user_id=123,
        )

        with self.assertRaises(RuntimeError):
            await CredentialCRUD.save_credential(db, credential, portal_id=10)

        self.assertTrue(db.rollback_called)

    async def test_create_or_update_user_reraises_db_errors_after_rollback(self):
        db = _FailingCommitDb()
        user_schema = BitrixUserCreate(
            id=123,
            name="Ivan",
            last_name="Petrov",
        )

        with self.assertRaises(RuntimeError):
            await user_crud.create_or_update(db, user_schema, portal_id=10)

        self.assertTrue(db.rollback_called)

    async def test_save_credential_uses_postgresql_upsert(self):
        db = _RecordingDb()
        credential = CredentialCreate(
            access_token="access-token",
            refresh_token="refresh-token",
            user_id=123,
        )

        await CredentialCRUD.save_credential(db, credential, portal_id=10)

        statement_sql = str(
            db.statements[0].compile(dialect=postgresql.dialect()),
        )
        self.assertIn(
            "ON CONFLICT ON CONSTRAINT uq_credentials_portal_user DO UPDATE",
            statement_sql,
        )
        self.assertEqual(db.commit_calls, 1)

    async def test_create_or_update_user_uses_postgresql_upsert(self):
        db = _RecordingDb()
        user_schema = BitrixUserCreate(
            id=123,
            name="Ivan",
            last_name="Petrov",
        )

        await user_crud.create_or_update(db, user_schema, portal_id=10)

        statement_sql = str(
            db.statements[0].compile(dialect=postgresql.dialect()),
        )
        self.assertIn("ON CONFLICT (portal_id, id) DO UPDATE", statement_sql)
        self.assertEqual(db.commit_calls, 1)
