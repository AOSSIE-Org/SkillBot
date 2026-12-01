"""Offline context regressions using discord.py's real history iterator."""

from types import SimpleNamespace
import unittest

import discord

import bot


class FixtureThread(discord.abc.Messageable):
    """Replace Discord's HTTP boundary while retaining its pagination behavior."""

    id = 123

    def __init__(self, count: int = 10) -> None:
        self.messages = [
            {
                "id": str(i),
                "content": f"message-{i}",
                "author": SimpleNamespace(bot=False, display_name="Contributor"),
            }
            for i in range(1, count + 1)
        ]
        self.calls = []
        self.history_error = False
        self.reference_error = False
        self._state = SimpleNamespace(
            http=SimpleNamespace(logs_from=self.logs_from),
            create_message=lambda channel, data: SimpleNamespace(
                id=int(data["id"]), content=data["content"], author=data["author"]
            ),
        )

    async def _get_channel(self) -> "FixtureThread":
        return self

    async def logs_from(
        self,
        channel_id: int,
        limit: int,
        *,
        before: int | None = None,
        after: int | None = None,
    ) -> list[dict]:
        self.calls.append({"limit": limit, "before": before, "after": after})
        if self.history_error:
            raise RuntimeError("simulated history error")
        rows = self.messages
        if after is not None:
            rows = [row for row in rows if int(row["id"]) > after][:limit]
        else:
            rows = [row for row in rows if before is None or int(row["id"]) < before][
                -limit:
            ]
        # Discord returns an API page newest-first, including for an after query.
        return list(reversed(rows))

    async def fetch_message(self, message_id: int) -> SimpleNamespace:
        if self.reference_error:
            raise RuntimeError("simulated reference error")
        row = next(row for row in self.messages if int(row["id"]) == message_id)
        return self._state.create_message(channel=self, data=row)


class ConversationContextTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.thread = FixtureThread()
        self.author = SimpleNamespace(display_name="Contributor")
        self.current = SimpleNamespace(id=11, reference=None, channel=self.thread)

    async def context(self) -> str:
        return await bot._build_conversation_context(
            self.thread, self.author, "please explain the fix", self.current
        )

    async def test_uses_four_messages_immediately_before_current(self) -> None:
        context = await self.context()
        for i in (7, 8, 9, 10):
            self.assertIn(f"Contributor: message-{i}\n", context)
        for i in (1, 2, 3, 4, 5, 6):
            self.assertNotIn(f"Contributor: message-{i}\n", context)

    async def test_recent_messages_are_in_chronological_order(self) -> None:
        context = await self.context()
        positions = [context.index(f"message-{i}") for i in (7, 8, 9, 10)]
        self.assertEqual(positions, sorted(positions))

    async def test_current_and_newer_messages_are_excluded(self) -> None:
        self.thread = FixtureThread(count=15)
        self.current.channel = self.thread
        context = await self.context()
        self.assertIn("message-10", context)
        for i in (11, 12, 13, 14, 15):
            self.assertNotIn(f"message-{i}", context)
        self.assertEqual(
            self.thread.calls,
            [{"limit": bot.THREAD_HISTORY_LIMIT, "before": 11, "after": None}],
        )

    async def test_without_current_message_uses_latest_history(self) -> None:
        context = await bot._build_conversation_context(
            self.thread, self.author, "please explain the fix"
        )
        self.assertIn("message-7", context)
        self.assertIn("message-10", context)
        self.assertEqual(
            self.thread.calls,
            [{"limit": bot.THREAD_HISTORY_LIMIT, "before": None, "after": None}],
        )

    async def test_preserves_reference_outside_recent_window(self) -> None:
        self.current.reference = SimpleNamespace(message_id=2)
        context = await self.context()
        self.assertIn("Replied-to Message (from Contributor): message-2", context)
        self.assertIn("Contributor: message-7", context)
        self.assertIn("Contributor: message-10", context)
        self.assertIn("PRIMARY TAGGED QUESTION (from Contributor):", context)
        self.assertTrue(context.endswith("please explain the fix"))

    async def test_short_history_is_preserved(self) -> None:
        self.thread = FixtureThread(count=3)
        context = await self.context()
        for i in (1, 2, 3):
            self.assertIn(f"message-{i}", context)

    async def test_empty_history_returns_current_query(self) -> None:
        self.thread = FixtureThread(count=0)
        self.assertEqual(await self.context(), "please explain the fix")

    async def test_preserves_bot_labels_and_content_limits(self) -> None:
        self.thread.messages[8]["author"].bot = True
        self.thread.messages[9]["content"] = "x" * 400
        context = await self.context()
        self.assertIn("Bot: message-9", context)
        self.assertIn("Contributor: " + "x" * 250, context)
        self.assertNotIn("x" * 251, context)

    async def test_failed_reference_does_not_discard_recent_history(self) -> None:
        self.current.reference = SimpleNamespace(message_id=2)
        self.thread.reference_error = True
        with self.assertLogs(bot.logger, level="WARNING"):
            context = await self.context()
        self.assertIn("message-7", context)
        self.assertIn("message-10", context)

    async def test_failed_history_preserves_reference_and_current_query(self) -> None:
        self.current.reference = SimpleNamespace(message_id=2)
        self.thread.history_error = True
        with self.assertLogs(bot.logger, level="ERROR"):
            context = await self.context()
        self.assertIn("Replied-to Message (from Contributor): message-2", context)
        self.assertTrue(context.endswith("please explain the fix"))


if __name__ == "__main__":
    unittest.main()
