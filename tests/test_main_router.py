import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from fastapi.responses import HTMLResponse

from b24.client import Bitrix24Error
from routers.main import main


class _FakeRequest:
    def __init__(self, session: dict | None = None) -> None:
        self.session = session if session is not None else {}
        self.query_params = {}


class _FakeDbSession:
    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        return None


class MainStartRouteTest(unittest.IsolatedAsyncioTestCase):
    async def test_start_without_domain_uses_portal_from_database(self):
        request = _FakeRequest()
        portal = SimpleNamespace(
            id=10,
            member_id="member-1",
            domain="stored.example.test",
        )
        session_data = SimpleNamespace(
            portal_id=10,
            member_id="member-1",
            user_id=123,
            domain=portal.domain,
        )
        get_portal = AsyncMock(return_value=portal)
        bootstrap = AsyncMock(return_value=session_data)
        render_page = AsyncMock(return_value=HTMLResponse("ok"))

        with patch(
            "routers.main.short_session",
            return_value=_FakeDbSession(),
        ), patch(
            "routers.main.portal_crud.get_portal_by_member_id",
            new=get_portal,
        ), patch(
            "routers.main.bitrix_session_service.bootstrap_from_bitrix",
            new=bootstrap,
        ), patch(
            "routers.main.bitrix_session_service.store_request_session",
            return_value="mobile-session",
        ), patch(
            "routers.main.ensure_csrf_token",
            return_value="csrf-token",
        ), patch(
            "routers.main._render_main_page_response",
            new=render_page,
        ):
            response = await main(
                request,
                member_id="member-1",
                auth_id="access-token",
                refresh_id="refresh-token",
            )

        self.assertEqual(response.status_code, 200)
        bootstrap.assert_awaited_once()
        auth_payload, passed_portal = bootstrap.await_args.args
        self.assertIs(passed_portal, portal)
        self.assertEqual(passed_portal.domain, "stored.example.test")
        self.assertEqual(auth_payload.member_id, "member-1")
        self.assertEqual(auth_payload.access_token, "access-token")
        self.assertEqual(auth_payload.refresh_token, "refresh-token")

    async def test_bitrix_error_clears_session_and_redirects(self):
        request = _FakeRequest(
            session={"portal_id": 10, "member_id": "member-1"},
        )
        portal = SimpleNamespace(
            id=10,
            member_id="member-1",
            domain="stored.example.test",
        )

        with patch(
            "routers.main.short_session",
            return_value=_FakeDbSession(),
        ), patch(
            "routers.main.portal_crud.get_portal_by_member_id",
            new=AsyncMock(return_value=portal),
        ), patch(
            "routers.main.bitrix_session_service.bootstrap_from_bitrix",
            new=AsyncMock(side_effect=Bitrix24Error("invalid token")),
        ):
            response = await main(
                request,
                member_id="member-1",
                auth_id="access-token",
                refresh_id="refresh-token",
            )

        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/main/reauthorize")
        self.assertEqual(request.session, {})

    async def test_unexpected_bootstrap_error_is_not_caught(self):
        request = _FakeRequest(session={"existing": "value"})
        portal = SimpleNamespace(
            id=10,
            member_id="member-1",
            domain="stored.example.test",
        )

        with patch(
            "routers.main.short_session",
            return_value=_FakeDbSession(),
        ), patch(
            "routers.main.portal_crud.get_portal_by_member_id",
            new=AsyncMock(return_value=portal),
        ), patch(
            "routers.main.bitrix_session_service.bootstrap_from_bitrix",
            new=AsyncMock(side_effect=RuntimeError("unexpected failure")),
        ):
            with self.assertRaises(RuntimeError):
                await main(
                    request,
                    member_id="member-1",
                    auth_id="access-token",
                    refresh_id="refresh-token",
                )

        self.assertEqual(request.session, {"existing": "value"})


if __name__ == "__main__":
    unittest.main()
