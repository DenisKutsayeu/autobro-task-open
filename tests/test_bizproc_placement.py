import unittest
from unittest.mock import AsyncMock, call

from services.bitrix.worker_placement import (
    WorkerPlacementError,
    ensure_worker_placement,
)


BASE_URL = "https://app.example.test"
PLACEMENT = "PAGE_BACKGROUND_WORKER"
HANDLER = f"{BASE_URL}/bizproc/worker"
ERROR_HANDLER = f"{HANDLER}/error"
REGISTRATION = {
    "placement": PLACEMENT,
    "userId": 0,
    "handler": HANDLER,
    "options": {"errorHandlerUrl": ERROR_HANDLER, "maxTimeCount": 10},
}
BIND_PARAMS = {
    "PLACEMENT": PLACEMENT,
    "HANDLER": HANDLER,
    "OPTIONS": {"errorHandlerUrl": ERROR_HANDLER},
}


class WorkerPlacementTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.client = AsyncMock()

    async def test_binds_for_everyone_without_touching_other_placements(self):
        registrations = [
            {"placement": "CRM_DEAL_DETAIL_TAB"},
            {**REGISTRATION, "userId": 246, "handler": "https://other.test"},
        ]
        self.client.call_method.side_effect = [
            {"result": registrations},
            {"result": True},
        ]

        result = await ensure_worker_placement(self.client, BASE_URL)

        self.assertTrue(result.restored)
        self.assertIsNone(result.slow_load_count)
        self.assertEqual(
            self.client.call_method.await_args_list,
            [call("placement.get", {}), call("placement.bind", BIND_PARAMS)],
        )

    async def test_reinstall_uses_matching_registration(self):
        self.client.call_method.return_value = {"result": [REGISTRATION]}

        result = await ensure_worker_placement(
            self.client, BASE_URL, verify_after_bind=True,
        )

        self.assertFalse(result.restored)
        self.assertEqual(result.slow_load_count, 10)
        self.client.call_method.assert_awaited_once_with("placement.get", {})

    async def test_reports_only_valid_slow_load_count(self) -> None:
        for count, expected in (
            (None, None),
            (False, None),
            (-1, None),
            (0, 0),
        ):
            with self.subTest(count=count):
                self.client.call_method.reset_mock()
                registration = {
                    **REGISTRATION,
                    "options": {
                        "errorHandlerUrl": ERROR_HANDLER,
                        "maxTimeCount": count,
                    },
                }
                self.client.call_method.return_value = {
                    "result": [registration],
                }

                result = await ensure_worker_placement(self.client, BASE_URL)

                self.assertEqual(result.slow_load_count, expected)
                self.client.call_method.assert_awaited_once_with(
                    "placement.get", {},
                )

    async def test_conflicting_general_registration_requires_manual_update(self):
        for conflict in (
            {**REGISTRATION, "handler": "https://other.test"},
            {**REGISTRATION, "options": {"errorHandlerUrl": "https://other.test"}},
            {**REGISTRATION, "options": []},
        ):
            with self.subTest(conflict=conflict):
                self.client.call_method.reset_mock()
                self.client.call_method.return_value = {"result": [conflict]}
                with self.assertRaisesRegex(WorkerPlacementError, "Обновите"):
                    await ensure_worker_placement(self.client, BASE_URL)
                self.client.call_method.assert_awaited_once_with(
                    "placement.get", {},
                )

    async def test_invalid_get_response_never_attempts_bind(self):
        for response in (
            {"error": "synthetic-denial", "result": []},
            {"result": {}},
            {"result": [None]},
            {"result": [{"placement": None}]},
        ):
            with self.subTest(response=response):
                self.client.call_method.reset_mock()
                self.client.call_method.return_value = response
                with self.assertRaises(WorkerPlacementError) as raised:
                    await ensure_worker_placement(self.client, BASE_URL)
                self.assertNotIn("synthetic-denial", str(raised.exception))
                self.client.call_method.assert_awaited_once_with(
                    "placement.get", {},
                )

    async def test_bind_requires_boolean_true_and_no_error(self):
        for response in (
            {"result": False}, {"result": 1},
            {"error": "synthetic-denial", "result": True},
        ):
            with self.subTest(response=response):
                self.client.call_method.reset_mock()
                self.client.call_method.side_effect = [{"result": []}, response]
                with self.assertRaises(WorkerPlacementError) as raised:
                    await ensure_worker_placement(self.client, BASE_URL)
                self.assertNotIn("synthetic-denial", str(raised.exception))
                self.assertEqual(
                    self.client.call_method.await_args_list,
                    [call("placement.get", {}),
                     call("placement.bind", BIND_PARAMS)],
                )

    async def test_verifies_new_registration(self) -> None:
        self.client.call_method.side_effect = [
            {"result": []}, {"result": True}, {"result": [REGISTRATION]},
        ]

        result = await ensure_worker_placement(
            self.client, BASE_URL, verify_after_bind=True,
        )

        self.assertTrue(result.restored)
        self.assertEqual(result.slow_load_count, 10)
        self.assertEqual(self.client.call_method.await_args_list, [
            call("placement.get", {}),
            call("placement.bind", BIND_PARAMS),
            call("placement.get", {}),
        ])

    async def test_invalid_confirmation_fails_without_rebinding(self) -> None:
        for confirmation in (
            {"result": []},
            {"result": [{**REGISTRATION, "userId": 246}]},
            {"result": [{**REGISTRATION, "handler": "https://other.test"}]},
            {"result": [{
                **REGISTRATION,
                "options": {"errorHandlerUrl": "other"},
            }]},
            {"error": "synthetic-denial", "result": []},
        ):
            with self.subTest(confirmation=confirmation):
                self.client.call_method.reset_mock()
                self.client.call_method.side_effect = [
                    {"result": []}, {"result": True}, confirmation,
                ]

                with self.assertRaises(WorkerPlacementError) as raised:
                    await ensure_worker_placement(
                        self.client, BASE_URL, verify_after_bind=True,
                    )

                self.assertNotIn("synthetic-denial", str(raised.exception))
                self.assertEqual(self.client.call_method.await_args_list, [
                    call("placement.get", {}),
                    call("placement.bind", BIND_PARAMS),
                    call("placement.get", {}),
                ])
