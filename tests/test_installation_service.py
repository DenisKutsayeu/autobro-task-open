import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from b24.client import Bitrix24Error
from services.installation import InstallPayload, InstallationService


class _FakeSessionContext:
    async def __aenter__(self):
        return SimpleNamespace()

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        return None


class _FakeBitrixClient:
    def __init__(self, credential, portal, events, error=None):
        self.portal = portal
        self._events = events
        self._error = error

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
        return None

    async def call_method(self, method, params):
        self._events.append("user.current")
        if self._error:
            raise self._error
        return {"result": {"ID": "123"}}


class _FakeInstallUsers:
    def __init__(self, credential, portal, events):
        self._events = events

    async def sync_users(self):
        self._events.append("sync_users")
        return True


class BitrixInstallationServiceTest(unittest.IsolatedAsyncioTestCase):
    def _patch_dependencies(
        self,
        events,
        existing_portal=None,
        user_current_error=None,
    ):
        session_factory = patch(
            "services.installation.short_session",
            new=lambda: _FakeSessionContext(),
        )
        portal_lookup = patch(
            "services.installation.portal_crud.get_portal_by_member_id",
            new=AsyncMock(return_value=existing_portal),
        )

        async def create_portal(session, portal_schema):
            events.append("create_portal")
            return SimpleNamespace(
                id=10,
                member_id=portal_schema.member_id,
                domain=portal_schema.domain,
            )

        portal_create = patch(
            "services.installation.portal_crud.create_portal",
            new=AsyncMock(side_effect=create_portal),
        )
        credential_save = patch(
            "services.installation.CredentialCRUD.save_credential",
            new=AsyncMock(),
        )

        def bitrix_client_factory(credential, portal):
            events.append(("client", portal))
            return _FakeBitrixClient(
                credential,
                portal,
                events,
                error=user_current_error,
            )

        bitrix_client = patch(
            "services.installation.Bitrix24Client",
            new=bitrix_client_factory,
        )

        def install_users_factory(credential, portal):
            return _FakeInstallUsers(credential, portal, events)

        install_users = patch(
            "services.installation.InstallUsers",
            new=install_users_factory,
        )

        return (
            session_factory,
            portal_lookup,
            portal_create,
            credential_save,
            bitrix_client,
            install_users,
        )

    async def test_new_portal_is_created_only_after_user_current_succeeds(self):
        events = []
        payload = InstallPayload(
            member_id="member-1",
            access_token="access-token",
            refresh_token="refresh-token",
            domain="new.example.test",
        )
        dependencies = self._patch_dependencies(events)

        with dependencies[0], dependencies[1], dependencies[2] as portal_create, \
                dependencies[3], dependencies[4], dependencies[5]:
            result = await InstallationService().install(payload)

        self.assertTrue(result.success)
        self.assertLess(events.index("user.current"), events.index("create_portal"))
        portal_create.assert_awaited_once()

    async def test_new_portal_is_not_created_when_user_current_fails(self):
        events = []
        payload = InstallPayload(
            member_id="member-1",
            access_token="access-token",
            refresh_token="refresh-token",
            domain="new.example.test",
        )
        dependencies = self._patch_dependencies(
            events,
            user_current_error=Bitrix24Error("invalid token"),
        )

        with dependencies[0], dependencies[1], dependencies[2] as portal_create, \
                dependencies[3], dependencies[4], dependencies[5]:
            result = await InstallationService().install(payload)

        self.assertFalse(result.success)
        portal_create.assert_not_awaited()

    async def test_existing_portal_uses_domain_from_database(self):
        events = []
        existing_portal = SimpleNamespace(
            id=42,
            member_id="member-1",
            domain="stored.example.test",
        )
        payload = InstallPayload(
            member_id="member-1",
            access_token="access-token",
            refresh_token="refresh-token",
            domain="request.example.test",
        )
        dependencies = self._patch_dependencies(
            events,
            existing_portal=existing_portal,
        )

        with dependencies[0], dependencies[1], dependencies[2] as portal_create, \
                dependencies[3], dependencies[4], dependencies[5]:
            result = await InstallationService().install(payload)

        self.assertTrue(result.success)
        portal_create.assert_not_awaited()
        client_portal = next(event[1] for event in events if isinstance(event, tuple))
        self.assertIs(client_portal, existing_portal)
        self.assertEqual(client_portal.domain, "stored.example.test")


if __name__ == "__main__":
    unittest.main()
