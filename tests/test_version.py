import unittest
from pathlib import Path

from app import VERSION


class VersionTests(unittest.TestCase):
    def test_the_release_has_the_version_the_app_says(self) -> None:
        """A change of the file VERSION on `main` makes a release (.github/workflows/version-release.yml)."""
        self.assertEqual((Path(__file__).parent.parent / "VERSION").read_text().strip(), VERSION)
