import unittest
from inspect import signature
from types import SimpleNamespace

from schemas.credential import CredentialCreate
from services.bitrix.session import BitrixAuthPayload, BitrixSessionService


class _FakeBitrixClient:
    def __init__(self, credential, portal):
        self.credential = credential
        self.portal = portal

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        return None

    async def call_method(self, method: str, params: dict):
        if method != "user.current":
            raise AssertionError(f"Unexpected method: {method}")
        return {
            "result": {
                "ID": "123",
                "NAME": "Ivan",
                "LAST_NAME": "Petrov",
            },
        }


class _FakeSessionFactory:
    def __init__(self):
        self.session = _FakeDatabaseSession()

    def __call__(self):
        return self

    async def __aenter__(self):
        return self.session

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        return None


class _FakeCredentialCRUD:
    def __init__(self):
        self.saved = []

    async def save_credential(
        self,
        session,
        credential,
        portal_id: int,
        commit: bool = True,
    ) -> None:
        self.saved.append((session, credential, portal_id, commit))


class _FakeUserCRUD:
    def __init__(self):
        self.saved = []

    async def create_or_update(
        self,
        session,
        user_schema,
        portal_id: int,
        commit: bool = True,
    ) -> None:
        self.saved.append((session, user_schema, portal_id, commit))


class _FakeDatabaseSession:
    def __init__(self):
        self.commit_calls = 0

    async def commit(self):
        self.commit_calls += 1


class BitrixSessionServiceTest(unittest.IsolatedAsyncioTestCase):
    async def test_bootstrap_from_bitrix_saves_credential_and_user(self):
        session_factory = _FakeSessionFactory()
        credential_crud = _FakeCredentialCRUD()
        user_crud = _FakeUserCRUD()
        service = BitrixSessionService(
            client_class=_FakeBitrixClient,
            credential_crud=credential_crud,
            user_crud=user_crud,
            session_factory=session_factory,
        )
        portal = SimpleNamespace(id=10, domain="example.bitrix24.ru")
        payload = BitrixAuthPayload(
            member_id="member-1",
            access_token="access-token",
            refresh_token="refresh-token",
        )

        session_data = await service.bootstrap_from_bitrix(payload, portal)

        self.assertEqual(session_data.portal_id, 10)
        self.assertEqual(session_data.member_id, "member-1")
        self.assertEqual(session_data.user_id, 123)
        self.assertEqual(session_data.domain, "example.bitrix24.ru")
        self.assertEqual(len(credential_crud.saved), 1)
        self.assertEqual(len(user_crud.saved), 1)
        self.assertEqual(credential_crud.saved[0][1].user_id, 123)
        self.assertEqual(user_crud.saved[0][1].name, "Ivan")
        self.assertFalse(credential_crud.saved[0][3])
        self.assertFalse(user_crud.saved[0][3])
        self.assertEqual(session_factory.session.commit_calls, 1)

    async def test_bootstrap_from_current_user_does_not_call_bitrix_again(self):
        session_factory = _FakeSessionFactory()
        credential_crud = _FakeCredentialCRUD()
        user_crud = _FakeUserCRUD()
        service = BitrixSessionService(
            credential_crud=credential_crud,
            user_crud=user_crud,
            session_factory=session_factory,
        )
        portal = SimpleNamespace(id=10, domain="example.bitrix24.ru")
        payload = BitrixAuthPayload(
            member_id="member-1",
            access_token="access-token",
            refresh_token="refresh-token",
        )

        bootstrap_from_current_user = getattr(
            service,
            "bootstrap_from_current_user",
            None,
        )

        self.assertIsNotNone(bootstrap_from_current_user)
        session_data = await bootstrap_from_current_user(
            payload,
            portal,
            {"ID": "123", "NAME": "Ivan", "LAST_NAME": "Petrov"},
        )

        self.assertEqual(session_data.user_id, 123)
        self.assertEqual(len(credential_crud.saved), 1)
        self.assertEqual(len(user_crud.saved), 1)

    async def test_bootstrap_from_current_user_saves_refreshed_credential(self):
        session_factory = _FakeSessionFactory()
        credential_crud = _FakeCredentialCRUD()
        user_crud = _FakeUserCRUD()
        service = BitrixSessionService(
            credential_crud=credential_crud,
            user_crud=user_crud,
            session_factory=session_factory,
        )
        payload = BitrixAuthPayload(
            member_id="member-1",
            access_token="expired-access-token",
            refresh_token="expired-refresh-token",
        )
        credential = CredentialCreate(
            access_token="refreshed-access-token",
            refresh_token="refreshed-refresh-token",
        )
        portal = SimpleNamespace(id=10, domain="example.bitrix24.ru")

        self.assertIn(
            "credential",
            signature(service.bootstrap_from_current_user).parameters,
        )
        await service.bootstrap_from_current_user(
            payload,
            portal,
            {"ID": "123", "NAME": "Ivan", "LAST_NAME": "Petrov"},
            credential=credential,
        )

        saved_credential = credential_crud.saved[0][1]
        self.assertEqual(saved_credential.access_token, "refreshed-access-token")
        self.assertEqual(saved_credential.refresh_token, "refreshed-refresh-token")
        self.assertEqual(saved_credential.user_id, 123)
