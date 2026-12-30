"""Offline checks for the original Markdown locations shown in Discord."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock

from app.ai import NOT_FOUND, write_answer
from app.docs import CHUNK_CHARS, Docs, Part


class SourceLinkTests(unittest.IsolatedAsyncioTestCase):
    def index(self, markdown: str) -> list[Part]:
        """Index a temporary README as the desktop app would."""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "Org" / "Demo" / "README.md"
            path.parent.mkdir(parents=True)
            path.write_bytes(markdown.encode())
            return Docs(Path(directory), "Org", [{"name": "Demo", "branch": "main"}]).parts

    def test_original_lines_survive_cleanup(self) -> None:
        raw = ("<!-- one\ntwo -->\n![logo](logo.png)\n\n# Install\n"
               "<b>Run</b> pip\n\n\n\n# Test\npytest\n")
        parts = self.index(raw.replace("\n", "\r\n"))
        self.assertEqual([p.lines for p in parts], [(5, 6), (10, 11)])
        self.assertEqual([p.text for p in parts], ["# Install\nRun pip", "# Test\npytest"])
        self.assertIn("Run pip", parts[0].text)

    def test_duplicate_headings_and_fenced_code(self) -> None:
        parts = self.index("# Same\ntext\n# Same\ntext\n# Code\n```sh\n# comment\n```")
        self.assertEqual([p.lines for p in parts], [(1, 2), (3, 4), (5, 8)])

    def test_long_line_and_empty_document(self) -> None:
        parts = self.index("x" * (CHUNK_CHARS + 2) + "\n# End")
        self.assertEqual([p.lines for p in parts], [(1, 1), (1, 1), (2, 2)])
        self.assertEqual(self.index("\n<!-- removed -->\n"), [])

    def test_inline_multiline_comment(self) -> None:
        parts = self.index("first<!-- hidden\ntext -->last")
        self.assertEqual(parts[0].text, "firstlast")
        self.assertEqual(parts[0].lines, (1, 2))

    async def test_footer_uses_first_match_per_file(self) -> None:
        first, second = self.index("# Intro\n# Install\nRun pip")
        other = Part("Demo", "FAQ.md", "FAQ", "https://github.com/Org/Demo/blob/main/FAQ.md", (8, 8))
        third = Part("Demo", "SETUP.md", "Setup", "https://github.com/Org/Demo/blob/main/SETUP.md")
        model = AsyncMock()
        model.chat.return_value = "a" * 2000
        answer = await write_answer(model, "install", [second, first, other, third])
        self.assertLessEqual(len(answer), 1500)
        self.assertIn("[Demo README.md L2–3](<" + second.url + "?plain=1#L2-L3>)", answer)
        self.assertIn("[Demo FAQ.md L8](<" + other.url + "?plain=1#L8>)", answer)
        self.assertNotIn("#L1", answer)
        self.assertNotIn("SETUP.md", answer)

    async def test_file_fallback_and_no_answer(self) -> None:
        part = Part("Demo", "FAQ.md", "FAQ", "https://github.com/Org/Demo/blob/main/FAQ.md")
        model = AsyncMock()
        model.chat.return_value = "See FAQ"
        self.assertIn(f"[Demo FAQ.md](<{part.url}>)", await write_answer(model, "faq", [part]))
        model.chat.return_value = NOT_FOUND
        self.assertEqual(await write_answer(model, "faq", [part]), NOT_FOUND)
