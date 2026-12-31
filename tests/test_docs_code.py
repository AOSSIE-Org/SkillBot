"""Offline checks that code in the docs reaches the AI as it was written."""

import tempfile
import time
import unittest
from pathlib import Path

from app.ai import write_answer
from app.docs import Docs, clean

FENCED = """```bash
git clone https://github.com/<your-username>/Demo.git
```"""
PAGE = """```html
<!-- Load the button -->
<div id="app"></div>
<script src="https://example.org/demo.js"></script>
```"""


class CodeInDocsTests(unittest.IsolatedAsyncioTestCase):
    def test_code_blocks_are_kept(self) -> None:
        in_a_list = "1. Clone it:\n   ```sh\n   git clone <url>\n   ```\n2. Done"
        same_line = "- ```js\n  return <App />;\n  ```"
        quoted = "> ```sh\n> cd <folder>\n> ```"
        tildes = "~~~sh\ncd <folder>\n~~~"
        longer = "````md\n```html\n<br>\n```\n<hr>\n````"
        unclosed = "```sh\ncd <folder>"
        for text in (FENCED, PAGE, in_a_list, same_line, quoted, tildes, longer, unclosed):
            with self.subTest(text=text):
                self.assertEqual(clean(text), text)

    def test_inline_code_is_kept(self) -> None:
        for text in ("Set `KEY=<your-key>` first.", "Use ``a `<b>` c`` here.", "Run `cd\n<folder>` now.",
                     "Add `<div id=\"app\">` and `<!-- note -->`."):
            with self.subTest(text=text):
                self.assertEqual(clean(text), text)

    def test_links_in_angle_brackets_are_kept(self) -> None:
        text = "Open <https://example.org/start> or write to <help@example.org>."
        self.assertEqual(clean(text), text)

    def test_markup_outside_code_is_still_dropped(self) -> None:
        badge = "[![Build](https://example.org/b.svg)](https://example.org)"
        text = (f"<p align=\"center\"><img src=\"logo.png\"/></p>\n{badge}\n<h1>Demo</h1>\n"
                f"<!-- Hidden:\n```sh\nold <command>\n```\n-->\nA lone ` mark.\n\n<br>\n{FENCED}\n</details>")
        self.assertEqual(clean(text), f"Demo\n\nA lone ` mark.\n\n{FENCED}")

    def test_an_unclosed_block_ends_with_its_quote_or_list_item(self) -> None:
        outside = "![logo](x.png)Outside <b>hello</b>"
        for start in ("> ```sh\n> cd <folder>\n\n", "- ```sh\n  cd <folder>\n\n",
                      "1. Go:\n\n   ```sh\n   cd <folder>\n\n", "- One\n  - Two\n    ```sh\n    cd <folder>\n- "):
            with self.subTest(start=start):
                self.assertEqual(clean(f"{start}{outside}\n\n{FENCED}"), f"{start}Outside hello\n\n{FENCED}")

    def test_only_the_same_marker_closes_a_block(self) -> None:
        for block in ("```html\n```~\n<div>keep</div>\n```", "~~~html\n~~~`\n<div>keep</div>\n~~~~  "):
            with self.subTest(block=block):
                self.assertEqual(clean(f"{block}\n<br>outside"), f"{block}\noutside")

    def test_a_marker_that_is_indented_too_far_closes_nothing(self) -> None:
        for block in ("```html\n    ```\n<div>keep</div>\n```", "- ```html\n      ```\n  <div>keep</div>\n     ```",
                      "> ```html\n>     ```\n> <div>keep</div>\n>    ```"):
            with self.subTest(block=block):
                self.assertEqual(clean(f"{block}\n<br>outside"), f"{block}\noutside")

    def test_blank_lines_are_only_dropped_outside_code(self) -> None:
        block = "```python\na = 1\n\n\n    \ndef f(): ...\n```"
        self.assertEqual(clean(f"Text\n\n\n<br>\n\n{block}\n\n\n<br>\n \nMore"), f"Text\n\n{block}\n\nMore")

    def test_inline_code_ends_with_its_paragraph(self) -> None:
        for text in ("Run `cd\n2. <folder>` now.", "> Run `cd\n> <folder>` now.", "- > Run `cd\n  > <folder>` now.",
                     "Run `cd\n--to <folder>` now."):
            with self.subTest(text=text):
                self.assertEqual(clean(text), text)
        for start in ("A lone ` mark.\n> ", "1. A lone ` mark.\n2. ", "A lone ` mark.\n1. ", "A lone ` mark.\n# ",
                      "A lone ` mark.\n---\n", "A lone ` mark.\n===\n", "A lone ` mark.\n***\n",
                      "A lone ` mark.\n_ _ _\n"):
            with self.subTest(start=start):
                self.assertEqual(clean(f"{start}<b>Outside</b>, then `x`."), f"{start}Outside, then `x`.")

    def test_an_escaped_backtick_starts_no_code(self) -> None:
        self.assertEqual(clean(r"Write \` literally, remove <b>markup</b>, then `x`."),
                         r"Write \` literally, remove markup, then `x`.")
        for text in (r"An escaped backslash: \\`<b>`", r"Open `C:\` and `<folder>`"):
            with self.subTest(text=text):
                self.assertEqual(clean(text), text)

    def test_many_backticks_do_not_slow_it_down(self) -> None:
        text = " ".join("`" * count + "x" for count in range(1, 630))
        start = time.perf_counter()
        self.assertEqual(clean(text), text)
        self.assertLess(time.perf_counter() - start, 1)  # it took over 3 seconds when each one was searched for

    async def test_the_ai_gets_commands_as_written(self) -> None:
        class ShowInput:
            """Stands in for the AI and keeps what it is sent."""
            sent = ""

            async def chat(self, system: str, user: str) -> str:
                self.sent = user
                return "ok"

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "Org" / "Demo" / "README.md"
            path.parent.mkdir(parents=True)
            path.write_text(f"# Setup\n{FENCED}\n{PAGE}\n", encoding="utf-8")
            docs = Docs(Path(folder), "Org", [{"name": "Demo", "branch": "main"}])
        ai = ShowInput()
        await write_answer(ai, "How do I set up Demo?", docs.find("How do I set up Demo?"))
        self.assertIn(FENCED, ai.sent)
        self.assertIn(PAGE, ai.sent)


if __name__ == "__main__":
    unittest.main()
