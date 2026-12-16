import asyncio
import unittest
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock, call, patch
from urllib.parse import urlencode

from loguru import logger
from uvicorn import Config as UvicornConfig
from uvicorn.protocols.http.h11_impl import H11Protocol
from uvicorn.server import ServerState

from b24.client import Bitrix24Client, Bitrix24Error
from config import Config
from crud import bizproc_commands
from crud.portal import portal_crud
from db.models import Credential, Portal
from helpers import db_utils
from main import app
from services.bitrix import bizproc_tasks


PATH = "/api/bizproc/open"
SECRET = "synthetic-webhook-key"
DOMAIN = "portal.example.test"
WORKFLOW_ID = "6B1bd6896dcb66.11240982"
RECEIVED_AT = datetime(2026, 12, 16, 8, 0, tzinfo=UTC)
PULL_METHOD = "pull.application.event.add"
PULL_PARAMS = {
    "MODULE_ID": "application",
    "COMMAND": "bizproc_task_open",
    "USER_ID": "246",
    "PARAMS": {"task_id": 58},
}
VALID_QUERY = {"key": SECRET, "workflow_id": WORKFLOW_ID, "user_id": "246"}
TASK_PAGE = {"result": [{
    "ID": "58",
    "WORKFLOW_ID": WORKFLOW_ID,
    "USER_ID": "246",
    "STATUS": "0",
    "USER_STATUS": "0",
}], "total": 1}


class BizprocWebhookTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.enterContext(patch.multiple(
            Config,
            BIZPROC_WEBHOOK_SECRET=SECRET,
            BIZPROC_PORTAL_DOMAIN=DOMAIN,
        ))
        self.events: list[str] = []
        self.sessions: list[object] = []
        self.portal = Portal(id=1, domain=DOMAIN, installer_user_id=900)
        self.credential = Credential(
            user_id=900,
            portal_id=1,
            access_token="synthetic-access-token",
            refresh_token="synthetic-refresh-token",
        )
        self.short_session = self.enterContext(
            patch.object(db_utils, "short_session", side_effect=self._session),
        )
        self.get_installer = self.enterContext(patch.object(
            portal_crud, "get_installer_context",
            return_value=(self.portal, self.credential),
        ))
        self.create_command = self.enterContext(patch.object(
            bizproc_commands, "create_command", return_value=object(),
        ))
        self.rest = self.enterContext(patch.object(
            Bitrix24Client, "call_method", autospec=True,
        ))

    @asynccontextmanager
    async def _session(self) -> AsyncIterator[object]:
        db = object()
        self.sessions.append(db)
        self.events.append("db_open")
        try:
            yield db
        finally:
            self.events.append("db_close")

    async def _request(
        self,
        path: str,
        query: dict[str, str] | list[tuple[str, str]],
        *,
        method: str = "POST",
    ) -> bytes:
        """Проводит HTTP-запрос через протокол Uvicorn без открытия сокета."""
        server = ServerState()
        config = UvicornConfig(app, http="h11", ws="none", log_config=None)
        protocol = H11Protocol(config, server, {})
        transport = Mock(spec=asyncio.Transport)
        transport.get_extra_info.return_value = None
        chunks: list[bytes] = []

        def write(data: bytes) -> None:
            chunks.append(data)
            if data.startswith(b"HTTP/1.1 "):
                self.events.append(f"http_{data.split(b' ')[1].decode()}")

        transport.write.side_effect = write
        protocol.connection_made(transport)
        target = f"{path}?{urlencode(query)}" if query else path
        request = (
            f"{method} {target} HTTP/1.1\r\n"
            "Host: app.example.test\r\nConnection: close\r\n\r\n"
        )
        try:
            protocol.data_received(request.encode("ascii"))
            await asyncio.gather(*server.tasks)
        finally:
            protocol.connection_lost(None)
        return b"".join(chunks)

    def _capture_app_logs(self) -> list[str]:
        messages: list[str] = []
        sink = logger.add(messages.append, format="{message}")
        self.addCleanup(logger.remove, sink)
        return messages

    async def test_uvicorn_redacts_query_without_redirect(self) -> None:
        wrong_key = "synthetic-wrong-webhook-key"
        with self.assertLogs("uvicorn.access", level="INFO") as access:
            for path, key, status in (
                (PATH, wrong_key, 403),
                (PATH, SECRET, 422),
                (f"{PATH}/", SECRET, 422),
                (f"{PATH}//", SECRET, 422),
            ):
                with self.subTest(path=path, status=status):
                    response = await self._request(path, {"key": key})
                    self.assertEqual(int(response.split(b" ")[1]), status)
                    self.assertNotIn(b"location:", response.lower())
                    self.assertNotIn(key.encode(), response)
        self.assertEqual(len(access.output), 4)
        for line in access.output:
            self.assertIn(PATH, line)
            self.assertNotIn("?", line)
        self.short_session.assert_not_called()
        self.rest.assert_not_awaited()

    async def test_preserves_other_redirects_and_access_logs(self) -> None:
        with self.assertLogs("uvicorn.access", level="INFO") as access:
            response = await self._request(
                "/health/", {"probe": "check"}, method="GET",
            )

        self.assertEqual(int(response.split(b" ")[1]), 307)
        self.assertIn(b"/health?probe=check", response)
        self.assertIn("/health/?probe=check", access.output[0])

    async def test_validates_key_before_identifiers(self) -> None:
        for key in (None, "", "incorrect", "неверный-ключ"):
            with self.subTest(key_present=key is not None):
                query = {"user_id": "bad-recipient"}
                if key is not None:
                    query["key"] = key
                response = await self._request(PATH, query)
                self.assertEqual(int(response.split(b" ")[1]), 403)
                self.assertNotIn(b"bad-recipient", response)

        self.short_session.assert_not_called()
        self.rest.assert_not_awaited()

    async def test_rejects_bad_identifiers_without_echo(self) -> None:
        for field, value in (
            ("workflow_id", None),
            ("workflow_id", ""),
            ("workflow_id", " "),
            ("workflow_id", "0"),
            ("workflow_id", "{=Workflow:ID}"),
            ("user_id", None),
            ("user_id", ""),
            ("user_id", "0"),
            ("user_id", "user_0"),
            ("user_id", "{=Variable:Responsible}"),
            ("user_id", "246,247"),
            ("user_id", "[246,247]"),
        ):
            with self.subTest(field=field, value=value):
                query = {**VALID_QUERY, field: value}
                params = {
                    key: val for key, val in query.items() if val is not None
                }
                response = await self._request(PATH, params)
                self.assertEqual(int(response.split(b" ")[1]), 422)
                self.assertNotIn(b"location:", response.lower())
                self.assertNotIn(SECRET.encode(), response)
                if value and len(value) > 1:
                    self.assertNotIn(value.encode(), response)

        response = await self._request(
            PATH, [*VALID_QUERY.items(), ("user_id", "247")],
        )
        self.assertEqual(int(response.split(b" ")[1]), 422)
        self.short_session.assert_not_called()
        self.rest.assert_not_awaited()

    async def test_missing_settings_or_installer_prevent_search(self) -> None:
        for setting in ("BIZPROC_WEBHOOK_SECRET", "BIZPROC_PORTAL_DOMAIN"):
            with self.subTest(setting=setting), patch.object(
                Config, setting, "",
            ):
                response = await self._request(PATH, VALID_QUERY)
                self.assertEqual(int(response.split(b" ")[1]), 503)
        self.short_session.assert_not_called()

        self.get_installer.return_value = None
        response = await self._request(PATH, {
            **VALID_QUERY, "domain": "untrusted.example.test",
        })
        self.assertEqual(int(response.split(b" ")[1]), 503)
        self.get_installer.assert_awaited_once_with(self.sessions[0], DOMAIN)
        self.rest.assert_not_awaited()

    async def test_hides_database_error_in_response_and_logs(self) -> None:
        message = "private installation error details"
        self.get_installer.side_effect = RuntimeError(message)
        app_logs = self._capture_app_logs()
        with self.assertNoLogs("uvicorn.error", level="ERROR"):
            response = await self._request(PATH, VALID_QUERY)

        self.assertEqual(int(response.split(b" ")[1]), 503)
        self.assertNotIn(message.encode(), response)
        self.assertNotIn(SECRET.encode(), response)
        self.assertTrue(app_logs)
        self.assertNotIn(message, "".join(app_logs))
        self.rest.assert_not_awaited()

    async def test_accepts_then_commits_before_sending_once(self) -> None:
        loop = asyncio.get_running_loop()
        loop.set_debug(False)
        now = loop.time()
        wall_time = RECEIVED_AT
        pages = iter(({"result": [], "total": 0}, TASK_PAGE, TASK_PAGE))

        async def advance(seconds: float) -> None:
            nonlocal now, wall_time
            now += seconds
            wall_time += timedelta(seconds=seconds)

        async def get_installer(db, domain):
            self.events.append("installation")
            await advance(3)
            return self.portal, self.credential

        async def create_command(*args, **kwargs):
            self.events.append("command_committed")
            return object() if self.create_command.await_count == 1 else None

        async def rest(client, method, params):
            self.events.append(method)
            if method == "bizproc.task.list":
                return next(pages)
            return {"result": True}

        app_logs = self._capture_app_logs()
        self.get_installer.side_effect = get_installer
        self.create_command.side_effect = create_command
        self.rest.side_effect = rest
        with (
            patch.object(loop, "time", side_effect=lambda: now),
            patch.object(bizproc_tasks, "sleep", side_effect=advance) as sleep,
            patch("routers.bizproc.datetime") as clock,
        ):
            clock.now.side_effect = lambda _tz: wall_time
            response = await self._request(PATH, VALID_QUERY)
            self.assertEqual(int(response.split(b" ")[1]), 202)
            self.assertTrue(response.endswith(b"\r\n\r\n"))
            self.assertEqual(self.events, [
                "db_open", "installation", "db_close", "http_202",
                "bizproc.task.list", "bizproc.task.list", "db_open",
                "command_committed", "db_close", PULL_METHOD,
            ])
            self.create_command.assert_awaited_once_with(
                self.sessions[1], portal_id=1, user_id=246, task_id=58,
                workflow_id=WORKFLOW_ID, received_at=RECEIVED_AT,
            )

            response = await self._request(
                f"{PATH}/", {**VALID_QUERY, "user_id": "user_246"},
            )
            self.assertEqual(int(response.split(b" ")[1]), 202)

        sleep.assert_awaited_once_with(1)
        clock.now.assert_has_calls([call(UTC), call(UTC)])
        self.assertEqual(self.create_command.await_args.kwargs["user_id"], 246)
        requested_signals = []
        for request_args in self.rest.await_args_list:
            client, method, params = request_args.args
            self.assertIs(client._portal, self.portal)
            self.assertIs(client._credential, self.credential)
            if method == PULL_METHOD:
                requested_signals.append(params)
            else:
                self.assertEqual(params["FILTER"]["USER_ID"], 246)
                self.assertEqual(params["FILTER"]["WORKFLOW_ID"], WORKFLOW_ID)
        self.assertEqual(requested_signals, [PULL_PARAMS])
        self.assertEqual(app_logs, ["bizproc_pull_accepted\n"])

    async def test_lookup_budget_includes_installation_lookup(self) -> None:
        loop = asyncio.get_running_loop()
        loop.set_debug(False)
        now = loop.time()

        async def get_installer(db, domain):
            nonlocal now
            now += 15
            return self.portal, self.credential

        self.get_installer.side_effect = get_installer
        with patch.object(loop, "time", side_effect=lambda: now):
            response = await self._request(PATH, VALID_QUERY)

        self.assertEqual(int(response.split(b" ")[1]), 202)
        self.rest.assert_not_awaited()
        self.create_command.assert_not_awaited()

    async def test_database_write_error_prevents_signal(self) -> None:
        self.rest.return_value = TASK_PAGE
        self.create_command.side_effect = RuntimeError("private insert error")
        with self.assertNoLogs("uvicorn.error", level="ERROR"):
            response = await self._request(PATH, VALID_QUERY)

        self.assertEqual(int(response.split(b" ")[1]), 202)
        self.create_command.assert_awaited_once()
        self.rest.assert_awaited_once()
        self.assertEqual(self.rest.await_args.args[1], "bizproc.task.list")

    async def test_push_failure_keeps_command(self) -> None:
        app_logs = self._capture_app_logs()
        for reply in (
            Bitrix24Error("private REST details"),
            {"result": False, "error_description": "private REST details"},
        ):
            with self.subTest(reply_type=type(reply).__name__):
                self.rest.side_effect = [TASK_PAGE, reply]
                with self.assertNoLogs("uvicorn.error", level="ERROR"):
                    response = await self._request(PATH, VALID_QUERY)

                self.assertEqual(int(response.split(b" ")[1]), 202)
                self.assertEqual(
                    self.rest.await_args.args[1:], (PULL_METHOD, PULL_PARAMS),
                )
        self.assertEqual(self.create_command.await_count, 2)
        self.assertEqual(self.short_session.call_count, 4)
        self.assertEqual(app_logs, ["bizproc_pull_failed\n"] * 2)
