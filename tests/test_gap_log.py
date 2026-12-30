"""Tests for append-only, non-blocking knowledge-gap logging and legacy migration."""

import asyncio
import builtins
import json
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any
from unittest.mock import patch

import bot


def read_lines(path: Path) -> list[dict]:
    """Parse every line of a JSON Lines gap log."""
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


class GapLogTests(unittest.IsolatedAsyncioTestCase):
    """Tests for append-only, non-blocking gap logging and legacy migration."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.folder = Path(self.tmp.name)
        self.log_path = self.folder / "gap_log.jsonl"
        self.path_patch = patch.object(bot, "GAP_LOG_PATH", self.log_path)
        self.lock_patch = patch.object(bot, "gap_log_lock", asyncio.Lock())
        self.path_patch.start()
        self.lock_patch.start()
        self.addCleanup(self.path_patch.stop)
        self.addCleanup(self.lock_patch.stop)

    def legacy_path(self) -> Path:
        """Return the path of the legacy JSON gap log in the test folder."""
        return self.folder / "gap_log.json"

    def backup_path(self, suffix: str = "") -> Path:
        """Return the expected path of the migrated legacy backup."""
        return self.folder / ("gap_log.json.migrated" + suffix)

    async def test_appends_preserve_fields_without_rewriting(self) -> None:
        await bot._log_gap("how do I start?", "no_matching_docs", thread_id=42)
        first_line = self.log_path.read_bytes()

        real_open = builtins.open
        modes = []

        def spy_open(file: Any, mode: str = "r", *args: Any, **kwargs: Any) -> Any:
            if Path(file) == self.log_path:
                modes.append(mode)
            return real_open(file, mode, *args, **kwargs)

        with patch("builtins.open", side_effect=spy_open):
            await bot._log_gap("second question?", "no_repo_context")

        # One bounded tail read for trailing-record recovery, then a single append.
        self.assertEqual(modes, ["rb", "a"])
        self.assertTrue(self.log_path.read_bytes().startswith(first_line))
        entries = read_lines(self.log_path)
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]["query"], "how do I start?")
        self.assertEqual(entries[0]["reason"], "no_matching_docs")
        self.assertEqual(entries[0]["thread_id"], 42)
        self.assertIn("timestamp", entries[0])
        self.assertEqual(entries[1]["query"], "second question?")
        self.assertEqual(entries[1]["reason"], "no_repo_context")
        self.assertNotIn("thread_id", entries[1])

    async def test_file_io_runs_in_worker_thread_without_blocking_event_loop(self) -> None:
        main_thread = threading.get_ident()
        writer_threads = []
        real_append = bot._append_gap_line

        def slow_append(line: str, path: Path) -> None:
            writer_threads.append(threading.get_ident())
            time.sleep(0.05)
            real_append(line, path)

        ticks = []

        async def ticker() -> None:
            for _ in range(5):
                await asyncio.sleep(0.01)
                ticks.append(1)

        with patch.object(bot, "_append_gap_line", side_effect=slow_append):
            await asyncio.gather(bot._log_gap("q?", "no_matching_docs"), ticker())

        self.assertNotIn(main_thread, writer_threads)
        self.assertGreaterEqual(len(ticks), 3)
        self.assertEqual(len(read_lines(self.log_path)), 1)

    async def test_concurrent_coroutine_and_thread_appends(self) -> None:
        await asyncio.gather(
            *(bot._log_gap(f"async-{i}", f"reason-{i}", thread_id=i) for i in range(20))
        )
        self.assertEqual({e["query"] for e in read_lines(self.log_path)},
                         {f"async-{i}" for i in range(20)})

        def write_from_thread(i: int) -> None:
            bot._append_gap_line(bot._gap_log_line({"query": f"thread-{i}"}), self.log_path)

        with ThreadPoolExecutor(max_workers=8) as pool:
            list(pool.map(write_from_thread, range(40)))

        entries = read_lines(self.log_path)
        self.assertEqual(len(entries), 60)
        self.assertEqual({e["query"] for e in entries},
                         {f"async-{i}" for i in range(20)} | {f"thread-{i}" for i in range(40)})

    async def test_concurrent_process_appends(self) -> None:
        script = (
            "import sys; from pathlib import Path; import bot; "
            "p = Path(sys.argv[1]); "
            "[bot._append_gap_line(bot._gap_log_line({'query': f'proc-{sys.argv[2]}-{i}'}), p) "
            "for i in range(20)]"
        )
        root = Path(bot.__file__).parent
        processes = await asyncio.gather(
            *(asyncio.create_subprocess_exec(
                sys.executable, "-c", script, str(self.log_path), str(n), cwd=root
            ) for n in range(4))
        )
        results = await asyncio.gather(*(p.wait() for p in processes))
        self.assertEqual(results, [0, 0, 0, 0])
        entries = read_lines(self.log_path)
        self.assertEqual(len(entries), 80)
        self.assertEqual({e["query"] for e in entries},
                         {f"proc-{n}-{i}" for n in range(4) for i in range(20)})

    async def test_io_failure_is_logged_and_does_not_stop_future_appends(self) -> None:
        with patch.object(bot, "GAP_LOG_PATH", self.folder), patch.object(bot.logger, "exception") as logged:
            await bot._log_gap("q?", "no_matching_docs")
        self.assertEqual(logged.call_count, 1)

        with patch.object(bot, "_append_gap_line", side_effect=OSError("disk full")):
            await bot._log_gap("q?", "no_repo_context")
        self.assertFalse(self.log_path.exists())

        await bot._log_gap("after failure?", "no_matching_docs")
        self.assertEqual([e["query"] for e in read_lines(self.log_path)], ["after failure?"])

    async def test_serialization_failure_does_not_raise(self) -> None:
        with patch.object(bot, "_gap_log_line", side_effect=TypeError("cannot serialize")), \
                patch.object(bot.logger, "exception") as logged:
            await bot._log_gap("q?", "no_matching_docs")
        self.assertEqual(logged.call_count, 1)
        self.assertFalse(self.log_path.exists())

    async def test_migrates_legacy_json_without_losing_entries(self) -> None:
        legacy = [
            {"timestamp": "2026-01-01T00:00:00+00:00", "query": "café?", "reason": "no_matching_docs",
             "thread_id": 7},
            {"timestamp": "2026-01-02T00:00:00+00:00", "query": "second?", "reason": "no_repo_context"},
        ]
        self.legacy_path().write_text(json.dumps(legacy, indent=2), encoding="utf-8")

        self.assertEqual(await bot.migrate_legacy_gap_log(), 2)
        self.assertFalse(self.legacy_path().exists())
        self.assertTrue(self.backup_path().is_file())
        self.assertEqual(read_lines(self.log_path), legacy)
        self.assertEqual(json.loads(self.backup_path().read_text(encoding="utf-8")), legacy)

        # Re-running the migration must not duplicate entries.
        self.assertEqual(await bot.migrate_legacy_gap_log(), 0)
        self.assertEqual(read_lines(self.log_path), legacy)

        await bot._log_gap("new?", "thread_closed")
        self.assertEqual(len(read_lines(self.log_path)), 3)
        self.assertEqual(read_lines(self.log_path)[-1]["query"], "new?")

    async def test_lazy_migration_runs_on_first_gap(self) -> None:
        legacy = [{"timestamp": "2026-01-01T00:00:00+00:00", "query": "old?", "reason": "no_repo_context"}]
        self.legacy_path().write_text(json.dumps(legacy), encoding="utf-8")

        await bot._log_gap("new?", "no_matching_docs")

        self.assertEqual([e["query"] for e in read_lines(self.log_path)], ["old?", "new?"])
        self.assertFalse(self.legacy_path().exists())
        self.assertTrue(self.backup_path().is_file())

    async def test_migration_deduplicates_against_existing_jsonl(self) -> None:
        first = {"timestamp": "2026-01-01T00:00:00+00:00", "query": "old?", "reason": "no_repo_context"}
        second = {"timestamp": "2026-01-02T00:00:00+00:00", "query": "café?", "reason": "no_matching_docs"}
        # Same entry, written with escaped unicode to check formatting-independent deduplication.
        self.log_path.write_text(json.dumps(first, ensure_ascii=True) + "\n", encoding="utf-8")
        self.legacy_path().write_text(json.dumps([first, second]), encoding="utf-8")

        self.assertEqual(await bot.migrate_legacy_gap_log(), 1)
        self.assertEqual(read_lines(self.log_path), [first, second])

    async def test_migration_keeps_corrupt_or_invalid_legacy_file(self) -> None:
        for content in ("{broken", '{"not": "a list"}'):
            with self.subTest(content=content):
                self.legacy_path().write_text(content, encoding="utf-8")
                self.assertEqual(await bot.migrate_legacy_gap_log(), 0)
                self.assertEqual(self.legacy_path().read_text(encoding="utf-8"), content)
                self.assertFalse(self.log_path.exists())
                await bot._log_gap("q?", "no_matching_docs")
                self.assertEqual([e["query"] for e in read_lines(self.log_path)], ["q?"])
                self.log_path.unlink()
                self.legacy_path().unlink()

    async def test_migration_preserves_existing_backup(self) -> None:
        self.backup_path().write_text("previous backup", encoding="utf-8")
        self.legacy_path().write_text(
            json.dumps([{"timestamp": "2026-01-01T00:00:00+00:00", "query": "old?", "reason": "no_repo_context"}]),
            encoding="utf-8",
        )

        self.assertEqual(await bot.migrate_legacy_gap_log(), 1)
        self.assertEqual(self.backup_path().read_text(encoding="utf-8"), "previous backup")
        self.assertTrue(self.backup_path(".1").is_file())
        self.assertEqual(len(read_lines(self.log_path)), 1)

    async def test_invalid_utf8_legacy_file_is_preserved_and_does_not_stop_appends(self) -> None:
        self.legacy_path().write_bytes(b"\xff")
        with patch.object(bot.logger, "warning") as warned:
            self.assertEqual(await bot.migrate_legacy_gap_log(), 0)
        self.assertTrue(warned.called)
        self.assertEqual(self.legacy_path().read_bytes(), b"\xff")
        await bot._log_gap("q?", "no_matching_docs")
        self.assertEqual([e["query"] for e in read_lines(self.log_path)], ["q?"])

    async def test_invalid_utf8_target_tail_is_quarantined_and_migration_continues(self) -> None:
        legacy = [{"timestamp": "2026-01-01T00:00:00+00:00", "query": "old?", "reason": "no_repo_context"}]
        self.legacy_path().write_text(json.dumps(legacy), encoding="utf-8")
        self.log_path.write_bytes(b"\xff")
        with patch.object(bot.logger, "warning") as warned:
            self.assertEqual(await bot.migrate_legacy_gap_log(), 1)
        self.assertTrue(warned.called)
        corrupt = self.log_path.with_name("gap_log.jsonl.corrupt")
        self.assertEqual(corrupt.read_bytes(), b"\xff\n")
        await bot._log_gap("q?", "no_matching_docs")
        self.assertEqual([e["query"] for e in read_lines(self.log_path)], ["old?", "q?"])
        self.assertTrue(self.backup_path().is_file())

    async def test_truncated_multibyte_tail_is_quarantined_without_blocking_appends(self) -> None:
        record = {"timestamp": "2026-01-01T00:00:00+00:00", "query": "first?", "reason": "no_matching_docs"}
        fragment = b'{"query": "\xc3'
        self.log_path.write_bytes(json.dumps(record).encode("utf-8") + b"\n" + fragment)
        await bot._log_gap("q?", "no_matching_docs")
        await bot._log_gap("q2?", "no_repo_context")
        self.assertEqual([e["query"] for e in read_lines(self.log_path)], ["first?", "q?", "q2?"])
        corrupt = self.log_path.with_name("gap_log.jsonl.corrupt")
        self.assertEqual(corrupt.read_bytes(), fragment + b"\n")

    async def test_lone_surrogate_in_legacy_entry_does_not_break_startup(self) -> None:
        legacy_json = (
            r'[{"timestamp": "2026-01-01T00:00:00+00:00", "query": "\ud800", "reason": "no_repo_context"}]'
        )
        self.legacy_path().write_text(legacy_json, encoding="utf-8")
        self.assertEqual(await bot.migrate_legacy_gap_log(), 1)
        self.assertIn(r"\ud800", self.log_path.read_text(encoding="utf-8"))
        await bot._log_gap("q?", "no_matching_docs")
        self.assertEqual(len(read_lines(self.log_path)), 2)
        self.assertEqual(read_lines(self.log_path)[1]["query"], "q?")

    async def test_complete_trailing_record_without_newline_is_recovered(self) -> None:
        record = {"timestamp": "2026-01-01T00:00:00+00:00", "query": "first?", "reason": "no_matching_docs"}
        self.log_path.write_text(json.dumps(record), encoding="utf-8")
        await bot._log_gap("second?", "no_repo_context")
        self.assertEqual([e["query"] for e in read_lines(self.log_path)], ["first?", "second?"])
        self.assertFalse(self.log_path.with_name("gap_log.jsonl.corrupt").exists())

    async def test_partial_trailing_record_is_quarantined_before_append(self) -> None:
        record = {"timestamp": "2026-01-01T00:00:00+00:00", "query": "first?", "reason": "no_matching_docs"}
        fragment = '{"timestamp": "2026-01-02T00:00:00+00:00", "query": "half'
        self.log_path.write_text(json.dumps(record) + "\n" + fragment, encoding="utf-8")
        await bot._log_gap("second?", "no_repo_context")
        self.assertEqual([e["query"] for e in read_lines(self.log_path)], ["first?", "second?"])
        corrupt = self.log_path.with_name("gap_log.jsonl.corrupt")
        self.assertEqual(corrupt.read_text(encoding="utf-8"), fragment + "\n")

    async def test_concurrent_migrations_do_not_duplicate_entries(self) -> None:
        legacy = [{"timestamp": "2026-01-01T00:00:00+00:00", "query": "old?", "reason": "no_repo_context"}]
        self.legacy_path().write_text(json.dumps(legacy), encoding="utf-8")
        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(lambda _: bot._migrate_legacy_gap_log(), range(16)))
        self.assertEqual(sum(results), 1)
        self.assertEqual(read_lines(self.log_path), legacy)
        self.assertTrue(self.backup_path().is_file())

    async def test_migration_deduplicates_ignoring_json_key_order(self) -> None:
        first = {"timestamp": "2026-01-01T00:00:00+00:00", "query": "old?", "reason": "no_repo_context"}
        reordered = {"reason": "no_repo_context", "query": "old?", "timestamp": "2026-01-01T00:00:00+00:00"}
        second = {"timestamp": "2026-01-02T00:00:00+00:00", "query": "new?", "reason": "no_matching_docs"}
        self.log_path.write_text(json.dumps(reordered, sort_keys=True) + "\n", encoding="utf-8")
        self.legacy_path().write_text(json.dumps([first, second]), encoding="utf-8")
        self.assertEqual(await bot.migrate_legacy_gap_log(), 1)
        self.assertEqual({e["query"] for e in read_lines(self.log_path)}, {"old?", "new?"})

    async def test_migration_recovers_trailing_record_before_appending(self) -> None:
        legacy = [{"timestamp": "2026-01-02T00:00:00+00:00", "query": "new?", "reason": "no_matching_docs"}]
        existing = {"timestamp": "2026-01-01T00:00:00+00:00", "query": "first?", "reason": "no_repo_context"}
        fragment = '{"query": "half'
        self.log_path.write_text(json.dumps(existing) + "\n" + fragment, encoding="utf-8")
        self.legacy_path().write_text(json.dumps(legacy), encoding="utf-8")
        self.assertEqual(await bot.migrate_legacy_gap_log(), 1)
        self.assertEqual([e["query"] for e in read_lines(self.log_path)], ["first?", "new?"])
        corrupt = self.log_path.with_name("gap_log.jsonl.corrupt")
        self.assertIn(fragment, corrupt.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
