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

    def test_concurrent_save_and_remove_do_not_fail(self) -> None:
        errors: list[Exception] = []
        with tempfile.TemporaryDirectory() as folder:
            cfg = Config(Path(folder))
            cfg.save(keep="yes", token="legacy")
            barrier = threading.Barrier(4)

            def saver(index: int) -> None:
                try:
                    barrier.wait()
                    for step in range(50):
                        cfg.save(**{f"k{index}": step})
                except Exception as exc:
                    errors.append(exc)

            def remover() -> None:
                try:
                    barrier.wait()
                    for step in range(50):
                        cfg.save(temp=step)
                        cfg.remove("temp")
                        cfg.remove("token")
                except Exception as exc:
                    errors.append(exc)

            threads = [threading.Thread(target=saver, args=(i,)) for i in range(3)]
            threads.append(threading.Thread(target=remover))
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()

            self.assertEqual(errors, [])
            saved = json.loads(cfg.path.read_text(encoding="utf-8"))
            self.assertNotIn("token", saved)
            self.assertNotIn("temp", saved)
            self.assertEqual(saved["keep"], "yes")


if __name__ == "__main__":
    unittest.main()
