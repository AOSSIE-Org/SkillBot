"""Offline ranking checks for Docs.find."""

import tempfile
import unittest
from pathlib import Path

from app.docs import Docs


class RetrievalIndexTests(unittest.TestCase):
    """Check ranking, repository preference and budget selection together."""

    def make_docs(self, **readmes: str) -> Docs:
        """Build one small searchable document per repository."""
        with tempfile.TemporaryDirectory() as folder:
            repos = []
            for name, text in readmes.items():
                path = Path(folder) / "Org" / name / "README.md"
                path.parent.mkdir(parents=True)
                path.write_text(text, encoding="utf-8")
                repos.append({"name": name, "branch": "main"})
            return Docs(Path(folder), "Org", repos)

    def test_named_repo_without_matching_terms(self) -> None:
        """Prefer a named repository even when its text shares no query terms."""
        docs = self.make_docs(RiverTools="alpha", SkyPanel="beta")
        self.assertEqual([p.text for p in docs.find("River Tools")], ["alpha"])
        self.assertEqual([p.text for p in docs.find("SkyPanel alpha")], ["beta", "alpha"])

    def test_ties_follow_document_order_not_query_order(self) -> None:
        """Break equal scores by passage order regardless of query word order."""
        docs = self.make_docs(First="zebra", Second="apple")
        for query in ("apple zebra", "zebra apple apple"):
            self.assertEqual([p.repo for p in docs.find(query)], ["First", "Second"])

    def test_frequency_and_multiple_terms_affect_ranking(self) -> None:
        """Reward repeated terms and passages matching both query terms."""
        docs = self.make_docs(One="build package", Two="build build", Three="run tests")
        self.assertEqual([p.repo for p in docs.find("build")], ["Two", "One"])
        self.assertEqual([p.repo for p in docs.find("build package")], ["One", "Two"])

    def test_first_passage_and_repeated_terms_are_searchable(self) -> None:
        """Find passage zero for unique, repeated and shared terms."""
        docs = self.make_docs(First="unique echo echo shared", Second="shared shared")
        for query in ("unique", "echo"):
            self.assertEqual([p.repo for p in docs.find(query)], ["First"])
        self.assertEqual([p.repo for p in docs.find("shared")], ["Second", "First"])

    def test_missing_and_filtered_terms_do_not_match(self) -> None:
        """Return no results for unknown words, stop words or an empty index."""
        docs = self.make_docs(Empty="the and of", Blank="")
        self.assertEqual(docs.find("unknown"), [])
        self.assertEqual(docs.find("the and"), [])
        self.assertEqual(self.make_docs().find("test"), [])

    def test_skip_large_match_and_keep_exact_fit(self) -> None:
        """Skip an oversized result and accept a passage exactly at the limit."""
        docs = self.make_docs(First="deploy deploy", Second="deploy")
        self.assertEqual([p.text for p in docs.find("deploy", max_chars=6)], ["deploy"])
        self.assertEqual(docs.find("deploy", max_chars=5), [])

    def test_multiple_named_repositories_keep_all_passages(self) -> None:
        """Include every passage from both named repositories in document order."""
        docs = self.make_docs(Alpha="# red\n# blue", Beta="# green", Gamma="# yellow")
        results = docs.find("Beta Alpha")
        self.assertEqual([p.repo for p in results], ["Alpha", "Alpha", "Beta"])
