"""What makes SkillBot a normal Linux app: one copy at a time, an icon in the panel, and a window that
can be closed while SkillBot keeps running."""

import fcntl
import logging
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

from .config import ICON, home

logger = logging.getLogger("skillbot.linux")
PANEL = "org.kde.StatusNotifierWatcher"  # what shows icons in the panel, on every desktop that has them
# Set by us, PyInstaller and pywebview. One lets pages use the camera without asking, so no browser may get it.
ONLY_FOR_US = ("QT_PLUGIN_PATH", "QML2_IMPORT_PATH", "QT_STYLE_OVERRIDE", "QT_QUICK_BACKEND", "QT_API",
               "QT_XCB_GL_INTEGRATION", "QTWEBENGINE_DISABLE_SANDBOX", "QTWEBENGINE_CHROMIUM_FLAGS")


def for_other_programs() -> dict[str, str]:
    """The environment for programs we start, like Ollama. The installed app brings its own libraries, but
    others must use the system's, or they may not start."""
    environment = {name: value for name, value in os.environ.items() if name not in ONLY_FOR_US}
    if getattr(sys, "frozen", False):
        environment.pop("LD_LIBRARY_PATH", None)
        if "LD_LIBRARY_PATH_ORIG" in environment:  # what it was before the app started
            environment["LD_LIBRARY_PATH"] = environment.pop("LD_LIBRARY_PATH_ORIG")
    return environment


class Browser(webbrowser.BaseBrowser):
    """The person's own browser."""

    def open(self, url: str, new: int = 0, autoraise: bool = True) -> bool:
        subprocess.Popen(["xdg-open", url], env=for_other_programs(), start_new_session=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return True


def prepare() -> None:
    """Settings for the window's engine, which it reads when the window is made, and the browser."""
    if shutil.which("xdg-open"):
        webbrowser.register("skillbot", None, Browser(), preferred=True)
    # Draw without the graphics card. With some drivers, and in virtual machines, the window stays empty otherwise.
    # Without any OpenGL, like on some remote desktops, the engine would even end the program.
    os.environ["QT_QUICK_BACKEND"] = "software"
    os.environ["QT_XCB_GL_INTEGRATION"] = "none"
    # The engine locks itself in with a feature of Linux that some systems keep from apps (Ubuntu since 23.10, and
    # containers), and then it doesn't start at all. Only there, go without: it only ever shows SkillBot's own page.
    if not _can_lock_in():
        os.environ["QTWEBENGINE_DISABLE_SANDBOX"] = "1"


def _can_lock_in() -> bool:
    child = os.fork()
    if child == 0:
        try:
            os.unshare(os.CLONE_NEWUSER)
            os.unshare(os.CLONE_NEWPID)
            os._exit(0)
        except OSError:
            os._exit(1)
    return os.waitpid(child, 0)[1] == 0


class OnlyOne:
    """Keeps one SkillBot running at a time. Another copy can tell the running one to "open" its
    window or to "quit"."""

    def __init__(self, name: str):
        folder = Path(os.getenv("XDG_RUNTIME_DIR") or home())
        folder.mkdir(parents=True, exist_ok=True)
        self._running = open(folder / f"{name}.lock", "w")
        self._places = {what: folder / f"{name}-{what}" for what in ("open", "quit")}
        self._sockets: dict[str, socket.socket] = {}

    def claim(self, wait_ms: int = 0) -> bool:
        """Become the running copy. Linux gives the place back when this program ends."""
        end = time.monotonic() + wait_ms / 1000
        while True:
            try:
                fcntl.flock(self._running, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= end:
                    return False
                time.sleep(0.05)
        for what, place in self._places.items():
            place.unlink(missing_ok=True)
            self._sockets[what] = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
            self._sockets[what].bind(str(place))
        return True

    def tell(self, what: str) -> None:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as messenger:
            try:
                messenger.sendto(b"!", str(self._places[what]))
            except OSError:
                pass  # it is just closing

    def close_running(self, wait_ms: int = 15_000) -> bool:
        """Close the running copy, if there is one, and take its place."""
        if self.claim():
            return True
        self.tell("quit")
        return self.claim(wait_ms)

    def listen(self, what: str, action) -> None:
        def wait() -> None:
            while self._sockets[what].recv(1):
                try:
                    action()
                except Exception:
                    logger.exception("Could not %s", what)

        threading.Thread(target=wait, daemon=True).start()


class Desktop:
    """Adds the icon in the panel and changes what closing the window does."""

    def __init__(self, window, service):
        self.window, self.service, self.quitting = window, service, False
        self.icon = self.bus = None
        window.events.before_show += self._add  # runs in the window's own thread
        window.events.closing += self._closing

    def _add(self) -> None:
        from jeepney.io.blocking import open_dbus_connection
        from PyQt6.QtGui import QGuiApplication
        from PyQt6.QtWebEngineCore import QWebEngineSettings
        # For "Copy link". Otherwise the page has to ask, and pywebview's answer to that ends the program.
        self.window.native.webview.settings().setAttribute(
            QWebEngineSettings.WebAttribute.JavascriptCanAccessClipboard, True)
        QGuiApplication.setDesktopFileName("skillbot")  # so the desktop shows the right name and icon
        try:
            self.bus = open_dbus_connection()
        except Exception as e:
            logger.warning("No icon and no messages, the desktop can't be reached: %r", e)
            return
        self._add_icon()

    def _add_icon(self, tries: int = 30) -> None:
        """At sign-in the panel may start after SkillBot. Qt looks for it only once, so wait for it."""
        from PyQt6.QtCore import QTimer
        from PyQt6.QtGui import QIcon
        from PyQt6.QtWidgets import QMenu, QSystemTrayIcon
        if tries and not self._panel_is_there():
            QTimer.singleShot(2000, lambda: self._add_icon(tries - 1))
            return
        self.menu = QMenu()
        self.menu.addAction("Open SkillBot").triggered.connect(lambda *_: self.open())
        self.menu.addAction("Quit").triggered.connect(lambda *_: self.quit())
        self.icon = QSystemTrayIcon(QIcon(str(ICON)))
        self.icon.setToolTip("SkillBot")
        self.icon.setContextMenu(self.menu)
        self.icon.activated.connect(
            lambda how: self.open() if how == QSystemTrayIcon.ActivationReason.Trigger else None)
        self.icon.show()

    def _panel_is_there(self) -> bool:
        from jeepney import MessageType, message_bus
        try:
            reply = self.bus.send_and_get_reply(message_bus.NameHasOwner(PANEL), timeout=5)
        except Exception as e:  # Qt ends the program if this gets out of its timer
            logger.warning("Could not look for the panel: %r", e)
            return False
        return reply.header.message_type == MessageType.method_return and reply.body[0]

    def _closing(self) -> bool:
        """Returns whether the window may really close. Before setup is finished there is nothing to
        keep running."""
        if self.quitting or not self.service.set_up:
            return True
        self.window.hide()
        if not self.service.config.get("told_still_running"):
            try:
                self._say("SkillBot is still running",
                          "It keeps answering questions. To see it again, open SkillBot like any other app.")
                self.service.config.save(told_still_running=True)
            except Exception:  # without an answer from here the window would close, and SkillBot with it
                logger.exception("Could not say that SkillBot is still running")
        return False

    def _say(self, title: str, text: str) -> None:
        from jeepney import DBusAddress, new_method_call
        if self.bus:  # it stays connected, because some desktops take the message away with the connection
            place = DBusAddress("/org/freedesktop/Notifications", "org.freedesktop.Notifications",
                                "org.freedesktop.Notifications")
            self.bus.send(new_method_call(place, "Notify", "susssasa{sv}i",
                                          ("SkillBot", 0, "skillbot", title, text, [], {}, 8000)))

    def open(self) -> None:
        self.window.show()
        self.window.restore()  # also brings it to the front

    def quit(self) -> None:
        self.quitting = True
        self.window.destroy()
