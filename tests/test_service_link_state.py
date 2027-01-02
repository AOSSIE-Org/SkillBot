"""Offline regression tests for clearing stale link state in app.service.Service (#165)."""

import asyncio
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from app.ai import AIProblem
from app.docs import Part
from app.service import RESTART_SECONDS, Service


class FakeSecrets:
    """In-memory stand-in for app.config.Secrets so tests never touch the OS keyring."""

    def __init__(self, initial: dict[str, str] | None = None) -> None:
        self._items: dict[str, str] = dict(initial or {})

    def get(self, name: str) -> str | None:
        return self._items.get(name)

    def set(self, name: str, value: str) -> None:
        self._items[name] = value

    def delete(self, name: str) -> None:
        self._items.pop(name, None)


class FakeSocket:
    """Minimal WebSocket stand-in capturing outbound JSON messages."""

    def __init__(self) -> None:
        self.closed: bool = False
        self.sent: list[dict[str, Any]] = []

    async def send_json(self, data: dict[str, Any]) -> None:
        self.sent.append(data)


class FakeDocs:
    """Minimal Docs stand-in returning a single part."""

    def find(self, question: str, max_chars: int = 7000) -> list[Part]:
        return [Part("Demo", "README.md", f"Docs for {question}", "https://example.com/README.md")]


class FakeAI:
    """Minimal AI stand-in exposing max_chars."""

    max_chars: int = 7000


class ServiceLinkStateTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.folder = Path(temp_dir.name)
        self.secrets = FakeSecrets({"relay": "old-token"})
        self.service = Service(self.folder, "http://127.0.0.1:1", secrets=self.secrets)
        self.service.token = "old-token"
        self.socket = FakeSocket()
        self.service.socket = self.socket
        self.service.docs = FakeDocs()  # type: ignore[assignment]
        self.service.config.save(ai="ollama")
        self.service.state["ollama"] = {"status": "ready"}
        self.service.ollama = FakeAI()  # type: ignore[assignment]
        self.service.state["server"] = {"name": "Server A", "channel_id": None, "channels": []}

    async def _start_answer_all(self) -> asyncio.Task[None]:
        task: asyncio.Task[None] = asyncio.create_task(self.service.answer_all())

        async def stop() -> None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        self.addAsyncCleanup(stop)
        return task

    async def test_unlink_clears_known_answers_and_queued_questions(self) -> None:
        self.service.known.update({1, 2})
        self.service.answers[1] = "Old answer from Server A"
        self.service.questions.put_nowait({"type": "question", "id": 2, "text": "Old queued question"})

        await self.service.on_message({"type": "server", "server": None})

        self.assertEqual(self.service.known, set())
        self.assertEqual(self.service.answers, {})
        self.assertTrue(self.service.questions.empty())
        self.assertIsNone(self.service.state["server"])

        await self.service.on_message(
            {"type": "server", "server": {"name": "Server B", "channel_id": None, "channels": []}}
        )
        await self.service.on_message({"type": "question", "id": 1, "text": "New question for Server B"})

        self.assertEqual(self.socket.sent, [])
        self.assertEqual(self.service.known, {1})
        self.assertEqual(self.service.questions.qsize(), 1)
        queued = self.service.questions.get_nowait()
        self.assertEqual(queued["text"], "New question for Server B")

    async def test_forget_token_clears_known_answers_and_queued_questions(self) -> None:
        self.service.known.update({1, 2})
        self.service.answers[1] = "Old answer before 401"
        self.service.questions.put_nowait({"type": "question", "id": 2, "text": "Old queued before 401"})

        await self.service.forget_token()

        self.assertIsNone(self.service.token)
        self.assertEqual(self.service.known, set())
        self.assertEqual(self.service.answers, {})
        self.assertTrue(self.service.questions.empty())

        await self.service.on_message({"type": "question", "id": 1, "text": "New question after re-register"})

        self.assertEqual(self.socket.sent, [])
        self.assertEqual(self.service.known, {1})
        self.assertEqual(self.service.questions.qsize(), 1)
        self.assertEqual(self.service.questions.get_nowait()["text"], "New question after re-register")

    async def test_in_flight_answer_after_unlink_is_discarded(self) -> None:
        started = asyncio.Event()
        release = asyncio.Event()

        async def slow_write_answer(*_args: Any, **_kwargs: Any) -> str:
            started.set()
            await release.wait()
            return "Stale answer for Server A"

        with patch("app.service.write_answer", side_effect=slow_write_answer):
            await self._start_answer_all()
            await self.service.on_message({"type": "question", "id": 1, "text": "Question before unlink"})
            await asyncio.wait_for(started.wait(), timeout=2)

            await self.service.on_message({"type": "server", "server": None})
            release.set()
            await asyncio.sleep(0.05)

        self.assertEqual(self.service.answers, {})
        self.assertEqual(self.service.known, set())
        self.assertTrue(self.service.questions.empty())
        self.assertEqual(self.socket.sent, [])
        self.assertFalse(self.service.state["answering"])

    async def test_in_flight_ai_problem_after_unlink_is_not_requeued(self) -> None:
        started = asyncio.Event()
        release = asyncio.Event()

        async def failing_write_answer(*_args: Any, **_kwargs: Any) -> str:
            started.set()
            await release.wait()
            raise AIProblem("Out of credit")

        with patch("app.service.write_answer", side_effect=failing_write_answer):
            await self._start_answer_all()
            await self.service.on_message({"type": "question", "id": 7, "text": "Question before unlink"})
            await asyncio.wait_for(started.wait(), timeout=2)

            await self.service.on_message({"type": "server", "server": None})
            release.set()
            await asyncio.sleep(0.05)

        self.assertTrue(self.service.questions.empty())
        self.assertEqual(self.service.answers, {})
        self.assertIsNone(self.service.state["problem"])
        self.assertFalse(self.service.state["answering"])

    async def test_in_flight_unexpected_error_after_unlink_is_not_requeued(self) -> None:
        started = asyncio.Event()
        release = asyncio.Event()

        async def crashing_write_answer(*_args: Any, **_kwargs: Any) -> str:
            started.set()
            await release.wait()
            raise RuntimeError("boom")

        with patch("app.service.write_answer", side_effect=crashing_write_answer), \
             patch("app.service.RESTART_SECONDS", 0.01):
            await self._start_answer_all()
            await self.service.on_message({"type": "question", "id": 8, "text": "Question before unlink"})
            await asyncio.wait_for(started.wait(), timeout=2)

            await self.service.on_message({"type": "server", "server": None})
            release.set()
            await asyncio.sleep(0.05)

        self.assertTrue(self.service.questions.empty())
        self.assertEqual(self.service.answers, {})
        self.assertFalse(self.service.state["answering"])

    async def test_unlink_during_retry_backoff_does_not_requeue(self) -> None:
        real_sleep = asyncio.sleep
        in_backoff = asyncio.Event()
        release_backoff = asyncio.Event()

        async def crashing_write_answer(*_args: Any, **_kwargs: Any) -> str:
            raise RuntimeError("boom")

        async def gated_sleep(delay: float) -> None:
            if delay == RESTART_SECONDS:
                in_backoff.set()
                await release_backoff.wait()
                return
            await real_sleep(delay)

        with patch("app.service.write_answer", side_effect=crashing_write_answer), \
             patch("app.service.asyncio.sleep", side_effect=gated_sleep), \
             self.assertLogs("skillbot", "WARNING"):
            await self._start_answer_all()
            await self.service.on_message({"type": "question", "id": 9, "text": "Question before backoff unlink"})
            await asyncio.wait_for(in_backoff.wait(), timeout=2)

            self.assertTrue(self.service.state["answering"])
            await self.service.on_message({"type": "server", "server": None})
            release_backoff.set()

            async with asyncio.timeout(2):
                while self.service.state["answering"]:
                    await real_sleep(0)

        self.assertTrue(self.service.questions.empty())
        self.assertEqual(self.service.answers, {})
        self.assertFalse(self.service.state["answering"])

    async def test_normal_reconnect_preserves_known_and_answers(self) -> None:
        self.service.known.add(1)
        self.service.answers[1] = "Written answer awaiting confirmation"

        await self.service.on_message(
            {"type": "server", "server": {"name": "Server A", "channel_id": "50", "channels": []}}
        )

        self.assertEqual(self.service.known, {1})
        self.assertEqual(self.service.answers, {1: "Written answer awaiting confirmation"})

        await self.service.on_message({"type": "question", "id": 1, "text": "Question 1"})
        self.assertEqual(self.socket.sent, [{"type": "answer", "id": 1, "text": "Written answer awaiting confirmation"}])
        self.assertTrue(self.service.questions.empty())


if __name__ == "__main__":
    unittest.main()
