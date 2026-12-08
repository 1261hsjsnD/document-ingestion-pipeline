from __future__ import annotations

import json
import unittest

import httpx

from knowledge_base.bailian import BailianBoundaryChunker
from knowledge_base.models import ChunkMethod, ChunkingConfig


class CharacterTools:
    def encode_tokens(self, text):
        return [ord(char) for char in text]

    def decode_tokens(self, tokens):
        return "".join(chr(token) for token in tokens)

    def encode_documents(self, texts):
        return [[1.0] for _ in texts]


class BailianBoundaryTests(unittest.TestCase):
    def test_reconstructs_only_original_sentences_and_keeps_tables_local(self) -> None:
        requests = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(json.loads(request.content))
            return httpx.Response(200, json={
                "choices": [{"message": {"content": '{"groups":[{"start":1,"end":2}]}'}}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 8, "total_tokens": 28},
            })

        chunker = BailianBoundaryChunker(
            api_key="test-secret", transport=httpx.MockTransport(handler)
        )
        text = "甲句。乙句。\n--- 表格 1 ---\n姓名\t分数\n张三\t90\n李四\t80"
        result = chunker.create_chunks(
            "doc", text,
            ChunkingConfig(method=ChunkMethod.LLM, chunk_size=80, overlap=0),
            CharacterTools(),
        )
        self.assertEqual(len(requests), 1)
        self.assertNotIn("张三", requests[0]["messages"][1]["content"])
        combined = "\n".join(item.text for item in result.chunks)
        self.assertIn("甲句。乙句。", combined)
        self.assertIn("张三\t90", combined)
        self.assertEqual(result.usage["total_tokens"], 28)

    def test_rejects_missing_or_overlapping_ranges(self) -> None:
        with self.assertRaisesRegex(ValueError, "遗漏|重叠|乱序"):
            BailianBoundaryChunker._parse_groups(
                '{"groups":[{"start":1,"end":1},{"start":1,"end":2}]}', 2
            )

    def test_public_status_never_returns_secret(self) -> None:
        chunker = BailianBoundaryChunker(api_key="do-not-leak")
        status = chunker.public_status()
        self.assertTrue(status["configured"])
        self.assertNotIn("do-not-leak", json.dumps(status))


if __name__ == "__main__":
    unittest.main()
