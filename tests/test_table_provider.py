"""表格视觉接口的输出契约和网络故障回归。"""

from __future__ import annotations

import asyncio
import json
from threading import Event
import unittest

import httpx
from pydantic import ValidationError

from structured_processing.bailian import BailianTableStructurer, StructureServiceError
from structured_processing.models import PageTablesPayload


IMAGE_DATA_URL = "data:image/png;base64,bW9jaw=="
USAGE = {"prompt_tokens": 100, "completion_tokens": 25, "total_tokens": 125}


def response_for(content: dict, *, finish_reason: str = "stop") -> httpx.Response:
    return httpx.Response(
        200,
        headers={"x-request-id": "example-vision-request"},
        json={
            "choices": [{
                "message": {"content": json.dumps(content)},
                "finish_reason": finish_reason,
            }],
            "usage": USAGE,
        },
    )


def client_for(handler) -> BailianTableStructurer:
    return BailianTableStructurer(
        api_key="placeholder", default_model="qwen3.7-plus",
        transport=httpx.MockTransport(handler),
    )


class TableProviderTests(unittest.TestCase):
    def test_visual_request_reads_dynamic_rows_from_image(self) -> None:
        page = {
            "outcome": "tables",
            "tables": [{
                "title": None,
                "headers": ["编号", "", "编号"],
                "rows": [["A-1", None, "X_1"], ["A-2", "原文", "X_2"]],
            }],
        }

        def handle(request: httpx.Request) -> httpx.Response:
            sent = json.loads(request.content)
            self.assertEqual(sent["response_format"], {"type": "json_object"})
            self.assertEqual(sent["messages"][1]["content"][1], {
                "type": "image_url", "image_url": {"url": IMAGE_DATA_URL},
            })
            self.assertNotIn("source_rows", sent["messages"][1]["content"][0]["text"])
            return response_for(page)

        result, usage = client_for(handle).extract_page_tables(IMAGE_DATA_URL)
        self.assertEqual(result.model_dump(), page)
        self.assertEqual(usage, USAGE)

    def test_indeterminate_outcomes_and_inconsistent_rows(self) -> None:
        for outcome in ("no_table", "unreadable"):
            payload = PageTablesPayload.model_validate({"outcome": outcome, "tables": []})
            self.assertEqual(payload.outcome, outcome)
        invalid = [
            {"outcome": "tables"},
            {"outcome": "tables", "tables": []},
            {"outcome": "tables", "tables": [{
                "title": None, "headers": ["列一", "列二"], "rows": [["只有一格"]],
            }]},
            {"outcome": "no_table", "tables": [{
                "title": None, "headers": ["列一"], "rows": [["一格"]],
            }]},
        ]
        for item in invalid:
            with self.subTest(item=item), self.assertRaises(ValidationError):
                PageTablesPayload.model_validate(item)

    def test_malformed_visual_response_preserves_usage_and_safe_error(self) -> None:
        client = client_for(lambda _: response_for({
            "outcome": "tables",
            "tables": [{"headers": ["私有表头"], "rows": [["私有单元格"]]}],
        }))
        with self.assertRaises(StructureServiceError) as caught:
            client.extract_page_tables(IMAGE_DATA_URL)
        self.assertEqual(caught.exception.code, "BAILIAN_INVALID_RESPONSE")
        self.assertEqual(caught.exception.request_id, "example-vision-request")
        self.assertEqual(caught.exception.usage, USAGE)
        self.assertIn("tables.0.title", caught.exception.safe_message)
        self.assertNotIn("私有", caught.exception.safe_message)

    def test_legacy_wrong_top_level_key_fails_with_usage(self) -> None:
        client = client_for(lambda _: response_for({"rows": []}))
        with self.assertRaises(StructureServiceError) as caught:
            client.structure_rows("表", [], [], [])
        self.assertEqual(caught.exception.code, "BAILIAN_INVALID_RESPONSE")
        self.assertIn("records", caught.exception.safe_message)
        self.assertEqual(caught.exception.usage, USAGE)

    def test_retries_explicit_rate_limit_once_with_budget(self) -> None:
        attempts = 0

        def handle(_: httpx.Request) -> httpx.Response:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                return httpx.Response(429, headers={"Retry-After": "0"})
            return response_for({"outcome": "no_table", "tables": []})

        result, usage = client_for(handle).extract_page_tables(IMAGE_DATA_URL)
        self.assertEqual(result.outcome, "no_table")
        self.assertEqual(usage, USAGE)
        self.assertEqual(attempts, 2)

    def test_wall_time_deadline_does_not_resubmit_an_ambiguous_send(self) -> None:
        attempts = 0
        finish_lookup = Event()
        lookup_wait_expired = Event()

        def lookup() -> None:
            if not finish_lookup.wait(1.0):
                lookup_wait_expired.set()

        async def handle(_: httpx.Request) -> httpx.Response:
            nonlocal attempts
            attempts += 1
            await asyncio.get_running_loop().run_in_executor(None, lookup)
            return response_for({"outcome": "no_table", "tables": []})

        try:
            with self.assertRaises(StructureServiceError) as caught:
                client_for(handle).extract_page_tables(IMAGE_DATA_URL, timeout_seconds=0.05)
        finally:
            finish_lookup.set()
        self.assertEqual(caught.exception.code, "BAILIAN_TIMEOUT")
        self.assertFalse(caught.exception.retryable)
        self.assertEqual(caught.exception.usage, {})
        self.assertEqual(attempts, 1)
        self.assertFalse(lookup_wait_expired.is_set())


if __name__ == "__main__":
    unittest.main()
