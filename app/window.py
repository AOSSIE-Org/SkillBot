"""What the window's page may ask the app to do."""

import logging
import sys
import webbrowser
from pathlib import Path
from urllib.parse import urlencode

from .docs import FriendlyError
from .service import Service

UI = Path(__file__).parent / "ui" / "index.html"
REPORT = "https://github.com/AOSSIE-Org/SkillBot/issues/new?" + urlencode({
    "title": "Report an answer", "body": "Question:\n\nAnswer SkillBot gave:\n\nWhat is wrong with it:\n"})
logger = logging.getLogger("skillbot.window")


class Buttons:
    """Each public method can be called from the page. Results are {"ok": ...} or {"error": text}."""

    def __init__(self, service: Service):
        self._service = service

    def _run(self, coroutine, timeout: float = 60) -> dict:
        try:
            return {"ok": self._service.call(coroutine, timeout)}
        except FriendlyError as e:
            return {"error": str(e)}
        except Exception:
            logger.exception("A button failed")
            return {"error": "Something went wrong. Please try again."}

    def state(self) -> dict:
        return {**self._service.snapshot(), "can_close": sys.platform in ("win32", "linux")}  # see windows.py and linux.py

    def set_autostart(self, on: bool) -> dict:
        return self._run(self._service.set_autostart(bool(on)))

    def report_answer(self) -> dict:
        webbrowser.open(REPORT)
        return {"ok": None}

    def add_to_discord(self) -> dict:
        return self._run(self._service.add_to_discord())

    def discord_link(self) -> dict:
        return self._run(self._service.discord_link())

    def find_repos(self, address: str) -> dict:
        return self._run(self._service.find_repos(address))

    def use_repos(self, owner: str, repos: list, channel_id: str | None) -> dict:
        return self._run(self._service.use_repos(owner, repos, channel_id))

    def use_ollama(self) -> dict:
        return self._run(self._service.use_ollama(), timeout=6 * 3600)

    def connect_openrouter(self) -> dict:
        return self._run(self._service.connect_openrouter())

    def use_openrouter(self, model: str) -> dict:
        return self._run(self._service.use_openrouter(model), timeout=130)

    def disconnect_openrouter(self) -> dict:
        return self._run(self._service.disconnect_openrouter())
