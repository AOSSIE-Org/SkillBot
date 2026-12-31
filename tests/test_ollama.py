"""Tests for Ollama startup handling when Ollama is not installed."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from app.ai import Ollama
from app.docs import FriendlyError
from app.service import Service


class OllamaStartTests(unittest.TestCase):
    """Tests for starting Ollama."""

    def test_start_raises_friendly_error_when_not_installed(self) -> None:
        """Verify Ollama.start() raises FriendlyError when Ollama is not installed."""
        ollama = Ollama(MagicMock())
        with patch.object(Path, "glob", return_value=[]), \
                patch.object(Ollama, "installed", return_value=None), \
                patch("app.ai.subprocess.Popen") as popen:
            with self.assertRaises(FriendlyError):
                ollama.start()
        popen.assert_not_called()


class ServiceStartOllamaTests(unittest.IsolatedAsyncioTestCase):
    """Tests for Service.start_ollama() state transitions and error handling."""

    async def test_start_ollama_transitions_from_starting_to_missing(self) -> None:
        """Verify Service.start_ollama() sets status to missing and re-raises FriendlyError."""
        with tempfile.TemporaryDirectory() as tmp:
            service = Service(Path(tmp), "http://localhost", secrets={})
            service.ollama = Ollama(MagicMock())
            seen_statuses: list[str] = []

            def missing_ollama() -> Path | None:
                seen_statuses.append(service.state["ollama"]["status"])
                return None

            with patch.object(Path, "glob", return_value=[]), \
                    patch.object(Ollama, "installed", side_effect=missing_ollama):
                with self.assertRaises(FriendlyError) as ctx:
                    await service.start_ollama()

            self.assertEqual(seen_statuses, ["starting"])
            self.assertEqual(service.state["ollama"], {"status": "missing"})
            self.assertIn("not installed", str(ctx.exception))

    async def test_start_ollama_resets_starting_on_unexpected_error(self) -> None:
        """Verify Service.start_ollama() does not stay stuck in starting on unexpected errors."""
        with tempfile.TemporaryDirectory() as tmp:
            service = Service(Path(tmp), "http://localhost", secrets={})
            service.ollama = Ollama(MagicMock())
            with patch.object(service.ollama, "start", side_effect=RuntimeError("boom")):
                with self.assertRaises(RuntimeError):
                    await service.start_ollama()

            self.assertEqual(service.state["ollama"], {"status": "stopped"})
