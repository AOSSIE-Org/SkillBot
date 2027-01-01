"""Copies an organization's public docs from GitHub and finds the parts that fit a question."""

import asyncio
import math
import re
from collections import Counter
from dataclasses import dataclass
from itertools import product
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
IE_NOUN_PLURALS = frozenset({"brownies", "calories", "cookies", "movies", "series", "species", "zombies"})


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
    tokens = []
    for w in found:
        if len(w) > 4 and w.endswith("ies") and w[-4] not in "aeiou" and w not in IE_NOUN_PLURALS:
            tokens.append(w[:-3] + "y")
        elif len(w) > 3 and w.endswith("s") and not w.endswith("ss"):
            tokens.append(w[:-1])
        else:
            tokens.append(w)
    return tokens


def clean(markdown: str) -> str:
    """Drop comments, images and HTML tags, which cost the model space and tell it nothing."""
    markdown = re.sub(r"<!--.*?-->", "", markdown, flags=re.DOTALL)
    markdown = re.sub(r"\[?!\[[^\]]*\]\([^)]*\)(\]\([^)]*\))?", "", markdown)
    markdown = re.sub(r"</?[a-zA-Z][^>\n]*>", "", markdown)
    return re.sub(r"\n\s*\n+", "\n\n", markdown).strip()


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


def _word_variants(word: str) -> tuple[str, ...]:
    """Return -ie / -y stem equivalents so -ies plurals match either singular form."""
    if len(word) > 3 and word.endswith("ie") and word[-3] not in "aeiou":
        return (word, word[:-2] + "y")
    if len(word) > 2 and word.endswith("y") and word[-2] not in "aeiou":
        return (word, word[:-1] + "ie")
    return (word,)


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
        asked_words = words(question)
        asked = {variant for w in asked_words for variant in _word_variants(w)}
        asked_groups = {frozenset(_word_variants(w)) for w in asked_words}
        joined = "".join(re.findall(r"[a-z0-9]+", question.lower()))
        joined_norm = "".join(asked_words)
        named = set()
        for repo, name in self.names.items():
            if not name:
                continue
            if set(name) <= asked:
                named.add(repo)
                continue
            if len("".join(name)) > 5:
                if sum(len(_word_variants(w)) > 1 for w in name) <= 4:
                    joined_forms = ("".join(combo) for combo in product(*(_word_variants(w) for w in name)))
                else:
                    joined_forms = (
                        "".join((*name[:i], variant, *name[i + 1 :]))
                        for i, w in enumerate(name)
                        for variant in _word_variants(w)
                    )
                if any(form in joined or form in joined_norm for form in joined_forms):
                    named.add(repo)
        # "Social Share Button" names SocialShareButton, not a shorter repository called Social.
        name_variants = {
            r: {frozenset(_word_variants(w)) for w in self.names[r]} for r in named
        }
        named = {
            r for r in named if not any(name_variants[r] < name_variants[o] for o in named)
        }
        group_seen = {
            variants: sum(1 for c in self.counts if any(w in c for w in variants))
            for variants in asked_groups
        }

        ranked = []
        for i, count in enumerate(self.counts):
            score = 0.0
            for variants in asked_groups:
                matched = [w for w in variants if w in count]
                if not matched:
                    continue
                term_count = sum(count[w] for w in matched)
                doc_freq = group_seen[variants]
                rarity = math.log(1 + (len(self.parts) - doc_freq + 0.5) / (doc_freq + 0.5))
                score += rarity * term_count * 2.2 / (
                    term_count + 1.2 * (0.25 + 0.75 * self.lengths[i] / self.average))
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
