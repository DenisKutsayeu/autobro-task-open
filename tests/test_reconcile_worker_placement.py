import asyncio
import unittest
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, call, patch

from loguru import logger

from b24.client import Bitrix24APIError
from config import Config
from services.bitrix import reconcile_worker_placement as command


DOMAIN = "portal.example.test"
PUBLIC_URL = "https://app.example.test"
HANDLER = f"{PUBLIC_URL}/bizproc/worker"
REGISTRATION = {
    "placement": "PAGE_BACKGROUND_WORKER",
    "userId": 0,
    "handler": HANDLER,
    "options": {"errorHandlerUrl": f"{HANDLER}/error", "maxTimeCount": 5},
}


class ReconcileWorkerPlacementTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.enterContext(patch.multiple(
            Config,
            BIZPROC_PORTAL_DOMAIN=DOMAIN,
            BIZPROC_PUBLIC_BASE_URL=f"{PUBLIC_URL}/",
        ))
        self.db = object()
        self.portal = object()
        self.credential = object()
        self.session_open = False
        self.enterContext(patch.object(
            command, "short_session", side_effect=self._session,
        ))
        self.get_installer = self.enterContext(patch.object(
            command.portal_crud, "get_installer_context",
            return_value=(self.portal, self.credential),
        ))
        self.client = AsyncMock()
        self.client.__aenter__.return_value = self.client
        self.client_factory = self.enterContext(patch.object(
            command, "Bitrix24Client", side_effect=self._client,
        ))
        self.messages: list[str] = []
        sink = logger.add(self.messages.append, format="{level} {message}")
        self.addCleanup(logger.remove, sink)

    @asynccontextmanager
    async def _session(self):
        self.session_open = True
        try:
            yield self.db
        finally:
            self.session_open = False

    def _client(self, credential, portal):
        self.assertFalse(self.session_open)
        return self.client

    async def test_existing_worker_uses_one_read_and_warns_at_threshold(self):
        self.client.call_method.return_value = {"result": [REGISTRATION]}

        self.assertEqual(await command.reconcile_worker_placement(), 0)
        self.get_installer.assert_awaited_once_with(self.db, DOMAIN)
        self.client_factory.assert_called_once_with(
            self.credential, self.portal,
        )
        self.client.call_method.assert_awaited_once_with("placement.get", {})
        self.assertIn("WARNING Регистрация", self.messages[-1])
        self.assertIn("maxTimeCount=5", self.messages[-1])

    async def test_missing_worker_is_bound_and_confirmed(self):
        self.client.call_method.side_effect = [
            {"result": []},
            {"result": True},
            {"result": [REGISTRATION]},
        ]

        self.assertEqual(await command.reconcile_worker_placement(), 0)
        self.assertEqual(self.client.call_method.await_args_list, [
            call("placement.get", {}),
            call("placement.bind", {
                "PLACEMENT": "PAGE_BACKGROUND_WORKER",
                "HANDLER": HANDLER,
                "OPTIONS": {"errorHandlerUrl": f"{HANDLER}/error"},
            }),
            call("placement.get", {}),
        ])
        self.assertIn("восстановлена", self.messages[-1])

    async def test_missing_installation_does_not_call_rest(self):
        self.get_installer.return_value = None

        self.assertEqual(await command.reconcile_worker_placement(), 1)
        self.client_factory.assert_not_called()
        self.assertIn("установке приложения", self.messages[-1])

    async def test_timeout_covers_database_lookup(self):
        async def delayed_lookup(*_args):
            await asyncio.sleep(0)

        self.get_installer.side_effect = delayed_lookup
        with patch.object(command, "_TIMEOUT_SECONDS", 0):
            self.assertEqual(await command.reconcile_worker_placement(), 1)

        self.assertFalse(self.session_open)
        self.client_factory.assert_not_called()
        self.assertIn("Таймаут проверки регистрации", self.messages[-1])

    async def test_rest_error_returns_failure_without_logging_response(self):
        sensitive_data = "https://app.example.test?auth=synthetic-secret"
        self.client.call_method.side_effect = Bitrix24APIError(
            "placement.get", "ACCESS_DENIED", sensitive_data,
        )

        self.assertEqual(await command.reconcile_worker_placement(), 1)
        self.client.call_method.assert_awaited_once_with("placement.get", {})
        self.assertIn("Bitrix24APIError", self.messages[-1])
        self.assertNotIn(sensitive_data, "".join(self.messages))
