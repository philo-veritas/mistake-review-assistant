from __future__ import annotations

import json
import os
import unittest
from unittest.mock import patch

import httpx

from providers.openai_provider import OpenAIAnalysisProvider
from providers.protocol import ProviderError, ProviderResponseError


class ImageGenerationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        credentials = patch.dict(os.environ, {"TUZI_API_KEY": "test-image-key", "VOLCENGINE_API_KEY": ""})
        credentials.start()
        self.addCleanup(credentials.stop)

    async def test_generation_accepts_b64_json_and_uses_image_model(self) -> None:
        requests: list[httpx.Request] = []

        def respond(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(200, json={"data": [{"b64_json": "aGVsbG8=", "revised_prompt": "clean"}]})

        with patch.dict(os.environ, {"OPENAI_IMAGE_MODEL": "gpt-image-2.5"}, clear=False):
            provider = OpenAIAnalysisProvider(api_key="test", transport=httpx.MockTransport(respond))
            result = await provider.generate_image("一张关于分数的课堂插图", quality="low")

        payload = json.loads(requests[0].content)
        self.assertEqual(requests[0].url.path, "/v1/images/generations")
        self.assertEqual(payload["model"], "gpt-image-2.5")
        self.assertEqual(payload["n"], 1)
        self.assertEqual(result["b64_json"], "aGVsbG8=")

    async def test_generation_accepts_hosted_url(self) -> None:
        def respond(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json={"data": [{"url": "https://cdn.example/image.png"}]})

        provider = OpenAIAnalysisProvider(api_key="test", transport=httpx.MockTransport(respond))
        result = await provider.generate_image("classroom illustration")
        self.assertEqual(result["url"], "https://cdn.example/image.png")

    async def test_generation_errors_are_normalized(self) -> None:
        with self.subTest("bad response"):
            provider = OpenAIAnalysisProvider(
                api_key="test",
                transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"data": []})),
            )
            with self.assertRaises(ProviderResponseError):
                await provider.generate_image("illustration")

        with self.subTest("http error"):
            provider = OpenAIAnalysisProvider(
                api_key="test",
                transport=httpx.MockTransport(lambda request: httpx.Response(500, text="oops")),
            )
            with self.assertRaises(ProviderError):
                await provider.generate_image("illustration")

        with self.subTest("empty prompt"):
            provider = OpenAIAnalysisProvider(api_key="test")
            with self.assertRaises(ProviderResponseError):
                await provider.generate_image(" ")


if __name__ == "__main__":
    unittest.main()
