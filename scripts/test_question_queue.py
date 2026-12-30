"""
Checks that no question is lost: missed while offline, interrupted by a crash, or asked while
Ollama is down. Discord and Ollama are faked, so this is safe to run while the bot is running:

    venv/Scripts/python.exe scripts/test_question_queue.py
"""

import asyncio
import io
import json
import sys
import tempfile
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

if sys.platform == "win32":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

bot_root = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(bot_root))

import discord

import bot
from question_queue import QuestionQueue

PASSED = 0
FAILED = 0
CHANNEL_ID = 100
BOT_USER = SimpleNamespace(id=1, name="bot", bot=True)
PERSON = SimpleNamespace(id=2, name="asker", display_name="Asker", bot=False)


def check(label: str, condition: bool, detail: str = ""):
    global PASSED, FAILED
    if condition:
        PASSED += 1
        print(f"  PASS  {label}")
    else:
        FAILED += 1
        print(f"  FAIL  {label}  {('- ' + detail) if detail else ''}")


def fake_history(messages):
    """channel.history() with discord.py's rules: with oldest_first, `limit` keeps the oldest."""

    def history(limit=100, after=None, before=None, oldest_first=None):
        async def iterate():
            found = sorted((m for m in messages if after is None or m.created_at > after), key=lambda m: m.id)
            newest_first = not (after is not None if oldest_first is None else oldest_first)
            if newest_first:
                found.reverse()
            for m in found[:limit]:
                yield m

        return iterate()

    return history


class FakeDiscord:
    def __init__(self):
        self.messages, self.threads = [], []
        self.channel = Mock(spec=discord.TextChannel, id=CHANNEL_ID)
        self.channel.history = fake_history(self.messages)
        self.channel.guild.active_threads = AsyncMock(side_effect=lambda: list(self.threads))
        self.channel.fetch_message = AsyncMock(side_effect=self._fetch_from(self.messages))
        self.client = Mock(user=BOT_USER)
        self.client.get_channel = lambda channel_id: None
        self.client.fetch_channel = AsyncMock(side_effect=self._fetch_channel)

    @staticmethod
    def _fetch_from(messages):
        def fetch(message_id):
            for m in messages:
                if m.id == message_id:
                    return m
            raise discord.NotFound(Mock(status=404, reason=""), "unknown message")

        return fetch

    def _fetch_channel(self, channel_id):
        for c in [self.channel, *self.threads]:
            if c.id == channel_id:
                return c
        raise discord.NotFound(Mock(status=404, reason=""), "unknown channel")

    def post(self, minutes_ago, text="question", author=PERSON, thread=None, kind=discord.MessageType.default):
        created_at = datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)
        message = SimpleNamespace(
            id=discord.utils.time_snowflake(created_at), created_at=created_at, content=text, author=author,
            type=kind, mentions=[], channel=thread or self.channel, guild=self.channel.guild,
            flags=SimpleNamespace(has_thread=False),
        )
        (thread.log if thread else self.messages).append(message)
        if thread:
            thread.last_message_id = max(thread.last_message_id, message.id)
        return message

    def open_thread(self, message):
        thread = Mock(spec=discord.Thread, id=message.id, parent_id=CHANNEL_ID, last_message_id=message.id)
        thread.log = []
        thread.history = fake_history(thread.log)
        thread.fetch_message = AsyncMock(side_effect=self._fetch_from(thread.log))
        thread.send = AsyncMock()
        message.flags.has_thread = True
        self.threads.append(thread)
        return thread


@asynccontextmanager
async def bot_run(server, folder, process, ollama=None):
    """One run of the bot, from start until it is stopped. State files survive in `folder`."""
    ready = asyncio.Event()
    ready.set()
    with (
        patch.object(bot, "client", server.client),
        patch.object(bot, "DISCORD_CHANNEL_ID_INT", CHANNEL_ID),
        patch.object(bot, "question_queue", QuestionQueue(folder / "queue_state.json")),
        patch.object(bot, "GAP_LOG_PATH", folder / "gap_log.jsonl"),
        patch.object(bot, "initial_sync_done", ready),
        patch.object(bot, "wait_for_ollama", ollama or AsyncMock()),
        patch.object(bot, "process_message", process),
    ):
        worker = asyncio.create_task(bot.answer_queued_questions())
        try:
            yield
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)


async def drained():
    async def wait():
        while len(bot.question_queue):
            await asyncio.sleep(0)

    await asyncio.wait_for(wait(), 5)


def recorder():
    seen = []

    async def process(message):
        seen.append(message.id)

    return seen, process


def refused(status=403):
    kind = discord.Forbidden if status == 403 else discord.HTTPException
    return kind(Mock(status=status, reason=""), "refused")


def gap_reasons(folder):
    path = folder / "gap_log.jsonl"
    if not path.exists():
        return []
    return [json.loads(line)["reason"] for line in path.read_text(encoding="utf-8").splitlines() if line]


async def section_1_missed_while_offline(folder):
    print("\n--- 1. Questions posted while the bot was offline ---")
    server = FakeDiscord()
    server.post(60 * 30, "older than 24 hours")
    asked = [server.post(600 - i * 10) for i in range(25)]
    server.post(5, "Asker joined", kind=discord.MessageType.new_member)

    answered = server.post(700)
    thread = server.open_thread(answered)
    server.post(699, "answer", author=BOT_USER, thread=thread)
    follow_up = server.post(20, "and on Windows?", thread=thread)

    seen, process = recorder()
    async with bot_run(server, folder, process):
        await bot.queue_missed_questions()
        await drained()
        expected = [m.id for m in asked] + [follow_up.id]
        check("all 25 channel questions and the thread follow-up are answered, oldest first",
              seen == sorted(expected), f"{len(seen)} of {len(expected)}")
        check("the question that already has an answer is skipped", answered.id not in seen)
        await bot.queue_missed_questions()
        await drained()
        check("a reconnect answers nothing twice", len(seen) == len(expected), str(len(seen)))

    seen, process = recorder()
    async with bot_run(server, folder, process):
        await bot.queue_missed_questions()
        await drained()
        check("a restart answers nothing twice", seen == [], str(len(seen)))


async def section_2_crash(folder):
    print("\n--- 2. Bot stopped in the middle of an answer ---")
    server = FakeDiscord()
    first, second = server.post(10, "first"), server.post(9, "second")
    started = asyncio.Event()

    async def hang(message):
        started.set()
        await asyncio.Event().wait()

    async with bot_run(server, folder, hang):
        await bot.on_message(first)
        await bot.on_message(second)
        await started.wait()
    # The unfinished answer left a bot message in the thread; it must not count as answered.
    server.post(8, "still in the queue", author=BOT_USER, thread=server.open_thread(first))

    seen, process = recorder()
    async with bot_run(server, folder, process):
        await bot.queue_missed_questions()
        await drained()
        check("both the interrupted and the waiting question are answered", seen == [first.id, second.id], str(seen))

    deleted = server.post(3, "deleted while waiting")
    async with bot_run(server, folder, hang):
        await bot.on_message(deleted)
    server.messages.remove(deleted)
    seen, process = recorder()
    async with bot_run(server, folder, process):
        await bot.queue_missed_questions()
        await drained()
        check("a question deleted in the meantime is dropped", seen == [] and not bot.question_queue.leftovers())


async def section_3_model_down(folder):
    print("\n--- 3. Ollama fails or is off ---")
    server = FakeDiscord()
    question, other = server.post(10), server.post(9)
    thread = server.open_thread(question)
    calls = []

    async def fails_once(message):
        calls.append(message.id)
        if calls == [question.id]:
            raise bot.ModelUnavailable(thread, "unavailable")

    async with bot_run(server, folder, fails_once):
        await bot.on_message(question)
        await bot.on_message(other)
        await drained()
    check("a failed question goes behind the others and is tried again", calls == [question.id, other.id, question.id])
    check("the asker is told once that it is queued",
          thread.send.await_count == 1 and "in the queue" in thread.send.await_args.args[0])
    check("a question answered on the retry is not logged as a gap", gap_reasons(folder) == [])

    broken = server.post(8)
    thread = server.open_thread(broken)

    async def always_fails(message):
        raise bot.ModelUnavailable(thread, "unavailable")

    async with bot_run(server, folder, always_fails):
        await bot.on_message(broken)
        await drained()
    check("after the last attempt the asker is told, and the gap is logged",
          thread.send.await_args.args[0] == "unavailable" and gap_reasons(folder) == ["ollama_unavailable"])

    waiting, old = server.post(7), server.post(60 * 30)
    back_up = asyncio.Event()
    seen, process = recorder()
    async with bot_run(server, folder, process, ollama=back_up.wait):
        await bot.on_message(old)
        await bot.on_message(waiting)
        await asyncio.sleep(0.05)
        check("nothing is answered while Ollama is off", seen == [] and len(bot.question_queue) == 2)
        back_up.set()
        await drained()
    check("the question is answered once Ollama is back", seen == [waiting.id], str(seen))
    check("one that waited over 24 hours is logged instead", gap_reasons(folder)[-1] == "expired_in_queue")

    late = server.post(6)
    seen, process = recorder()
    # First the check at startup, then two waits that time out, then Ollama is back.
    ollama = AsyncMock(side_effect=[False, False, False, True])
    with patch.object(bot, "OLLAMA_RECHECK_SECONDS", 0):
        async with bot_run(server, folder, process, ollama=ollama):
            await bot.on_message(late)
            await drained()
    check("a question outlasts OLLAMA_WAIT_TIMEOUT_SECONDS", seen == [late.id] and ollama.await_count == 4)


async def section_4_model_failure_reaches_queue(folder):
    print("\n--- 4. process_message reports a model failure instead of posting it as the answer ---")
    server = FakeDiscord()
    thread = server.open_thread(server.post(10))
    thread.name, thread.archived, thread.locked = "Demo", False, False
    question = server.post(5, "how do I install Demo?", thread=thread)
    process = bot.process_message
    for label, repo, text in [
        ("answer", "Demo", "how do I install Demo?"),
        ("clarification", None, "hello"),
        ("issue draft", "Demo", "create an issue for this"),
    ]:
        question.content = text
        with (
            patch.object(bot, "client", server.client),
            patch.object(bot, "GAP_LOG_PATH", folder / "gap_log.jsonl"),
            patch.object(bot, "get_available_repos", return_value=["Demo"]),
            patch.object(bot, "_resolve_repo", AsyncMock(return_value=(repo, "Query Keywords", None))),
            patch.object(bot, "_build_conversation_context", AsyncMock(return_value=text)),
            patch.object(bot, "load_skill_context", return_value="guidance"),
            patch.object(bot, "get_repo_full_name", return_value="org/Demo"),
            patch.object(bot, "extract_and_fetch_external_links", AsyncMock(return_value="")),
            patch.object(bot, "load_repo_context", return_value="--- README.md ---\ninstall it"),
            patch.object(bot, "generate_ollama_response", AsyncMock(return_value=("unavailable", True))) as model,
        ):
            try:
                await process(question)
                raised = False
            except bot.ModelUnavailable:
                raised = True
            check(f"{label}: raises ModelUnavailable, sends nothing", raised and thread.send.await_count == 0)

            model.return_value = ("TITLE: a\nBODY: b", False)
            with (
                patch.object(thread, "send", AsyncMock(side_effect=refused())),
                patch.object(bot, "create_github_issue", AsyncMock(return_value="https://issue")),
                patch.object(bot, "question_queue", QuestionQueue(folder / "queue_state.json")),
            ):
                try:
                    await process(question)
                    raised = False
                except discord.Forbidden:
                    raised = True
            check(f"{label}: a reply Discord refuses is reported, not swallowed", raised)


async def section_5_robustness(folder):
    print("\n--- 5. Bad input ---")
    server = FakeDiscord()
    bad, good = server.post(10), server.post(9)
    seen = []

    async def process(message):
        if message is bad:
            raise RuntimeError("boom")
        seen.append(message.id)

    async with bot_run(server, folder, process):
        await bot.on_message(bad)
        await bot.on_message(good)
        await bot.on_message(good)
        await bot.on_message(server.post(8, author=BOT_USER))
        await drained()
    check("one failing question doesn't stop the next; duplicates and bots are ignored", seen == [good.id], str(seen))
    check("the failure is logged as a gap", gap_reasons(folder) == ["processing_error: boom"])

    server = FakeDiscord()
    unclear = server.post(7)
    server.open_thread(unclear)
    fetch_channel = server.client.fetch_channel.side_effect

    def thread_fails(channel_id):
        if channel_id == unclear.id:
            raise discord.HTTPException(Mock(status=503, reason=""), "unavailable")
        return fetch_channel(channel_id)

    seen, process = recorder()
    async with bot_run(server, folder, process):
        server.client.fetch_channel.side_effect = thread_fails
        await bot.queue_missed_questions()
        await drained()
        check("a question whose thread can't be read is not answered, in case it already was", seen == [])
        server.client.fetch_channel.side_effect = fetch_channel
        await bot.queue_missed_questions()
        await drained()
        check("the next scan picks it up", seen == [unclear.id], str(seen))

    state = folder / "queue_state.json"
    for text in ("{broken", "[]", '{"pending": 3, "done": []}'):
        state.write_text(text, encoding="utf-8")
        check(f"unreadable queue file {text!r} starts empty", QuestionQueue(state).leftovers() == [])


async def section_6_delivery(folder):
    print("\n--- 6. Replies that can't be delivered ---")
    server = FakeDiscord()
    question, other = server.post(10), server.post(9)
    blocked, seen = True, []

    async def process(message):
        if blocked and message is question:
            raise refused()
        seen.append(message.id)

    async with bot_run(server, folder, process):
        await bot.on_message(question)
        await bot.on_message(other)
        await drained()
        check("an undelivered answer isn't marked as done and doesn't block others",
              seen == [other.id] and bot.question_queue.leftovers() == [(question.id, CHANNEL_ID)])
        blocked = False
        await bot.queue_missed_questions()
        await drained()
        check("it is answered after the next reconnect", seen == [other.id, question.id], str(seen))

        broken, good = server.post(8), server.post(7)

        async def fails(message):
            if message is broken:
                raise RuntimeError("boom")
            seen.append(message.id)

        with patch.object(bot, "process_message", fails), patch.object(bot, "GAP_LOG_PATH", folder):
            await bot.on_message(broken)
            await bot.on_message(good)
            await drained()
        check("an unwritable gap log doesn't stop the worker", seen[-1] == good.id)


async def section_7_recovery(folder):
    print("\n--- 7. Finding what was missed ---")
    long_ago = discord.utils.time_snowflake(datetime.now(timezone.utc) - timedelta(hours=20))
    server = FakeDiscord()
    parent = server.post(100)
    thread = server.open_thread(parent)
    never_seen = server.post(50, "missed", thread=thread)
    server.post(40, "answer to someone else", author=BOT_USER, thread=thread)
    seen, process = recorder()
    async with bot_run(server, folder, process):
        bot.question_queue.since = long_ago
        bot.question_queue.finish(parent.id)
        await bot.queue_missed_questions()
        await drained()
    check("a missed thread question is answered even if the bot replied to a later one", seen == [never_seen.id])

    older, live = server.post(30), server.post(1)
    server.messages.remove(live)
    history = server.channel.history

    def live_during_scan(**kwargs):
        async def iterate():
            await bot.on_message(live)
            for _ in range(20):
                await asyncio.sleep(0)
            async for m in history(**kwargs):
                yield m

        return iterate()

    server.channel.history = live_during_scan
    seen, process = recorder()
    async with bot_run(server, folder, process):
        await asyncio.sleep(0)  # the worker is already waiting for a question
        await bot.queue_missed_questions()
        await drained()
    check("one that arrives during the scan waits for older ones", seen == [older.id, live.id], str(seen))

    (folder / "queue_state.json").unlink()
    server = FakeDiscord()
    busy = server.post(100)
    thread = server.open_thread(busy)
    for i in range(20):
        server.post(90 - i, author=SimpleNamespace(id=3, bot=True), thread=thread)
    server.post(50, "answer", author=BOT_USER, thread=thread)
    seen, process = recorder()
    async with bot_run(server, folder, process):
        await bot.queue_missed_questions()
        await drained()
    check("without a record, an answer after 20 other messages is still found", seen == [], str(seen))


async def section_8_leftovers(folder):
    print("\n--- 8. Leftovers from the previous run ---")
    server = FakeDiscord()
    elsewhere = Mock(spec=discord.TextChannel, id=200)
    edited, hidden = server.post(10), server.post(9)
    for m in (edited, hidden):
        server.messages.remove(m)
        m.channel, m.mentions = elsewhere, [BOT_USER]
    elsewhere.fetch_message = AsyncMock(side_effect=lambda i: edited if i == edited.id else hidden)
    server.client.get_channel = lambda i: elsewhere if i == 200 else None

    async def hang(message):
        await asyncio.Event().wait()

    async with bot_run(server, folder, hang):
        await bot.on_message(edited)
        await bot.on_message(hidden)

    edited.mentions = []

    def no_access(message_id):
        if message_id == hidden.id:
            raise refused()
        return edited

    seen, process = recorder()
    async with bot_run(server, folder, process):
        with patch.object(elsewhere, "fetch_message", AsyncMock(side_effect=no_access)):
            await bot.queue_missed_questions()
            await drained()
        check("a message that no longer mentions the bot is dropped", bot.question_queue.is_known(edited.id)
              and seen == [] and bot.question_queue.leftovers() == [(hidden.id, 200)])
        await bot.queue_missed_questions()
        await drained()
        check("one the bot temporarily can't read is answered later", seen == [hidden.id], str(seen))

    state = folder / "queue_state.json"
    state.write_text("{broken", encoding="utf-8")
    QuestionQueue(state)
    check("an unreadable queue file is kept", (folder / "queue_state.unreadable").read_text(encoding="utf-8") == "{broken")


async def section_9_issues(folder):
    print("\n--- 9. One GitHub issue per request ---")
    server = FakeDiscord()
    thread = server.open_thread(server.post(10))
    request = server.post(5, "create an issue for this", thread=thread)
    state = folder / "queue_state.json"
    create = AsyncMock(return_value="https://issue/1")

    async def ask():
        # A new queue each time, as after a restart.
        with (
            patch.object(bot, "question_queue", QuestionQueue(state)),
            patch.object(bot, "get_repo_full_name", return_value="org/Demo"),
            patch.object(bot, "_build_conversation_context", AsyncMock(return_value="it crashes")),
            patch.object(bot, "generate_ollama_response", AsyncMock(return_value=("TITLE: a\nBODY: b", False))),
            patch.object(bot, "create_github_issue", create),
        ):
            await bot.handle_issue_creation_request(thread, PERSON, "Demo", request.content, request)

    thread.send.side_effect = refused(500)
    try:
        await ask()
    except discord.HTTPException:
        pass
    thread.send.side_effect = None
    await ask()
    check("if the link could not be posted, the retry posts it without a second issue",
          create.await_count == 1 and thread.send.await_args.args[0] == "Opened: https://issue/1")

    state.unlink()
    create.side_effect = asyncio.CancelledError  # the bot is stopped while GitHub creates it
    try:
        await ask()
    except asyncio.CancelledError:
        pass
    await ask()
    check("if the bot stopped while opening it, it asks to check instead of opening another",
          create.await_count == 2 and "may already exist" in thread.send.await_args.args[0])


async def main():
    for section in (section_1_missed_while_offline, section_2_crash, section_3_model_down,
                    section_4_model_failure_reaches_queue, section_5_robustness, section_6_delivery,
                    section_7_recovery, section_8_leftovers, section_9_issues):
        with tempfile.TemporaryDirectory() as folder:
            await section(Path(folder))
    print(f"\n{PASSED} passed, {FAILED} failed")
    sys.exit(1 if FAILED else 0)


if __name__ == "__main__":
    asyncio.run(main())
