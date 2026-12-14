"""
Regression test for backlog re-processing on Discord reconnection (issue #58).

Covers the behaviours the fix adds to bot.py:
  * a message ID is claimed before work and completed only after a reply/issue is delivered
  * a failed message releases its claim so a later reconnect can retry it
  * the completed-ID cache stays bounded
  * an unreadable thread history is treated as "unknown", never as "unanswered"

Follows the same plain print-based convention as test_bot_routing.py /
test_link_and_issue_features.py (no pytest in this project) — run directly:

    venv/bin/python scripts/test_backlog_dedup.py

Everything here is offline: Discord objects are mocked, no network calls are made.
"""

import asyncio
import io
import logging
import sys
from pathlib import Path
from typing import Any, AsyncIterator, Callable
from unittest.mock import AsyncMock, Mock, patch

if sys.platform == "win32":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

bot_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(bot_root))

import bot

logger = logging.getLogger("skillbot.test_backlog_dedup")

PASSED = 0
FAILED = 0

BOT_USER_ID = 999
CHANNEL_ID = 1234


def check(label: str, condition: bool, detail: str = "") -> None:
    """Record a single assertion result and print a PASS/FAIL line."""
    global PASSED, FAILED
    if condition:
        PASSED += 1
        logger.info("  PASS  %s", label)
    else:
        FAILED += 1
        logger.info("  FAIL  %s  %s", label, f"- {detail}" if detail else "")


class _AsyncIter:
    """Minimal async iterator standing in for discord.py's history() result."""

    def __init__(self, items: list[Any]) -> None:
        self._items = list(items)

    def __aiter__(self) -> "_AsyncIter":
        return self

    async def __anext__(self) -> Any:
        if not self._items:
            raise StopAsyncIteration
        return self._items.pop(0)


def _reset_cache() -> None:
    """Clear the in-process claim/completed state between test sections."""
    bot._completed_message_ids.clear()
    bot._completed_message_order.clear()
    bot._in_flight_message_ids.clear()


def _make_message(msg_id: int, has_thread: bool = False, author_id: int = 42) -> Mock:
    """Build a Mock discord.Message with the given id, thread flag and author id."""
    msg = Mock()
    msg.id = msg_id
    msg.author = Mock(id=author_id, bot=False, name="contributor", display_name="Contributor")
    msg.flags = Mock(has_thread=has_thread)
    msg.guild = Mock()
    msg.content = "how do I contribute?"
    msg.created_at = bot.datetime.now(bot.timezone.utc)
    return msg


def _make_thread(replies: list[Mock]) -> Mock:
    """Build a Mock discord.Thread whose history() yields the given replies."""
    thread = Mock(spec=bot.discord.Thread)
    thread.history = Mock(return_value=_AsyncIter(replies))
    return thread


def section_1_claim_lifecycle() -> None:
    """Verify claim/complete/release semantics and the completed-cache bound."""
    logger.info("--- 1. Claim lifecycle (claim / complete / release / bound) ---")
    _reset_cache()

    check("unknown ID is claimable", bot._claim_message(1))
    check("claimed ID is in flight", 1 in bot._in_flight_message_ids)
    check("claimed ID cannot be claimed again", not bot._claim_message(1))

    bot._complete_message(1)
    check("completed ID is no longer in flight", 1 not in bot._in_flight_message_ids)
    check("completed ID is recorded", bot._was_message_completed(1))
    check("completed ID cannot be claimed again", not bot._claim_message(1))

    check("fresh ID is claimable", bot._claim_message(2))
    bot._release_message(2)
    check("released ID is no longer in flight", 2 not in bot._in_flight_message_ids)
    check("released ID is not completed", not bot._was_message_completed(2))
    check("released ID can be claimed again", bot._claim_message(2))
    bot._release_message(2)

    _reset_cache()
    limit = bot.PROCESSED_MESSAGE_CACHE_SIZE
    for i in range(limit + 5):
        bot._claim_message(i)
        bot._complete_message(i)
    check(
        f"completed cache stays bounded at {limit}",
        len(bot._completed_message_ids) == limit,
        f"size={len(bot._completed_message_ids)}",
    )
    check("oldest completed IDs evicted", not bot._was_message_completed(0))
    check("newest completed ID retained", bot._was_message_completed(limit + 4))


async def section_2_thread_has_bot_reply() -> None:
    """Verify _thread_has_bot_reply() returns True/False/None correctly."""
    logger.info("--- 2. _thread_has_bot_reply() tri-state result ---")
    fake_client = Mock()
    fake_client.user = Mock(id=BOT_USER_ID)

    with patch.object(bot, "client", fake_client):
        no_thread = _make_message(10, has_thread=False)
        check("no thread -> False", await bot._thread_has_bot_reply(no_thread) is False)

        answered = _make_message(11, has_thread=True)
        answered.guild.get_thread = Mock(
            return_value=_make_thread([Mock(author=Mock(id=BOT_USER_ID))])
        )
        check("thread with bot reply -> True", await bot._thread_has_bot_reply(answered) is True)

        unanswered = _make_message(12, has_thread=True)
        unanswered.guild.get_thread = Mock(
            return_value=_make_thread([Mock(author=Mock(id=42))])
        )
        check("thread without bot reply -> False", await bot._thread_has_bot_reply(unanswered) is False)

        broken = _make_message(13, has_thread=True)
        broken.guild.get_thread = Mock(side_effect=RuntimeError("rate limited"))
        check(
            "unreadable history -> None (not False)",
            await bot._thread_has_bot_reply(broken) is None,
        )


async def section_3_process_message_claim_states() -> None:
    """Verify process_message() claims before work and releases on a failed outcome."""
    _reset_cache()

    fake_client = Mock()
    fake_client.user = Mock(id=BOT_USER_ID)

    with patch.object(bot, "client", fake_client), patch.object(bot, "DISCORD_CHANNEL_ID_INT", CHANNEL_ID):
        # A fresh message blocks on the docs-sync event, proving the ID was claimed before
        # any real work started.
        msg = _make_message(20)
        msg.channel = Mock(id=CHANNEL_ID, parent_id=None)
        msg.mentions = []

        try:
            await asyncio.wait_for(bot.process_message(msg), timeout=0.2)
            check("fresh message blocks on initial sync", False, "returned instead of waiting")
        except asyncio.TimeoutError:
            check("fresh message blocks on initial sync", True)

        check("fresh message ID was claimed (in flight)", 20 in bot._in_flight_message_ids)

        # A second delivery of the same message must return immediately without waiting.
        try:
            await asyncio.wait_for(bot.process_message(msg), timeout=0.2)
            check("duplicate delivery returns immediately", True)
        except asyncio.TimeoutError:
            check("duplicate delivery returns immediately", False, "blocked instead of skipping")

        # A failed outcome (archived/locked thread) must release the claim so a reconnect
        # can retry it, rather than leaving the message permanently skipped.
        locked = _make_message(21)
        locked.channel = Mock(spec=bot.discord.Thread, id=CHANNEL_ID, parent_id=CHANNEL_ID)
        locked.channel.archived = True
        locked.channel.locked = False
        locked.mentions = []

        with patch.object(bot, "initial_sync_done", _set_event()):
            await bot.process_message(locked)

        check("failed message released its claim", 21 not in bot._in_flight_message_ids)
        check("failed message is not completed", not bot._was_message_completed(21))
        check("failed message can be claimed again", bot._claim_message(21))
        bot._release_message(21)


def _set_event() -> asyncio.Event:
    """Return an already-set asyncio.Event so process_message() does not block on sync."""
    ev = asyncio.Event()
    ev.set()
    return ev


async def section_4_backlog_scan_skips_completed() -> None:
    """Verify on_ready() skips completed messages and only processes the rest."""
    _reset_cache()

    already_done = _make_message(30)
    fresh = _make_message(31)
    bot._claim_message(30)
    bot._complete_message(30)

    channel = Mock()

    def history_side_effect(**kwargs: Any) -> _AsyncIter:
        # First call looks for the last bot message; the second lists candidates.
        if kwargs.get("limit") == 50:
            return _AsyncIter([])
        return _AsyncIter([already_done, fresh])

    channel.history = Mock(side_effect=history_side_effect)

    fake_client = Mock()
    fake_client.user = Mock(id=BOT_USER_ID, name="skillbot")
    fake_client.fetch_channel = AsyncMock(return_value=channel)

    processed = AsyncMock()

    with patch.object(bot, "client", fake_client), \
         patch.object(bot, "DISCORD_CHANNEL_ID_INT", CHANNEL_ID), \
         patch.object(bot, "wait_for_ollama", AsyncMock()), \
         patch.object(bot, "process_message", processed), \
         patch.object(bot, "context_sync_task", Mock()):
        await bot.on_ready()

    check("process_message called once", processed.await_count == 1, f"calls={processed.await_count}")
    if processed.await_count == 1:
        check(
            "only the unprocessed message was handled",
            processed.await_args.args[0].id == 31,
            f"got id={processed.await_args.args[0].id}",
        )


async def section_5_backlog_scan_skips_unknown_history() -> None:
    """Verify on_ready() skips messages whose thread history cannot be read."""
    _reset_cache()

    broken = _make_message(40, has_thread=True)
    broken.guild.get_thread = Mock(side_effect=RuntimeError("rate limited"))

    channel = Mock()

    def history_side_effect(**kwargs: Any) -> _AsyncIter:
        if kwargs.get("limit") == 50:
            return _AsyncIter([])
        return _AsyncIter([broken])

    channel.history = Mock(side_effect=history_side_effect)

    fake_client = Mock()
    fake_client.user = Mock(id=BOT_USER_ID, name="skillbot")
    fake_client.fetch_channel = AsyncMock(return_value=channel)

    processed = AsyncMock()

    with patch.object(bot, "client", fake_client), \
         patch.object(bot, "DISCORD_CHANNEL_ID_INT", CHANNEL_ID), \
         patch.object(bot, "wait_for_ollama", AsyncMock()), \
         patch.object(bot, "process_message", processed), \
         patch.object(bot, "context_sync_task", Mock()):
        await bot.on_ready()

    check(
        "unreadable history is not treated as unanswered",
        processed.await_count == 0,
        f"calls={processed.await_count}",
    )


async def main() -> None:
    """Run all sections and exit non-zero on any failure."""
    section_1_claim_lifecycle()
    await section_2_thread_has_bot_reply()
    await section_3_process_message_claim_states()
    await section_4_backlog_scan_skips_completed()
    await section_5_backlog_scan_skips_unknown_history()

    logger.info("=== %d passed, %d failed ===", PASSED, FAILED)
    if FAILED:
        sys.exit(1)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    asyncio.run(main())
