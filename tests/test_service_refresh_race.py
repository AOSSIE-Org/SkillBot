"""Regression tests for overlapping documentation refreshes in Service."""

import asyncio
import tempfile
import unittest
from pathlib import Path
from typing import Any, Callable
from unittest.mock import patch

from app.service import Service


class FakeDocs(dict):
    """Minimal Docs stand-in supporting both attribute and subscript access."""

    parts: list[Any] = []


class ServiceRefreshRaceTests(unittest.TestCase):
    """Tests that stale documentation refreshes cannot overwrite newer selections."""

    def test_case_1_overlapping_use_repos_stale_finishes_last(self) -> None:
        """Ensure an older use_repos() refresh cannot overwrite a newer selection or emit stale progress."""

        async def scenario() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                svc = Service(Path(tmp), "http://localhost:8000")
                svc.session = object()

                started_first = asyncio.Event()
                release_first = asyncio.Event()
                finished_second = asyncio.Event()
                progress_updates: list[dict[str, Any]] = []
                call_count = 0

                async def fake_copy_docs(
                    session: Any,
                    owner: str,
                    repos: list[dict[str, str]],
                    folder: Path,
                    progress: Callable[[int, int], None],
                ) -> int:
                    nonlocal call_count
                    call_count += 1
                    progress(0, len(repos))
                    if call_count == 1:
                        started_first.set()
                        try:
                            await release_first.wait()
                        finally:
                            if release_first.is_set():
                                progress(99, 99)
                    progress(len(repos), len(repos))
                    if call_count == 2:
                        finished_second.set()
                    return len(repos)

                def fake_docs(folder: Path, owner: str, repos: list[dict[str, str]]) -> FakeDocs:
                    return FakeDocs(owner=owner, repos=[r["name"] for r in repos])

                orig_state = svc.state

                class TrackingState(dict):
                    """Records docs updates after a repository switch."""

                    def __setitem__(self, key: str, value: Any) -> None:
                        super().__setitem__(key, value)
                        if key == "docs" and value is not None and svc.docs_version >= 2:
                            progress_updates.append(value)

                svc.state = TrackingState(orig_state)

                old_task: asyncio.Task[Any] | None = None
                new_task: asyncio.Task[Any] | None = None

                with (
                    patch("app.service.copy_docs", side_effect=fake_copy_docs),
                    patch("app.service.Docs", side_effect=fake_docs),
                ):
                    try:
                        await svc.use_repos("AOSSIE-Org", [{"name": "RepoOld", "branch": "main"}], None)
                        await asyncio.wait_for(started_first.wait(), timeout=2.0)
                        old_task = svc.refreshing

                        await svc.use_repos("AOSSIE-Org", [{"name": "RepoNew", "branch": "main"}], None)
                        await asyncio.wait_for(finished_second.wait(), timeout=2.0)
                        new_task = svc.refreshing

                        release_first.set()
                        tasks = [t for t in (old_task, new_task) if t is not None]
                        await asyncio.gather(*tasks, return_exceptions=True)

                        self.assertEqual(svc.docs["repos"], ["RepoNew"])
                        self.assertEqual(svc.state["docs"]["files"], 1)
                        self.assertFalse(
                            any(u.get("done") == 99 and u.get("total") == 99 for u in progress_updates),
                            f"Stale progress update leaked into state: {progress_updates}",
                        )
                        self.assertFalse(
                            any(
                                u.get("done") == 1 and u.get("total") == 1 and u.get("files") == 1
                                for u in progress_updates[:-1]
                            ),
                            f"Stale result leaked into state: {progress_updates}",
                        )
                    finally:
                        release_first.set()
                        pending = [
                            t for t in (old_task, new_task, svc.refreshing)
                            if t is not None and not t.done()
                        ]
                        for t in pending:
                            t.cancel()
                        if pending:
                            await asyncio.gather(*pending, return_exceptions=True)

        asyncio.run(scenario())

    def test_case_2_keep_docs_fresh_cancelled_without_blocking_use_repos(self) -> None:
        """Ensure use_repos() cancels an obsolete keep_docs_fresh() copy without waiting for it."""

        async def scenario() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                svc = Service(Path(tmp), "http://localhost:8000")
                svc.session = object()
                svc.state["online"] = True
                svc.config.save(owner="AOSSIE-Org", repos=[{"name": "RepoOld", "branch": "main"}])

                started_fresh = asyncio.Event()
                release_fresh = asyncio.Event()
                call_count = 0

                async def fake_copy_docs(
                    session: Any,
                    owner: str,
                    repos: list[dict[str, str]],
                    folder: Path,
                    progress: Callable[[int, int], None],
                ) -> int:
                    nonlocal call_count
                    call_count += 1
                    progress(0, len(repos))
                    if call_count == 1:
                        started_fresh.set()
                        await release_fresh.wait()
                    progress(len(repos), len(repos))
                    return len(repos)

                def fake_docs(folder: Path, owner: str, repos: list[dict[str, str]]) -> FakeDocs:
                    return FakeDocs(owner=owner, repos=[r["name"] for r in repos])

                fresh_loop: asyncio.Task[Any] | None = None
                with (
                    patch("app.service.copy_docs", side_effect=fake_copy_docs),
                    patch("app.service.Docs", side_effect=fake_docs),
                ):
                    try:
                        fresh_loop = asyncio.create_task(svc.keep_docs_fresh())
                        await asyncio.wait_for(started_fresh.wait(), timeout=2.0)

                        # Switch repos while keep_docs_fresh()'s copy stays blocked.
                        await svc.use_repos("AOSSIE-Org", [{"name": "RepoNew", "branch": "main"}], None)
                        assert svc.refreshing is not None
                        await asyncio.wait_for(svc.refreshing, timeout=2.0)

                        self.assertEqual(svc.docs["repos"], ["RepoNew"])
                        self.assertEqual(svc.state["docs"]["files"], 1)

                        self.assertFalse(fresh_loop.done())
                        fresh_loop.cancel()
                        with self.assertRaises(asyncio.CancelledError):
                            await fresh_loop
                        fresh_loop = None
                    finally:
                        release_fresh.set()
                        pending = [
                            t for t in (fresh_loop, svc.refreshing)
                            if t is not None and not t.done()
                        ]
                        for t in pending:
                            t.cancel()
                        if pending:
                            await asyncio.gather(*pending, return_exceptions=True)

        asyncio.run(scenario())

    def test_keep_docs_fresh_cancellation_not_swallowed_after_replacement(self) -> None:
        """Cancelling keep_docs_fresh() after start_refresh() replaces its task must still cancel the loop."""
        async def scenario() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                svc = Service(Path(tmp), "http://localhost", secrets={})
                svc.config.save(owner="AOSSIE-Org", repos=[{"name": "SkillBot", "branch": "main"}])
                svc.state["online"] = True
                svc.session = object()
                started, release = asyncio.Event(), asyncio.Event()

                async def fake_copy_docs(
                    session: Any,
                    owner: str,
                    repos: list[dict[str, str]],
                    folder: Path,
                    progress: Callable[[int, int], None],
                ) -> int:
                    started.set()
                    await release.wait()
                    return len(repos)

                def fake_docs(folder: Path, owner: str, repos: list[dict[str, str]]) -> FakeDocs:
                    return FakeDocs(owner=owner, repos=[r["name"] for r in repos])

                fresh_loop: asyncio.Task[Any] | None = None
                with (
                    patch("app.service.copy_docs", side_effect=fake_copy_docs),
                    patch("app.service.Docs", side_effect=fake_docs),
                ):
                    try:
                        fresh_loop = asyncio.create_task(svc.keep_docs_fresh())
                        await asyncio.wait_for(started.wait(), timeout=2.0)

                        svc.start_refresh()
                        fresh_loop.cancel()
                        with self.assertRaises(asyncio.CancelledError):
                            await asyncio.wait_for(fresh_loop, timeout=2.0)
                        fresh_loop = None
                    finally:
                        release.set()
                        pending = [
                            t for t in (fresh_loop, svc.refreshing)
                            if t is not None and not t.done()
                        ]
                        for t in pending:
                            t.cancel()
                        if pending:
                            await asyncio.gather(*pending, return_exceptions=True)

        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
