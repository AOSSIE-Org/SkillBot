"""Offline checks for the passage and character limits in Docs.find."""

import tempfile
import unittest
from pathlib import Path

from app.docs import Docs


class DocsBudgetTests(unittest.TestCase):
    def make_docs(self, sections):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "Org" / "Demo" / "README.md"
            path.parent.mkdir(parents=True)
            path.write_text("\n".join(sections), encoding="utf-8")
            return Docs(Path(folder), "Org", [{"name": "Demo", "branch": "main"}])

    def test_shorter_match_fills_remaining_space(self):
        # Each long passage keeps its trailing newline (1,101 characters).
        # After six, the remaining 394 characters fit only the lower-ranked note.
        long = "# " + "install " * 137 + "it"
        note = "# Quick tip\nRun install once after downloading the package."
        docs = self.make_docs([long] * 12 + [note])
        self.assertEqual([p.text for p in docs.find("install")], [long + "\n"] * 6 + [note])

    def test_at_most_twelve_passages_even_with_space_left(self):
        docs = self.make_docs(["# Install"] * 15)
        self.assertEqual(len(docs.find("install")), 12)

    def test_exact_fit_and_insufficient_space(self):
        docs = self.make_docs(["# Install"])
        self.assertEqual(len(docs.find("install", max_chars=9)), 1)
        self.assertEqual(docs.find("install", max_chars=8), [])
