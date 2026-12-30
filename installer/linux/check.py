"""Checks the Linux app: python installer/linux/check.py PROGRAM

Uses it like a person would: opens it, clicks, closes the window, signs in again, removes it. PROGRAM is `skillbot`
once a package is installed, or the path of the AppImage. Discord, Ollama and the browser are stand-ins.

It needs a desktop of its own, with a window manager and an unlocked keyring: see desktop.sh.
"""

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from aiohttp import web  # noqa: E402

from relay.server import Relay  # noqa: E402
from relay.store import Store  # noqa: E402

PROGRAM = sys.argv[1:] or sys.exit(__doc__)
OUT = ROOT / "dist/check"
OUT.mkdir(parents=True, exist_ok=True)
HOME = Path(tempfile.mkdtemp(prefix="skillbot check "))  # the spaces are on purpose
DATA, AUTOSTART = HOME / ".local/share/skillbot", HOME / ".config/autostart/skillbot.desktop"
OPENED, BROWSER_ENV = HOME / "opened", HOME / "browser.env"
failed, started = [], time.time()

(HOME / "bin").mkdir()
(HOME / "run").mkdir(mode=0o700)
browser = HOME / "bin/xdg-open"
browser.write_text(f'#!/bin/sh\nenv > "{BROWSER_ENV}"\necho "$1" > "{OPENED}"\n')
browser.chmod(0o755)
ENV = {name: value for name, value in os.environ.items() if not name.startswith(("XDG_", "WAYLAND", "BROWSER"))}
ENV |= {"HOME": str(HOME), "XDG_RUNTIME_DIR": str(HOME / "run"), "PATH": f"{HOME}/bin:{os.environ['PATH']}",
        "RELAY_URL": "http://localhost:8787"}


def check(text: str, ok, more="") -> None:
    failed.extend([] if ok else [text])
    print(f"{time.time() - started:6.1f}s {'ok  ' if ok else 'FAIL'} {text} {more}", flush=True)


def run(*command) -> str:
    return subprocess.run(command, capture_output=True, text=True, env=ENV, timeout=20).stdout.strip()


def start(*options) -> subprocess.Popen:
    return subprocess.Popen([*PROGRAM, *options], env=ENV, cwd=HOME, stdout=log, stderr=log)


def windows() -> list[str]:
    return run("xdotool", "search", "--onlyvisible", "--name", "^SkillBot$").split()


def press(*keys) -> None:
    if not windows():
        return
    run("xdotool", "windowfocus", "--sync", windows()[0])
    run("xdotool", "key", "--delay", "150", *keys)


def picture(name: str) -> int:
    """Returns how many colours the window has. An empty one has only a few."""
    if not windows():
        return 0
    file = OUT / f"{name}.png"
    run("import", "-window", windows()[0], str(file))
    return int(run("identify", "-format", "%k", str(file)) or 0)


async def until(condition, seconds: float = 15) -> bool:
    end = time.time() + seconds
    while time.time() < end:
        if condition():
            return True
        await asyncio.sleep(0.1)
    return False


class Discord:
    posted = []

    def channels(self, _):
        return [{"id": "50", "name": "help"}]

    async def deliver(self, question, answer):
        self.posted.append(answer)
        return True


async def serve(app, port: int) -> None:
    runner = web.AppRunner(app, shutdown_timeout=0.1)
    await runner.setup()
    await web.TCPSite(runner, "localhost", port).start()


async def ollama() -> None:
    app = web.Application()
    for method, path, data in (("GET", "/api/version", {"version": "1"}),
                               ("GET", "/api/tags", {"models": [{"name": "llama3.2:latest"}]}),
                               ("POST", "/api/chat", {"message": {"content": "Read the README."}})):
        app.router.add_route(method, path, lambda _, data=data: asyncio.sleep(0, web.json_response(data)))
    await serve(app, 11434)


async def use() -> None:
    store, discord = Store(), Discord()
    relay = Relay(store, "id", "secret", "http://localhost:8787", discord)
    await serve(relay.web_app(), 8787)
    await ollama()

    # The first start, before anything is set up
    first = start()
    check("opens a window", await until(windows))
    check("reaches the relay", await until(lambda: relay.sockets), first.poll())
    if not relay.sockets or not windows():
        return
    app = next(iter(relay.sockets))
    check("draws its page", await until(lambda: picture("1-first-start") > 100))
    key = run("secret-tool", "lookup", "service", "SkillBot", "username", "relay")
    check("its key is in the password store", key and store.app_for_token(key) == app)
    check("and in none of its files", key and not any(
        key.encode() in f.read_bytes() for f in HOME.rglob("*") if f.is_file()))
    check("no automatic start before setup is finished", not AUTOSTART.exists())
    press("Tab", "Return")
    check("its button opens Discord in the browser", await until(
        lambda: OPENED.exists() and OPENED.read_text().startswith("https://discord.com/")))
    theirs = BROWSER_ENV.read_text().splitlines() if BROWSER_ENV.exists() else []
    ours = [line for line in theirs if line.startswith(("LD_LIBRARY_PATH=", "QT_", "QTWEBENGINE_"))]
    check("the browser gets none of our settings", theirs and not ours, ours)
    press("Tab", "Return")
    check("its link can be copied for an admin", await until(
        lambda: run("xclip", "-o", "-selection", "clipboard").startswith("https://discord.com/")))
    await asyncio.sleep(1.5)
    picture("2-code")
    press("alt+F4")
    check("closing the window before setup is finished ends it", await until(lambda: first.poll() is not None),
          first.poll())

    # Set up, like after the three steps
    (DATA / "settings.json").write_text(json.dumps(
        {"owner": "AOSSIE-Org", "ai": "ollama", "repos": [{"name": "SkillBot", "branch": "main"}]}))
    store.link_server(900, app, "Test Server")
    await until(lambda: not relay.sockets)
    second = start()
    check("is the same app after a restart", await until(lambda: app in relay.sockets))
    check("starts at sign-in once setup is finished", await until(AUTOSTART.exists))
    await relay.send_question(app, store.add_question(900, 50, 1, 7, "How do I contribute to SkillBot?"))
    check("answers a question from the docs", await until(lambda: discord.posted, 60)
          and discord.posted[0].startswith("Read the README."), discord.posted[:1])
    check("shows that it runs", await until(windows) and await until(lambda: picture("3-running") > 100))
    press("alt+F4")
    check("closing the window hides it", await until(lambda: not windows()))
    await asyncio.sleep(1)
    check("and it keeps running", second.poll() is None and app in relay.sockets)
    another = start()
    check("opening it again shows the same window", await until(windows) and await until(
        lambda: another.poll() is not None) and second.poll() is None)
    check("with its page", await until(lambda: picture("4-again") > 100))
    start("--quit").wait(30)
    check("--quit ends it", await until(lambda: second.poll() is not None), second.poll())
    await until(lambda: not relay.sockets)

    # The next sign-in
    entry = AUTOSTART.read_text(encoding="utf-8")
    wrong = subprocess.run(["desktop-file-validate", str(AUTOSTART)], capture_output=True, text=True)
    check("its sign-in entry is valid", wrong.returncode == 0, wrong.stdout)
    command = next(line for line in entry.splitlines() if line.startswith("Exec=")).removeprefix("Exec=")
    third = subprocess.Popen(["sh", "-c", f"exec {command}"], env=ENV, cwd="/", stdout=log, stderr=log)
    check("starts at sign-in without its window", await until(lambda: app in relay.sockets) and not windows(), command)
    start()
    check("and opens when asked", await until(windows) and await until(lambda: picture("5-after-sign-in") > 100))
    check("--remove says it worked", start("--remove").wait(30) == 0)
    check("--remove deletes its files, automatic start and key", await until(lambda: third.poll() is not None)
          and not DATA.exists() and not AUTOSTART.exists()
          and not run("secret-tool", "lookup", "service", "SkillBot", "username", "relay"))


with open(OUT / "app.log", "w") as log:
    try:
        asyncio.run(use())
    finally:
        subprocess.run([*PROGRAM, "--quit"], env=ENV, stdout=log, stderr=log, timeout=40)
if failed:
    print((OUT / "app.log").read_text(errors="replace")[-5000:])
shutil.rmtree(HOME, ignore_errors=True)
print("FAILED:" if failed else "ALL OK", failed or "")
sys.exit(bool(failed))
