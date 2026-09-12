from __future__ import annotations

import json
import os
import unittest
from unittest.mock import patch

import httpx

from providers.openai_provider import OpenAIAnalysisProvider
from providers.protocol import ProviderConfigurationError


class DeepSeekConfigurationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        environment = patch.dict(os.environ, {
            "AI_PROVIDER": "deepseek", "DEEPSEEK_API_KEY": "official-test-key",
            "TUZI_API_KEY": "tuzi-test-key", "OPENAI_ANALYSIS_MODEL": "old-tuzi-alias",
            "OPENAI_CHAT_URL": "https://old-tuzi.example/chat/completions",
        }, clear=True)
        environment.start()
        self.addCleanup(environment.stop)
        dotenv = patch("providers.openai_provider.load_dotenv")
        dotenv.start()
        self.addCleanup(dotenv.stop)

    async def test_analysis_and_image_credentials_are_routed_independently(self) -> None:
        requests = []

        def respond(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            if request.url.path.endswith("/images/generations"):
                return httpx.Response(200, json={"data": [{"url": "https://example.com/test.png"}]})
            return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}]})

        provider = OpenAIAnalysisProvider(transport=httpx.MockTransport(respond))
        await provider._request_json([], purpose="test analysis")
        await provider.generate_image("test illustration")
        analysis, illustration = requests
        self.assertEqual(str(analysis.url), "https://api.deepseek.com/chat/completions")
        self.assertEqual(analysis.headers["authorization"], "Bearer official-test-key")
        self.assertEqual(json.loads(analysis.content)["model"], "deepseek-flash")
        self.assertEqual(str(illustration.url), "https://api.tu-zi.com/v1/images/generations")
        self.assertEqual(illustration.headers["authorization"], "Bearer tuzi-test-key")
        self.assertEqual(json.loads(illustration.content)["model"], "gpt-image-2.5")

    async def test_missing_official_key_never_falls_back_to_tuzi_key(self) -> None:
        os.environ.pop("DEEPSEEK_API_KEY")
        provider = OpenAIAnalysisProvider()
        with self.assertLogs("mistake_review", level="INFO"), self.assertRaises(ProviderConfigurationError):
            await provider._request_json([], purpose="test analysis")

    async def test_missing_image_key_never_falls_back_to_official_key(self) -> None:
        os.environ.pop("TUZI_API_KEY")
        provider = OpenAIAnalysisProvider(api_key="explicit-official-key")
        with self.assertRaises(ProviderConfigurationError):
            await provider.generate_image("test illustration")

    def test_tuzi_configuration_remains_available(self) -> None:
        os.environ["AI_PROVIDER"] = "openai"
        provider = OpenAIAnalysisProvider()
        self.assertEqual(provider.api_key, "tuzi-test-key")
        self.assertEqual(provider.model, "old-tuzi-alias")
        self.assertEqual(provider.endpoint, "https://old-tuzi.example/chat/completions")
