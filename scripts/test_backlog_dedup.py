"""
Regression test for backlog re-processing on Discord reconnection (issue #58).

Covers the three behaviours the fix adds to bot.py:
  * a message ID is handled at most once per process, even across on_ready() re-runs
  * the processed-ID cache stays bounded
  * an unreadable thread history is treated as "unknown", never as "unanswered"

Follows the same plain print-based convention as test_bot_routing.py /
test_link_and_issue_features.py (no pytest in this project) — run directly:

    venv/bin/python scripts/test_backlog_dedup.py

Everything here is offline: Discord objects are mocked, no network calls are made.
"""

import asyncio
import io
import sys
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

if sys.platform == "win32":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

bot_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(bot_root))

import bot

PASSED = 0
FAILED = 0

BOT_USER_ID = 999
CHANNEL_ID = 1234


def check(label: str, condition: bool, detail: str = ""):
    global PASSED, FAILED
    if condition:
        PASSED += 1
        print(f"  PASS  {label}")
    else:
        FAILED += 1
        print(f"  FAIL  {label}  {('- ' + detail) if detail else ''}")


class _AsyncIter:
    """Minimal async iterator standing in for discord.py's history() result."""

    def __init__(self, items):
        self._items = list(items)

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self._items:
            raise StopAsyncIteration
        return self._items.pop(0)


def _reset_cache():
    bot._processed_message_ids.clear()
    bot._processed_message_order.clear()


def _make_message(msg_id: int, has_thread: bool = False, author_id: int = 42):
    msg = Mock()
    msg.id = msg_id
    msg.author = Mock(id=author_id, bot=False, name="contributor", display_name="Contributor")
    msg.flags = Mock(has_thread=has_thread)
    msg.guild = Mock()
    msg.created_at = bot.datetime.now(bot.timezone.utc)
    return msg


def _make_thread(replies):
    thread = Mock(spec=bot.discord.Thread)
    thread.history = Mock(return_value=_AsyncIter(replies))
    return thread


def section_1_processed_id_cache():
    print("\n--- 1. Processed-ID cache (mark / query / bound) ---")
    _reset_cache()

    check("unknown ID is not processed", not bot._was_message_processed(1))
    bot._mark_message_processed(1)
    check("marked ID is processed", bot._was_message_processed(1))
    check("other ID still unprocessed", not bot._was_message_processed(2))

    bot._mark_message_processed(1)
    check(
        "re-marking does not duplicate the order entry",
        len(bot._processed_message_order) == 1,
        f"order={len(bot._processed_message_order)}",
    )

    _reset_cache()
    limit = bot.PROCESSED_MESSAGE_CACHE_SIZE
    for i in range(limit + 5):
        bot._mark_message_processed(i)
    check(
        f"cache stays bounded at {limit}",
        len(bot._processed_message_ids) == limit,
        f"size={len(bot._processed_message_ids)}",
    )
    check("oldest IDs evicted", not bot._was_message_processed(0))
    check("newest ID retained", bot._was_message_processed(limit + 4))


async def section_2_thread_has_bot_reply():
    print("\n--- 2. _thread_has_bot_reply() tri-state result ---")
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


async def section_3_process_message_claims_id():
    print("\n--- 3. process_message() claims the ID before doing work ---")
    _reset_cache()

    fake_client = Mock()
    fake_client.user = Mock(id=BOT_USER_ID)

    with patch.object(bot, "client", fake_client), patch.object(bot, "DISCORD_CHANNEL_ID_INT", CHANNEL_ID):
        msg = _make_message(20)
        msg.channel = Mock(id=CHANNEL_ID, parent_id=None)
        msg.mentions = []

        # A fresh message blocks on the docs-sync event, which proves the ID was claimed
        # before any real work started.
        try:
            await asyncio.wait_for(bot.process_message(msg), timeout=0.2)
            check("fresh message blocks on initial sync", False, "returned instead of waiting")
        except asyncio.TimeoutError:
            check("fresh message blocks on initial sync", True)

        check("fresh message ID was claimed", bot._was_message_processed(20))

        # Second delivery of the same message must return immediately, without waiting.
        try:
            await asyncio.wait_for(bot.process_message(msg), timeout=0.2)
            check("duplicate delivery returns immediately", True)
        except asyncio.TimeoutError:
            check("duplicate delivery returns immediately", False, "blocked instead of skipping")


async def section_4_backlog_scan_skips_processed():
    print("\n--- 4. on_ready() backlog scan skips already-processed messages ---")
    _reset_cache()

    already_done = _make_message(30)
    fresh = _make_message(31)
    bot._mark_message_processed(30)

    channel = Mock()

    def history_side_effect(**kwargs):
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


async def section_5_backlog_scan_skips_unknown_history():
    print("\n--- 5. on_ready() skips messages whose thread history is unreadable ---")
    _reset_cache()

    broken = _make_message(40, has_thread=True)
    broken.guild.get_thread = Mock(side_effect=RuntimeError("rate limited"))

    channel = Mock()

    def history_side_effect(**kwargs):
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


async def main():
    section_1_processed_id_cache()
    await section_2_thread_has_bot_reply()
    await section_3_process_message_claims_id()
    await section_4_backlog_scan_skips_processed()
    await section_5_backlog_scan_skips_unknown_history()

    print(f"\n=== {PASSED} passed, {FAILED} failed ===")
    if FAILED:
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
