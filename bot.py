import os
import re
import json
import logging
import threading
import aiohttp
import discord
import httpx
import asyncio
import shutil
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from dotenv import load_dotenv
from repo_router import (
    get_available_repos,
    get_repo_from_thread_name,
    detect_repo_by_keywords,
    classify_repo_with_llm,
    load_repo_context,
    send_clarification_request,
    extract_and_fetch_external_links,
    get_repo_full_name,
    fetch_github_issue_comments,
    create_github_issue,
    README_FALLBACK_LABEL,
)
from repo_metadata import REPO_METADATA
from question_queue import QuestionQueue


# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger('skillbot')

# Load environment variables
load_dotenv()

DISCORD_TOKEN = os.getenv('DISCORD_TOKEN')
DISCORD_CHANNEL_ID = os.getenv('DISCORD_CHANNEL_ID')
DISCORD_CHANNEL_ID_INT = None
OLLAMA_MODEL = os.getenv('OLLAMA_MODEL', 'llama3.2')
ORG_NAME = os.getenv('ORG_NAME', '').strip()
# Hours between refreshes of repos/ from the repositories in repo_metadata.py. 0 = only the startup sync.
SYNC_INTERVAL_HOURS = float(os.getenv('SYNC_INTERVAL_HOURS', '24'))
# On startup, answer missed questions only if they are newer than this.
BACKLOG_MAX_AGE_HOURS = float(os.getenv('BACKLOG_MAX_AGE_HOURS', '24'))
# How long to wait for Ollama before logging what is wrong. Questions stay queued meanwhile.
OLLAMA_WAIT_TIMEOUT_SECONDS = float(os.getenv('OLLAMA_WAIT_TIMEOUT_SECONDS', '120'))
if not OLLAMA_WAIT_TIMEOUT_SECONDS >= 0:  # also catches nan, which would make the wait endless
    logger.warning(f"OLLAMA_WAIT_TIMEOUT_SECONDS must be 0 or more, got {OLLAMA_WAIT_TIMEOUT_SECONDS}; using 120.")
    OLLAMA_WAIT_TIMEOUT_SECONDS = 120.0
# How long each of those checks waits for Ollama to answer.
OLLAMA_PROBE_TIMEOUT_SECONDS = 5.0
# Pause between two of those waits while Ollama stays down.
OLLAMA_RECHECK_SECONDS = 10.0
SKILL_FILE_PATH = os.getenv('SKILL_FILE_PATH', '.clinerules')
OLLAMA_BASE_URL = "http://localhost:11434"
OLLAMA_URL = f"{OLLAMA_BASE_URL}/api/generate"
# Ollama's own runtime default measured via `ollama ps` on this machine (no num_ctx was set
# anywhere before this). Made explicit + tunable since it silently caps every request's
# system+prompt+response budget â€” raising it costs VRAM/RAM this machine is already tight on.
OLLAMA_NUM_CTX = int(os.getenv('OLLAMA_NUM_CTX', '4096'))
GAP_LOG_PATH = Path("gap_log.jsonl")
QUEUE_STATE_PATH = Path("queue_state.json")
MAX_RETRIES = 3
# How often a question goes through the queue when the model fails on it. Time spent waiting for
# Ollama to come back doesn't count, so an outage alone never uses these up.
MAX_ANSWER_ATTEMPTS = 2

# Initialize bot with intents
intents = discord.Intents.default()
intents.message_content = True
client = discord.Client(intents=intents)

# Lock to prevent Ollama requests from clashing
ollama_lock = asyncio.Lock()

question_queue = QuestionQueue(QUEUE_STATE_PATH)

# What discord.py raises when a message can't be delivered: refused by Discord, or no connection.
DELIVERY_ERRORS = (discord.HTTPException, aiohttp.ClientError, asyncio.TimeoutError)


class ModelUnavailable(Exception):
    """The local model gave no answer, so the question should be tried again later."""

    def __init__(self, thread: discord.Thread, user_message: str):
        super().__init__(user_message)
        self.thread = thread
        self.user_message = user_message


THREAD_HISTORY_LIMIT = 4  # Pull up to 3-4 preceding messages for immediate context in threads


def clean_bot_mention(content: str) -> str:
    """Remove a leading mention of the bot from the content."""
    if client.user:
        content = re.sub(
            rf'^\s*(?:<@!?{client.user.id}>\s*)+',
            '',
            content,
            count=1,
        )
    return content.strip()


def _gap_log_line(entry: dict) -> str:
    """Serialize one gap entry as an encoding-safe, single-line JSON record.

    `ensure_ascii=True` escapes non-ASCII and lone surrogates so every entry is valid UTF-8
    on disk, matching the legacy writer's encoding behavior.
    """
    return json.dumps(entry, ensure_ascii=True, default=str)


gap_log_thread_lock = threading.Lock()


@contextmanager
def _gap_log_exclusive(path: Path) -> Iterator[None]:
    """Serialize gap-log writes across threads and processes with a sidecar lock file.

    O_APPEND alone is not enough on Windows when several handles write at once, so
    writes take an exclusive byte lock on `gap_log.jsonl.lock` before appending.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_name(path.name + ".lock")
    with gap_log_thread_lock:
        with open(lock_path, "a+b") as lock_file:
            if os.name == "nt":
                import msvcrt
                deadline = time.monotonic() + 10
                while True:
                    lock_file.seek(0)
                    try:
                        msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
                        break
                    except OSError:
                        if time.monotonic() >= deadline:
                            raise
                        time.sleep(0.005)
            else:
                import fcntl
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                if os.name == "nt":
                    lock_file.seek(0)
                    msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)


def _trailing_gap_record(path: Path) -> tuple[int, bytes] | None:
    """Return `(offset, bytes)` of an unterminated trailing line, reading backwards in chunks.

    Returns `None` when the file is empty or already ends with a newline. Reading only the
    trailing chunk keeps this bounded even for large gap logs.
    """
    if not path.is_file():
        return None
    chunk_size = 65536
    with open(path, "rb") as f:
        f.seek(0, os.SEEK_END)
        end = f.tell()
        if end == 0:
            return None
        pieces: list[bytes] = []
        pos = end
        while pos > 0:
            start = max(0, pos - chunk_size)
            f.seek(start)
            pieces.append(f.read(pos - start))
            pos = start
            if b"\n" in pieces[-1]:
                break
        data = b"".join(reversed(pieces))
    cut = data.rfind(b"\n")
    if cut == len(data) - 1:
        return None
    return (end - len(data)) + cut + 1, data[cut + 1:]


def _recover_trailing_gap_record(path: Path) -> None:
    """Repair or quarantine an incomplete trailing JSON Lines record.

    Must be called while holding `_gap_log_exclusive(path)`. A complete record missing
    only its newline gets one; partial bytes are moved to `<path>.corrupt` and the file
    is truncated back to the last complete line so a later append cannot join onto them.
    """
    tail_info = _trailing_gap_record(path)
    if tail_info is None:
        return
    offset, tail = tail_info
    corrupt = path.with_name(path.name + ".corrupt")

    def quarantine() -> None:
        with open(corrupt, "ab") as f:
            f.write(tail if tail.endswith(b"\n") else tail + b"\n")
        with open(path, "r+b") as f:
            f.truncate(offset)
        logger.warning("Quarantined incomplete trailing gap-log record in %s", corrupt)

    try:
        text = tail.decode("utf-8")
    except UnicodeDecodeError:
        # A truncated multi-byte character is an incomplete record; quarantine the raw bytes
        # so subsequent appends can continue without losing the complete prefix.
        logger.warning("Invalid UTF-8 trailing gap-log record in %s, quarantining", path)
        quarantine()
        return
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        quarantine()
        return
    if not isinstance(parsed, dict):
        quarantine()
        return
    with open(path, "ab") as f:
        f.write(b"\n")


def _append_gap_line(line: str, path: Path) -> None:
    """Append one JSON Lines record (worker thread only)."""
    with _gap_log_exclusive(path):
        _recover_trailing_gap_record(path)
        with open(path, "a", encoding="utf-8") as f:
            f.write(line + "\n")


def _unused_backup_path(legacy: Path) -> Path:
    """Pick a non-existing `.migrated` backup name for the legacy gap log."""
    backup = legacy.with_name(legacy.name + ".migrated")
    counter = 1
    while backup.exists():
        backup = legacy.with_name(f"{legacy.name}.migrated.{counter}")
        counter += 1
    return backup


def _migrate_legacy_gap_log(path: Path | None = None) -> int:
    """Convert a legacy `gap_log.json` array into append-only `gap_log.jsonl` entries.

    All reads happen under the exclusive lock so concurrent migrations cannot use a stale
    snapshot. Entries already present in the JSON Lines file are skipped, and the legacy
    file is renamed to `gap_log.json.migrated` only after every entry has been appended,
    so a failure never loses history. Returns the number of entries copied.
    """
    target = GAP_LOG_PATH if path is None else Path(path)
    legacy = target.with_suffix(".json")
    if legacy == target:
        return 0
    try:
        with _gap_log_exclusive(target):
            if not legacy.is_file():
                return 0
            try:
                with open(legacy, "r", encoding="utf-8") as f:
                    entries = json.load(f)
            except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
                logger.warning("Could not read legacy gap log %s, leaving it untouched: %s", legacy, e)
                return 0
            if not isinstance(entries, list):
                logger.warning("Legacy gap log %s is not a JSON array, leaving it untouched", legacy)
                return 0

            _recover_trailing_gap_record(target)
            existing: set[str] = set()
            if target.is_file():
                try:
                    with open(target, "r", encoding="utf-8") as f:
                        for raw in f:
                            raw = raw.strip()
                            if not raw:
                                continue
                            try:
                                parsed = json.loads(raw)
                                existing.add(
                                    json.dumps(parsed, ensure_ascii=False, default=str, sort_keys=True)
                                )
                            except json.JSONDecodeError:
                                existing.add(raw)
                except (OSError, UnicodeDecodeError) as e:
                    logger.warning("Could not read %s to check migrated entries: %s", target, e)
                    return 0

            migrated = 0
            with open(target, "a", encoding="utf-8") as f:
                for entry in entries:
                    if not isinstance(entry, dict):
                        continue
                    key = json.dumps(entry, ensure_ascii=False, default=str, sort_keys=True)
                    if key in existing:
                        continue
                    f.write(_gap_log_line(entry) + "\n")
                    existing.add(key)
                    migrated += 1
            backup = _unused_backup_path(legacy)
            legacy.rename(backup)
    except (OSError, UnicodeError) as e:
        logger.error("Could not finish migrating %s, leaving it in place: %s", legacy, e)
        return 0
    logger.info(
        "Migrated %d gap entry/entries from %s to %s; legacy file kept as %s",
        migrated, legacy, target, backup,
    )
    return migrated


async def migrate_legacy_gap_log() -> int:
    """Migrate `gap_log.json` to the append-only log without blocking the event loop."""
    return await asyncio.to_thread(_migrate_legacy_gap_log)


gap_log_lock = asyncio.Lock()


async def _log_gap(query: str, reason: str, thread_id: int | None = None) -> None:
    """Record a question the bot could not answer. Never raises: a full disk or a locked file
    must not stop the bot from answering. Each call is one O(1) append to the JSON Lines log."""
    async with gap_log_lock:
        entry = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "query": query,
            "reason": reason,
        }
        if thread_id:
            entry["thread_id"] = thread_id
        try:
            await asyncio.to_thread(_migrate_legacy_gap_log)
            await asyncio.to_thread(_append_gap_line, _gap_log_line(entry), GAP_LOG_PATH)
        except Exception:
            logger.exception("Could not write %s, entry lost: %s", GAP_LOG_PATH, entry)
            return
    logger.info(f"Gap logged: {reason} â€” query: {query[:80]}")


def load_skill_context() -> str:
    """Load context from the local skill file."""
    try:
        if os.path.exists(SKILL_FILE_PATH):
            with open(SKILL_FILE_PATH, 'r', encoding='utf-8') as f:
                return f.read()
    except Exception as e:
        logger.error(f"Error loading skill file {SKILL_FILE_PATH}: {e}")
    return ""


async def generate_ollama_response(
    prompt: str,
    context: str,
    has_external_link: bool = False,
    context_label: str = "Repository Context & Guidelines",
) -> tuple[str, bool]:
    """Send prompt to local Ollama instance. Returns (response_text, used_llm_fallback)."""
    base_instructions = (
        f"You are an expert open-source maintainer and contributor assistant for {ORG_NAME}.\n"
        if ORG_NAME
        else "You are an expert open-source maintainer and contributor assistant.\n"
    )
    if has_external_link:
        # Only add PR/Issue-review framing when a link was actually fetched â€” otherwise it's
        # irrelevant noise competing for attention in every single answer.
        base_instructions += (
            "Guidelines:\n"
            "- When evaluating GitHub PR or Issue links provided by users (e.g., 'is this correct?'), review the PR's title, author, description, and changes against the repository goals.\n"
            "- Do NOT comment on trivial URL syntax or trailing slashes.\n"
            "- Provide a helpful, constructive, and direct answer regarding the validity and content of the PR/issue.\n"
        )
    if context:
        system_prompt = f"{base_instructions}\n{context_label}:\n{context}"
    else:
        system_prompt = base_instructions

    payload = {
        "model": OLLAMA_MODEL,
        "prompt": prompt,
        "system": system_prompt,
        "stream": False,
        "options": {"num_ctx": OLLAMA_NUM_CTX},
    }

    for attempt in range(1, MAX_RETRIES + 1):
        try:
            async with httpx.AsyncClient(timeout=120.0) as http_client:
                response = await http_client.post(OLLAMA_URL, json=payload)
                response.raise_for_status()
                data = response.json()
                text = data.get("response", "")
                if text:
                    return text, False  # False = Ollama succeeded, no fallback gap
                logger.warning(f"Empty Ollama response (attempt {attempt}/{MAX_RETRIES})")
        except httpx.TimeoutException:
            logger.error(f"Ollama timed out (attempt {attempt}/{MAX_RETRIES})")
        except httpx.HTTPStatusError as e:
            logger.error(f"Ollama HTTP error {e.response.status_code} (attempt {attempt}/{MAX_RETRIES}): {e}")
            if e.response.status_code == 404:
                err_msg = (
                    f"I'm sorry, the local Ollama model '{OLLAMA_MODEL}' was not found (HTTP 404).\n"
                    f"Please contact @karunpacholi0408 , @b.wp or run `ollama pull {OLLAMA_MODEL}` on your machine."
                )
                return err_msg, True
            elif 400 <= e.response.status_code < 500:
                err_msg = (
                    f"Local Ollama configuration or client error (HTTP {e.response.status_code}).\n"
                    f"Details: {e.response.text}"
                )
                return err_msg, True
        except httpx.RequestError as e:
            logger.error(f"Ollama unreachable (attempt {attempt}/{MAX_RETRIES}): {e}")
        except Exception as e:
            logger.error(f"Ollama error (attempt {attempt}/{MAX_RETRIES}): {e}")
        if attempt < MAX_RETRIES:
            await asyncio.sleep(2)

    return "I'm sorry, the local AI model is currently unavailable. Please try again later or ask a maintainer.", True


async def _build_conversation_context(thread: discord.Thread, current_author: discord.User, current_query: str, current_msg: discord.Message | None = None) -> str:
    """Pull up to 3-4 preceding messages for thread context, prioritizing the tagged current query and reply references."""
    history_parts = []

    # Check if current message is replying to another message via Discord reference
    if current_msg and current_msg.reference and current_msg.reference.message_id:
        try:
            ref_msg = await current_msg.channel.fetch_message(current_msg.reference.message_id)
            if ref_msg:
                ref_cleaned = clean_bot_mention(ref_msg.content)
                history_parts.append(f"Replied-to Message (from {ref_msg.author.display_name}): {ref_cleaned}")
        except Exception as e:
            logger.warning(f"Failed to fetch referenced message {current_msg.reference.message_id}: {e}")

    try:
        recent_messages = [
            msg
            async for msg in thread.history(
                limit=THREAD_HISTORY_LIMIT, before=current_msg, oldest_first=False
            )
        ]
        for msg in reversed(recent_messages):
            if current_msg and msg.id == current_msg.id:
                continue
            content_cleaned = clean_bot_mention(msg.content)
            if not content_cleaned:
                continue
            if msg.author.bot:
                history_parts.append(f"Bot: {content_cleaned[:250]}")
            else:
                history_parts.append(f"{msg.author.display_name}: {content_cleaned[:250]}")
    except Exception as e:
        logger.error(f"Error fetching thread history for {thread.id}: {e}")

    current_query_cleaned = clean_bot_mention(current_query)
    if history_parts:
        return (
            "Immediate preceding context (last 3-4 messages & reply target):\n" +
            "\n".join(history_parts[-5:]) +
            f"\n\nPRIMARY TAGGED QUESTION (from {current_author.display_name}): {current_query_cleaned}"
        )
    return current_query_cleaned


async def _get_or_create_thread(
    message: discord.Message, channel: discord.TextChannel, thread_prefix: str = "Unassigned"
) -> discord.Thread | None:
    """If message is already in a thread, return that thread. Otherwise create a new one.
    One thread per conversation â€” never reuses threads by user ID. Returns None on failure."""
    if isinstance(message.channel, discord.Thread):
        thread = message.channel
        if not thread.archived and not thread.locked:
            return thread
        logger.warning(f"Thread {thread.id} is archived/locked â€” creating a new one")
        return None  # cannot create thread from message already in a thread

    # If the message already has a thread attached to it, fetch and use it
    if message.flags.has_thread:
        try:
            thread = message.guild.get_thread(message.id) if message.guild else None
            if not thread:
                thread = await client.fetch_channel(message.id)
            if (
                isinstance(thread, discord.Thread)
                and not thread.archived
                and not thread.locked
            ):
                logger.info(
                    f"Reusing existing active thread {thread.id} from message object"
                )
                return thread
        except Exception as fetch_err:
            logger.error(
                f"Failed to fetch existing thread for message {message.id}: {fetch_err}"
            )

    try:
        author = message.author
        thread_name = f"{thread_prefix} | {author.display_name} â€” skill-bot chat"
        thread = await message.create_thread(
            name=thread_name[:100],
            auto_archive_duration=1440,  # 24 hours
        )
        logger.info(
            f"Created thread '{thread.name}' (ID: {thread.id}) for {author.name}"
        )
        return thread
    except discord.Forbidden:
        logger.error(f"Cannot create thread â€” missing permissions in channel {channel.id}")
    except discord.HTTPException as e:
        if e.code == 160004:
            logger.info(f"Thread already exists for message {message.id}. Attempting to retrieve it...")
            try:
                # Thread ID equals the message ID it was created from
                thread = message.guild.get_thread(message.id) if message.guild else None
                if not thread:
                    thread = await client.fetch_channel(message.id)
                if isinstance(thread, discord.Thread):
                    logger.info(f"Successfully retrieved existing thread {thread.id}")
                    return thread
            except Exception as fetch_err:
                logger.error(f"Failed to fetch existing thread for message {message.id}: {fetch_err}")
        else:
            logger.error(f"Discord API error creating thread: {e}")
    except Exception as e:
        logger.error(f"Unexpected error creating thread for {message.author.id}: {e}")
    return None


def is_query_covered(query: str) -> bool:
    """Check if the query contains keywords covered in .clinerules using word boundaries."""
    q = query.lower()

    # Predefined keyword maps based on .clinerules
    categories = {
        "setup": ["setup", "install", "run", "build", "clone", "docker", "env", "start", "dev server", "npm run dev"],
        "readme": ["readme", "read me", "documentation", "project name", "description", "user flow", "feature"],
        "contribute": ["contribute", "contributor", "fork", "pr", "pull request", "issue", "branch", "git", "onboarding"],
        "error": ["error", "exception", "bug", "fail", "crash", "issue", "logs", "broken", "debug", "not working"]
    }

    for cat, keywords in categories.items():
        for kw in keywords:
            # Use raw pattern and re.escape for safety, matching word boundaries for the keyword/phrase
            pattern = r'\b' + re.escape(kw) + r'\b'
            if re.search(pattern, q):
                return True
    return False


ISSUE_TRIGGER_PATTERN = re.compile(
    r"\b(?:create|open|file|raise|make)\s+(?:an?\s+)?(?:github\s+)?issue\b",
    re.IGNORECASE,
)


def is_issue_creation_request(query: str) -> bool:
    """Detect an EXPLICIT ask to open a GitHub issue. Only fires on the words a user actually
    typed â€” SkillBot never opens an issue on its own just because it hit a skill gap."""
    return bool(ISSUE_TRIGGER_PATTERN.search(query))


def parse_issue_draft(text: str) -> tuple[str | None, str | None]:
    """Parse the 'TITLE: ...\\nBODY: ...' format we ask the model to draft an issue in."""
    title_match = re.search(r"TITLE:\s*(.+)", text, re.IGNORECASE)
    body_match = re.search(r"BODY:\s*(.+)", text, re.DOTALL | re.IGNORECASE)
    title = title_match.group(1).strip() if title_match else None
    body = body_match.group(1).strip() if body_match else None
    return title, body


async def handle_issue_creation_request(
    thread: discord.Thread,
    author: discord.User,
    mapped_repo: str,
    cleaned_query: str,
    message: discord.Message,
) -> None:
    """Draft and open a GitHub issue from the surrounding discussion â€” never automatic, only
    reached when is_issue_creation_request() matched an explicit user ask."""
    repo_full_name = get_repo_full_name(mapped_repo)
    if not repo_full_name:
        await thread.send(
            f"I don't have a GitHub repo mapped for '{mapped_repo}', so I can't open an issue there."
        )
        return

    # Set if an earlier attempt was interrupted. Never open a second issue for the same request.
    earlier_issue = question_queue.issue_for(message.id)
    if earlier_issue is not None:
        await thread.send(
            f"Opened: {earlier_issue}"
            if earlier_issue
            else "I was interrupted while opening this issue, so it may already exist. Please check "
            f"https://github.com/{repo_full_name}/issues before asking again."
        )
        return

    # The trigger message itself ("create an issue for this") rarely contains the actual
    # problem â€” pull the last 3-4 messages so the real description is in view.
    context_text = await _build_conversation_context(thread, author, cleaned_query, message)

    # If an existing GitHub issue/PR is already part of this discussion, pull its comments too
    # rather than drafting from Discord lines alone.
    extra_comments = ""
    ref_match = re.search(
        r"https?://github\.com/([^/\s]+)/([^/\s]+)/(?:pull|issues)/(\d+)",
        f"{cleaned_query}\n{context_text}",
        re.IGNORECASE,
    )
    if ref_match:
        owner, repo, number = ref_match.groups()
        extra_comments = await fetch_github_issue_comments(owner, repo, number)

    draft_prompt = (
        "A contributor wants to open a GitHub issue based on the discussion below. "
        "Reply in EXACTLY this format, nothing else:\n"
        "TITLE: <a short, specific issue title>\n"
        "BODY: <a clear issue body describing the problem/request, using only what's in the discussion below>\n\n"
        f"Discussion:\n{context_text}\n\n{extra_comments}"
    )
    async with ollama_lock:
        draft_text, used_fallback = await generate_ollama_response(draft_prompt, "")

    if used_fallback:
        raise ModelUnavailable(thread, draft_text)

    title, body = parse_issue_draft(draft_text)
    if not title or not body:
        await thread.send(
            "I couldn't draft a clear issue from this discussion â€” could you restate the problem in one message?"
        )
        return

    body_with_attribution = f"{body}\n\n---\n_Requested by @{author.display_name} via Discord._"

    question_queue.record_issue(message.id)
    issue_url = await create_github_issue(repo_full_name, title[:256], body_with_attribution)
    if issue_url:
        question_queue.record_issue(message.id, issue_url)
        await thread.send(f"Opened: {issue_url}")
    else:
        await thread.send("Something went wrong creating the issue â€” please open it manually or ask a maintainer.")


DISCORD_MESSAGE_LIMIT = 2000


async def send_long(thread, text: str):
    """Send text as one or more messages, since Discord rejects messages over 2000 characters.
    Splits at paragraph or line breaks where possible."""
    chunks = []
    while len(text) > DISCORD_MESSAGE_LIMIT:
        cut = text.rfind("\n\n", 0, DISCORD_MESSAGE_LIMIT)
        if cut < DISCORD_MESSAGE_LIMIT // 2:
            cut = text.rfind("\n", 0, DISCORD_MESSAGE_LIMIT)
        if cut < DISCORD_MESSAGE_LIMIT // 2:
            cut = DISCORD_MESSAGE_LIMIT
        chunks.append(text[:cut])
        text = text[cut:].lstrip("\n")
    chunks.append(text)
    for chunk in chunks:
        if chunk.strip():
            await thread.send(chunk)


async def _resolve_repo(
    message: discord.Message, cleaned_query: str, available_repos: list[str]
) -> tuple[str | None, str | None, str | None]:
    """Resolve target repository using thread name, keywords, thread history, or LLM classification."""
    is_in_thread = isinstance(message.channel, discord.Thread)

    if is_in_thread:
        thread = message.channel
        mapped_repo = get_repo_from_thread_name(thread.name, available_repos)
        if mapped_repo:
            return mapped_repo, f"Thread Name ('{thread.name}')", None

        detected_repo = detect_repo_by_keywords(cleaned_query, available_repos)
        match_method = None
        built_context = None

        if detected_repo:
            match_method = "Query Keywords"
        else:
            built_context = await _build_conversation_context(thread, message.author, cleaned_query, message)
            detected_repo = detect_repo_by_keywords(built_context, available_repos)
            if detected_repo:
                match_method = "Recent Thread History Keywords"

        if not detected_repo:
            logger.info("ðŸ¤– Calling Ollama LLM classifier to determine target project...")
            async with ollama_lock:
                detected_repo = await classify_repo_with_llm(
                    cleaned_query, available_repos, OLLAMA_MODEL, OLLAMA_URL, OLLAMA_NUM_CTX
                )
            if detected_repo:
                match_method = "LLM Classifier"

        if detected_repo:
            new_name = thread.name.replace("[Unassigned]", f"[{detected_repo}]").replace("Unassigned", detected_repo)
            try:
                await thread.edit(name=new_name[:100])
                logger.info(f"Renamed thread {thread.id} to: {new_name}")
            except Exception as e:
                logger.error(f"Failed to rename thread {thread.id}: {e}")
            return detected_repo, match_method, built_context

        return None, None, built_context
    else:
        detected_repo = detect_repo_by_keywords(cleaned_query, available_repos)
        if detected_repo:
            return detected_repo, "Query Keywords", None

        logger.info("ðŸ¤– Calling Ollama LLM classifier for initial message...")
        async with ollama_lock:
            detected_repo = await classify_repo_with_llm(
                cleaned_query, available_repos, OLLAMA_MODEL, OLLAMA_URL, OLLAMA_NUM_CTX
            )
        if detected_repo:
            return detected_repo, "LLM Classifier", None

        return None, None, None


def should_answer(message: discord.Message) -> bool:
    """True for a person's message that is in the configured channel, in one of its threads,
    or that mentions the bot anywhere else."""
    if message.author.bot or message.type not in (discord.MessageType.default, discord.MessageType.reply):
        return False
    is_in_thread = isinstance(message.channel, discord.Thread)
    channel_id = message.channel.parent_id if is_in_thread else message.channel.id
    return channel_id == DISCORD_CHANNEL_ID_INT or client.user in message.mentions


async def process_message(message: discord.Message):
    """Answer a single queued message: new messages in the main channel spawn a thread,
    messages in existing threads continue the conversation there.
    Raises ModelUnavailable if the local model gave no answer, and one of DELIVERY_ERRORS if
    the reply could not be sent. Returning normally means the question is dealt with."""
    is_in_thread = isinstance(message.channel, discord.Thread)
    author = message.author
    cleaned_query = clean_bot_mention(message.content)

    available_repos = get_available_repos()

    logger.info("==================================================")
    logger.info(f"ðŸ“¥ RECEIVED MESSAGE from '{author.display_name}' ({author.name})")
    logger.info(f"ðŸ“ Location: {'Thread' if is_in_thread else 'Channel'} -> '{message.channel.name}' (ID: {message.channel.id})")
    logger.info(f"ðŸ’¬ Query: \"{cleaned_query or '(bot mention only)'}\"")
    logger.info(f"ðŸ” Discovered Available Projects: {available_repos}")

    if is_in_thread:
        thread = message.channel
        if thread.archived or thread.locked:
            logger.warning(f"Thread {thread.id} is archived/locked â€” cannot respond")
            await _log_gap(cleaned_query, "thread_closed", thread_id=thread.id)
            return

    mapped_repo, match_method, cached_context = await _resolve_repo(message, cleaned_query, available_repos)

    if is_in_thread:
        thread = message.channel
    else:
        channel = message.channel
        thread_prefix = mapped_repo if mapped_repo else "Unassigned"
        thread = await _get_or_create_thread(message, channel, thread_prefix)
        if not thread:
            await message.reply(
                "I couldn't create a thread to answer your question. Please ask a maintainer for help."
            )
            await _log_gap(cleaned_query, "thread_creation_failed")
            return

    # If repository is still not determined, request clarification using .clinerules skill context
    if not mapped_repo:
        logger.info("â“ UNMAPPED QUERY: Could not determine target project. Requesting clarification...")
        skill_context = load_skill_context()
        if skill_context:
            fallback_prompt = (
                f"The user asked: '{cleaned_query}'. "
                f"No specific repository was matched from available projects ({', '.join(available_repos)}). "
                f"Politely ask the user which project they need help with or clarify their request."
            )
            async with ollama_lock:
                response_text, used_fallback = await generate_ollama_response(
                    fallback_prompt,
                    skill_context,
                    context_label="Global Bot Guidance (.clinerules â€” not repository-specific)",
                )
            if used_fallback:
                raise ModelUnavailable(thread, response_text)
            await send_long(thread, response_text)
            logger.info("ðŸ“¤ Clarification response sent to thread successfully [HTTP 200 OK]")
        else:
            await send_clarification_request(thread, available_repos)
            logger.info("ðŸ“¤ Default project list clarification sent to thread [HTTP 200 OK]")

        await _log_gap(
            cleaned_query, "repo_clarification_needed", thread_id=thread.id
        )
        logger.info("==================================================")
        return

    logger.info(f"âœ… MAPPED PROJECT: '{mapped_repo}' (via {match_method})")

    if is_issue_creation_request(cleaned_query):
        logger.info("ðŸ“ EXPLICIT ISSUE-CREATION REQUEST detected â€” drafting and opening issue")
        await handle_issue_creation_request(thread, author, mapped_repo, cleaned_query, message)
        logger.info("==================================================")
        return

    async with ollama_lock:
        try:
            await asyncio.sleep(1)  # let Discord register the new thread
            async with thread.typing():
                pass
        except Exception as e:
            logger.warning(
                f"Could not trigger typing indicator in thread {thread.id}: {e}"
            )

        try:
            if is_in_thread:
                # Inside threads: pull up to 3-4 preceding messages + reply targets + primary tagged message
                if cached_context:
                    full_prompt = cached_context
                else:
                    full_prompt = await _build_conversation_context(
                        thread, author, cleaned_query, message
                    )
            else:
                # Initial message in channel: check if replying to a message or standalone
                full_prompt = cleaned_query

            # Check for external links (e.g. GitHub PRs / Issues) in full_prompt and query
            external_link_info = await extract_and_fetch_external_links(f"{cleaned_query}\n{full_prompt}")

            # Load repository-specific context dynamically
            combined_query_text = f"{cleaned_query} {full_prompt} {external_link_info}"
            repo_context = await asyncio.to_thread(load_repo_context, mapped_repo, combined_query_text)

            if external_link_info:
                # Fetched PR/Issue data is request-specific, not a repository guideline â€” keep it
                # in the prompt only, so it isn't duplicated into (or mislabeled as) the
                # "Repository Context & Guidelines" system block built in generate_ollama_response.
                full_prompt = f"{external_link_info}\n\n{full_prompt}"
                link_count = external_link_info.count("--- Fetched GitHub")
                logger.info(f"ðŸ”— EXTERNAL LINKS: {link_count} fetched, +{len(external_link_info)} chars to prompt")

            context_files = [line for line in repo_context.splitlines() if line.startswith("--- ")]
            logger.info(
                f"ðŸ“„ CONTEXT: {len(context_files)} section(s) {context_files or ['Base Overview']} "
                f"â€” system={len(repo_context)} chars, prompt={len(full_prompt)} chars"
            )

            # No doc matched the question: answering would mean the model making it up.
            # A guessed repository's README fallback doesn't count: it would answer about the wrong project.
            matched_files = [f for f in context_files if f != README_FALLBACK_LABEL]
            guessed = match_method == "LLM Classifier"
            if not external_link_info and (not context_files or (guessed and not matched_files)):
                if guessed:
                    # The repository was only a guess, so ask instead of answering about the wrong one.
                    logger.info("â“ NO DOCS for a guessed repository â€” asking which project instead")
                    # The thread name carries the guess and would win over the user's reply.
                    try:
                        await thread.edit(name=thread.name.replace(mapped_repo, "Unassigned", 1)[:100])
                    except Exception as e:
                        logger.warning(f"Could not reset name of thread {thread.id}: {e}")
                    await send_clarification_request(thread, available_repos)
                    await _log_gap(cleaned_query, "repo_clarification_needed", thread_id=thread.id)
                else:
                    logger.info(f"ðŸ“­ NO DOCS in {mapped_repo} match this question")
                    await thread.send(
                        f"I couldn't find anything about this in the {mapped_repo} docs, so I won't guess. "
                        "I've noted the question for the maintainers; you can also ask them directly here."
                    )
                    await _log_gap(cleaned_query, "no_matching_docs", thread_id=thread.id)
                logger.info("==================================================")
                return

            response_text, used_fallback = await generate_ollama_response(
                full_prompt, repo_context, has_external_link=bool(external_link_info)
            )
            if used_fallback:
                raise ModelUnavailable(thread, response_text)

            # Prefix response with the active repository context header
            if not response_text.startswith("According to the"):
                response_text = f"According to the {mapped_repo} repository context:\n\n{response_text}"

            logger.info(f"âœ¨ RESPONSE: {len(response_text)} chars [HTTP 200 OK]")

            if not repo_context:
                await _log_gap(cleaned_query, "no_repo_context", thread_id=thread.id)
        except (ModelUnavailable, *DELIVERY_ERRORS):
            raise
        except Exception as e:
            logger.error(
                f"Unexpected error processing message from {author.name}: {e}"
            )
            response_text = (
                "An unexpected error occurred. Please try again or ask a maintainer."
            )
            await _log_gap(
                cleaned_query, f"processing_error: {e}", thread_id=thread.id
            )

        await send_long(thread, response_text)


def _ollama_not_responding_hint(problem: str, status_code: int | None = None) -> str:
    """Return a user-facing explanation of why Ollama did not respond, and what to do about it."""
    if problem == "refused" and shutil.which("ollama") is None:
        return (
            "Ollama does not seem to be installed (the `ollama` command was not found). "
            "Install it from https://ollama.com/download, then start it with `ollama serve`."
        )
    if problem == "refused":
        return (
            f"Nothing is listening at {OLLAMA_BASE_URL}, so Ollama is probably not running. "
            "Start it in a separate terminal with `ollama serve` (or open the Ollama app)."
        )
    if problem == "timeout":
        return (
            f"Ollama at {OLLAMA_BASE_URL} did not answer within "
            f"{OLLAMA_PROBE_TIMEOUT_SECONDS:.0f} seconds on any check. If it is still starting up, raising "
            "OLLAMA_WAIT_TIMEOUT_SECONDS in .env gives it longer to come up. If it is always this slow, "
            "the machine is likely overloaded; free up memory or CPU, or restart Ollama."
        )
    if problem == "bad_status":
        return (
            f"Something at {OLLAMA_BASE_URL} answered with HTTP {status_code}, which does not look "
            "like Ollama. Check that no other program is using port 11434, or restart Ollama."
        )
    return (
        f"Could not connect to Ollama at {OLLAMA_BASE_URL}. Check that it is installed and "
        "running, and that a firewall or proxy is not blocking localhost."
    )


def _with_default_tag(model: str) -> str:
    """Ollama treats a model name without a tag as name:latest."""
    return model if ":" in model.rsplit("/", 1)[-1] else f"{model}:latest"


async def _warn_if_model_missing(http_client: httpx.AsyncClient) -> None:
    """Warn at startup if Ollama is up but OLLAMA_MODEL has not been pulled yet."""
    try:
        response = await http_client.get(f"{OLLAMA_BASE_URL}/api/tags")
        if response.status_code != 200:
            return  # Ollama could not list its models, so there is nothing to compare against
        data = response.json()
    except (httpx.RequestError, ValueError):
        return
    models = data.get("models") if isinstance(data, dict) else None
    if not isinstance(models, list):
        return  # not the list Ollama returns, so skip the check rather than guess
    names = {_with_default_tag(m["name"]) for m in models
             if isinstance(m, dict) and isinstance(m.get("name"), str)}
    if _with_default_tag(OLLAMA_MODEL) not in names:
        logger.warning(
            f"Ollama is running, but the model '{OLLAMA_MODEL}' is not downloaded, so questions "
            f"will fail. Run `ollama pull {OLLAMA_MODEL}` (or change OLLAMA_MODEL in .env)."
        )


async def wait_for_ollama():
    """Wait until Ollama is up and responding; returns False if it is still down after the timeout."""
    logger.info("Waiting for Ollama to be ready...")
    deadline = time.monotonic() + OLLAMA_WAIT_TIMEOUT_SECONDS
    problem, status_code = "unknown", None
    while True:  # the last check runs at the deadline, so the whole wait is used
        try:
            async with httpx.AsyncClient(timeout=OLLAMA_PROBE_TIMEOUT_SECONDS) as http_client:
                response = await http_client.get(f"{OLLAMA_BASE_URL}/")
                if response.status_code == 200:
                    logger.info("Ollama is ready!")
                    await _warn_if_model_missing(http_client)
                    return True
                problem, status_code = "bad_status", response.status_code
        except httpx.ConnectError:
            problem = "refused"
        except httpx.TimeoutException:
            problem = "timeout"
        except httpx.RequestError:
            problem = "unknown"
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        delay = min(10, remaining)
        logger.info(f"Ollama not reachable yet. Retrying in {delay:.1f} seconds...")
        await asyncio.sleep(delay)
    logger.warning(
        f"Ollama is not responding after {OLLAMA_WAIT_TIMEOUT_SECONDS:g} seconds. "
        + _ollama_not_responding_hint(problem, status_code)
    )
    return False


def _sync_context_files():
    """Refresh repos/ from GitHub. Blocking; run in a worker thread."""
    from scripts.update_subtrees import sync_all_subtrees
    sync_all_subtrees()


# Set once the startup sync has finished (or failed), so no question is answered from an
# empty repos/ on a fresh clone.
initial_sync_done = asyncio.Event()


async def context_sync_loop():
    while True:
        logger.info(f"Syncing docs for the {len(REPO_METADATA)} repositories in repo_metadata.py...")
        try:
            await asyncio.to_thread(_sync_context_files)
            logger.info("Context sync done.")
        except (Exception, SystemExit) as e:
            logger.error(f"Context sync failed, keeping the previous docs: {e}")
        initial_sync_done.set()
        if SYNC_INTERVAL_HOURS <= 0:
            return  # startup sync only
        await asyncio.sleep(SYNC_INTERVAL_HOURS * 3600)


def oldest_answerable() -> datetime:
    """Questions from before this are left alone: answering week-old messages surprises people."""
    return datetime.now(timezone.utc) - timedelta(hours=BACKLOG_MAX_AGE_HOURS)


async def answer_queued_questions():
    """Answer the queued questions one at a time, for as long as the bot runs."""
    await wait_for_ollama()  # logs a problem at startup, before anyone asks something
    await initial_sync_done.wait()  # no answers from an empty repos/ on a fresh clone
    attempts: dict[int, int] = {}
    while True:
        message = await question_queue.next()
        while not await wait_for_ollama():
            logger.warning(f"{len(question_queue)} question(s) stay in the queue until Ollama is up.")
            await asyncio.sleep(OLLAMA_RECHECK_SECONDS)
        query = clean_bot_mention(message.content)
        try:
            if message.created_at < oldest_answerable():
                # Too late to be useful, e.g. Ollama was off for days. Leave it to the maintainers.
                await _log_gap(query, "expired_in_queue")
            else:
                await process_message(message)
        except ModelUnavailable as e:
            attempts[message.id] = attempts.get(message.id, 0) + 1
            retrying = attempts[message.id] < MAX_ANSWER_ATTEMPTS
            try:
                await e.thread.send(
                    "The local AI model isn't responding right now. Your question is still in the "
                    "queue, and I'll answer it here."
                    if retrying
                    else e.user_message
                )
            except DELIVERY_ERRORS as send_error:
                logger.error(f"Error sending to thread {e.thread.id}: {send_error}")
            if retrying:
                question_queue.retry(message)
                continue
            await _log_gap(query, "ollama_unavailable", thread_id=e.thread.id)
        except DELIVERY_ERRORS as e:
            logger.error(f"Could not send the answer to message {message.id}: {e!r}")
            attempts[message.id] = attempts.get(message.id, 0) + 1
            if attempts[message.id] < MAX_ANSWER_ATTEMPTS:
                question_queue.retry(message)
            else:
                # Not finished: tried again after the next (re)connect, until it is too old.
                del attempts[message.id]
                question_queue.set_aside(message.id)
            continue
        except Exception as e:
            # One bad question must not stop the ones behind it.
            logger.exception(f"Could not answer message {message.id}")
            await _log_gap(query, f"processing_error: {e}")
        attempts.pop(message.id, None)
        question_queue.finish(message.id)
        logger.info(f"Questions left in the queue: {len(question_queue)}")


async def _bot_replied_in_thread_of(message: discord.Message) -> bool | None:
    """True if the bot already wrote in the thread attached to a channel message.
    None if Discord could not tell, which must not be treated as unanswered."""
    if not message.flags.has_thread:
        return False
    try:
        thread = await client.fetch_channel(message.id)  # a thread has the ID of its first message
        async for reply in thread.history(limit=None, oldest_first=True):
            if reply.author.id == client.user.id:
                return True
    except discord.NotFound:
        return False  # the thread was deleted
    except DELIVERY_ERRORS as e:
        logger.warning(f"Could not check the thread of message {message.id}, leaving it for the next scan: {e}")
        return None
    return False


async def _queue_leftovers(cutoff: datetime) -> None:
    """Queue again what was received but not finished, by the previous run or this one."""
    for message_id, channel_id in question_queue.leftovers():
        try:
            channel = client.get_channel(channel_id) or await client.fetch_channel(channel_id)
            message = await channel.fetch_message(message_id)
        except discord.NotFound:
            question_queue.finish(message_id)  # deleted
            continue
        except DELIVERY_ERRORS as e:
            # Includes missing permission, which may come back.
            if discord.utils.snowflake_time(message_id) < cutoff:
                logger.warning(f"Giving up on message {message_id}, too old and still not readable: {e}")
                question_queue.finish(message_id)
            else:
                logger.warning(f"Could not load message {message_id}, keeping it for the next scan: {e}")
            continue
        if should_answer(message):
            question_queue.add(message)
        else:
            question_queue.finish(message_id)  # edited since, and no longer meant for the bot


scan_lock = asyncio.Lock()


async def queue_missed_questions() -> None:
    """Queue the recent questions, in the channel and in its threads, that the bot missed while
    it was offline. Answers wait until this is done, so the oldest question comes first."""
    async with scan_lock:
        question_queue.pause()
        try:
            await _scan_for_missed_questions()
        finally:
            question_queue.resume()


async def _scan_for_missed_questions() -> None:
    cutoff = oldest_answerable()
    question_queue.forget_before(cutoff)
    await _queue_leftovers(cutoff)

    channel = await client.fetch_channel(DISCORD_CHANNEL_ID_INT)
    missed, answered = [], []

    # The queue records every question it sees, so an unrecorded one was missed. Only for messages
    # from before the record began does the bot have to guess from its replies.
    async for message in channel.history(limit=None, after=cutoff, oldest_first=True):
        if should_answer(message) and not question_queue.is_known(message.id):
            replied = message.id < question_queue.since and await _bot_replied_in_thread_of(message)
            if replied is not None:
                (answered if replied else missed).append(message)

    oldest_id = discord.utils.time_snowflake(cutoff)
    for thread in await channel.guild.active_threads():
        if thread.parent_id != channel.id or (thread.last_message_id or 0) < oldest_id:
            continue
        try:
            recent = [m async for m in thread.history(limit=None, after=cutoff, oldest_first=True)]
        except DELIVERY_ERRORS as e:
            logger.warning(f"Could not check thread {thread.id} for missed questions: {e}")
            continue
        last_reply_id = max((m.id for m in recent if m.author.id == client.user.id), default=0)
        for message in recent:
            if should_answer(message) and not question_queue.is_known(message.id):
                replied = message.id < min(question_queue.since, last_reply_id)
                (answered if replied else missed).append(message)

    # Skip what arrived live, and was queued, during the scan.
    question_queue.finish(*(m.id for m in answered if not question_queue.is_known(m.id)))
    added = sum(question_queue.add(m) for m in sorted(missed, key=lambda m: m.id))
    logger.info(f"Found {added} missed question(s). {len(question_queue)} in the queue.")


background_tasks: list[asyncio.Task] = []


@client.event
async def on_ready():
    logger.info(f"Logged in as {client.user.name} ({client.user.id})")

    # on_ready fires again after a reconnect; start the background tasks only once.
    if not background_tasks:
        background_tasks.append(asyncio.create_task(context_sync_loop()))
        background_tasks.append(asyncio.create_task(answer_queued_questions()))

    # Do this after every reconnect too: messages sent while disconnected may never arrive live.
    try:
        await queue_missed_questions()
    except Exception:
        logger.exception("Error looking for missed questions")

    logger.info("Skill Bot is fully ready.")


@client.event
async def on_message(message: discord.Message):
    if should_answer(message):
        question_queue.add(message)


if __name__ == "__main__":
    if not DISCORD_TOKEN:
        logger.critical("DISCORD_TOKEN is missing from environment. Exiting.")
        exit(1)

    if not DISCORD_CHANNEL_ID:
        logger.critical("DISCORD_CHANNEL_ID is missing from environment. Exiting.")
        exit(1)

    try:
        DISCORD_CHANNEL_ID_INT = int(DISCORD_CHANNEL_ID)
    except ValueError:
        logger.critical(
            f"DISCORD_CHANNEL_ID '{DISCORD_CHANNEL_ID}' is not a valid integer. Exiting."
        )
        exit(1)

    logger.info("Starting bot...")
    asyncio.run(migrate_legacy_gap_log())
    client.run(DISCORD_TOKEN)
