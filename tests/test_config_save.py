"""Offline tests for thread-safe Config.save()."""

import json
import tempfile
import threading
import unittest
from pathlib import Path

from app.config import Config


class ConfigSaveTests(unittest.TestCase):
    def test_concurrent_saves_do_not_fail_or_lose_updates(self) -> None:
        errors: list[Exception] = []
        with tempfile.TemporaryDirectory() as folder:
            cfg = Config(Path(folder))
            barrier = threading.Barrier(4)

            def worker(index: int) -> None:
                try:
                    barrier.wait()
                    for step in range(50):
                        cfg.save(**{f"k{index}": step})
                except Exception as exc:
                    errors.append(exc)

            threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()

            self.assertEqual(errors, [])
            saved = json.loads(cfg.path.read_text(encoding="utf-8"))
            self.assertEqual(saved, {f"k{i}": 49 for i in range(4)})


if __name__ == "__main__":
    unittest.main()
