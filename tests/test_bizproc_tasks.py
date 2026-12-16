import asyncio
import unittest
from unittest.mock import Mock, call, patch

from aiohttp import ClientError

from b24.client import Bitrix24Client, Bitrix24Error
from services.bitrix import bizproc_tasks


WORKFLOW_ID = "6b1bd6896dcb66.11240982"
OTHER_WORKFLOW_ID = "6b1bd6896dcb66.11240983"
USER_ID = 246
RECEIVED_MONOTONIC = 100.0
SELECT = ["ID", "WORKFLOW_ID", "USER_ID", "STATUS", "USER_STATUS"]


def _task(task_id: int | str = 58, **overrides: object) -> dict[str, object]:
    return {
        "ID": task_id,
        "WORKFLOW_ID": WORKFLOW_ID,
        "USER_ID": USER_ID,
        "STATUS": 0,
        "USER_STATUS": 0,
        **overrides,
    }


def _lookup_call(start: int = 0):
    return call(
        "bizproc.task.list",
        {
            "SELECT": SELECT,
            "FILTER": {
                "WORKFLOW_ID": WORKFLOW_ID,
                "USER_ID": USER_ID,
                "STATUS": 0,
                "USER_STATUS": 0,
            },
            "START": start,
        },
    )


class BizprocTasksTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        loop = asyncio.get_running_loop()
        # Подменённые часы увеличивают длительность шагов в отладчике цикла.
        loop.set_debug(False)
        self.now = RECEIVED_MONOTONIC
        self.enterContext(patch.object(loop, "time", new=lambda: self.now))
        self.sleep = self.enterContext(
            patch.object(bizproc_tasks, "sleep", side_effect=self._sleep)
        )
        self.logger = self.enterContext(patch.object(bizproc_tasks, "logger"))
        self.client = Mock(spec=Bitrix24Client)
        self.request = self.client.call_method

    async def _sleep(self, seconds: float) -> None:
        self.now += seconds

    async def _find(
        self, received_monotonic: float = RECEIVED_MONOTONIC
    ) -> int | None:
        return await bizproc_tasks.find_active_task(
            self.client,
            workflow_id=WORKFLOW_ID,
            user_id=USER_ID,
            received_monotonic=received_monotonic,
        )

    async def test_retries_empty_result_and_deduplicates_task(self) -> None:
        self.request.side_effect = [
            {"result": [], "total": 0},
            {
                "result": [
                    _task("58", USER_ID="246", STATUS="0", USER_STATUS="0"),
                    _task(),
                ],
                "total": 2,
            },
        ]

        self.assertEqual(await self._find(), 58)
        self.assertEqual(
            self.request.await_args_list, [_lookup_call(), _lookup_call()]
        )
        self.sleep.assert_awaited_once_with(1)

    async def test_validates_each_row_regardless_of_filters(self) -> None:
        missing_status = _task(65)
        del missing_status["USER_STATUS"]
        self.request.return_value = {
            "result": [
                _task(59, WORKFLOW_ID=OTHER_WORKFLOW_ID),
                _task(60, WORKFLOW_ID=f" {WORKFLOW_ID}"),
                _task(61, USER_ID="247"),
                _task(62, STATUS="1"),
                _task(63, USER_STATUS=1),
                _task(64, STATUS=False),
                missing_status,
                _task(66, USER_STATUS=False),
                _task("0"),
                _task(-1),
                _task(True),
                _task("67.5"),
                _task(),
            ],
        }

        self.assertEqual(await self._find(), 58)
        self.assertEqual(self.request.await_args_list, [_lookup_call()])
        self.sleep.assert_not_awaited()

    async def test_reads_next_page_by_unfiltered_row_count(self) -> None:
        self.request.side_effect = [
            {"result": [_task(59, STATUS=1)] * 50},
            {"result": [_task()]},
        ]

        self.assertEqual(await self._find(), 58)
        self.assertEqual(
            self.request.await_args_list, [_lookup_call(), _lookup_call(50)]
        )

    async def test_distinct_matches_on_two_pages_stop_search(self) -> None:
        self.request.side_effect = [
            {"result": [_task()] * 50, "total": 101},
            {"result": [_task(59)] * 50, "total": 101},
        ]

        self.assertIsNone(await self._find())
        self.logger.warning.assert_called_once_with("task_ambiguous")
        self.assertEqual(
            self.request.await_args_list, [_lookup_call(), _lookup_call(50)]
        )
        self.sleep.assert_not_awaited()

    async def test_failed_page_discards_preceding_match(self) -> None:
        bad_pages = (
            Bitrix24Error("sensitive response text"),
            ClientError("sensitive request context"),
            {"error": "ACCESS_DENIED", "result": []},
            {"total": 51},
            {"result": {}},
            {"result": [None]},
            {"result": [], "total": 51},
            {"result": [], "total": 0},
        )
        for bad_page in bad_pages:
            with self.subTest(page=bad_page):
                self.request.reset_mock()
                self.logger.reset_mock()
                self.request.side_effect = [
                    {"result": [_task()] * 50, "total": 51},
                    bad_page,
                ]

                self.assertIsNone(await self._find())
                self.logger.warning.assert_called_once_with(
                    "task_lookup_failed"
                )
                self.assertEqual(
                    self.request.await_args_list,
                    [_lookup_call(), _lookup_call(50)],
                )
        self.sleep.assert_not_awaited()

    async def test_empty_results_use_budget_remaining_from_post(self) -> None:
        self.now += 12.5
        self.request.return_value = {"result": [], "total": 0}

        self.assertIsNone(await self._find())
        self.assertEqual(self.request.await_args_list, [_lookup_call()] * 3)
        self.assertEqual(
            self.sleep.await_args_list, [call(1), call(1), call(0.5)]
        )
        self.assertEqual(self.now, RECEIVED_MONOTONIC + 15)
        self.logger.info.assert_called_once_with("task_not_found")

    async def test_deadline_cancels_rest_call_and_discards_partial_result(
        self,
    ) -> None:
        pending = asyncio.get_running_loop().create_future()

        async def respond(_method: str, params: dict):
            if params["START"] == 0:
                return {"result": [_task()] * 50, "total": 51}
            self.now += 15
            return await pending

        self.request.side_effect = respond

        self.assertIsNone(await self._find())
        self.assertTrue(pending.cancelled())
        self.logger.warning.assert_called_once_with("task_lookup_failed")
        self.assertEqual(
            self.request.await_args_list, [_lookup_call(), _lookup_call(50)]
        )
        self.sleep.assert_not_awaited()

    async def test_does_not_accept_match_returned_at_deadline(self) -> None:
        async def respond(_method: str, _params: dict):
            self.now += 15
            return {"result": [_task()], "total": 1}

        self.request.side_effect = respond

        self.assertIsNone(await self._find())
        self.logger.warning.assert_called_once_with("task_lookup_failed")
        self.request.assert_awaited_once()

    async def test_expired_budget_skips_rest_call(self) -> None:
        self.now += 15

        self.assertIsNone(await self._find())
        self.request.assert_not_awaited()
        self.sleep.assert_not_awaited()
        self.logger.warning.assert_called_once_with("task_lookup_failed")

    async def test_cancellation_propagates(self) -> None:
        self.request.side_effect = asyncio.CancelledError

        with self.assertRaises(asyncio.CancelledError):
            await self._find()

    async def test_verifies_exact_pairs_with_flat_id_filter(self) -> None:
        candidates = {
            (58, WORKFLOW_ID), (59, OTHER_WORKFLOW_ID), (60, WORKFLOW_ID)
        }
        self.request.side_effect = [
            {"result": [_task()] * 50, "total": 54},
            {
                "result": [
                    _task("59", WORKFLOW_ID=OTHER_WORKFLOW_ID),
                    _task(60, WORKFLOW_ID=OTHER_WORKFLOW_ID),
                    _task(61),
                    _task(60, USER_ID=USER_ID + 1),
                ],
                "total": 54,
            },
        ]

        verified = await bizproc_tasks.verify_active_tasks(
            self.client, user_id=USER_ID, candidates=candidates
        )

        self.assertEqual(
            verified, {(58, WORKFLOW_ID), (59, OTHER_WORKFLOW_ID)}
        )
        params = {
            "SELECT": SELECT,
            "FILTER": {
                "ID": [58, 59, 60],
                "USER_ID": USER_ID,
                "STATUS": 0,
                "USER_STATUS": 0,
            },
        }
        self.assertEqual(
            self.request.await_args_list,
            [
                call("bizproc.task.list", {**params, "START": start})
                for start in (0, 50)
            ],
        )
        self.sleep.assert_not_awaited()

    async def test_verification_does_not_call_rest_without_candidates(
        self,
    ) -> None:
        self.assertEqual(
            await bizproc_tasks.verify_active_tasks(
                self.client, user_id=USER_ID, candidates=set()
            ),
            set(),
        )
        self.request.assert_not_awaited()

    async def test_verification_does_not_retry_empty_result(self) -> None:
        self.request.return_value = {"result": [], "total": 0}

        self.assertEqual(
            await bizproc_tasks.verify_active_tasks(
                self.client, user_id=USER_ID, candidates={(58, WORKFLOW_ID)}
            ),
            set(),
        )
        self.request.assert_awaited_once()
        self.sleep.assert_not_awaited()

    async def test_verification_discards_matches_on_page_error(self) -> None:
        self.request.side_effect = [
            {"result": [_task()] * 50, "total": 51},
            ClientError("sensitive request context"),
        ]

        self.assertEqual(
            await bizproc_tasks.verify_active_tasks(
                self.client, user_id=USER_ID, candidates={(58, WORKFLOW_ID)}
            ),
            set(),
        )
        self.assertEqual(self.request.await_count, 2)
        self.sleep.assert_not_awaited()
        self.logger.warning.assert_called_once_with("task_lookup_failed")
