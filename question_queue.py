"""The questions waiting for an answer, kept on disk so a restart or crash loses none of them."""

import asyncio
import json
import logging
import os
from datetime import datetime, timezone
from pathlib import Path

import discord

logger = logging.getLogger("skillbot")


class QuestionQueue:
    """Queue of Discord messages, oldest first.

    A question stays in the state file until finish() is called, so one that was waiting or
    half-answered when the bot stopped is still there on the next start. Finished message IDs are
    remembered too, so scanning the channel again never answers the same question twice.
    """

    def __init__(self, path: Path):
        self._path = path
        # (position, message ID, message). The position is the message ID, or a later one for a retry.
        self._queue: asyncio.PriorityQueue[tuple[int, int, discord.Message]] = asyncio.PriorityQueue()
        self._running = asyncio.Event()
        self._running.set()
        self._queued: set[int] = set()  # in memory: waiting, or being answered right now
        self._pending: dict[int, int] = {}  # on disk: message ID -> channel or thread ID
        self._done: set[int] = set()  # on disk: finished message IDs
        self._issues: dict[int, str] = {}  # on disk: message ID -> URL of its GitHub issue, "" until known
        # On disk: every question from this message ID on is recorded here, so one that isn't
        # was never seen. Older ones may have been handled without a record.
        self.since = discord.utils.time_snowflake(datetime.now(timezone.utc))
        self._load()

    def _load(self) -> None:
        if not self._path.exists():
            return
        try:
            state = json.loads(self._path.read_text(encoding="utf-8"))
            pending = {int(m): int(c) for m, c in state["pending"].items()}
            done = {int(m) for m in state["done"]}
            issues = {int(m): str(url) for m, url in state["issues"].items()}
            since = int(state["since"])
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            backup = self._path.with_suffix(".unreadable")
            logger.error(f"Could not read {self._path}, starting with an empty queue. Keeping it as {backup}: {e}")
            try:
                os.replace(self._path, backup)
            except OSError as backup_error:
                logger.error(f"Could not keep {backup}: {backup_error}")
            return
        self._pending, self._done, self._issues, self.since = pending, done, issues, since

    def _save(self) -> None:
        state = {
            "since": self.since,
            "pending": self._pending,
            "done": sorted(self._done),
            "issues": self._issues,
        }
        tmp = self._path.with_suffix(".tmp")
        try:
            # Replace in one step, so a crash while writing can't leave a half-written file.
            tmp.write_text(json.dumps(state), encoding="utf-8")
            os.replace(tmp, self._path)
        except OSError as e:
            # The question is still queued in memory; only surviving a restart is at risk.
            logger.error(f"Could not save {self._path}: {e}")

    def is_known(self, message_id: int) -> bool:
        """True if the question is finished, queued, or left over from the previous run."""
        return message_id in self._done or message_id in self._pending

    def add(self, message: discord.Message) -> bool:
        """Queue a question. Returns False if it is already queued or finished."""
        if message.id in self._done or message.id in self._queued:
            return False
        self._queued.add(message.id)
        self._pending[message.id] = message.channel.id
        self._queue.put_nowait((message.id, message.id, message))
        self._save()
        return True

    async def next(self) -> discord.Message:
        """Wait for the oldest question. It stays pending until finish() is called."""
        while True:
            await self._running.wait()
            entry = await self._queue.get()
            if self._running.is_set():
                return entry[2]
            self._queue.put_nowait(entry)  # paused while waiting: an older one may still be added

    def pause(self) -> None:
        """Hand out no questions until resume(), so older ones can be added first."""
        self._running.clear()

    def resume(self) -> None:
        """Hand out questions again."""
        self._running.set()

    def retry(self, message: discord.Message) -> None:
        """Put a question that could not be answered behind everything asked until now."""
        self._queue.put_nowait((discord.utils.time_snowflake(datetime.now(timezone.utc)), message.id, message))

    def set_aside(self, message_id: int) -> None:
        """Stop trying for now. The question stays pending, so leftovers() returns it again."""
        self._queued.discard(message_id)

    def issue_for(self, message_id: int) -> str | None:
        """URL of the GitHub issue opened for a question, "" if that was started but its result
        is unknown, None if it was never started."""
        return self._issues.get(message_id)

    def record_issue(self, message_id: int, url: str = "") -> None:
        """Remember that an issue is being opened, and then its URL, so a retry opens no second one."""
        self._issues[message_id] = url
        self._save()

    def finish(self, *message_ids: int) -> None:
        """Mark questions as dealt with, so they are never queued again."""
        for message_id in message_ids:
            self._pending.pop(message_id, None)
            self._queued.discard(message_id)
            self._issues.pop(message_id, None)
            self._done.add(message_id)
        self._save()

    def leftovers(self) -> list[tuple[int, int]]:
        """(message ID, channel ID) of questions that are pending but not queued, oldest first."""
        return sorted((m, c) for m, c in self._pending.items() if m not in self._queued)

    def forget_before(self, cutoff: datetime) -> None:
        """Drop finished IDs older than the catch-up window, which are never scanned again."""
        oldest = discord.utils.time_snowflake(cutoff)
        self._done = {m for m in self._done if m >= oldest}
        self.since = max(self.since, oldest)
        self._save()

    def __len__(self) -> int:
        return len(self._queued)
