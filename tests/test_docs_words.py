"""Offline checks for token normalization in app.docs.words."""

import tempfile
import unittest
from pathlib import Path

from app.docs import Docs, words


class WordsTests(unittest.TestCase):
    """Verify search-token normalization and repository-name matching."""

    def make_docs(self, repo: str, text: str) -> Docs:
        """Create an offline Docs instance with one README for the given repo."""
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "Org" / repo / "README.md"
            path.parent.mkdir(parents=True)
            path.write_text(text, encoding="utf-8")
            return Docs(Path(folder), "Org", [{"name": repo, "branch": "main"}])

    def test_ies_plurals_also_produce_y_singular(self) -> None:
        """-ies plurals keep their trailing-s form and add the -y singular."""
        self.assertEqual(words("dependencies"), ["dependencie", "dependency"])
        self.assertEqual(words("categories"), ["categorie", "category"])
        self.assertEqual(words("policies"), ["policie", "policy"])

    def test_existing_normalization_is_preserved(self) -> None:
        """Existing singularization, stop words and CamelCase splitting are unchanged."""
        self.assertEqual(words("installs"), ["install"])
        self.assertEqual(words("class"), ["class"])
        self.assertEqual(words("is"), [])  # stop word
        self.assertEqual(words("OrgExplorer"), ["org", "explorer"])

    def test_non_y_ies_words_do_not_get_bogus_singulars(self) -> None:
        """Words whose -ies ending is not from -y do not invent a -y token."""
        self.assertEqual(words("series"), ["serie"])
        self.assertEqual(words("ties"), ["tie"])

    def test_repo_name_matching_uses_canonical_concatenation_and_normalized_sets(self) -> None:
        """Both concatenated and reordered plural queries still select the repository."""
        docs = self.make_docs("OpenLibraries", "# Getting started\nInstall the package.")
        self.assertEqual([p.repo for p in docs.find("openlibraries")], ["OpenLibraries"])
        self.assertEqual([p.repo for p in docs.find("libraries open")], ["OpenLibraries"])


if __name__ == "__main__":
    unittest.main()
