"""Run the app: python -m app

--background  start without showing the window (what the system runs when the person signs in)
--quit        close the running app (what the Windows installer runs before an update)
--remove      close it and delete everything it saved (what the Windows uninstaller runs)
"""

import logging
import os
import sys
from logging.handlers import RotatingFileHandler

if sys.stdout is None:  # the installed app has no console, and some libraries expect one
    sys.stdout = sys.stderr = open(os.devnull, "w", encoding="utf-8")

import webview

from . import autostart, msstore
from .config import ICON, app_name, home, relay_url, remove_everything
from .service import Service
from .window import Buttons, UI


def start_log() -> None:
    folder = home() / "logs"
    folder.mkdir(parents=True, exist_ok=True)
    file = RotatingFileHandler(folder / "skillbot.log", maxBytes=500_000, backupCount=1, encoding="utf-8")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        handlers=[file, logging.StreamHandler()])


def main() -> None:
    background, only_one = "--background" in sys.argv, None
    if sys.platform in ("win32", "linux"):
        if sys.platform == "win32":
            from .windows import Desktop, OnlyOne
        else:
            from .linux import Desktop, OnlyOne, own_libraries_only_for_us, prepare_window
            own_libraries_only_for_us()
        only_one = OnlyOne(app_name())
        if "--quit" in sys.argv or "--remove" in sys.argv:
            only_one.close_running()
            if "--remove" in sys.argv:
                autostart.turn(False)
                remove_everything()
            return
        if not only_one.claim():
            if not background:
                only_one.tell("open")
            return
        if sys.platform == "linux":
            prepare_window()

    start_log()
    if msstore.family():
        msstore.restart_after_update()
    service = Service(home(), relay_url())
    service.start_thread()
    window = webview.create_window("SkillBot", str(UI), js_api=Buttons(service), width=520, height=720,
                                   min_size=(440, 560), hidden=background and only_one is not None)
    if only_one:
        desktop = Desktop(window, service)
        window.events.before_show += lambda: (only_one.listen("open", desktop.open),
                                              only_one.listen("quit", desktop.quit))
    # A fixed folder, so a shutdown doesn't leave a new temporary one behind each time.
    webview.start(gui="qt" if sys.platform == "linux" else None, icon=str(ICON), storage_path=str(home() / "window"))


if __name__ == "__main__":
    main()
