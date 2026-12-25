"""What makes SkillBot a normal Windows app: one copy at a time, an icon by the clock, and a window
that can be closed while SkillBot keeps running."""

import ctypes
import logging
import threading
from ctypes import wintypes

from .config import ICON

logger = logging.getLogger("skillbot.windows")

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.CreateMutexW.restype = kernel32.CreateEventW.restype = wintypes.HANDLE
kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.CreateEventW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.SetEvent.argtypes = [wintypes.HANDLE]
kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
kernel32.WaitForSingleObject.restype = wintypes.DWORD
WAIT_OBJECT_0, WAIT_ABANDONED, FOREVER = 0, 0x80, 0xFFFFFFFF


class OnlyOne:
    """Keeps one SkillBot running at a time. Another copy can tell the running one to "open" its
    window or to "quit"."""

    def __init__(self, name: str):
        self._running = kernel32.CreateMutexW(None, False, f"Local\\{name}-running")
        self._events = {what: kernel32.CreateEventW(None, False, False, f"Local\\{name}-{what}")
                        for what in ("open", "quit")}

    def claim(self, wait_ms: int = 0) -> bool:
        """Become the running copy. Windows gives the place back when this thread ends."""
        return kernel32.WaitForSingleObject(self._running, wait_ms) in (WAIT_OBJECT_0, WAIT_ABANDONED)

    def tell(self, what: str) -> None:
        ctypes.windll.user32.AllowSetForegroundWindow(-1)  # lets the running copy come to the front
        kernel32.SetEvent(self._events[what])

    def close_running(self, wait_ms: int = 15_000) -> bool:
        """Close the running copy, if there is one, and take its place."""
        if self.claim():
            return True
        self.tell("quit")
        return self.claim(wait_ms)

    def listen(self, what: str, action) -> None:
        def wait() -> None:
            while kernel32.WaitForSingleObject(self._events[what], FOREVER) == WAIT_OBJECT_0:
                try:
                    action()
                except Exception:
                    logger.exception("Could not %s", what)

        threading.Thread(target=wait, daemon=True).start()


class Desktop:
    """Adds the icon by the clock and changes what closing the window does."""

    def __init__(self, window, service):
        self.window, self.service, self.quitting = window, service, False
        window.events.before_show += self._add  # runs in the window's own thread

    def _add(self) -> None:
        import clr
        clr.AddReference("System.Windows.Forms")
        clr.AddReference("System.Drawing")
        from System.Drawing import Icon
        from System.Windows.Forms import ContextMenuStrip, MouseButtons, NotifyIcon, SystemInformation

        menu = ContextMenuStrip()
        menu.Items.Add("Open SkillBot").Click += lambda *_: self.open()
        menu.Items.Add("Quit").Click += lambda *_: self.quit()
        self.icon = NotifyIcon()
        self.icon.Icon = Icon(str(ICON), SystemInformation.SmallIconSize)
        self.icon.Text = "SkillBot"
        self.icon.ContextMenuStrip = menu
        self.icon.MouseClick += lambda _, click: self.open() if click.Button == MouseButtons.Left else None
        self.icon.BalloonTipClicked += lambda *_: self.open()
        self.icon.Visible = True
        self.window.native.FormClosing += self._closing
        self.window.native.FormClosed += lambda *_: self.icon.Dispose()

    def _closing(self, form, event) -> None:
        from System.Windows.Forms import CloseReason, ToolTipIcon
        # Only the person's own click on X hides the window. Windows shutting down must go ahead,
        # and before setup is finished there is nothing to keep running.
        if self.quitting or event.CloseReason != CloseReason.UserClosing or not self.service.set_up:
            return
        event.Cancel = True
        form.Hide()
        if not self.service.config.get("told_still_running"):
            self.icon.ShowBalloonTip(8000, "SkillBot is still running",
                                     "It keeps answering questions. Its icon is by the clock.", ToolTipIcon.Info)
            self.service.config.save(told_still_running=True)

    def _in_window_thread(self, action) -> None:
        from System import Action
        self.window.native.BeginInvoke(Action(action))

    def open(self) -> None:
        def show() -> None:
            from System.Windows.Forms import FormWindowState
            form = self.window.native
            form.Show()
            if form.WindowState == FormWindowState.Minimized:
                form.WindowState = FormWindowState.Normal
            form.Activate()

        self._in_window_thread(show)

    def quit(self) -> None:
        self.quitting = True
        self._in_window_thread(self.window.native.Close)
