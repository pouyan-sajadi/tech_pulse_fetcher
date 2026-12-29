import json
import os
import unittest
from unittest.mock import patch

import httpx
from openai import OpenAI

from src.llm_client import LLMClient


class ReasoningEffortTests(unittest.TestCase):
    def test_env_level_is_sent_and_empty_level_is_omitted(self):
        bodies = []

        def respond(request):
            bodies.append(json.loads(request.content))
            return httpx.Response(200, json={
                "id": "chatcmpl-test",
                "object": "chat.completion",
                "model": "test-model",
                "created": 0,
                "choices": [{"index": 0, "finish_reason": "stop",
                             "message": {"role": "assistant", "content": '{"ok": true}'}}],
            })

        env = {"LLM_API_KEY": "test-key", "LLM_BASE_URL": "https://example.invalid/v1",
               "LLM_MODEL": "test-model"}
        for value, expected in [(None, None), (" ", None), ("medium", "medium"), (" XHIGH ", "xhigh")]:
            with self.subTest(value=value):
                variables = env.copy()
                if value is not None:
                    variables["LLM_REASONING_EFFORT"] = value
                with patch.dict(os.environ, variables, clear=True):
                    client = LLMClient()
                    with OpenAI(
                        api_key=client.api_key,
                        base_url=client.base_url,
                        http_client=httpx.Client(transport=httpx.MockTransport(respond)),
                    ) as sdk:
                        with patch("src.llm_client.OpenAI", return_value=sdk):
                            self.assertEqual(client.chat_json("system", "user", timeout=60), {"ok": True})
                self.assertEqual(bodies[-1]["response_format"], {"type": "json_object"})
                if expected is None:
                    self.assertNotIn("reasoning_effort", bodies[-1])
                else:
                    self.assertEqual(bodies[-1]["reasoning_effort"], expected)
