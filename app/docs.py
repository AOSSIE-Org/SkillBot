"""Copies an organization's public docs from GitHub and finds the parts that fit a question."""

import asyncio
import math
import os
import re
import tempfile
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

import aiohttp

DOC_FILES = ["README.md", "Readme.md", "readme.md", "CONTRIBUTING.md", "contributing.md",
             "SETUP.md", "FAQ.md", ".github/CONTRIBUTING.md",
             "docs/README.md", "docs/setup.md", "docs/installation.md"]
_CASE_SENSITIVITY: dict[str, bool | None] = {}
MAX_FILE_BYTES = 200_000
CHUNK_CHARS = 1200
NAME = re.compile(r"[A-Za-z0-9_.-]{1,100}")
# Full-width ASCII variants (！ through ～) sometimes appear in pasted questions.
FULLWIDTH_ASCII = {ord("！") + i: ord("!") + i for i in range(94)}
STOP_WORDS = set("a an and are as at be by can do does for from how i in is it me my of on or please "
                 "should tell that the this to use we what when where which who why will with you your".split())


class FriendlyError(Exception):
    """A problem whose message is written for the person using the app."""


def cache_case_sensitive(folder: Path) -> bool | None:
    """Probe and cache whether the filesystem containing the docs cache distinguishes case."""
    if not folder.is_dir():
        return None
    try:
        key = os.path.realpath(folder)
    except OSError:
        return None
    if key in _CASE_SENSITIVITY:
        return _CASE_SENSITIVITY[key]
    try:
        with tempfile.TemporaryDirectory(prefix=".skillbot-case-", dir=folder) as directory:
            probe = Path(directory) / "SkillBotCaseProbe"
            probe.touch(exist_ok=False)
            _CASE_SENSITIVITY[key] = not probe.with_name("skillbotcaseprobe").exists()
    except OSError:
        # Unknown filesystems are handled conservatively: skip case-variant groups.
        return None
    return _CASE_SENSITIVITY[key]


def _group_key(name: str, case_sensitive: bool | None) -> str:
    """Return a filename-group key; unknown filesystems retain exact spelling."""
    return name if case_sensitive is not False else name.casefold()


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
    folder.mkdir(parents=True, exist_ok=True)
    case_sensitive = cache_case_sensitive(folder)
    limit = asyncio.Semaphore(8)
    done = 0

    async def copy_file(repo: dict, name: str) -> bytes | bool | None:
        async with limit:
            try:
                async with session.get(f"{raw}/{owner}/{repo['name']}/{repo['branch']}/{name}") as response:
                    if response.status == 404:
                        return False
                    response.raise_for_status()
                    content = bytearray()
                    async for part in response.content.iter_chunked(16_384):
                        content += part
                        if len(content) > MAX_FILE_BYTES:
                            break
            except (aiohttp.ClientError, TimeoutError):
                return None  # keep the previous copy after a network problem
            return bytes(content[:MAX_FILE_BYTES])

    def cache_key(path: Path) -> str:
        key = os.path.abspath(path)
        return key if case_sensitive is not False else key.casefold()

    def cached_variants(repo: dict, names: list[str]) -> list[Path]:
        repo_folder = folder / owner / repo["name"]
        group_keys = {_group_key(name, case_sensitive) for name in names}
        if not repo_folder.is_dir():
            return []
        return [path for path in repo_folder.rglob("*") if path.is_file()
                and path.relative_to(repo_folder).as_posix() in DOC_FILES
                and _group_key(path.relative_to(repo_folder).as_posix(), case_sensitive) in group_keys]

    def remove_cached_variants(repo: dict, names: list[str]) -> None:
        if case_sensitive is None and len(names) > 1:
            return  # Without a successful probe, do not delete a possibly independent spelling.
        for path in cached_variants(repo, names):
            path.unlink(missing_ok=True)

    def save_file(repo: dict, name: str, content: bytes, names: list[str]) -> None:
        path = folder / owner / repo["name"] / name
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary: Path | None = None
        backups: list[tuple[Path, Path]] = []
        try:
            file = tempfile.NamedTemporaryFile(dir=path.parent, prefix=".skillbot-download-", delete=False)
            temporary = Path(file.name)  # Track the path before a write or close can fail.
            with file:
                file.write(content)

            seen = set()
            for cached in cached_variants(repo, names):
                key = cache_key(cached)
                if key in seen:
                    continue
                seen.add(key)
                descriptor, backup_name = tempfile.mkstemp(dir=cached.parent, prefix=".skillbot-backup-")
                backup = Path(backup_name)
                try:
                    os.close(descriptor)
                    os.replace(cached, backup)
                except BaseException:
                    try:
                        os.close(descriptor)
                    except OSError:
                        pass
                    try:
                        if backup.exists() and not cached.exists():
                            os.replace(backup, cached)
                        else:
                            backup.unlink(missing_ok=True)
                    except OSError:
                        # Keep the backup if the move may have preserved the only valid copy.
                        pass
                    raise
                backups.append((backup, cached))

            os.replace(temporary, path)
            temporary = None
        except BaseException:
            for backup, original in reversed(backups):
                try:
                    if backup.exists():
                        os.replace(backup, original)
                except OSError:
                    # Leave an unrestored backup in place as a recoverable copy.
                    pass
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass
            raise

        for backup, _ in backups:
            backup.unlink(missing_ok=True)

    async def copy_group(repo: dict, names: list[str]) -> int:
        if case_sensitive is None and len(names) > 1:
            # A failed probe cannot safely distinguish aliases from independent files.
            return int(bool(cached_variants(repo, names)))
        transient_failure = False
        for name in names:
            result = await copy_file(repo, name)
            if isinstance(result, bytes):
                save_file(repo, name, result, names)
                return 1
            if result is None:
                transient_failure = True

        if transient_failure:
            return int(bool(cached_variants(repo, names)))

        # Only confirmed 404s for every spelling remove cached variants.
        remove_cached_variants(repo, names)
        return 0

    async def copy_repo(repo: dict) -> int:
        nonlocal done
        groups = {}
        for name in DOC_FILES:
            key = name.casefold() if case_sensitive is None else _group_key(name, case_sensitive)
            groups.setdefault(key, []).append(name)
        results = await asyncio.gather(*(copy_group(repo, names) for names in groups.values()))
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


class Docs:
    def __init__(self, folder: Path, owner: str, repos: list[dict]):
        self.parts: list[Part] = []
        case_sensitive = cache_case_sensitive(folder)
        for repo in repos:
            repo_folder = folder / owner / repo["name"]
            paths = repo_folder.rglob("*") if repo_folder.is_dir() else ()
            cached: dict[str, list[tuple[str, Path]]] = {}
            for path in paths:
                if not path.is_file():
                    continue
                name = path.relative_to(repo_folder).as_posix()
                group = _group_key(name, case_sensitive)
                if any(_group_key(configured, case_sensitive) == group for configured in DOC_FILES):
                    cached.setdefault(group, []).append((name, path))
            seen_groups = set()
            for name in DOC_FILES:
                group = _group_key(name, case_sensitive)
                if group in seen_groups or group not in cached:
                    continue
                seen_groups.add(group)
                candidates = cached[group]
                path = next((path for actual_name, path in candidates if actual_name == name), None)
                if path is None:
                    path = min(candidates, key=lambda candidate: (candidate[0].casefold(), candidate[0]))[1]
                actual_name = path.relative_to(repo_folder).as_posix()
                url = f"https://github.com/{owner}/{repo['name']}/blob/{repo['branch']}/{actual_name}"
                text = path.read_text(encoding="utf-8", errors="replace")
                self.parts += [Part(repo["name"], actual_name, part.strip("\n"), url)
                               for part in split(text) if part.strip()]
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
