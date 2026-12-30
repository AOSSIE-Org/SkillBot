"""What is different when SkillBot was installed from the Microsoft Store.

Such an app has its own folder, which Windows deletes together with the app. Nothing of ours runs when
it is removed, so everything it keeps has to be in there, including its keys. It also can't write to
the list of programs that start with Windows, and asks Windows for that instead.
"""

import ctypes
import functools
import json
import os
import sys
import xml.etree.ElementTree as ElementTree
from pathlib import Path

NOT_FROM_THE_STORE = 15700  # APPMODEL_ERROR_NO_PACKAGE
TASK = "SkillBot"  # the TaskId in installer/store/AppxManifest.xml
NEVER_ASK = 1  # CRYPTPROTECT_UI_FORBIDDEN


def _package_name() -> str | None:
    """Read SkillBot's Store package name from AppxManifest.xml (frozen) or identity.json (source/CI)."""
    try:
        if getattr(sys, "frozen", False):
            manifest = Path(sys.executable).parent / "AppxManifest.xml"
            identity = ElementTree.parse(manifest).getroot().find("{*}Identity")
            name = identity.get("Name") if identity is not None else None
        else:
            identity_file = Path(__file__).resolve().parent.parent / "installer" / "store" / "identity.json"
            name = json.loads(identity_file.read_text(encoding="utf-8")).get("name")
    except (OSError, ValueError, ElementTree.ParseError):
        return None
    return name if isinstance(name, str) and name else None


@functools.cache
def family() -> str | None:
    """Windows' name for the installed Store app, or None for every other copy."""
    if sys.platform != "win32":
        return None
    length = ctypes.c_uint32(0)
    name = ctypes.windll.kernel32.GetCurrentPackageFamilyName
    if name(ctypes.byref(length), None) == NOT_FROM_THE_STORE:
        return None
    text = ctypes.create_unicode_buffer(length.value)
    if name(ctypes.byref(length), text) != 0:
        return None
    # Running from source under Microsoft Store Python reports Python's own package family, not SkillBot's.
    expected = _package_name()
    package, sep, _ = text.value.partition("_")
    if not expected or not sep or package.casefold() != expected.casefold():
        return None
    return text.value


def folder() -> Path:
    return Path(os.environ["LOCALAPPDATA"]) / "Packages" / family() / "LocalState"


# --- keys -----------------------------------------------------------------------------------------
class _Blob(ctypes.Structure):
    _fields_ = [("size", ctypes.c_uint32), ("data", ctypes.c_void_p)]


def _crypt(name: str, data: bytes) -> bytes:
    """Encrypt or decrypt with the key Windows keeps for this person's account."""
    source, result = ctypes.create_string_buffer(data, len(data)), _Blob()
    given = _Blob(len(data), ctypes.addressof(source))
    if not getattr(ctypes.WinDLL("crypt32", use_last_error=True), name)(
            ctypes.byref(given), None, None, None, None, NEVER_ASK, ctypes.byref(result)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return ctypes.string_at(result.data, result.size)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(result.data))


class Keys:
    """Used in place of `keyring`: Windows' credential store keeps its entries after an app is gone."""

    def __init__(self, place: Path):
        self.place = place / "keys"

    def get_password(self, _, name: str) -> str | None:
        try:
            return _crypt("CryptUnprotectData", (self.place / name).read_bytes()).decode()
        except FileNotFoundError:
            return None

    def set_password(self, _, name: str, value: str) -> None:
        self.place.mkdir(parents=True, exist_ok=True)
        new = self.place / f"{name}.new"
        new.write_bytes(_crypt("CryptProtectData", value.encode()))
        os.replace(new, self.place / name)

    def delete_password(self, _, name: str) -> None:
        (self.place / name).unlink(missing_ok=True)


# --- starting with Windows ------------------------------------------------------------------------
@functools.cache
def _winrt():
    """Windows' own functions for Store apps. The first call lets any of our threads use them."""
    from winrt.windows import applicationmodel
    ctypes.windll.ole32.CoIncrementMTAUsage(ctypes.byref(ctypes.c_void_p()))
    return applicationmodel


def starts_with_windows() -> bool:
    states = _winrt().StartupTaskState
    return _task().state in (states.ENABLED, states.ENABLED_BY_POLICY)


def start_with_windows(on: bool) -> bool:
    """Returns whether it is now as asked. What the person or their company switched off in Windows
    itself stays off: only they can turn it on again there."""
    if on:
        _task().request_enable_async().get()
    else:
        _task().disable()
    return starts_with_windows() == on


def _task():
    return _winrt().StartupTask.get_async(TASK).get()


def restart_after_update() -> None:
    """If the Store closes SkillBot to update it, this asks Windows to start it again afterwards."""
    after_a_restart_of_windows = 8  # RESTART_NO_REBOOT: then, the automatic start does it
    ctypes.windll.kernel32.RegisterApplicationRestart("--background", after_a_restart_of_windows)
