"""Starting SkillBot when the person signs in to Windows.

Only the installed app does this, never a copy run from the source code. A Microsoft Store version
will need Windows' StartupTask here instead, because Store apps can't write this part of the registry.
"""

import sys

from .config import app_name

RUN = r"Software\Microsoft\Windows\CurrentVersion\Run"
# Where Windows remembers what was switched off in Task Manager or Settings > Apps > Startup.
APPROVED = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"


def available() -> bool:
    return sys.platform == "win32" and getattr(sys, "frozen", False)


def is_on() -> bool | None:
    """None when this copy can't start automatically."""
    if not available():
        return None
    switch = _read(APPROVED)
    return _read(RUN) is not None and not (switch and switch[0] % 2)  # an odd first byte means off


def register() -> None:
    """Ask Windows to start this app. If it was switched off in Windows itself, it stays off."""
    if available():
        import winreg
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN) as key:
            winreg.SetValueEx(key, app_name(), 0, winreg.REG_SZ, f'"{sys.executable}" --background')


def turn(on: bool) -> None:
    if available():
        _delete(APPROVED)
        register() if on else _delete(RUN)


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
