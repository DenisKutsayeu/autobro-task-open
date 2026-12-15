import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from b24.client import Bitrix24Client
from schemas.credential import CredentialCreate


class _FakeJsonResponse:
    def __init__(self, status: int, payload: dict):
        self.status = status
        self._payload = payload

    async def json(self):
        return self._payload


class _FakePostContext:
    def __init__(self, response: _FakeJsonResponse):
        self._response = response

    async def __aenter__(self):
        return self._response

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        return None


class _FakeSession:
    def __init__(self, responses: list[_FakeJsonResponse]):
        self._responses = responses

    def post(self, api_url: str, json: dict):
        if not self._responses:
            raise AssertionError("Unexpected extra HTTP request")
        return _FakePostContext(self._responses.pop(0))


class _FakeDbSessionContext:
    async def __aenter__(self):
        return object()

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        return None


class BitrixClientTokenRefreshTest(unittest.IsolatedAsyncioTestCase):
    async def test_refresh_during_user_current_does_not_save_credential_without_user_id(self):
        credential = CredentialCreate(
            access_token="expired-access",
            refresh_token="refresh-token",
        )
        portal = SimpleNamespace(id=10, domain="example.bitrix24.ru", member_id="member-1")
        client = Bitrix24Client(credential, portal)
        client._session = _FakeSession(
            [
                _FakeJsonResponse(401, {"error": "expired_token"}),
                _FakeJsonResponse(200, {"result": {"ID": "123"}}),
            ],
        )
        client._rate_limit = AsyncMock()
        refreshed = CredentialCreate(
            access_token="fresh-access",
            refresh_token="fresh-refresh",
        )

        with patch("b24.client.refresh_bitrix_token", new=AsyncMock(return_value=refreshed)), patch(
            "b24.client.short_session",
            return_value=_FakeDbSessionContext(),
        ), patch(
            "b24.client.CredentialCRUD.save_credential",
            new=AsyncMock(),
        ) as save_credential:
            response = await client.call_method("user.current", {})

        self.assertEqual(response, {"result": {"ID": "123"}})
        save_credential.assert_not_awaited()

    async def test_refresh_after_user_known_saves_credential(self):
        credential = CredentialCreate(
            access_token="expired-access",
            refresh_token="refresh-token",
            user_id=123,
        )
        portal = SimpleNamespace(id=10, domain="example.bitrix24.ru", member_id="member-1")
        client = Bitrix24Client(credential, portal)
        client._session = _FakeSession(
            [
                _FakeJsonResponse(401, {"error": "expired_token"}),
                _FakeJsonResponse(200, {"result": True}),
            ],
        )
        client._rate_limit = AsyncMock()
        refreshed = CredentialCreate(
            access_token="fresh-access",
            refresh_token="fresh-refresh",
            user_id=123,
        )

        with patch("b24.client.refresh_bitrix_token", new=AsyncMock(return_value=refreshed)), patch(
            "b24.client.short_session",
            return_value=_FakeDbSessionContext(),
        ), patch(
            "b24.client.CredentialCRUD.save_credential",
            new=AsyncMock(),
        ) as save_credential:
            response = await client.call_method("crm.item.get", {})

        self.assertEqual(response, {"result": True})
        save_credential.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
