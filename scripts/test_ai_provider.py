import json
import os
import unittest
from unittest.mock import patch

import httpx

from ai_provider import (
    AIProvider,
    OllamaProvider,
    create_ai_provider,
)


_REAL_ASYNC_CLIENT = httpx.AsyncClient


class AIProviderTests(unittest.IsolatedAsyncioTestCase):
    def test_provider_interface_is_abstract(self):
        with self.assertRaises(TypeError):
            AIProvider()

    def test_factory_creates_default_ollama_provider(self):
        with patch.dict(os.environ, {}, clear=True):
            provider = create_ai_provider()

        self.assertIsInstance(provider, OllamaProvider)
        self.assertEqual(provider.model, "llama3.2")
        self.assertEqual(provider.base_url, "http://localhost:11434")
        self.assertEqual(provider.num_ctx, 4096)

    def test_factory_uses_environment_configuration(self):
        env = {
            "AI_PROVIDER": "ollama",
            "OLLAMA_MODEL": "test-model",
            "OLLAMA_BASE_URL": "http://127.0.0.1:1234/",
            "OLLAMA_NUM_CTX": "2048",
        }

        with patch.dict(os.environ, env, clear=True):
            provider = create_ai_provider()

        self.assertEqual(provider.model, "test-model")
        self.assertEqual(provider.base_url, "http://127.0.0.1:1234")
        self.assertEqual(provider.num_ctx, 2048)

    def test_factory_rejects_unsupported_provider(self):
        with patch.dict(
            os.environ,
            {"AI_PROVIDER": "unsupported"},
            clear=True,
        ):
            with self.assertRaisesRegex(ValueError, "Unsupported AI provider"):
                create_ai_provider()

    async def test_generate_sends_correct_payload(self):
        captured = {}

        def handler(request):
            captured["url"] = str(request.url)
            captured["payload"] = json.loads(request.content)
            return httpx.Response(
                200,
                json={"response": "  Generated response  "},
            )

        provider = OllamaProvider(
            model="test-model",
            base_url="http://localhost:11434",
            num_ctx=2048,
        )

        def client_factory(*, timeout):
            return _REAL_ASYNC_CLIENT(
                timeout=timeout,
                transport=httpx.MockTransport(handler),
            )

        with patch(
            "ai_provider.httpx.AsyncClient",
            side_effect=client_factory,
        ):
            result = await provider.generate(
                "Test prompt",
                system="Test system",
                options={"temperature": 0.0},
            )

        self.assertEqual(result, "Generated response")
        self.assertEqual(
            captured["url"],
            "http://localhost:11434/api/generate",
        )
        self.assertEqual(captured["payload"]["model"], "test-model")
        self.assertEqual(captured["payload"]["prompt"], "Test prompt")
        self.assertEqual(captured["payload"]["system"], "Test system")
        self.assertFalse(captured["payload"]["stream"])
        self.assertEqual(
            captured["payload"]["options"],
            {"num_ctx": 2048, "temperature": 0.0},
        )

    async def test_is_ready_returns_true_for_successful_server(self):
        def handler(request):
            return httpx.Response(200, text="Ollama is running")

        provider = OllamaProvider("test-model", "http://localhost:11434")

        def client_factory(*, timeout):
            return _REAL_ASYNC_CLIENT(
                timeout=timeout,
                transport=httpx.MockTransport(handler),
            )

        with patch(
            "ai_provider.httpx.AsyncClient",
            side_effect=client_factory,
        ):
            self.assertTrue(await provider.is_ready())

    async def test_is_ready_returns_false_for_unavailable_server(self):
        def handler(request):
            return httpx.Response(503)

        provider = OllamaProvider("test-model", "http://localhost:11434")

        def client_factory(*, timeout):
            return _REAL_ASYNC_CLIENT(
                timeout=timeout,
                transport=httpx.MockTransport(handler),
            )

        with patch(
            "ai_provider.httpx.AsyncClient",
            side_effect=client_factory,
        ):
            self.assertFalse(await provider.is_ready())


if __name__ == "__main__":
    unittest.main(verbosity=2)
