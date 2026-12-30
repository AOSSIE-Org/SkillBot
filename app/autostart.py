"""Starting SkillBot when the person signs in to the computer.

Only the installed app does this, never a copy run from the source code. Windows has a list for it in the
registry. A copy from the Microsoft Store can't write to that, so it asks Windows (see msstore.py). Linux
desktops start what has a file in ~/.config/autostart.
"""

import os
import sys
from pathlib import Path

from . import msstore
from .config import app_name
from .docs import FriendlyError

RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
# Where Windows remembers what was switched off in Task Manager or Settings > Apps > Startup.
APPROVED = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"


def available() -> bool:
    return sys.platform in ("win32", "linux") and getattr(sys, "frozen", False)


def is_on() -> bool | None:
    """None when this copy can't start automatically."""
    if not available():
        return None
    if sys.platform == "linux":
        return _file().exists() and not _switched_off()
    if msstore.family():
        return msstore.starts_with_windows()
    switch = _read(APPROVED)
    return _read(RUN) is not None and not (switch and switch[0] % 2)  # an odd first byte means off


def register() -> None:
    """Ask the system to start this app. If it was switched off in the system itself, it stays off."""
    if available() and sys.platform == "linux":
        if not _switched_off():
            _file().parent.mkdir(parents=True, exist_ok=True)
            _file().write_text(_entry(os.getenv("APPIMAGE") or sys.executable), encoding="utf-8")
    elif available() and msstore.family():
        msstore.start_with_windows(True)
    elif available():
        import winreg
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN) as key:
            winreg.SetValueEx(key, app_name(), 0, winreg.REG_SZ, f'"{sys.executable}" --background')


def turn(on: bool) -> None:
    if available() and sys.platform == "linux":
        _file().unlink(missing_ok=True)
        if on:
            register()
    elif available() and msstore.family():
        if not msstore.start_with_windows(on):
            os.startfile("ms-settings:startupapps")
            raise FriendlyError(f"Windows decides this one. Turn SkillBot {'on' if on else 'off'} on the Settings "
                                "page that just opened.")
    elif available():
        _delete(APPROVED)
        register() if on else _delete(RUN)


def _file() -> Path:
    """Where Linux desktops look for what to start."""
    settings = Path(os.getenv("XDG_CONFIG_HOME") or Path.home() / ".config")
    return settings / "autostart" / f"{app_name().lower().replace(' ', '-')}.desktop"


def _switched_off() -> bool:
    """Whether it was switched off in the desktop's own settings, which keep the file and add a line."""
    lines = _file().read_text(encoding="utf-8").splitlines() if _file().exists() else []
    return "Hidden=true" in lines or "X-GNOME-Autostart-enabled=false" in lines


def _entry(program: str) -> str:
    """Desktops leave out an entry whose TryExec is gone, so none stays behind when the app is removed."""
    quoted = program
    for sign in '\\"`$':
        quoted = quoted.replace(sign, f"\\{sign}")
    quoted = quoted.replace("\\", "\\\\").replace("%", "%%")
    tried = program.replace("\\", "\\\\")
    return (f"[Desktop Entry]\nType=Application\nName=SkillBot\nIcon=skillbot\nTryExec={tried}\n"
            f'Exec="{quoted}" --background\n')


def _read(path: str):
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path) as key:
            return winreg.QueryValueEx(key, app_name())[0]
    except FileNotFoundError:
        return None


def _delete(path: str) -> None:
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, path, 0, winreg.KEY_SET_VALUE) as key:
            winreg.DeleteValue(key, app_name())
    except FileNotFoundError:
        pass
