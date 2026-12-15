import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

from routers.dependencies import require_bitrix_session_context


class _FakeRequest:
    def __init__(
        self,
        session: dict | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.session = session or {}
        self.headers = headers or {}
        self.query_params = {}
        self.cookies = {}
        self.method = "GET"


class _FakeDbSession:
    def __init__(self) -> None:
        self.entered = False
        self.closed = False

    async def __aenter__(self):
        self.entered = True
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        self.closed = True


class BitrixSessionDependencyTest(unittest.IsolatedAsyncioTestCase):
    async def test_rejects_request_without_session_before_database_query(self):
        request = _FakeRequest()

        with self.assertRaises(HTTPException) as context:
            await require_bitrix_session_context(request)

        self.assertEqual(context.exception.status_code, 401)
        self.assertEqual(context.exception.detail, "Не авторизовано")

    async def test_rejects_invalid_mobile_session(self):
        request = _FakeRequest(headers={"X-Mobile-Session": "invalid"})

        with patch(
            "routers.dependencies.decode_mobile_session_token",
            return_value=None,
        ):
            with self.assertRaises(HTTPException) as context:
                await require_bitrix_session_context(request)

        self.assertEqual(context.exception.status_code, 401)
        self.assertEqual(request.session, {})

    async def test_rejects_mobile_session_for_another_portal(self):
        request = _FakeRequest(
            session={"portal_id": 3, "member_id": "member", "user_id": 4},
            headers={"X-Mobile-Session": "valid-but-foreign"},
        )

        with patch(
            "routers.dependencies.decode_mobile_session_token",
            return_value={
                "portal_id": 7,
                "member_id": "other-member",
                "user_id": 9,
                "csrf_token": "csrf",
            },
        ):
            with self.assertRaises(HTTPException) as context:
                await require_bitrix_session_context(request)

        self.assertEqual(context.exception.status_code, 403)

    async def test_rejects_session_without_matching_portal_user_and_credential(self):
        request = _FakeRequest(
            session={"portal_id": 3, "member_id": "member", "user_id": 4},
        )
        db_session = _FakeDbSession()

        with patch("routers.dependencies.short_session", return_value=db_session), patch(
            "routers.dependencies.get_authorized_bitrix_session_context",
            new=AsyncMock(return_value=None),
        ):
            with self.assertRaises(HTTPException) as context:
                await require_bitrix_session_context(request)

        self.assertEqual(context.exception.status_code, 401)
        self.assertEqual(request.session, {})
        self.assertTrue(db_session.closed)

    async def test_returns_context_after_single_authorized_database_lookup(self):
        request = _FakeRequest(
            session={"portal_id": 3, "member_id": "member", "user_id": 4},
        )
        db_session = _FakeDbSession()
        portal = SimpleNamespace(id=3, member_id="member")
        credential = SimpleNamespace(portal_id=3, user_id=4)
        get_context = AsyncMock(return_value=(portal, credential))

        with patch("routers.dependencies.short_session", return_value=db_session), patch(
            "routers.dependencies.get_authorized_bitrix_session_context",
            new=get_context,
        ):
            context = await require_bitrix_session_context(request)

        self.assertIs(context.portal, portal)
        self.assertIs(context.credential, credential)
        self.assertEqual(
            context.session_data,
            {"portal_id": 3, "member_id": "member", "user_id": 4},
        )
        get_context.assert_awaited_once_with(
            db_session,
            portal_id=3,
            member_id="member",
            user_id=4,
        )
        self.assertTrue(db_session.closed)

    async def test_requires_csrf_token_for_update_request(self):
        request = _FakeRequest(
            session={
                "portal_id": 3,
                "member_id": "member",
                "user_id": 4,
                "csrf_token": "csrf",
            },
        )
        request.method = "POST"
        db_session = _FakeDbSession()

        with patch("routers.dependencies.short_session", return_value=db_session), patch(
            "routers.dependencies.get_authorized_bitrix_session_context",
            new=AsyncMock(
                return_value=(
                    SimpleNamespace(id=3, member_id="member"),
                    SimpleNamespace(portal_id=3, user_id=4),
                ),
            ),
        ):
            with self.assertRaises(HTTPException) as context:
                await require_bitrix_session_context(request)

        self.assertEqual(context.exception.status_code, 403)
        self.assertEqual(context.exception.detail, "CSRF token недействителен")


if __name__ == "__main__":
    unittest.main()
