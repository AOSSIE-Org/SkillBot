"""Copies an organization's public docs from GitHub and finds the parts that fit a question."""

import asyncio
import math
import re
from array import array
from collections import Counter
from dataclasses import dataclass
from itertools import repeat
from pathlib import Path
from urllib.parse import urlparse

import aiohttp

DOC_FILES = ["README.md", "CONTRIBUTING.md", "SETUP.md", "FAQ.md",
             "docs/README.md", "docs/setup.md", "docs/installation.md"]
MAX_FILE_BYTES = 200_000
CHUNK_CHARS = 1200
NAME = re.compile(r"[A-Za-z0-9_.-]{1,100}")
# Full-width ASCII variants (！ through ～) sometimes appear in pasted questions.
FULLWIDTH_ASCII = {ord("！") + i: ord("!") + i for i in range(94)}
STOP_WORDS = set("a an and are as at be by can do does for from how i in is it me my of on or please "
                 "should tell that the this to use we what when where which who why will with you your".split())


class FriendlyError(Exception):
    """A problem whose message is written for the person using the app."""


# --- GitHub ---------------------------------------------------------------------------------
def parse_github(text: str) -> tuple[str, str | None]:
    """Read a GitHub address or name. Returns (owner, repository or None for all of them)."""
    text = text.strip()
    if "://" not in text and not text.lower().startswith(("github.com/", "www.github.com/")):
        parts = text.split("/")  # "AOSSIE-Org" or "AOSSIE-Org/SkillBot"
    else:
        url = urlparse(text if "://" in text else "https://" + text)
        if (url.hostname or "").lower() not in ("github.com", "www.github.com"):
            raise FriendlyError("That isn't a GitHub address. It should look like github.com/your-organization")
        parts = url.path.strip("/").split("/")
        if parts[0] == "orgs":
            parts = parts[1:2]
    parts = [p.removesuffix(".git") for p in parts[:2] if p]
    if not parts or not all(NAME.fullmatch(p) and p.strip(".") for p in parts):
        raise FriendlyError("Enter your organization's GitHub address, like github.com/your-organization")
    return parts[0], parts[1] if len(parts) > 1 else None


async def list_repos(session: aiohttp.ClientSession, address: str,
                     api: str = "https://api.github.com") -> tuple[str, list[dict]]:
    owner, only = parse_github(address)
    repos = []
    try:
        for number in range(1, 11):  # up to 1000 repositories
            async with session.get(f"{api}/users/{owner}/repos",
                                   params={"per_page": 100, "page": number, "sort": "pushed"}) as response:
                if response.status == 404:
                    raise FriendlyError(f"GitHub has no organization called “{owner}”. Check the spelling.")
                if response.status in (403, 429):
                    raise FriendlyError("GitHub is limiting requests from this network. Try again in an hour.")
                response.raise_for_status()
                batch = await response.json()
            repos += batch
            if len(batch) < 100:
                break
    except (aiohttp.ClientError, TimeoutError):
        raise FriendlyError("Couldn't reach GitHub. Check your internet connection and try again.") from None

    found = [{"name": r["name"], "branch": r["default_branch"], "about": r.get("description") or "",
              "selected": not r["fork"] and not r["archived"]}
             for r in repos if NAME.fullmatch(r["name"]) and r["name"].strip(".")]
    if only:
        found = [dict(r, selected=True) for r in found if r["name"].lower() == only.lower()]
    if not found:
        raise FriendlyError("There are no public repositories there.")
    return (repos[0]["owner"]["login"], found)


async def copy_docs(session: aiohttp.ClientSession, owner: str, repos: list[dict], folder: Path,
                    progress=lambda done, total: None, raw: str = "https://raw.githubusercontent.com") -> int:
    """Copy each repository's docs into folder/<owner>/<repo>/. Returns how many files exist now."""
    limit = asyncio.Semaphore(8)
    done = 0

    async def copy_file(repo: dict, name: str) -> bool:
        path = folder / owner / repo["name"] / name
        async with limit:
            try:
                async with session.get(f"{raw}/{owner}/{repo['name']}/{repo['branch']}/{name}") as response:
                    if response.status == 404:
                        path.unlink(missing_ok=True)
                        return False
                    response.raise_for_status()
                    content = bytearray()
                    async for part in response.content.iter_chunked(16_384):
                        content += part
                        if len(content) > MAX_FILE_BYTES:
                            break
            except (aiohttp.ClientError, TimeoutError):
                return path.exists()  # keep the previous copy after a network problem
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content[:MAX_FILE_BYTES])
            return True

    async def copy_repo(repo: dict) -> int:
        nonlocal done
        results = await asyncio.gather(*(copy_file(repo, name) for name in DOC_FILES))
        done += 1
        progress(done, len(repos))
        return sum(results)

    return sum(await asyncio.gather(*(copy_repo(r) for r in repos)))


# --- search ---------------------------------------------------------------------------------
@dataclass
class Part:
    repo: str
    file: str
    text: str
    url: str
    lines: tuple[int, int] | None = None


def words(text: str) -> list[str]:
    text = re.sub(r"([a-z])([A-Z])", r"\1 \2", text)  # OrgExplorer -> Org Explorer
    found = [w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in STOP_WORDS and len(w) > 1]
    return [w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w for w in found]


def _clean_with_lines(markdown: str) -> tuple[str, array]:
    """Carry original line numbers through the same deletions as the document text."""
    lines = array("I")
    for number, line in enumerate(markdown.split("\n"), 1):
        lines.extend(repeat(number, len(line) + 1))
    lines.pop()  # No newline after the final split element.

    # Keep the first and last newline of a blank-line run, deleting only its interior.
    for pattern in (r"(?s)<!--.*?-->", r"\[?!\[[^\]]*\]\([^)]*\)(\]\([^)]*\))?",
                    r"</?[a-zA-Z][^>\n]*>", r"(?<=\n)\s+(?=\n)"):
        pieces = []
        kept = array("I")
        pos = 0
        for match in re.finditer(pattern, markdown):
            pieces.append(markdown[pos:match.start()])
            kept.extend(lines[pos:match.start()])
            pos = match.end()
        if pos:
            pieces.append(markdown[pos:])
            kept.extend(lines[pos:])
            markdown, lines = "".join(pieces), kept

    start = len(markdown) - len(markdown.lstrip())
    text = markdown.strip()
    return text, lines[start:start + len(text)]


def clean(markdown: str) -> str:
    """Remove markup and extra whitespace before indexing."""
    return _clean_with_lines(markdown)[0]


def split(markdown: str) -> list[str]:
    """Return the same passage text used by the search index."""
    return _split_cleaned(clean(markdown))


def _split_cleaned(text: str) -> list[str]:
    """Split at headings outside code, keeping parts under CHUNK_CHARS."""
    parts, current, in_code = [], "", False

    for line in text.splitlines(keepends=True):
        if line.lstrip().startswith("```"):
            in_code = not in_code

        heading = not in_code and re.match(r"#{1,6} ", line)

        if heading and current.strip():
            parts.append(current)
            current = ""

        if len(current) + len(line) > CHUNK_CHARS and current:
            parts.append(current)
            current = ""

        while line:
            available = CHUNK_CHARS - len(current)

            if available == 0:
                parts.append(current)
                current = ""
                available = CHUNK_CHARS

            current += line[:available]
            line = line[available:]

            if line:
                parts.append(current)
                current = ""

    if current:
        parts.append(current)

    return parts


class Docs:
    def __init__(self, folder: Path, owner: str, repos: list[dict]):
        self.parts: list[Part] = []
        for repo in repos:
            for name in DOC_FILES:
                path = folder / owner / repo["name"] / name
                if path.is_file():
                    url = f"https://github.com/{owner}/{repo['name']}/blob/{repo['branch']}/{name}"
                    text = path.read_text(encoding="utf-8", errors="replace")
                    cleaned, lines = _clean_with_lines(text)
                    offset = 0
                    for part in _split_cleaned(cleaned):
                        # Advance by position, even if the same passage appears more than once.
                        start = offset + len(part) - len(part.lstrip())
                        end = offset + len(part.rstrip())
                        offset += len(part)
                        if start < end:
                            span = (lines[start], lines[end - 1])
                            self.parts.append(Part(repo["name"], name, part.strip("\n"), url, span))
        self.counts = [Counter(words(p.text)) for p in self.parts]
        self.lengths = [sum(c.values()) for c in self.counts]
        self.average = sum(self.lengths) / len(self.lengths) if self.parts else 1
        self.seen_in = Counter(w for c in self.counts for w in c)
        self.names = {p.repo: words(p.repo) for p in self.parts}

    def find(self, question: str, max_chars: int = 7000) -> list[Part]:
        """The parts that best match a question (BM25), preferring a repository it names."""
        # Use the same spelling for BM25 and repository matching. Keep visible separators.
        question = question.translate(FULLWIDTH_ASCII)
        question = re.sub(r"(?<=[a-zA-Z0-9])\u200b+(?=[a-zA-Z0-9])", "", question)
        asked = set(words(question))
        joined = "".join(re.findall(r"[a-z0-9]+", question.lower()))
        named = {repo for repo, name in self.names.items()
                 if name and (set(name) <= asked or (len("".join(name)) > 5 and "".join(name) in joined))}
        # "Social Share Button" names SocialShareButton, not a shorter repository called Social.
        named = {r for r in named if not any(set(self.names[r]) < set(self.names[o]) for o in named)}

        ranked = []
        for i, count in enumerate(self.counts):
            score = 0.0
            for word in asked & count.keys():
                rarity = math.log(1 + (len(self.parts) - self.seen_in[word] + 0.5) / (self.seen_in[word] + 0.5))
                score += rarity * count[word] * 2.2 / (
                    count[word] + 1.2 * (0.25 + 0.75 * self.lengths[i] / self.average))
            if self.parts[i].repo in named:
                score = (score + 1) * 3
            if score:
                ranked.append((-score, i))

        chosen, used = [], 0
        for _, i in sorted(ranked):
            if used + len(self.parts[i].text) <= max_chars:
                chosen.append(self.parts[i])
                used += len(self.parts[i].text)
                if len(chosen) == 12 or used == max_chars:
                    break
        return chosen
