"""Runs the app in the background: stays connected to the relay and answers its questions."""

import asyncio
import logging
import platform
import threading
import time
import webbrowser
from pathlib import Path

import aiohttp

from . import autostart, openrouter
from .ai import AIProblem, Ollama, write_answer
from .config import Config, Secrets, StoreProblem
from .docs import Docs, FriendlyError, copy_docs, list_repos
from .openrouter import OpenRouter

logger = logging.getLogger("skillbot")

REFRESH_DOCS_SECONDS = 24 * 3600
RETRY_AI_SECONDS = 30
RESEND_SECONDS = 120
RESTART_SECONDS = 5
LINK_SECONDS = 15 * 60  # how long a link to Discord works, see relay/store.py


class Service:
    def __init__(self, folder: Path, relay_url: str, ollama_url: str = "http://localhost:11434",
                 openrouter_url: str = openrouter.URL, secrets=None):
        self.folder, self.relay_url, self.ollama_url = folder, relay_url.rstrip("/"), ollama_url
        self.openrouter_url = openrouter_url
        self.config, self.secrets = Config(folder), Secrets() if secrets is None else secrets
        self.token: str | None = None  # this app's key for the relay
        self.new_token: str | None = None  # received, but not saved yet
        self.registering = asyncio.Lock()
        self.code: str | None = None  # shown here and on the page where the link is confirmed
        self.code_until = 0.0
        self.openrouter: OpenRouter | None = None
        self.connecting: asyncio.Task | None = None
        self.ai_changed = asyncio.Event()
        self.docs: Docs | None = None
        self.docs_version = 0
        self.docs_lock = asyncio.Lock()
        self.refreshing: asyncio.Task | None = None
        self._replaced_refreshes: set[asyncio.Task] = set()
        self.socket: aiohttp.ClientWebSocketResponse | None = None
        self.questions: asyncio.Queue = asyncio.Queue()
        self.known: set[int] = set()  # questions received and not yet delivered
        self.answers: dict[int, str] = {}  # written, but not yet confirmed as posted
        # Everything the window shows. Read by window.py.
        self.state = {
            "online": False, "server": None, "owner": self.config.get("owner"), "docs": None,
            "ollama": {"status": "off"},
            "openrouter": {"status": "off", "model": self.config.get("model"), "models": [], "error": None},
            "answered": 0, "answering": False, "problem": None,
        }

    @property
    def ai(self) -> Ollama | OpenRouter | None:
        """The chosen AI, once it can answer."""
        if self.config.get("ai") == "openrouter":
            return self.openrouter
        if self.config.get("ai") == "ollama" and self.state["ollama"]["status"] == "ready":
            return self.ollama
        return None

    @property
    def set_up(self) -> bool:
        return bool(self.config.get("owner") and self.config.get("ai"))

    def snapshot(self) -> dict:
        return {**self.state, "ai": self.config.get("ai"), "ready": self.ai is not None,
                "autostart": autostart.is_on(), "code": self.code if time.monotonic() < self.code_until else None}

    # --- running ------------------------------------------------------------------------------
    def start_thread(self) -> None:
        ready = threading.Event()

        def run() -> None:
            self.loop = asyncio.new_event_loop()
            self.loop.run_until_complete(self.run(ready))

        threading.Thread(target=run, daemon=True).start()
        ready.wait()

    def call(self, coroutine, timeout: float = 60):
        """Run a coroutine from the window's thread and wait for its result."""
        return asyncio.run_coroutine_threadsafe(coroutine, self.loop).result(timeout)

    async def run(self, ready: threading.Event | None = None) -> None:
        async with aiohttp.ClientSession(headers={"User-Agent": "SkillBot"},
                                         timeout=aiohttp.ClientTimeout(total=30)) as session:
            self.session = session
            self.ollama = Ollama(session, self.ollama_url)
            await self.load_openrouter()
            self.start_with_computer()
            if ready:
                ready.set()
            await asyncio.gather(*(self.keep_running(job) for job in (
                self.stay_connected, self.keep_docs_fresh, self.watch_ai, self.answer_all, self.resend_answers)))

    async def keep_running(self, job) -> None:
        """One unexpected problem must not stop SkillBot until somebody notices."""
        while True:
            try:
                await job()
            except Exception:
                logger.exception("%s stopped unexpectedly, starting it again", job.__name__)
            await asyncio.sleep(RESTART_SECONDS)

    def start_with_computer(self) -> None:
        """Once setup is finished, start with the computer unless the person turned that off."""
        if self.set_up and self.config.get("autostart", True):
            autostart.register()

    async def set_autostart(self, on: bool) -> None:
        autostart.turn(on)
        self.config.save(autostart=on)

    # --- relay --------------------------------------------------------------------------------
    async def stay_connected(self) -> None:
        wait = 1
        while True:
            try:
                headers = {"Authorization": f"Bearer {await self.ensure_registered()}"}
                async with self.session.ws_connect(f"{self.relay_url}/api/connect", headers=headers,
                                                   heartbeat=30) as socket:
                    self.socket, self.state["online"], self.state["problem"], wait = socket, True, None, 1
                    async for message in socket:
                        if message.type == aiohttp.WSMsgType.TEXT:
                            await self.on_message(message.json())
            except aiohttp.WSServerHandshakeError as e:
                if e.status == 401:  # the relay no longer knows this app, so start again
                    await self.forget_token()
                    self.state["server"] = None
            except StoreProblem as e:
                self.state["problem"] = str(e)
            except (aiohttp.ClientError, TimeoutError, OSError):
                pass
            self.socket, self.state["online"] = None, False
            await asyncio.sleep(wait)
            wait = min(wait * 2, 60)

    async def ensure_registered(self) -> str:
        """Returns this app's key for the relay. The first time, it asks the relay for one."""
        async with self.registering:
            if not self.token:
                # If the store can't be read, this raises. Asking for a new key instead would
                # disconnect the Discord server for good.
                self.token = await self.load_token()
            if not self.token:
                if not self.new_token:
                    async with self.session.post(f"{self.relay_url}/api/register") as response:
                        response.raise_for_status()
                        self.new_token = (await response.json())["token"]
                await asyncio.to_thread(self.secrets.set, "relay", self.new_token)
                self.token, self.new_token = self.new_token, None
            return self.token

    async def load_token(self) -> str | None:
        """Early versions kept the key in settings.json. Move it, and keep using it there if that fails."""
        old = self.config.get("token")
        if not old:
            return await asyncio.to_thread(self.secrets.get, "relay")
        try:
            await asyncio.to_thread(self.secrets.set, "relay", old)
        except StoreProblem:
            return old
        del self.config["token"]
        self.config.save()
        return old

    async def forget_token(self) -> None:
        self.token = None
        if self.config.pop("token", None):
            self.config.save()
        await asyncio.to_thread(self.secrets.delete, "relay")

    async def on_message(self, data: dict) -> None:
        if data["type"] == "server":
            self.state["server"] = data["server"]
        elif data["type"] == "linked":
            self.code = None
        elif data["type"] == "question":
            if data["id"] in self.answers:  # written earlier, but the connection dropped
                await self.send_answer(data["id"])
            elif data["id"] not in self.known:
                self.known.add(data["id"])
                self.questions.put_nowait(data)
        elif data["type"] == "delivered":
            self.known.discard(data["id"])
            if self.answers.pop(data["id"], None) is not None:
                self.state["answered"] += 1

    async def send_answer(self, question_id: int) -> None:
        if self.socket and not self.socket.closed:
            try:
                await self.socket.send_json(
                    {"type": "answer", "id": question_id, "text": self.answers[question_id]})
            except ConnectionError:
                pass  # the relay asks again after reconnecting

    async def resend_answers(self) -> None:
        """Try again to post what the relay hasn't confirmed, e.g. after a problem at Discord. The
        relay deletes a question once it is posted, so this never posts one twice."""
        while True:
            await asyncio.sleep(RESEND_SECONDS)
            for question_id in list(self.answers):
                if question_id in self.answers:
                    await self.send_answer(question_id)

    # --- answering ----------------------------------------------------------------------------
    async def answer_all(self) -> None:
        while True:
            question = await self.questions.get()
            while self.docs is None or self.ai is None:  # setup isn't finished; the question waits
                await self.wake_ollama()
                await asyncio.sleep(0.5)
            self.state["answering"] = True
            try:
                ai = self.ai
                parts = self.docs.find(question["text"], ai.max_chars)
                self.answers[question["id"]] = await write_answer(ai, question["text"], parts)
                self.state["problem"] = None
                await self.send_answer(question["id"])
            except AIProblem as e:
                self.state["problem"], self.state["answering"] = str(e), False
                self.questions.put_nowait(question)
                self.ai_changed.clear()
                try:  # try again later, or as soon as another AI is chosen
                    await asyncio.wait_for(self.ai_changed.wait(), RETRY_AI_SECONDS)
                except TimeoutError:
                    pass
            except Exception:
                logger.warning("The AI did not answer, trying again", exc_info=True)
                await asyncio.sleep(RESTART_SECONDS)
                self.questions.put_nowait(question)
            finally:
                self.state["answering"] = False

    # --- docs ---------------------------------------------------------------------------------
    def _handle_refresh_done(self, task: asyncio.Task) -> None:
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.exception("Background docs refresh failed", exc_info=exc)

    def start_refresh(self) -> asyncio.Task:
        """Cancel any in-flight docs refresh and start a new one."""
        prev = self.refreshing
        if prev and not prev.done():
            self._replaced_refreshes.add(prev)
            prev.add_done_callback(self._replaced_refreshes.discard)
            prev.cancel()
        task = asyncio.create_task(self.refresh_docs())
        task.add_done_callback(self._handle_refresh_done)
        self.refreshing = task
        return task

    async def keep_docs_fresh(self) -> None:
        while True:
            if self.config.get("repos"):
                saved = await asyncio.to_thread(
                    Docs, self.folder / "docs", self.config["owner"], self.config["repos"])
                if saved.parts:  # otherwise questions wait for the first copy
                    self.docs = saved
                while not self.state["online"]:  # there may be no Wi-Fi yet when the computer starts
                    await asyncio.sleep(1)
                task = self.start_refresh()
                try:
                    await task
                except asyncio.CancelledError:
                    was_replaced = task in self._replaced_refreshes
                    self._replaced_refreshes.discard(task)
                    if not was_replaced:
                        raise
            await asyncio.sleep(REFRESH_DOCS_SECONDS)

    async def refresh_docs(self) -> None:
        version = self.docs_version
        try:
            async with self.docs_lock:
                if version != self.docs_version:
                    return
                owner, repos = self.config["owner"], list(self.config["repos"])

                def progress(done: int, total: int) -> None:
                    if version == self.docs_version:
                        self.state["docs"] = {"done": done, "total": total, "files": None}

                progress(0, len(repos))
                files = await copy_docs(self.session, owner, repos, self.folder / "docs", progress)
                if version != self.docs_version:
                    return
                docs = await asyncio.to_thread(Docs, self.folder / "docs", owner, repos)
                if version != self.docs_version:
                    return
                self.docs = docs
                self.state["docs"] = {"done": len(repos), "total": len(repos), "files": files}
        except asyncio.CancelledError:
            if version == self.docs_version:
                raise
            return

    # --- AI -----------------------------------------------------------------------------------
    async def watch_ai(self) -> None:
        """Keep state["ollama"] true, including when Ollama is installed or closed later."""
        await self.check_ollama()
        await self.wake_ollama()
        while True:
            await self.check_ollama()
            if self.state["openrouter"]["status"] == "connected" and not self.state["openrouter"]["models"]:
                try:
                    self.state["openrouter"]["models"] = await openrouter.list_models(self.session, self.openrouter_url)
                except (aiohttp.ClientError, TimeoutError, KeyError, ValueError) as e:
                    logger.warning("Could not list OpenRouter's models yet: %r", e)
            await asyncio.sleep(3)

    async def check_ollama(self) -> None:
        if self.state["ollama"]["status"] in ("downloading", "starting"):
            return
        try:
            if not await self.ollama.running():
                status = "stopped" if self.ollama.installed() else "missing"
            else:
                status = "ready" if await self.ollama.has_model() else "no_model"
        except (aiohttp.ClientError, TimeoutError):
            status = "stopped"
        if self.state["ollama"]["status"] not in ("downloading", "starting"):
            self.state["ollama"] = {"status": status}

    async def start_ollama(self) -> bool:
        self.state["ollama"] = {"status": "starting"}
        try:
            self.ollama.start()
            for _ in range(60):
                if await self.ollama.running():
                    self.state["ollama"] = {"status": "off"}  # check_ollama() sees what it can do
                    return True
                await asyncio.sleep(1)
        except OSError:
            logger.exception("Ollama could not be started")
        self.state["ollama"] = {"status": "stopped"}
        return False

    async def wake_ollama(self) -> None:
        """Start Ollama when it is needed: its own automatic start can be switched off."""
        if self.config.get("ai") == "ollama" and self.state["ollama"]["status"] == "stopped":
            if await self.start_ollama():
                await self.check_ollama()

    def choose_ai(self, name: str | None, **more) -> None:
        self.config.save(ai=name, **more)
        self.start_with_computer()
        self.state["problem"] = None
        self.ai_changed.set()

    async def use_ollama(self) -> None:
        """What the Ollama button does, from wherever setup currently is. The AI in use only
        changes once Ollama is ready."""
        if not await self.ollama.running():
            if not self.ollama.installed():
                self.ollama.open_download_page()
                return  # watch_ai notices once it is installed
            if not await self.start_ollama():
                raise FriendlyError("Ollama didn't start. Open Ollama yourself, then try again.")
        if not await self.ollama.has_model():
            self.state["ollama"] = {"status": "downloading", "done": 0, "total": 0}

            def progress(done: int, total: int) -> None:
                if total >= self.state["ollama"]["total"]:  # the model's small extra files don't count
                    self.state["ollama"] = {"status": "downloading", "done": done, "total": total}

            try:
                await self.ollama.download_model(progress)
            except (aiohttp.ClientError, TimeoutError):
                self.state["ollama"] = {"status": "no_model"}
                raise FriendlyError("The download stopped. Try again and it continues where it left off.") from None
            except FriendlyError:
                self.state["ollama"] = {"status": "no_model"}
                raise
        self.state["ollama"] = {"status": "ready"}
        self.choose_ai("ollama")

    async def load_openrouter(self) -> None:
        try:
            key = await asyncio.to_thread(self.secrets.get, "openrouter")
        except StoreProblem as e:
            key, self.state["openrouter"]["error"] = None, str(e)
        if key:
            self.state["openrouter"]["status"] = "connected"
            if self.config.get("model"):
                self.openrouter = OpenRouter(self.session, key, self.config["model"], self.openrouter_url)

    async def connect_openrouter(self) -> None:
        """Open OpenRouter's page. The window follows state["openrouter"] from here."""
        if self.connecting:
            self.connecting.cancel()
        self.connecting = asyncio.create_task(self._connect_openrouter())

    async def _connect_openrouter(self) -> None:
        shown = self.state["openrouter"]
        shown.update(status="waiting", error=None)
        try:
            key = await openrouter.connect(self.session, webbrowser.open, self.openrouter_url)
            await asyncio.to_thread(self.secrets.set, "openrouter", key)
            shown["status"] = "connected"
        except TimeoutError:
            shown.update(status="off", error="The approval page expired. Please try again.")
        except FriendlyError as e:
            shown.update(status="off", error=str(e))

    async def use_openrouter(self, model: str) -> None:
        key = await asyncio.to_thread(self.secrets.get, "openrouter")
        if not key:
            self.state["openrouter"]["status"] = "off"
            raise FriendlyError("Connect with OpenRouter first.")
        chosen = OpenRouter(self.session, key, model, self.openrouter_url)
        try:
            await chosen.check()
        except (aiohttp.ClientError, TimeoutError):
            raise FriendlyError("Couldn't reach OpenRouter. Check your internet connection and try again.") from None
        self.openrouter, self.state["openrouter"]["model"] = chosen, model
        self.choose_ai("openrouter", model=model)

    async def disconnect_openrouter(self) -> None:
        await asyncio.to_thread(self.secrets.delete, "openrouter")
        self.openrouter = None
        self.state["openrouter"].update(status="off", model=None, error=None)
        self.choose_ai(None if self.config.get("ai") == "openrouter" else self.config.get("ai"), model=None)

    # --- buttons in the window ------------------------------------------------------------------
    async def discord_link(self) -> str:
        """A link that connects a Discord server to this computer. The page that confirms it shows
        this computer's name and the same code as the window."""
        try:
            headers = {"Authorization": f"Bearer {await self.ensure_registered()}"}
            async with self.session.post(f"{self.relay_url}/api/link", headers=headers,
                                         json={"name": platform.node()}) as response:
                response.raise_for_status()
                link = await response.json()
            self.code, self.code_until = link.get("code"), time.monotonic() + LINK_SECONDS
            return link["url"]
        except (aiohttp.ClientError, TimeoutError, OSError):
            raise FriendlyError("SkillBot's service can't be reached right now. Try again in a minute.") from None

    async def add_to_discord(self) -> None:
        webbrowser.open(await self.discord_link())

    async def find_repos(self, address: str) -> dict:
        owner, repos = await list_repos(self.session, address)
        return {"owner": owner, "repos": repos}

    async def use_repos(self, owner: str, repos: list[dict], channel_id: str | None) -> None:
        if not repos:
            raise FriendlyError("Select at least one repository.")
        self.config.save(owner=owner, repos=[{"name": r["name"], "branch": r["branch"]} for r in repos])
        self.state["owner"] = owner
        self.docs_version += 1
        try:
            if self.socket and not self.socket.closed:
                await self.socket.send_json({"type": "set_channel", "channel_id": channel_id})
        except ConnectionError:
            logger.warning("Socket closed while sending repo update; continuing with refresh")
        finally:
            self.start_refresh()
