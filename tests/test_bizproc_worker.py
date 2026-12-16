import json
import unittest
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from unittest.mock import DEFAULT, AsyncMock, patch

from loguru import logger
from starlette.types import Message, Scope

from b24.client import Bitrix24Client
from config import Config
from crud import bizproc_commands
from crud.portal import portal_crud
from db.models import Credential, Portal
from helpers import db_utils
from helpers.mobile_session import create_mobile_session_token
from main import app


WORKER = "/bizproc/worker"
SESSION = "/api/bizproc/session"
COMMANDS = "/api/bizproc/commands"
DOMAIN = "portal.example.test"
MEMBER = "member-1"
ACCESS_TOKEN = "synthetic-user-access-token"
SESSION_BODY = {"member_id": MEMBER, "access_token": ACCESS_TOKEN}
NO_SHOWN_TASKS = {"shown_task_ids": []}
WORKFLOW_ID = "6b1bd6896dcb66.11240982"
RECEIVED_AT = datetime(2026, 12, 16, 8, 0, tzinfo=UTC)
TASK = {
    "ID": "58",
    "WORKFLOW_ID": WORKFLOW_ID,
    "USER_ID": "246",
    "STATUS": "0",
    "USER_STATUS": "0",
}


async def post(
    path: str,
    payload: dict | bytes = b"",
    *,
    token: str | None = None,
    content_type: bytes = b"application/json",
) -> tuple[int, dict[bytes, bytes], bytes]:
    """Отправляет запрос приложению напрямую через ASGI."""
    body = json.dumps(payload).encode() if isinstance(payload, dict) else payload
    headers = [(b"content-type", content_type), (b"accept", b"text/html")]
    if token is not None:
        headers.append((b"authorization", f"Bearer {token}".encode()))
    scope: Scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "scheme": "https",
        "method": "POST",
        "path": path,
        "query_string": b"",
        "headers": headers,
    }
    messages: list[Message] = []

    async def receive() -> Message:
        return {"type": "http.request", "body": body}

    async def send(message: Message) -> None:
        messages.append(message)

    await app(scope, receive, send)
    start, *chunks = messages
    return start["status"], dict(start["headers"]), b"".join(
        chunk["body"] for chunk in chunks if chunk["type"] == "http.response.body"
    )


class BizprocWorkerTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.enterContext(patch.multiple(
            Config, BIZPROC_PORTAL_DOMAIN=DOMAIN, SECRET_KEY="synthetic-signing-key",
        ))
        self.portal = Portal(id=1, member_id=MEMBER, domain=DOMAIN)
        self.installer = Credential(
            user_id=900,
            portal_id=1,
            access_token="synthetic-installer-token",
            refresh_token="synthetic-installer-refresh",
        )
        self.live_sessions: set[object] = set()
        self.rows = {(1, 246, 58): (WORKFLOW_ID, RECEIVED_AT)}
        self.now = RECEIVED_AT + timedelta(seconds=20)
        clock = self.enterContext(patch("services.bizproc.datetime"))
        clock.now.side_effect = lambda _zone: self.now
        self.short_session = self.enterContext(patch.object(
            db_utils, "short_session", side_effect=self._session,
        ))
        self.get_portal = self.enterContext(patch.object(
            portal_crud, "get_portal_by_member_id", return_value=self.portal,
        ))
        self.get_installer = self.enterContext(patch.object(
            portal_crud, "get_installer_context",
            return_value=(self.portal, self.installer),
        ))
        self.list_commands = self.enterContext(patch.object(
            bizproc_commands, "list_open_commands", side_effect=self._list_commands,
        ))
        self.close_command = self.enterContext(patch.object(
            bizproc_commands, "close_command", side_effect=self._close_command,
        ))
        self.http_session = self.enterContext(patch("b24.client.aiohttp.ClientSession"))
        transport = self.http_session.return_value
        transport.close = AsyncMock()
        self.rest = transport.post
        self.rest.side_effect = self._assert_no_open_db_session
        self.rest_response = self.rest.return_value.__aenter__.return_value
        self.rest_response.status = 200
        self.rest_response.json = AsyncMock(return_value={"result": {"ID": "246"}})
        self.enterContext(patch.object(Bitrix24Client, "_rate_limit"))
        self.refresh = self.enterContext(patch("b24.client.refresh_bitrix_token"))
        self.save_credential = self.enterContext(patch(
            "b24.client.CredentialCRUD.save_credential",
        ))

    @asynccontextmanager
    async def _session(self) -> AsyncIterator[object]:
        db = object()
        self.live_sessions.add(db)
        try:
            yield db
        finally:
            self.live_sessions.remove(db)

    def _assert_no_open_db_session(self, *_args, **_kwargs):
        self.assertFalse(self.live_sessions)
        return DEFAULT

    async def _list_commands(self, db, *, portal_id, user_id, now, shown_task_ids=()):
        self.assertIn(db, self.live_sessions)
        cutoff = now - bizproc_commands.COMMAND_TTL
        return sorted(
            (
                (task_id, workflow_id, received_at)
                for (portal, user, task_id), (workflow_id, received_at)
                in self.rows.items()
                if (portal, user) == (portal_id, user_id)
                and task_id not in shown_task_ids and received_at > cutoff
            ),
            key=lambda row: (row[2], row[0]),
        )

    async def _close_command(self, db, *, portal_id, user_id, task_id, closed_at):
        self.assertIn(db, self.live_sessions)
        return self.rows.pop((portal_id, user_id, task_id), None) is not None

    async def _session_token(self) -> str:
        status, _, body = await post(SESSION, SESSION_BODY)
        self.assertEqual(status, 200)
        self.rest.reset_mock()
        return json.loads(body)["session_token"]

    def _capture_logs(self) -> list[str]:
        messages: list[str] = []
        sink = logger.add(messages.append, format="{message}")
        self.addCleanup(logger.remove, sink)
        return messages

    async def test_worker_returns_plain_html_without_io(self) -> None:
        secret = b"synthetic-placement-token"
        status, headers, body = await post(
            WORKER, b"AUTH_ID=" + secret,
            content_type=b"application/x-www-form-urlencoded",
        )
        self.assertEqual(status, 200)
        self.assertIn(b"text/html", headers[b"content-type"])
        self.assertIn(b"<!doctype html>", body.lower())
        self.assertNotIn(secret, body)
        self.assertNotIn(b"mobile-bridge.js", body)
        self.short_session.assert_not_called()
        self.http_session.assert_not_called()

    async def test_worker_error_records_only_the_disconnect_code(self) -> None:
        code = "ERROR_PLACEMENT_LOADING_OVERTIME"
        messages = self._capture_logs()
        for payload, content_type in (
            ({"error": code, "details": ACCESS_TOKEN}, b"application/json"),
            (f"ERROR={code}&details={ACCESS_TOKEN}".encode(),
             b"application/x-www-form-urlencoded"),
            ({"error": ACCESS_TOKEN}, b"application/json"),
            (b'{"error":"' + ACCESS_TOKEN.encode(), b"application/json"),
        ):
            with self.subTest(content_type=content_type, payload_type=type(payload)):
                status, _, body = await post(
                    f"{WORKER}/error", payload, content_type=content_type,
                )
                self.assertEqual((status, body), (204, b""))
        self.assertEqual([message.strip() for message in messages], [code, code])
        self.short_session.assert_not_called()
        self.http_session.assert_not_called()

    async def test_session_uses_current_user_and_does_not_set_cookie(self) -> None:
        status, headers, body = await post(SESSION, SESSION_BODY)
        self.assertEqual(status, 200)
        self.assertEqual(headers[b"cache-control"], b"no-store")
        self.assertNotIn(b"set-cookie", headers)
        self.assertNotIn(ACCESS_TOKEN.encode(), body)
        data = json.loads(body)
        self.assertEqual(set(data), {"user_id", "session_token"})
        self.assertEqual(data["user_id"], 246)
        self.get_portal.assert_awaited_once()
        self.assertEqual(self.get_portal.await_args.args[1], MEMBER)
        self.get_installer.assert_not_awaited()
        self.rest.assert_called_once_with(
            f"https://{DOMAIN}/rest/user.current.json", json={"auth": ACCESS_TOKEN},
        )
        self.save_credential.assert_not_awaited()

    async def test_session_rejects_unknown_and_foreign_portals(self) -> None:
        for portal in (None, Portal(id=2, domain="foreign.example.test")):
            with self.subTest(portal=portal):
                self.get_portal.return_value = portal
                status, headers, body = await post(SESSION, SESSION_BODY)
                self.assertEqual(status, 401)
                self.assertNotIn(b"location", headers)
                self.assertNotIn(ACCESS_TOKEN.encode(), body)
        self.http_session.assert_not_called()

    async def test_bad_json_and_extra_identity_fields_do_not_expose_access(self) -> None:
        for payload in (
            {"access_token": ACCESS_TOKEN},
            {**SESSION_BODY, "access_token": [ACCESS_TOKEN]},
            {**SESSION_BODY, "user_id": 900},
            {**SESSION_BODY, "domain": "foreign.example.test"},
            {**SESSION_BODY, "portal_id": 2},
            b'{"access_token":"' + ACCESS_TOKEN.encode(),
        ):
            with self.subTest(payload_type=type(payload)):
                status, headers, body = await post(SESSION, payload)
                self.assertEqual(status, 422)
                self.assertEqual(headers[b"cache-control"], b"no-store")
                self.assertNotIn(ACCESS_TOKEN.encode(), body)
        self.short_session.assert_not_called()
        self.http_session.assert_not_called()

    async def test_session_does_not_refresh_expired_or_invalid_oauth(self) -> None:
        messages = self._capture_logs()
        self.rest_response.status = 401
        for error in ("expired_token", "invalid_token"):
            with self.subTest(error=error):
                self.rest_response.json.return_value = {
                    "error": error,
                    "error_description": ACCESS_TOKEN,
                }
                status, headers, body = await post(SESSION, SESSION_BODY)
                self.assertEqual(status, 401)
                self.assertNotIn(b"location", headers)
                self.assertNotIn(ACCESS_TOKEN.encode(), body)
        self.assertEqual(self.rest.call_count, 2)
        self.refresh.assert_not_awaited()
        self.save_credential.assert_not_awaited()
        self.assertNotIn(ACCESS_TOKEN, "".join(messages))

    async def test_commands_require_valid_current_bearer(self) -> None:
        with patch("itsdangerous.timed.TimestampSigner.get_timestamp") as timestamp:
            timestamp.return_value = 1_000_000
            valid_token = await self._session_token()
            mobile_token = create_mobile_session_token(
                portal_id=1, user_id=246, member_id=MEMBER, csrf_token="synthetic",
            )
            timestamp.return_value += 3 * 60 * 60 - 1
            status, _, body = await post(
                COMMANDS, {"shown_task_ids": [58]}, token=valid_token,
            )
            self.assertEqual((status, json.loads(body)), (200, []))
            timestamp.return_value += 2
            self.short_session.reset_mock()
            for token in (None, "forged-token", valid_token + "a", mobile_token, valid_token):
                for path in (COMMANDS, f"{COMMANDS}/58/close"):
                    with self.subTest(path=path, has_token=token is not None):
                        status, headers, _ = await post(path, NO_SHOWN_TASKS, token=token)
                        self.assertEqual(status, 401)
                        self.assertNotIn(b"location", headers)
        self.short_session.assert_not_called()
        self.rest.assert_not_called()

    async def test_empty_signing_key_refuses_issuance_and_use(self) -> None:
        token = await self._session_token()
        self.short_session.reset_mock()
        with patch.object(Config, "SECRET_KEY", ""):
            status, _, _ = await post(SESSION, SESSION_BODY)
            self.assertEqual(status, 401)
            status, _, _ = await post(COMMANDS, NO_SHOWN_TASKS, token=token)
            self.assertEqual(status, 401)
            status, _, _ = await post(f"{COMMANDS}/58/close", token=token)
            self.assertEqual(status, 401)
        self.short_session.assert_not_called()
        self.rest.assert_not_called()

    async def test_commands_respect_per_tab_shown_ids_and_shared_close(self) -> None:
        token = await self._session_token()
        self.rest_response.json.return_value = {"result": [TASK], "total": 1}
        shown = {"shown_task_ids": [58]}
        status, _, body = await post(COMMANDS, shown, token=token)
        self.assertEqual((status, json.loads(body)), (200, []))
        self.rest.assert_not_called()
        self.get_installer.assert_not_awaited()

        status, headers, body = await post(COMMANDS, NO_SHOWN_TASKS, token=token)
        self.assertEqual(status, 200)
        self.assertEqual(headers[b"cache-control"], b"no-store")
        self.assertEqual(json.loads(body), [{"task_id": 58, "remaining_ms": 40_000}])
        self.rest.assert_called_once()
        url = self.rest.call_args.args[0]
        params = self.rest.call_args.kwargs["json"]
        self.assertEqual(url, f"https://{DOMAIN}/rest/bizproc.task.list.json")
        self.assertEqual(params["auth"], self.installer.access_token)
        self.assertEqual(params["FILTER"]["ID"], [58])
        self.assertEqual(params["FILTER"]["USER_ID"], 246)

        for _ in range(2):
            status, headers, body = await post(f"{COMMANDS}/58/close", token=token)
            self.assertEqual((status, body), (204, b""))
            self.assertEqual(headers[b"cache-control"], b"no-store")
        for payload in (shown, NO_SHOWN_TASKS):
            status, _, body = await post(COMMANDS, payload, token=token)
            self.assertEqual((status, json.loads(body)), (200, []))
        self.rest.assert_called_once()

    async def test_command_identity_is_bound_to_the_bearer(self) -> None:
        self.rest_response.json.return_value = {"result": {"ID": "247"}}
        token = await self._session_token()
        for payload, expected in (
            (NO_SHOWN_TASKS, 200),
            ({**NO_SHOWN_TASKS, "user_id": 246, "portal_id": 1}, 422),
        ):
            status, _, body = await post(COMMANDS, payload, token=token)
            self.assertEqual(status, expected)
            if status == 200:
                self.assertEqual(json.loads(body), [])
        status, _, body = await post(
            f"{COMMANDS}/58/close", {"user_id": 246}, token=token,
        )
        self.assertEqual((status, body), (204, b""))
        self.assertEqual(self.list_commands.await_args.kwargs["user_id"], 247)
        self.assertEqual(self.close_command.await_args.kwargs["user_id"], 247)
        self.assertEqual(self.close_command.await_args.kwargs["portal_id"], 1)
        self.assertIn((1, 246, 58), self.rows)
        self.rest.assert_not_called()

    async def test_rejects_task_ids_outside_the_database_integer_range(self) -> None:
        token = await self._session_token()
        self.short_session.reset_mock()
        for task_id in (0, -1, 2**31):
            with self.subTest(task_id=task_id):
                status, _, _ = await post(
                    COMMANDS, {"shown_task_ids": [task_id]}, token=token,
                )
                self.assertEqual(status, 422)
                status, _, _ = await post(f"{COMMANDS}/{task_id}/close", token=token)
                self.assertEqual(status, 422)
        self.short_session.assert_not_called()

    async def test_final_query_excludes_commands_closed_or_expired_during_rest(self) -> None:
        token = await self._session_token()
        self.rows[(1, 246, 59)] = (WORKFLOW_ID, RECEIVED_AT)
        self.rows[(1, 246, 60)] = (WORKFLOW_ID, RECEIVED_AT + timedelta(seconds=10))

        async def verify_page():
            self.assertEqual(self.rest.call_args.kwargs["json"]["FILTER"]["ID"], [58, 59, 60])
            status, _, _ = await post(f"{COMMANDS}/60/close", token=token)
            self.assertEqual(status, 204)
            self.now = RECEIVED_AT + timedelta(seconds=60)
            return {"result": [TASK, {**TASK, "ID": "59"}, {**TASK, "ID": "60"}]}

        self.rest_response.json.side_effect = verify_page
        status, _, body = await post(COMMANDS, NO_SHOWN_TASKS, token=token)
        self.assertEqual((status, json.loads(body)), (200, []))
        self.assertEqual(self.list_commands.await_count, 2)
        self.assertIsNot(
            self.list_commands.await_args_list[0].args[0],
            self.list_commands.await_args_list[1].args[0],
        )

    async def test_final_query_only_returns_confirmed_pairs_in_database_order(self) -> None:
        token = await self._session_token()
        self.rows[(1, 246, 57)] = (WORKFLOW_ID, RECEIVED_AT)
        self.rows[(1, 246, 55)] = (WORKFLOW_ID, RECEIVED_AT + timedelta(seconds=1))
        self.rows[(1, 246, 59)] = (WORKFLOW_ID, RECEIVED_AT)

        async def verify_page():
            self.now += timedelta(seconds=5)
            self.rows[(1, 246, 59)] = ("different-workflow", RECEIVED_AT)
            self.rows[(1, 246, 60)] = (WORKFLOW_ID, self.now)
            return {"result": [{**TASK, "ID": str(i)} for i in (59, 55, 58, 60, 57)]}

        self.rest_response.json.side_effect = verify_page
        status, _, body = await post(COMMANDS, NO_SHOWN_TASKS, token=token)
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body), [
            {"task_id": 57, "remaining_ms": 35_000},
            {"task_id": 58, "remaining_ms": 35_000},
            {"task_id": 55, "remaining_ms": 36_000},
        ])

    async def test_commands_are_hidden_if_rest_cannot_verify(self) -> None:
        token = await self._session_token()
        self.rest_response.status = 403
        self.rest_response.json.return_value = {"error": "ACCESS_DENIED"}
        status, _, body = await post(COMMANDS, NO_SHOWN_TASKS, token=token)
        self.assertEqual((status, json.loads(body)), (200, []))
        self.assertIn((1, 246, 58), self.rows)
        self.rest.assert_called_once()

    async def test_commands_do_not_use_another_portal_installer(self) -> None:
        token = await self._session_token()
        other_portal = Portal(id=2, domain=DOMAIN)
        self.get_installer.return_value = (other_portal, self.installer)
        status, _, body = await post(COMMANDS, NO_SHOWN_TASKS, token=token)
        self.assertEqual((status, json.loads(body)), (200, []))
        self.rest.assert_not_called()


if __name__ == "__main__":
    unittest.main()
