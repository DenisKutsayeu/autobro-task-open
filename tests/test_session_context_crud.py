import unittest
from types import SimpleNamespace

from crud.session_context import get_authorized_bitrix_session_context


class _FakeResult:
    def __init__(self, value):
        self._value = value

    def one_or_none(self):
        return self._value


class _FakeSession:
    def __init__(self, value):
        self._value = value
        self.statements = []

    async def execute(self, statement):
        self.statements.append(statement)
        return _FakeResult(self._value)


class SessionContextCrudTest(unittest.IsolatedAsyncioTestCase):
    async def test_loads_portal_and_credential_with_one_query(self):
        expected_context = (
            SimpleNamespace(id=3, member_id="member"),
            SimpleNamespace(portal_id=3, user_id=4),
        )
        session = _FakeSession(expected_context)

        result = await get_authorized_bitrix_session_context(
            session,
            portal_id=3,
            member_id="member",
            user_id=4,
        )

        self.assertIs(result, expected_context)
        self.assertEqual(len(session.statements), 1)
        query = str(session.statements[0])
        self.assertIn("JOIN bitrix_users", query)
        self.assertIn("JOIN credentials", query)
        self.assertIn("portals.member_id", query)


if __name__ == "__main__":
    unittest.main()
