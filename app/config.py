"""Where the app keeps its settings and its copy of the docs."""

import json
import logging
import os
import shutil
import sys
import threading
import zlib
from pathlib import Path

import keyring
from keyring.errors import PasswordDeleteError

from . import msstore
from .docs import FriendlyError

logger = logging.getLogger("skillbot.config")
ICON = Path(__file__).parent / "ui" / "skillbot.ico"


def app_name() -> str:
    """What this copy is called in Windows and in the credential store. A copy with its own
    SKILLBOT_HOME, used for testing, stays completely apart from the real one."""
    own = os.getenv("SKILLBOT_HOME")
    if own:
        return f"SkillBot test {zlib.crc32(own.encode()):08x}"
    return "SkillBot from the Store" if msstore.family() else "SkillBot"


def relay_url() -> str:
    """The address the installer was built with (see installer/build.py), or this computer."""
    built_in = Path(__file__).parent / "relay_url.txt"
    return os.getenv("RELAY_URL") or (
        built_in.read_text(encoding="utf-8").strip() if built_in.exists() else "http://localhost:8787")


def home() -> Path:
    """The system's standard folder for app data, so nobody has to choose one."""
    if os.getenv("SKILLBOT_HOME"):
        return Path(os.environ["SKILLBOT_HOME"])
    if msstore.family():
        return msstore.folder()
    if sys.platform == "win32":
        return Path(os.environ["LOCALAPPDATA"]) / "SkillBot"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "SkillBot"
    return Path(os.getenv("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "skillbot"


class StoreProblem(FriendlyError):
    def __init__(self):
        super().__init__(
            "This computer's password store isn't available, so SkillBot can't keep its connection safely. "
            + ("Unlock it, or install GNOME Keyring or KWallet and sign in again." if sys.platform == "linux"
               else "Restart the computer, then try again."))


class Secrets:
    """Keys kept in the system's own credential store (Windows Credential Manager, Mac Keychain, GNOME
    Keyring or KWallet), or encrypted in the app's folder if it came from the Microsoft Store (see msstore.py):
    "relay" is this app's key for the relay, "openrouter" the one for OpenRouter.

    Windows' own errors are not KeyringErrors, so every kind is caught here. Only their type is
    logged, in case a message ever holds a key."""

    one_at_a_time = threading.Lock()  # on Windows, saving a second key first moves the first one

    @property
    def store(self):
        return msstore.Keys(home()) if msstore.family() else keyring

    def get(self, name: str) -> str | None:
        """None means there is no such key. StoreProblem means it can't be read right now."""
        with self.one_at_a_time:
            try:
                return self.store.get_password(app_name(), name)
            except Exception as e:
                logger.error("Reading the %s key failed: %s", name, type(e).__name__)
                raise StoreProblem from None

    def set(self, name: str, value: str) -> None:
        with self.one_at_a_time:
            try:
                self.store.set_password(app_name(), name, value)
            except Exception as e:
                logger.error("Saving the %s key failed: %s", name, type(e).__name__)
                raise StoreProblem from None

    def delete(self, name: str) -> bool:
        """Returns whether the key is gone."""
        with self.one_at_a_time:
            try:
                self.store.delete_password(app_name(), name)
            except PasswordDeleteError:
                pass  # there was none
            except Exception as e:
                logger.error("Deleting the %s key failed: %s", name, type(e).__name__)
                return False
            return True


class Config(dict):
    """Settings saved as JSON: owner, repos ([{name, branch}]), ai ("ollama" or "openrouter"), model
    (the one chosen on OpenRouter) and autostart (False once turned off here). No keys: see Secrets."""

    def __init__(self, folder: Path):
        super().__init__()
        self.path = folder / "settings.json"
        self._lock = threading.Lock()
        try:
            self.update(json.loads(self.path.read_text(encoding="utf-8")))
        except (FileNotFoundError, ValueError):
            pass

    def save(self, **changes) -> None:
        with self._lock:
            self.update(changes)
            self._write()

    def remove(self, name: str) -> None:
        """Remove a setting and save, if it is there."""
        with self._lock:
            if name in self:
                del self[name]
                self._write()

    def _write(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self, indent=2), encoding="utf-8")
        os.replace(temporary, self.path)


def remove_everything() -> bool:
    """Delete what the app saved. Only its own files, in case the folder holds anything else. Returns whether
    the keys are gone too."""
    keys_gone = all([Secrets().delete(name) for name in ("relay", "openrouter")])
    for name in ("docs", "logs", "window"):
        shutil.rmtree(home() / name, ignore_errors=True)
    for name in ("settings.json", "settings.tmp"):
        (home() / name).unlink(missing_ok=True)
    try:
        home().rmdir()
    except OSError:
        pass  # already gone, or not empty
    return keys_gone
