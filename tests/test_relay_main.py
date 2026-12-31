"""Tests for relay startup cleanup when Discord connection or setup fails."""

import asyncio
import sqlite3
import tempfile
import unittest
from pathlib import Path
from typing import Self
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp

from relay import __main__ as relay_main
from relay.store import Store


class RelayMainCleanupTests(unittest.IsolatedAsyncioTestCase):
    async def test_connect_failure_cancels_opener_and_closes_store_and_socket(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            door = MagicMock()
            created_stores: list[Store] = []
            ready_event = asyncio.Event()

            def make_store(path: str) -> Store:
                store = Store(path)
                created_stores.append(store)
                return store

            class FakeBot:
                def __init__(self, store: Store) -> None:
                    self.store = store
                    self.relay = None

                async def __aenter__(self) -> Self:
                    return self

                async def __aexit__(self, *args: object) -> None:
                    return None

                async def login(self, token: str) -> None:
                    return None

                async def wait_until_ready(self) -> None:
                    await ready_event.wait()

                async def connect(self) -> None:
                    await asyncio.sleep(0)
                    raise aiohttp.ClientConnectionError("network down")

            fake_runner = MagicMock()
            fake_runner.setup = AsyncMock()
            fake_runner.cleanup = AsyncMock()
            fake_site = MagicMock()
            fake_site.start = AsyncMock()

            env = {
                "DISCORD_CLIENT_ID": "cid",
                "DISCORD_CLIENT_SECRET": "sec",
                "DISCORD_BOT_TOKEN": "tok",
            }
            baseline_tasks = set(asyncio.all_tasks())
            with (
                patch.object(relay_main, "load_dotenv"),
                patch.dict("os.environ", env, clear=True),
                patch.object(relay_main, "place", return_value=("http://localhost:8787", "127.0.0.1", 8787, Path(tmp))),
                patch.object(relay_main, "reserve", return_value=door),
                patch.object(relay_main, "Store", side_effect=make_store),
                patch.object(relay_main, "SkillBotDiscord", FakeBot),
                patch.object(relay_main, "Relay"),
                patch.object(relay_main.web, "AppRunner", return_value=fake_runner),
                patch.object(relay_main.web, "SockSite", return_value=fake_site),
                self.assertRaises(aiohttp.ClientConnectionError),
            ):
                await relay_main.main()

            leaked = set(asyncio.all_tasks()) - baseline_tasks
            self.assertEqual(leaked, set())
            fake_runner.cleanup.assert_awaited_once()
            door.close.assert_called_once()
            self.assertEqual(len(created_stores), 1)
            with self.assertRaises(sqlite3.ProgrammingError):
                created_stores[0].db.execute("SELECT 1")

    async def test_runner_setup_failure_closes_store_and_socket(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            door = MagicMock()
            created_stores: list[Store] = []

            def make_store(path: str) -> Store:
                store = Store(path)
                created_stores.append(store)
                return store

            fake_runner = MagicMock()
            fake_runner.setup = AsyncMock(side_effect=RuntimeError("setup boom"))
            fake_runner.cleanup = AsyncMock()

            env = {
                "DISCORD_CLIENT_ID": "cid",
                "DISCORD_CLIENT_SECRET": "sec",
                "DISCORD_BOT_TOKEN": "tok",
            }
            with (
                patch.object(relay_main, "load_dotenv"),
                patch.dict("os.environ", env, clear=True),
                patch.object(relay_main, "place", return_value=("http://localhost:8787", "127.0.0.1", 8787, Path(tmp))),
                patch.object(relay_main, "reserve", return_value=door),
                patch.object(relay_main, "Store", side_effect=make_store),
                patch.object(relay_main, "SkillBotDiscord"),
                patch.object(relay_main, "Relay"),
                patch.object(relay_main.web, "AppRunner", return_value=fake_runner),
                self.assertRaisesRegex(RuntimeError, "setup boom"),
            ):
                await relay_main.main()

            fake_runner.cleanup.assert_not_awaited()
            door.close.assert_called_once()
            self.assertEqual(len(created_stores), 1)
            with self.assertRaises(sqlite3.ProgrammingError):
                created_stores[0].db.execute("SELECT 1")


if __name__ == "__main__":
    unittest.main()
