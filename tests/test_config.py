"""Tests for SkillBot data-directory resolution."""

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import config


class ConfigHomeTests(unittest.TestCase):
    def test_linux_xdg_data_home_fallback_and_override(self):
        default = Path.home() / ".local" / "share" / "skillbot"
        custom_root = Path(tempfile.gettempdir()) / "custom-data"
        cases = (
            (None, default),
            ("", default),
            ("relative/path", default),
            (str(custom_root), custom_root / "skillbot"),
        )
        with patch.object(sys, "platform", "linux"), patch.object(config.msstore, "family", return_value=None):
            for xdg, expected in cases:
                with self.subTest(XDG_DATA_HOME=xdg):
                    env = dict(os.environ)
                    env.pop("SKILLBOT_HOME", None)
                    if xdg is None:
                        env.pop("XDG_DATA_HOME", None)
                    else:
                        env["XDG_DATA_HOME"] = xdg
                    with patch.dict(os.environ, env, clear=True):
                        self.assertEqual(config.home(), expected)


if __name__ == "__main__":
    unittest.main()
