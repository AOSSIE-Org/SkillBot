"""Shared AI provider interface and Ollama implementation."""

import os
from abc import ABC, abstractmethod

import httpx


class AIProvider(ABC):
    """Interface implemented by supported AI providers."""

    @abstractmethod
    async def generate(
        self,
        prompt: str,
        system: str = "",
        options: dict | None = None,
        timeout: float = 120.0,
    ) -> str:
        """Generate text from a prompt."""

    @abstractmethod
    async def is_ready(self) -> bool:
        """Check whether the provider is reachable."""


class OllamaProvider(AIProvider):
    """AI provider backed by an Ollama server."""

    def __init__(
        self,
        model: str,
        base_url: str,
        num_ctx: int = 4096,
    ):
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.num_ctx = num_ctx

    async def generate(
        self,
        prompt: str,
        system: str = "",
        options: dict | None = None,
        timeout: float = 120.0,
    ) -> str:
        """Send an asynchronous generation request to Ollama."""
        request_options = {"num_ctx": self.num_ctx}
        if options:
            request_options.update(options)

        payload = {
            "model": self.model,
            "prompt": prompt,
            "system": system,
            "stream": False,
            "options": request_options,
        }

        async with httpx.AsyncClient(timeout=timeout) as client:
            response = await client.post(
                f"{self.base_url}/api/generate",
                json=payload,
            )
            response.raise_for_status()
            return response.json().get("response", "").strip()

    async def is_ready(self) -> bool:
        """Return whether the Ollama server responds successfully."""
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                response = await client.get(f"{self.base_url}/")
                return response.status_code == 200
        except httpx.RequestError:
            return False


def create_ai_provider() -> AIProvider:
    """Create the configured AI provider."""
    provider_name = os.getenv("AI_PROVIDER", "ollama").strip().lower()

    if provider_name == "ollama":
        return OllamaProvider(
            model=os.getenv("OLLAMA_MODEL", "llama3.2"),
            base_url=os.getenv(
                "OLLAMA_BASE_URL",
                "http://localhost:11434",
            ),
            num_ctx=int(os.getenv("OLLAMA_NUM_CTX", "4096")),
        )

    raise ValueError(
        f"Unsupported AI provider: {provider_name!r}. "
        "Currently supported: ollama."
    )
