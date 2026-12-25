"""Where the app keeps its settings and its copy of the docs."""

import json
import os
import shutil
import sys
import zlib
from pathlib import Path

import keyring
from keyring.errors import KeyringError

ICON = Path(__file__).parent / "ui" / "skillbot.ico"


def app_name() -> str:
    """What this copy is called in Windows and in the credential store. A copy with its own
    SKILLBOT_HOME, used for testing, stays completely apart from the real one."""
    own = os.getenv("SKILLBOT_HOME")
    return f"SkillBot test {zlib.crc32(own.encode()):08x}" if own else "SkillBot"


def relay_url() -> str:
    """The address the installer was built with (see installer/build.py), or this computer."""
    built_in = Path(__file__).parent / "relay_url.txt"
    return os.getenv("RELAY_URL") or (
        built_in.read_text(encoding="utf-8").strip() if built_in.exists() else "http://localhost:8787")


def home() -> Path:
    """The system's standard folder for app data, so nobody has to choose one."""
    if os.getenv("SKILLBOT_HOME"):
        return Path(os.environ["SKILLBOT_HOME"])
    if sys.platform == "win32":
        return Path(os.environ["LOCALAPPDATA"]) / "SkillBot"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "SkillBot"
    return Path(os.getenv("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "skillbot"


class Secrets:
    """Keys kept in the system's own credential store (Windows Credential Manager, Mac Keychain)."""

    def get(self, name: str) -> str | None:
        try:
            return keyring.get_password(app_name(), name)
        except KeyringError:
            return None

    def set(self, name: str, value: str) -> bool:
        try:
            keyring.set_password(app_name(), name, value)
            return True
        except KeyringError:
            return False

    def delete(self, name: str) -> None:
        try:
            keyring.delete_password(app_name(), name)
        except KeyringError:
            pass


class Config(dict):
    """Settings saved as JSON: token, owner, repos ([{name, branch}]), ai ("ollama" or
    "openrouter"), model (the one chosen on OpenRouter) and autostart (False once turned off here)."""

    def __init__(self, folder: Path):
        super().__init__()
        self.path = folder / "settings.json"
        try:
            self.update(json.loads(self.path.read_text(encoding="utf-8")))
        except (FileNotFoundError, ValueError):
            pass

    def save(self, **changes) -> None:
        self.update(changes)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(json.dumps(self, indent=2), encoding="utf-8")
        os.replace(temporary, self.path)


def remove_everything() -> None:
    """Delete what the app saved. Only its own files, in case the folder holds anything else."""
    Secrets().delete("openrouter")
    for name in ("docs", "logs", "window"):
        shutil.rmtree(home() / name, ignore_errors=True)
    for name in ("settings.json", "settings.tmp"):
        (home() / name).unlink(missing_ok=True)
    try:
        home().rmdir()
    except OSError:
        pass  # already gone, or not empty
