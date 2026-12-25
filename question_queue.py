"""The questions waiting for an answer, kept on disk so a restart or crash loses none of them."""

import asyncio
import json
import logging
import os
from datetime import datetime
from pathlib import Path

import discord

logger = logging.getLogger("skillbot")


class QuestionQueue:
    """First-in, first-out queue of Discord messages.

    A question stays in the state file until finish() is called, so one that was waiting or
    half-answered when the bot stopped is still there on the next start. Finished message IDs are
    remembered too, so scanning the channel again never answers the same question twice.
    """

    def __init__(self, path: Path):
        self._path = path
        self._queue: asyncio.Queue[discord.Message] = asyncio.Queue()
        self._queued: set[int] = set()  # in memory: waiting, or being answered right now
        self._pending: dict[int, int] = {}  # on disk: message ID -> channel or thread ID
        self._done: set[int] = set()  # on disk: finished message IDs
        self._load()

    def _load(self) -> None:
        if not self._path.exists():
            return
        try:
            state = json.loads(self._path.read_text(encoding="utf-8"))
            pending = {int(m): int(c) for m, c in state["pending"].items()}
            done = {int(m) for m in state["done"]}
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            logger.warning(f"Could not read {self._path}, starting with an empty queue: {e}")
            return
        self._pending, self._done = pending, done

    def _save(self) -> None:
        state = {"pending": self._pending, "done": sorted(self._done)}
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
        self._queue.put_nowait(message)
        self._save()
        return True

    async def next(self) -> discord.Message:
        """Wait for the next question. It stays pending until finish() is called."""
        return await self._queue.get()

    def retry(self, message: discord.Message) -> None:
        """Put a question that could not be answered at the back of the queue."""
        self._queue.put_nowait(message)

    def finish(self, *message_ids: int) -> None:
        """Mark questions as dealt with, so they are never queued again."""
        for message_id in message_ids:
            self._pending.pop(message_id, None)
            self._queued.discard(message_id)
            self._done.add(message_id)
        self._save()

    def leftovers(self) -> list[tuple[int, int]]:
        """(message ID, channel ID) of questions the previous run did not finish, oldest first."""
        return sorted((m, c) for m, c in self._pending.items() if m not in self._queued)

    def forget_before(self, cutoff: datetime) -> None:
        """Drop finished IDs older than the catch-up window, which are never scanned again."""
        oldest = discord.utils.time_snowflake(cutoff)
        self._done = {m for m in self._done if m >= oldest}
        self._save()

    def __len__(self) -> int:
        return len(self._queued)
