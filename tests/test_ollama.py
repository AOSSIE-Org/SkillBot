"""Tests for Ollama startup handling when Ollama is not installed."""

import unittest
from unittest.mock import MagicMock, patch

from app.ai import Ollama
from app.docs import FriendlyError


class OllamaStartTests(unittest.TestCase):
    def test_start_raises_friendly_error_when_not_installed(self):
        ollama = Ollama(MagicMock())
        with patch.object(Ollama, "installed", return_value=None):
            with patch("app.ai.subprocess.Popen") as popen:
                with self.assertRaises(FriendlyError):
                    ollama.start()
        popen.assert_not_called()
