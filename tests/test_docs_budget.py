"""Offline checks for the passage and character limits in Docs.find."""

import tempfile
import unittest
from pathlib import Path

from app.docs import Docs, words


class DocsBudgetTests(unittest.TestCase):
    def make_docs(self, sections):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "Org" / "Demo" / "README.md"
            path.parent.mkdir(parents=True)
            path.write_text("\n".join(sections), encoding="utf-8")
            return Docs(Path(folder), "Org", [{"name": "Demo", "branch": "main"}])

    def test_shorter_match_fills_remaining_space(self):
        # Six 1,100-character passages fit. The next six score higher than
        # the short note but cannot fit in the remaining 400 characters.
        long = "# " + "install " * 137 + "it"
        note = "# Quick tip\nRun install once after downloading the package."
        docs = self.make_docs([long] * 12 + [note])
        self.assertEqual([p.text for p in docs.find("install")], [long] * 6 + [note])

    def test_at_most_twelve_passages_even_with_space_left(self):
        docs = self.make_docs(["# Install"] * 15)
        self.assertEqual(len(docs.find("install")), 12)

    def test_exact_fit_and_insufficient_space(self):
        docs = self.make_docs(["# Install"])
        self.assertEqual(len(docs.find("install", max_chars=9)), 1)
        self.assertEqual(docs.find("install", max_chars=8), [])

    def test_ies_plural_matches_singular_y_query(self):
        self.assertEqual(words("dependencies"), ["dependency"])
        self.assertEqual(words("categories"), ["category"])
        self.assertEqual(words("cookies"), ["cookie"])
        with tempfile.TemporaryDirectory() as folder:
            for repo_name, text in (
                ("Demo", "# Dependencies\nInstall project dependencies and categories."),
                ("WebUtilities", "# WebUtilities\nHelper functions for browser tasks."),
            ):
                path = Path(folder) / "Org" / repo_name / "README.md"
                path.parent.mkdir(parents=True)
                path.write_text(text, encoding="utf-8")
            docs = Docs(
                Path(folder),
                "Org",
                [{"name": "Demo", "branch": "main"}, {"name": "WebUtilities", "branch": "main"}],
            )
            self.assertEqual(docs.find("dependency")[0].repo, "Demo")
            self.assertEqual(docs.find("category")[0].repo, "Demo")
            self.assertEqual(docs.find("dependencies")[0].repo, "Demo")
            for query in ("how do i use webutilities?", "how do i use web utility?", "WebUtilities"):
                self.assertEqual(docs.find(query)[0].repo, "WebUtilities", query)

    def test_ie_singular_and_ies_plural_match_without_duplicating_tokens(self):
        with tempfile.TemporaryDirectory() as folder:
            for repo_name, text in (
                ("Genies", "# Genies\nGenies and selfies are available."),
                ("Rookies", "# Rookie\nA rookie guide and brownie recipe."),
            ):
                path = Path(folder) / "Org" / repo_name / "README.md"
                path.parent.mkdir(parents=True)
                path.write_text(text, encoding="utf-8")
            docs = Docs(
                Path(folder),
                "Org",
                [{"name": "Genies", "branch": "main"}, {"name": "Rookies", "branch": "main"}],
            )
            self.assertEqual(docs.find("genie")[0].repo, "Genies")
            self.assertEqual(docs.find("selfie")[0].repo, "Genies")
            self.assertEqual(docs.find("rookies")[0].repo, "Rookies")

    def test_variant_repo_subset_suppression_and_group_doc_freq(self):
        with tempfile.TemporaryDirectory() as folder:
            for repo_name, text in (
                ("Bodie", "# Bodie\nOverview."),
                ("BodyTool", "Setup manual."),
                ("CodeSelfies", "# CodeSelfies\nSetup manual."),
                ("CaddyDoc", "# CaddyDoc\nA caddy guide."),
                ("CaddieOnly", "# CaddieOnly\nA caddie guide."),
                ("CaddieTwo", "# CaddieTwo\nA caddie guide."),
                ("TokenDoc", "# TokenDoc\nToken setup."),
                ("TokenTwo", "# TokenTwo\nToken details."),
            ):
                path = Path(folder) / "Org" / repo_name / "README.md"
                path.parent.mkdir(parents=True)
                path.write_text(text, encoding="utf-8")
            docs = Docs(
                Path(folder),
                "Org",
                [
                    {"name": "Bodie", "branch": "main"},
                    {"name": "BodyTool", "branch": "main"},
                    {"name": "CodeSelfies", "branch": "main"},
                    {"name": "CaddyDoc", "branch": "main"},
                    {"name": "CaddieOnly", "branch": "main"},
                    {"name": "CaddieTwo", "branch": "main"},
                    {"name": "TokenDoc", "branch": "main"},
                    {"name": "TokenTwo", "branch": "main"},
                ],
            )
            self.assertEqual(docs.find("codeselfie")[0].repo, "CodeSelfies")
            results = docs.find("How do I use BodyTool?")
            self.assertEqual(results[0].repo, "BodyTool")
            self.assertNotIn("Bodie", [part.repo for part in results[:1]])
            # "caddy"/"caddie" appears in 3 docs total vs "token" in 2 docs total,
            # so "token" is rarer and must outrank "caddy" under the 1-doc budget.
            best = docs.find("caddy token", max_chars=25)
            self.assertEqual(len(best), 1)
            self.assertTrue(best[0].repo.startswith("Token"), best)
