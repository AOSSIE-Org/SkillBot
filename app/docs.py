"""Copies an organization's public docs from GitHub and finds the parts that fit a question."""

import asyncio
import math
import re
from bisect import bisect_right
from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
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


def words(text: str) -> list[str]:
    text = re.sub(r"([a-z])([A-Z])", r"\1 \2", text)  # OrgExplorer -> Org Explorer
    found = [w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in STOP_WORDS and len(w) > 1]
    return [w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w for w in found]


MARKUP = re.compile(r"""
    ^(?P<lead>(?:[ \t>]|[-*+][ \t]|\d+[.)][ \t])*)(?P<fence>`{3,}(?=[^`\n]*$)|~{3,})    # a code block starts
  | (?P<ticks>`+)                                 # inline code starts, or a lone backtick
  | (?P<escaped>\\[\\`])                          # \\` is only a character
  | <!--.*?-->
  | \[?!\[[^\]]*\]\([^)]*\)(?:\]\([^)]*\))?       # an image, also inside a link
  | </?[a-zA-Z][a-zA-Z0-9-]*(?=[\s/>])[^>\n]*>    # a tag, but not a link like <https://example.org>
""", re.DOTALL | re.MULTILINE | re.VERBOSE)
LEAD = re.compile(r"(?:[ \t>]|[-*+][ \t]|\d+[.)][ \t])*")  # what can come before the text of a line
LINE = re.compile(r"^.*$", re.MULTILINE)
LIST_ITEM = re.compile(r" *(?:[-*+]|\d+[.)]) +")
# What ends a paragraph without a blank line. A new numbered list only does if it starts with 1. The last part is
# a line of --- or === (which makes a heading of the text above it), *** or ___.
NEW_BLOCK = re.compile(r" *(?:#{1,6} |[-*+] |1[.)] |`{3,}[^`]*$|~{3}|(?:-+ *|=+ *|(?:\* *){3,}|(?:_ *){3,})$)")


def indent(line: str) -> int:
    return len(line) - len(line.lstrip())


def quote_depth(line: str) -> int:
    return line[:len(line) - len(line.lstrip(" \t>"))].count(">")


def open_items(items: list[int], text: str) -> list[int]:
    """The list items that are still open after this text, as how far the text in each is indented."""
    for line in text.replace(">", " ").expandtabs(4).splitlines():
        if line.strip():
            items = [i for i in items if i <= indent(line)]
            if item := LIST_ITEM.match(line):
                items.append(item.end())
    return items


def paragraph_end(markdown: str, pos: int, item: int) -> int:
    """Where the paragraph around this place ends. Inline code can't go on after that."""
    quotes = LEAD.match(markdown, markdown.rfind("\n", 0, pos) + 1)[0].count(">")
    for line in LINE.finditer(markdown, markdown.find("\n", pos) + 1 or len(markdown)):
        depth = quote_depth(line[0])
        text = line[0].replace(">", " ", depth).expandtabs(4)
        next_item = indent(text) < item and LIST_ITEM.match(text)
        if not text.strip() or depth > quotes or next_item or NEW_BLOCK.match(text):
            return line.start()
    return len(markdown)


def block_end(markdown: str, start: re.Match, item: int) -> int:
    """Where a code block ends: after its closing fence, or together with the quote or list item it is in."""
    fence, quotes = start["fence"], start["lead"].count(">")
    lead = start["lead"].expandtabs(4)
    inside = max(item, lead.rfind(">") + 2 if quotes else 0)
    deepest = max(inside + 3, indent(lead.replace(">", " ") + fence))  # further in, a fence is part of the code
    end = LINE.match(markdown, start.start()).end()
    for line in LINE.finditer(markdown, end + 1):
        text = line[0].replace(">", " ", quotes).expandtabs(4)
        if quote_depth(line[0]) < quotes or (text.strip() and indent(text) < item):
            return end
        if len(text.strip()) >= len(fence) and not text.strip().strip(fence[0]) and indent(text) <= deepest:
            return line.end()
        if text.strip():
            end = line.end()
    return len(markdown)


def find_markup(markdown: str) -> Iterator[tuple[int, int, bool]]:
    """Where comments, images and HTML tags are (False), and code blocks (True). Tags in code are not markup."""
    runs = defaultdict(list)  # how many backticks -> where there are that many in a row
    for run in re.finditer("`+", markdown):
        runs[len(run[0])].append(run.start())
    items, checked, pos, paragraph = [], 0, 0, 0
    while found := MARKUP.search(markdown, pos):
        pos = found.end()
        if found["fence"] or (found["ticks"] and pos > paragraph):
            items = open_items(items, markdown[checked:pos])
            checked = markdown.rfind("\n", 0, pos) + 1
        item = items[-1] if items else 0
        if found["fence"]:
            pos = checked = block_end(markdown, found, item)
            yield found.start(), pos, True
        elif found["ticks"]:
            if pos > paragraph:
                paragraph = paragraph_end(markdown, pos, item)
            same = runs[len(found["ticks"])]
            closing = bisect_right(same, found.start())
            if closing < len(same) and same[closing] < paragraph:
                pos = same[closing] + len(found["ticks"])
        elif not found["escaped"]:
            yield *found.span(), False


def clean(markdown: str) -> str:
    """Drop comments, images, HTML tags and extra blank lines, which only cost the model space. Code stays."""
    done, text, pos = "", "", 0
    for start, end, is_code in [*find_markup(markdown), (len(markdown), len(markdown), True)]:
        text += markdown[pos:start]
        if is_code:
            done += re.sub(r"\n\s*\n+", "\n\n", text) + markdown[start:end]
            text = ""
        pos = end
    return done.strip()


def split(markdown: str) -> list[str]:
    """Split at headings (not at # comments inside code), keeping parts under CHUNK_CHARS."""
    parts, current, in_code = [], "", False

    for line in clean(markdown).splitlines(keepends=True):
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
                    self.parts += [Part(repo["name"], name, part.strip("\n"), url) for part in split(text) if part.strip()]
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
