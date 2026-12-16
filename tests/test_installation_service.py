import unittest
from contextlib import asynccontextmanager
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, call, patch

from fastapi.responses import HTMLResponse
from loguru import logger

from b24.client import Bitrix24Client, Bitrix24Error
from config import Config
from db.models import Portal
from helpers.sync_users import InstallUsers
from routers import installation as installation_router
from schemas.credential import CredentialCreate
from services.installation import InstallationService, InstallPayload, InstallResult


DOMAIN = "portal.example.test"
PUBLIC_URL = "https://app.example.test"
MEMBER = "synthetic-member"
ACCESS = "synthetic-access-token"
REFRESH = "synthetic-refresh-token"
RAW_ERROR = "<script>synthetic-external-error</script>"
PAYLOAD = InstallPayload(
    member_id=MEMBER,
    access_token=ACCESS,
    refresh_token=REFRESH,
    domain=DOMAIN,
)


class BitrixInstallationServiceTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.enterContext(patch.multiple(
            Config,
            BIZPROC_PORTAL_DOMAIN=DOMAIN,
            BIZPROC_PUBLIC_BASE_URL=f"{PUBLIC_URL}/",
        ))
        self.events = []
        self.session_open = False
        self.session = MagicMock()
        self.session.begin.side_effect = self._transaction
        self.enterContext(patch(
            "services.installation.short_session", side_effect=self._session,
        ))
        self.lookup = self.enterContext(patch(
            "services.installation.portal_crud.get_portal_by_member_id",
            return_value=None,
        ))
        self.create_portal = self.enterContext(patch(
            "services.installation.portal_crud.create_portal",
            side_effect=self._create_portal,
        ))
        self.save_credential = self.enterContext(patch(
            "services.installation.CredentialCRUD.save_credential",
            side_effect=self._save_credential,
        ))
        self.responses = {
            "user.current": {"result": {"ID": "123"}},
            "user.admin": {"result": True},
            "placement.get": {"result": []},
            "placement.bind": {"result": True},
        }
        self.client = AsyncMock()
        self.client.__aenter__.return_value = self.client
        self.client.call_method.side_effect = self._call_rest
        self.client_factory = self.enterContext(patch(
            "services.installation.Bitrix24Client", side_effect=self._client,
        ))
        self.users = self.enterContext(patch("services.installation.InstallUsers"))
        self.sync_result = True
        self.users.return_value.sync_users = AsyncMock(side_effect=self._sync_users)
        self.messages = []
        sink = logger.add(self.messages.append, format="{message}")
        self.addCleanup(logger.remove, sink)

    @asynccontextmanager
    async def _session(self):
        self.assertFalse(self.session_open)
        self.session_open = True
        try:
            yield self.session
        finally:
            self.session_open = False

    @asynccontextmanager
    async def _transaction(self):
        self.assertTrue(self.session_open)
        self.events.append("begin")
        try:
            yield
        except Exception:
            self.events.append("rollback")
            raise
        else:
            self.events.append("commit")

    async def _create_portal(self, session, portal_schema, *, commit=True):
        self.events.append("create_portal")
        return Portal(
            id=10,
            member_id=portal_schema.member_id,
            domain=portal_schema.domain,
        )

    async def _save_credential(
        self, session, credential, portal_id, *, commit=True,
    ):
        self.events.append("save_credential")

    def _client(self, credential, portal):
        self.assertFalse(self.session_open)
        self.oauth = credential
        return self.client

    async def _call_rest(self, method, params):
        self.assertFalse(self.session_open)
        self.assertIsNone(self.oauth.user_id)
        self.events.append(method)
        response = self.responses[method]
        if isinstance(response, Exception):
            raise response
        return response

    async def _sync_users(self):
        self.assertFalse(self.session_open)
        self.events.append("sync_users")
        return self.sync_result

    def assert_no_writes(self) -> None:
        self.session.begin.assert_not_called()
        self.create_portal.assert_not_awaited()
        self.save_credential.assert_not_awaited()
        self.users.assert_not_called()

    def assert_safe_error(self, result: InstallResult) -> None:
        self.assertFalse(result.success)
        self.assertTrue(result.error_message)
        for value in (RAW_ERROR, ACCESS, REFRESH, MEMBER, DOMAIN):
            self.assertNotIn(value, result.error_message)
            self.assertNotIn(value, "".join(self.messages))

    async def test_new_portal_is_created_only_after_registration_succeeds(self):
        result = await InstallationService().install(PAYLOAD)

        self.assertTrue(result.success)
        self.assertTrue(result.users_synced)
        self.assertEqual(
            self.events,
            [
                "user.current", "user.admin", "placement.get", "placement.bind",
                "begin", "create_portal", "save_credential", "commit", "sync_users",
            ],
        )
        self.assertEqual(
            self.client.call_method.await_args_list,
            [
                call("user.current", {}),
                call("user.admin", {}),
                call("placement.get", {}),
                call(
                    "placement.bind",
                    {
                        "PLACEMENT": "PAGE_BACKGROUND_WORKER",
                        "HANDLER": f"{PUBLIC_URL}/bizproc/worker",
                        "OPTIONS": {
                            "errorHandlerUrl": f"{PUBLIC_URL}/bizproc/worker/error",
                        },
                    },
                ),
            ],
        )
        self.create_portal.assert_awaited_once()
        self.assertFalse(self.create_portal.await_args.kwargs["commit"])
        self.save_credential.assert_awaited_once_with(
            self.session, self.oauth, 10, commit=False,
        )
        self.assertEqual(self.oauth.user_id, 123)
        self.assertEqual(self.users.call_args.args[1].installer_user_id, 123)

    async def test_new_portal_is_not_created_when_user_current_fails(self):
        self.responses["user.current"] = Bitrix24Error(RAW_ERROR)

        result = await InstallationService().install(PAYLOAD)

        self.assert_safe_error(result)
        self.assert_no_writes()
        self.client.call_method.assert_awaited_once_with("user.current", {})

    async def test_invalid_current_user_is_rejected_before_admin_check(self):
        for response in ({"error": RAW_ERROR}, {"result": {"ID": "0"}}):
            with self.subTest(response=response):
                self.client.call_method.reset_mock()
                self.responses["user.current"] = response
                result = await InstallationService().install(PAYLOAD)
                self.assert_safe_error(result)
                self.assert_no_writes()
                self.client.call_method.assert_awaited_once_with(
                    "user.current", {},
                )

    async def test_only_the_administrator_can_install(self):
        portal = Portal(
            id=42, member_id=MEMBER, domain=DOMAIN, installer_user_id=99,
        )
        self.lookup.return_value = portal
        for response in (
            {"result": False}, {"result": 1}, {"result": True, "error": RAW_ERROR},
        ):
            with self.subTest(response=response):
                self.client.call_method.reset_mock()
                self.responses["user.admin"] = response
                result = await InstallationService().install(PAYLOAD)
                self.assert_safe_error(result)
                self.assertIn("администратор", result.error_message)
                self.assert_no_writes()
                self.assertEqual(portal.installer_user_id, 99)
                self.assertEqual(self.client.call_method.await_args_list, [
                    call("user.current", {}), call("user.admin", {}),
                ])

    async def test_existing_portal_uses_domain_from_database(self):
        portal = Portal(id=42, member_id=MEMBER, domain=DOMAIN)
        self.lookup.return_value = portal
        payload = replace(PAYLOAD, domain="request.example.test")

        result = await InstallationService().install(payload)

        self.assertTrue(result.success)
        self.create_portal.assert_not_awaited()
        self.assertIs(self.client_factory.call_args.args[1], portal)
        self.save_credential.assert_awaited_once_with(
            self.session, self.oauth, portal.id, commit=False,
        )
        self.assertEqual(portal.installer_user_id, 123)

    async def test_new_domain_must_match_configuration_before_rest(self):
        result = await InstallationService().install(
            replace(PAYLOAD, domain="other.example.test"),
        )

        self.assert_safe_error(result)
        self.assert_no_writes()
        self.client_factory.assert_not_called()

    async def test_existing_portal_must_also_have_a_trusted_domain(self):
        self.lookup.return_value = Portal(
            id=42, member_id=MEMBER, domain="old.example.test",
        )

        result = await InstallationService().install(PAYLOAD)

        self.assert_safe_error(result)
        self.assert_no_writes()
        self.client_factory.assert_not_called()

    async def test_missing_or_invalid_configuration_stops_installation(self):
        invalid_settings = {
            "BIZPROC_PORTAL_DOMAIN": ("", "portal.example.test/rest"),
            "BIZPROC_PUBLIC_BASE_URL": (
                "", "http://app.example.test", "https://",
                "https://user:secret@app.example.test",
                "https://app.example.test?key=value",
                "https://app.example.test/#fragment",
            ),
        }
        for setting, values in invalid_settings.items():
            for value in values:
                with self.subTest(setting=setting, value=value):
                    with patch.object(Config, setting, value):
                        result = await InstallationService().install(PAYLOAD)
                    self.assert_safe_error(result)
                    self.assertIn(setting, result.error_message)
                    self.assert_no_writes()
                    self.client_factory.assert_not_called()

    async def test_installation_requires_nonempty_text_form_fields(self):
        for field, value in (
            ("member_id", None), ("refresh_token", ""),
            ("access_token", object()), ("domain", " "),
        ):
            with self.subTest(field=field, value=value):
                result = await InstallationService().install(
                    replace(PAYLOAD, **{field: value}),
                )
                self.assert_safe_error(result)
                self.assert_no_writes()
                self.lookup.assert_not_awaited()
                self.client_factory.assert_not_called()

    async def test_placement_refusal_keeps_existing_installer_and_tokens(self):
        portal = Portal(
            id=42, member_id=MEMBER, domain=DOMAIN, installer_user_id=99,
        )
        self.lookup.return_value = portal
        self.responses["placement.bind"] = {"error": RAW_ERROR}

        result = await InstallationService().install(PAYLOAD)

        self.assert_safe_error(result)
        self.assert_no_writes()
        self.assertEqual(portal.installer_user_id, 99)

    async def test_persists_oauth_pair_refreshed_during_registration(self):
        async def call_with_refresh(method, params):
            if method == "placement.get":
                self.oauth.access_token = "fresh-access"
                self.oauth.refresh_token = "fresh-refresh"
            return await self._call_rest(method, params)

        self.client.call_method.side_effect = call_with_refresh
        result = await InstallationService().install(PAYLOAD)

        self.assertTrue(result.success)
        saved = self.save_credential.await_args.args[1]
        self.assertEqual((saved.access_token, saved.refresh_token, saved.user_id), (
            "fresh-access", "fresh-refresh", 123,
        ))

    async def test_credential_failure_rolls_back_creation_and_skips_sync(self):
        self.save_credential.side_effect = RuntimeError(RAW_ERROR)

        result = await InstallationService().install(PAYLOAD)

        self.assert_safe_error(result)
        self.assertIn("create_portal", self.events)
        self.assertIn("rollback", self.events)
        self.assertNotIn("commit", self.events)
        self.users.assert_not_called()

    async def test_failed_sync_requires_retry_after_saving_installation(self):
        self.sync_result = False

        result = await InstallationService().install(PAYLOAD)

        self.assert_safe_error(result)
        self.assertIn("Повторите установку", result.error_message)
        self.assertEqual(self.events[-2:], ["commit", "sync_users"])


class UserSyncTest(unittest.IsolatedAsyncioTestCase):
    async def test_failed_second_page_prevents_synchronization(self):
        portal = Portal(id=42, member_id=MEMBER, domain=DOMAIN)
        credential = CredentialCreate(
            access_token=ACCESS, refresh_token=REFRESH, user_id=123,
        )
        client = Bitrix24Client(credential, portal)
        first_page = {"result": [{"ID": str(i)} for i in range(1, 51)]}
        context = MagicMock()
        context.__aenter__.return_value = client
        messages = []
        sink = logger.add(messages.append, format="{message}")
        self.addCleanup(logger.remove, sink)
        for error in ({"error": RAW_ERROR}, Bitrix24Error(RAW_ERROR)):
            with self.subTest(error=error):
                with (
                    patch.object(
                        client, "call_method", side_effect=[first_page, error],
                    ),
                    patch("helpers.sync_users.Bitrix24Client", return_value=context),
                    patch("helpers.sync_users.short_session") as storage,
                ):
                    result = await InstallUsers(credential, portal).sync_users()
                self.assertFalse(result)
                storage.assert_not_called()
        self.assertNotIn(RAW_ERROR, "".join(messages))


class InstallationRouteTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.service = self.enterContext(patch.object(
            installation_router.installation_service, "install",
            return_value=InstallResult(success=True),
        ))
        self.template = self.enterContext(patch.object(
            installation_router.templates, "TemplateResponse",
            return_value=HTMLResponse("BX24.installFinish()"),
        ))

    async def test_get_instructs_user_and_head_returns_ok(self):
        response = await installation_router.install(SimpleNamespace(method="GET"))
        self.assertEqual(response.status_code, 200)
        self.assertIn("Битрикс24", response.body.decode())
        self.assertNotIn(b"installFinish", response.body)

        response = await installation_router.install(SimpleNamespace(method="HEAD"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.body, b"")
        self.service.assert_not_awaited()
        self.template.assert_not_called()

    async def test_only_successful_post_returns_installation_template(self):
        for form in (
            {"member_id": MEMBER, "AUTH_ID": ACCESS, "REFRESH_ID": REFRESH},
            {
                "auth[member_id]": MEMBER,
                "auth[access_token]": ACCESS,
                "auth[refresh_token]": REFRESH,
            },
        ):
            with self.subTest(fields=list(form)):
                self.service.reset_mock()
                self.template.reset_mock()
                request = SimpleNamespace(
                    method="POST",
                    form=AsyncMock(return_value=form),
                    query_params={"DOMAIN": DOMAIN},
                )
                for success, status_code in ((False, 400), (True, 200)):
                    self.service.return_value = InstallResult(success=success)
                    response = await installation_router.install(request)
                    self.assertEqual(response.status_code, status_code)
                    self.assertEqual(b"installFinish" in response.body, success)
                    self.service.assert_awaited_with(PAYLOAD)
                self.template.assert_called_once()
                self.assertEqual(self.template.call_args.args[1], "install.html")


if __name__ == "__main__":
    unittest.main()
