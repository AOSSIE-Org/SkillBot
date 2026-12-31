"""Run the relay: python -m relay

apps         list the apps that use this relay
remove ID    cancel one app's key and disconnect its server. Other apps don't notice.

On your own computer it reads .env and accepts connections only from that computer. On a host, which
sets PORT, it accepts connections from everywhere and takes the same settings as variables.
"""

import asyncio
import logging
import os
import signal
import socket
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

import aiohttp
import discord
from aiohttp import web
from dotenv import load_dotenv

from .discord_bot import SkillBotDiscord
from .server import Relay, clean_name
from .store import Store

ROOT = Path(__file__).resolve().parent.parent
RETRY_SECONDS, LONGEST_RETRY_SECONDS = 15, 600
logger = logging.getLogger("relay")


def place() -> tuple[str, str, int, Path]:
    """Returns the relay's public address, where it listens (address and port) and its data folder."""
    url, data = os.getenv("RELAY_URL", "").strip(), os.getenv("DATA_DIR") or os.getenv("RAILWAY_VOLUME_MOUNT_PATH")
    if "PORT" not in os.environ:
        url = url or "http://localhost:8787"
        return url, "127.0.0.1", urlparse(url).port or 8787, Path(data or ROOT)
    if not url and os.getenv("RAILWAY_PUBLIC_DOMAIN"):
        url = "https://" + os.environ["RAILWAY_PUBLIC_DOMAIN"]
    if not url.startswith("https://"):
        sys.exit("This relay has no public address yet. Create one, or set RELAY_URL to its https:// address.")
    if not data:
        sys.exit("Attach a volume, or set DATA_DIR to a folder that is kept. Without it, every restart would "
                 "disconnect all Discord servers.")
    return url, "0.0.0.0", int(os.environ["PORT"]), Path(data)


def reserve(listen: str, port: int) -> socket.socket:
    """Take the port before connecting to Discord, so a second relay stops before it can answer."""
    taken = socket.socket()
    if os.name == "posix":
        taken.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        taken.bind((listen, port))
    except OSError as e:
        sys.exit(f"Port {port} can't be used. Is the relay already running? ({e})")
    return taken


async def main() -> None:
    load_dotenv(ROOT / ".env")
    names = ("DISCORD_CLIENT_ID", "DISCORD_CLIENT_SECRET", "DISCORD_BOT_TOKEN")
    client_id, secret, token = (os.getenv(n, "").strip() for n in names)
    missing = [n for n, v in zip(names, (client_id, secret, token)) if not v]
    if missing:
        sys.exit(f"Missing settings: {', '.join(missing)}. Add them to .env, or as variables on your host. "
                 "See DEVELOPMENT.md, step 1.")

    url, listen, port, data = place()
    door = reserve(listen, port)
    store: Store | None = None
    runner: web.AppRunner | None = None
    opener: asyncio.Task[None] | None = None
    runner_setup = False

    try:
        store = Store(str(data / "relay.db"))
        bot = SkillBotDiscord(store)
        bot.relay = Relay(store, client_id, secret, url, bot)
        runner = web.AppRunner(bot.relay.web_app(), access_log=None)  # addresses contain one-time codes
        await runner.setup()
        runner_setup = True
        site = web.SockSite(runner, door)

        async def open_when_ready() -> None:
            # Before this, channel lists are empty and answers can't be posted. Apps keep retrying.
            await bot.wait_until_ready()
            await site.start()
            logger.info("Ready for apps at %s", url)

        async with bot:
            await bot.login(token)
            opener = asyncio.create_task(open_when_ready())
            await bot.connect()
    except discord.LoginFailure:
        sys.exit("Discord rejected DISCORD_BOT_TOKEN. Copy it again from the Developer Portal, Bot page.")
    finally:
        if opener is not None:
            opener.cancel()
            await asyncio.gather(opener, return_exceptions=True)
        if runner_setup and runner is not None:
            await runner.cleanup()
        door.close()
        if store is not None:
            store.db.close()


async def keep_running() -> None:
    """Try again after a problem. Without internet that is every few seconds, because the computer may
    just have started. Otherwise the waits grow: Discord cancels a token that connects too often."""
    wait = RETRY_SECONDS
    while True:
        started = time.monotonic()
        try:
            return await main()
        except aiohttp.ClientConnectionError as e:
            logger.warning("Can't reach Discord, trying again: %s", e)
            await asyncio.sleep(RETRY_SECONDS)
        except Exception:
            wait = RETRY_SECONDS if time.monotonic() - started > LONGEST_RETRY_SECONDS else wait
            logger.exception("The relay stopped, trying again in %d seconds", wait)
            await asyncio.sleep(wait)
            wait = min(wait * 2, LONGEST_RETRY_SECONDS)


def manage(command: str, *values: str) -> None:
    """The commands for whoever runs the relay. A running relay follows within a few seconds."""
    load_dotenv(ROOT / ".env")
    file = place()[3] / "relay.db"
    if not file.exists():
        sys.exit(f"There is no relay.db in {file.parent}. Start the relay once first.")
    store = Store(str(file))
    if command == "apps" and not values:
        print(f"{'ID':18}{'Added':12}{'Computer':42}Discord server")
        for app in store.apps():
            added = time.strftime("%Y-%m-%d", time.localtime(app["created"]))
            print(f"{app['id']:18}{added:12}{app['computer'] or '-':42}{clean_name(app['server']) or '-'}")
    elif command == "remove" and len(values) == 1:
        if not store.remove_app(values[0]):
            sys.exit(f"There is no app {values[0]}. To see all of them: python -m relay apps")
        print("Removed. Its key no longer works, and its Discord server is disconnected.")
    else:
        sys.exit("Use: python -m relay, python -m relay apps, or python -m relay remove ID")


if __name__ == "__main__":
    if len(sys.argv) > 1:
        sys.stdout.reconfigure(errors="replace")  # server names can hold emoji the terminal can't show
        manage(*sys.argv[1:])
        sys.exit()
    if sys.stderr is None:  # started without a window (pythonw), so keep the messages in a file
        log = ROOT / "relay.log"
        small = log.exists() and log.stat().st_size < 1_000_000
        sys.stdout = sys.stderr = open(log, "a" if small else "w", encoding="utf-8", buffering=1)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    signal.signal(signal.SIGTERM, signal.default_int_handler)  # how a host stops it: close properly
    try:
        asyncio.run(keep_running())
    except KeyboardInterrupt:
        pass
