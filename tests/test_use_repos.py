"""Tests for Service.use_repos()."""

import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

from app.service import Service


class UseReposTests(unittest.IsolatedAsyncioTestCase):
    async def test_closed_or_failing_socket_still_starts_refresh(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            svc = Service(Path(folder), "http://localhost:8787")
            started = asyncio.Event()

            async def fake_refresh() -> None:
                started.set()

            svc.refresh_docs = fake_refresh
            svc.socket = MagicMock(closed=True, send_json=AsyncMock())

            await svc.use_repos("org", [{"name": "repo", "branch": "main"}], "123")
            await asyncio.wait_for(started.wait(), timeout=1.0)
            svc.socket.send_json.assert_not_called()

            started.clear()
            svc.socket = MagicMock(
                closed=False,
                send_json=AsyncMock(side_effect=ConnectionResetError("closed")),
            )

            await svc.use_repos("org2", [{"name": "repo2", "branch": "main"}], "456")
            await asyncio.wait_for(started.wait(), timeout=1.0)
            self.assertEqual(svc.state["owner"], "org2")

    async def test_new_selection_cancels_previous_refresh_task(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            svc = Service(Path(folder), "http://localhost:8787")
            gate = asyncio.Event()
            calls = 0

            async def fake_refresh() -> None:
                nonlocal calls
                calls += 1
                if calls == 1:
                    await gate.wait()

            svc.refresh_docs = fake_refresh
            svc.socket = None

            await svc.use_repos("org1", [{"name": "r1", "branch": "main"}], None)
            first_task = svc.refreshing
            await asyncio.sleep(0)

            await svc.use_repos("org2", [{"name": "r2", "branch": "main"}], None)
            second_task = svc.refreshing
            await second_task
            await asyncio.sleep(0)

            self.assertTrue(first_task.cancelled())
            self.assertTrue(second_task.done())
            self.assertEqual(calls, 2)
