"""Offline checks for the self-hosted repository context budget."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import mock_open, patch

import repo_router as router


class RepoContextBudgetTests(unittest.TestCase):
    """Exercise routing and accounting with temporary Markdown files."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        lookup = patch.object(router, "get_repo_path", return_value=self.root)
        lookup.start()
        self.addCleanup(lookup.stop)

    def write(self, name: str, text: str) -> None:
        """Create a Markdown fixture under the temporary repository."""
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def test_read_is_bounded_and_exact_fit_is_unmarked(self) -> None:
        opened = mock_open(read_data="a" * 40)
        with patch.object(Path, "open", opened):
            self.assertEqual(router._read_excerpt(Path("test.md"), 40), "a" * 40)
        opened().read.assert_called_once_with(41)

    def test_all_sources_share_the_file_limit(self) -> None:
        files = [
            ".agent/info/operational-data.md", ".agent/core/architecture.md",
            ".agent/core/examples.md", ".agent/instructions/testing.md",
            "skills/widgets/SKILL.md", "README.md", "docs/testing.md",
        ]
        for i, name in enumerate(files):
            self.write(name, str(i) + "界" * 50000)
        with patch.object(router, "CONTEXT_FILE_CHARS", 64):
            context = router.load_repo_context("Demo", "how to test widgets example")
        marker = router.TRUNCATION_MARKER
        self.assertEqual(context.count(marker), len(files))
        for i in range(len(files)):
            self.assertIn(str(i) + "界" * (63 - len(marker)) + marker, context)

    def test_total_counts_labels_separators_and_marker(self) -> None:
        self.write(".agent/info/operational-data.md", "ops")
        self.write(".agent/core/architecture.md", "a" * 50000)
        self.write("README.md", "unreachable")
        prefix = ("=== REPOSITORY: Demo ===\n\n--- Operational Data "
                  "(.agent/info/operational-data.md) ---\nops\n\n"
                  "--- Core Architecture (.agent/core/architecture.md) ---\n")
        expected = prefix + "aaa" + router.TRUNCATION_MARKER
        with patch.object(router, "CONTEXT_TOTAL_CHARS", len(expected)), \
                patch.object(router, "_read_excerpt", wraps=router._read_excerpt) as read:
            self.assertEqual(router.load_repo_context("Demo"), expected)
        self.assertEqual(read.call_count, 2)

    def test_tiny_budgets_never_overflow(self) -> None:
        self.write("README.md", "a" * 100)
        for limit in range(100):
            with self.subTest(limit=limit), patch.object(router, "CONTEXT_TOTAL_CHARS", limit):
                result = router.load_repo_context("Demo")
                self.assertLessEqual(len(result), limit)
                if "aaa" in result:
                    self.assertTrue(result.endswith(router.TRUNCATION_MARKER))

    def test_intent_and_readme_fallback(self) -> None:
        self.write(".agent/instructions/testing.md", "run pytest")
        self.write("README.md", "x" * 50000)
        self.assertIn("run pytest", router.load_repo_context("Demo", "test"))
        result = router.load_repo_context("Demo", "unrelated")
        self.assertNotIn("run pytest", result)
        self.assertIn(router.README_FALLBACK_LABEL, result)
        self.assertTrue(result.endswith(router.TRUNCATION_MARKER))
        self.assertEqual(len(result.split("---\n")[-1]), router.CONTEXT_FILE_CHARS)

    def test_other_docs_keep_their_separate_budget(self) -> None:
        self.write("a/testing.md", "first")
        self.write("b/testing.md", "too long")
        self.write("c/testing.md", "ok")
        with patch.object(router, "OTHER_DOCS_BUDGET", 7):
            result = router.load_repo_context("Demo", "testing")
        self.assertIn("first", result)
        self.assertNotIn("too long", result)
        self.assertTrue(result.endswith("ok"))

    def test_read_error_is_logged_and_later_files_are_loaded(self) -> None:
        self.write(".agent/core/architecture.md", "broken")
        self.write("README.md", "usable")
        with patch.object(router, "_read_excerpt", side_effect=[OSError("bad file"), "usable"]), \
                self.assertLogs(router.logger, level="ERROR") as logs:
            result = router.load_repo_context("Demo")
        self.assertIn("architecture.md", logs.output[0])
        self.assertTrue(result.endswith("usable"))
