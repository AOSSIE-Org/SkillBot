"""Search for identifiers in documentation independently of repository names."""

import tempfile
import unittest
from pathlib import Path

from app.docs import Docs, words


class IdentifierSearchTests(unittest.TestCase):
    """Check both whole identifiers and their searchable components."""

    def test_lowercase_identifier_finds_the_right_passage(self) -> None:
        """Use an unrelated repository name so a name boost cannot hide a miss."""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "Org" / "Toolkit" / "README.md"
            path.parent.mkdir(parents=True)
            path.write_text("# Setup\nInstall OrgExplorer.\n# Other\nInstall a viewer.", encoding="utf-8")
            docs = Docs(Path(folder), "Org", [{"name": "Toolkit", "branch": "main"}])
            for query in ("orgexplorer", "OrgExplorer", "org explorer", "explorer", "ＯＲＧＥＸＰＬＯＲＥＲ"):
                with self.subTest(query=query):
                    self.assertEqual([p.text for p in docs.find(query)], ["# Setup\nInstall OrgExplorer."])

    def test_identifier_frequency_and_boundaries(self) -> None:
        """Count each occurrence once without joining ordinary adjacent words."""
        self.assertCountEqual(words("OrgExplorer"), ["org", "explorer", "orgexplorer"])
        self.assertEqual(words("OpenRouter OpenRouter").count("openrouter"), 2)
        self.assertEqual(words("openrouter"), ["openrouter"])
        self.assertNotIn("openrouter", words("Open Router Open-Router"))

    def test_spaced_name_still_boosts_repository(self) -> None:
        """Repository matching must not require a compound term for spaced names."""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "Org" / "OrgExplorer" / "README.md"
            path.parent.mkdir(parents=True)
            path.write_text("Getting started.", encoding="utf-8")
            docs = Docs(Path(folder), "Org", [{"name": "OrgExplorer", "branch": "main"}])
            for query in ("org explorer", "orgexplorer", "OrgExplorer"):
                with self.subTest(query=query):
                    self.assertEqual([p.repo for p in docs.find(query)], ["OrgExplorer"])
