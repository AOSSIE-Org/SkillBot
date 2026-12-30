"""Tests for automatic start, one copy at a time and closing the window. They use their own names,
so they never touch an installed SkillBot."""

import asyncio
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import uuid
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, Mock, patch

from app import autostart, config, msstore
from app.docs import FriendlyError
from app.service import Service


@unittest.skipUnless(sys.platform == "win32", "Windows only")
class WindowsTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        test_home = patch.dict(os.environ, SKILLBOT_HOME=str(self.folder / "SkillBot"))
        test_home.start()
        self.addCleanup(test_home.stop)

    def registry(self):
        """Use a private registry key in place of Windows' own startup list."""
        import winreg
        root = rf"Software\{config.app_name()}"
        for name in ("RUN", "APPROVED"):
            place = patch.object(autostart, name, rf"{root}\{name}")
            place.start()
            self.addCleanup(place.stop)
            winreg.CreateKey(winreg.HKEY_CURRENT_USER, rf"{root}\{name}").Close()
        frozen = patch.object(sys, "frozen", True, create=True)
        frozen.start()
        self.addCleanup(winreg.DeleteKey, winreg.HKEY_CURRENT_USER, root)
        for name in ("RUN", "APPROVED"):
            self.addCleanup(winreg.DeleteKey, winreg.HKEY_CURRENT_USER, rf"{root}\{name}")
        self.addCleanup(frozen.stop)
        return winreg

    def test_autostart_begins_when_setup_is_finished_and_stays_off_when_turned_off(self):
        self.registry()
        service = Service(self.folder, "http://localhost", secrets={})
        service.start_with_computer()
        self.assertFalse(autostart.is_on())  # setup isn't finished
        service.config.save(owner="Org")
        service.choose_ai("ollama")
        self.assertTrue(autostart.is_on())
        self.assertEqual(autostart._read(autostart.RUN), f'"{sys.executable}" --background')
        autostart.turn(False)
        service.config.save(autostart=False)
        service.start_with_computer()  # what the next start does
        self.assertFalse(autostart.is_on())

    def test_autostart_respects_the_switch_in_task_manager(self):
        winreg = self.registry()
        autostart.register()
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, autostart.APPROVED, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, config.app_name(), 0, winreg.REG_BINARY, b"\x03" + bytes(11))
        self.assertFalse(autostart.is_on())
        autostart.register()  # the next start of the app leaves it off
        self.assertFalse(autostart.is_on())
        autostart.turn(True)  # the switch in SkillBot turns it on again
        self.assertTrue(autostart.is_on())

    def test_running_from_source_never_starts_automatically(self):
        self.assertIsNone(autostart.is_on())
        with patch("winreg.SetValueEx") as write:
            autostart.register()
            autostart.turn(True)
        write.assert_not_called()

    def test_a_second_copy_opens_or_closes_the_first(self):
        from app.windows import OnlyOne
        name = f"SkillBot test {uuid.uuid4()}"
        first, opened = OnlyOne(name), threading.Event()
        self.assertTrue(first.claim())
        first.listen("open", opened.set)
        code = ("import sys; from app.windows import OnlyOne; o = OnlyOne(sys.argv[1]); "
                "print(o.claim()); o.tell('open'); print(o.close_running(300))")
        result = subprocess.run([sys.executable, "-c", code, name], capture_output=True, text=True, timeout=30)
        self.assertEqual(result.stdout.split(), ["False", "False"], result.stderr)  # the first is still there
        self.assertTrue(opened.wait(2))

    def closing(self, reason, set_up=True, quitting=False):
        import clr
        clr.AddReference("System.Windows.Forms")
        from System.Windows.Forms import CloseReason

        from app.windows import Desktop
        service = Service(self.folder, "http://localhost", secrets={})
        service.config.save(**({"owner": "Org", "ai": "ollama"} if set_up else {}))
        desktop = Desktop(MagicMock(), service)
        desktop.quitting, desktop.icon = quitting, Mock()
        event = SimpleNamespace(CloseReason=getattr(CloseReason, reason), Cancel=False)
        form = Mock()
        desktop._closing(form, event)
        desktop._closing(form, event)
        return event.Cancel, desktop.icon.ShowBalloonTip.call_count

    def test_closing_the_window(self):
        self.assertEqual(self.closing("UserClosing"), (True, 1))  # hidden, and explained only once
        self.assertEqual(self.closing("WindowsShutDown"), (False, 0))
        self.assertEqual(self.closing("UserClosing", quitting=True), (False, 0))

    def test_closing_before_setup_is_finished_really_closes(self):
        self.assertEqual(self.closing("UserClosing", set_up=False), (False, 0))

    def test_two_keys_in_windows_own_store(self):
        keys = config.Secrets()  # the real one, under a name of its own
        self.addCleanup(keys.delete, "relay")
        self.addCleanup(keys.delete, "openrouter")
        self.assertIsNone(keys.get("relay"))
        keys.set("relay", "one")
        keys.set("openrouter", "two")
        keys.set("relay", "three")
        self.assertEqual((keys.get("relay"), keys.get("openrouter")), ("three", "two"))
        keys.delete("relay")
        self.assertEqual((keys.get("relay"), keys.get("openrouter")), (None, "two"))
        keys.delete("relay")  # deleting twice is fine
        keys.delete("openrouter")
        self.assertIsNone(keys.get("openrouter"))

    def from_the_store(self, **functions):
        """Act like the copy from the Microsoft Store, in a folder of its own."""
        os.environ.pop("SKILLBOT_HOME")  # setUp puts it back
        for name, value in {"family": Mock(return_value="SkillBot_test"), **functions}.items():
            place = patch.object(msstore, name, value)
            place.start()
            self.addCleanup(place.stop)
        for place in (patch.dict(os.environ, LOCALAPPDATA=str(self.folder)),
                      patch.object(sys, "frozen", True, create=True), patch("app.config.keyring", None)):
            place.start()
            self.addCleanup(place.stop)

    def test_store_version_keeps_everything_in_its_own_folder(self):
        self.from_the_store()
        self.assertEqual(config.home(), self.folder / "Packages/SkillBot_test/LocalState")
        self.assertNotEqual(config.app_name(), "SkillBot")  # apart from a copy from the website
        keys = config.Secrets()
        self.assertIsNone(keys.get("relay"))
        keys.set("relay", "first-key")
        keys.set("relay", "second-key")
        keys.set("openrouter", "other-key")
        self.assertEqual((keys.get("relay"), keys.get("openrouter")), ("second-key", "other-key"))
        files = [f for f in config.home().rglob("*") if f.is_file()]
        self.assertEqual(sorted(f.name for f in files), ["openrouter", "relay"])
        self.assertFalse([f for f in files if b"-key" in f.read_bytes()])
        keys.delete("relay")
        keys.delete("relay")
        self.assertIsNone(keys.get("relay"))
        (config.home() / "keys/openrouter").write_bytes(b"damaged")
        with self.assertLogs("skillbot", "ERROR"), self.assertRaises(config.StoreProblem):
            keys.get("openrouter")  # not "there is no key", which would replace it

    def test_store_version_asks_windows_for_its_automatic_start(self):
        ask, on = Mock(return_value=True), Mock(return_value=False)
        self.from_the_store(start_with_windows=ask, starts_with_windows=on)
        service = Service(self.folder, "http://localhost", secrets={})
        with patch("winreg.SetValueEx") as write:
            service.start_with_computer()
            ask.assert_not_called()  # setup isn't finished
            service.config.save(owner="Org")
            service.choose_ai("ollama")
            ask.assert_called_once_with(True)
            self.assertFalse(autostart.is_on())
            asyncio.run(service.set_autostart(False))
            ask.return_value = False  # the person switched it off in Windows, so Windows says no
            with patch("os.startfile") as settings, self.assertRaisesRegex(FriendlyError, "Settings"):
                asyncio.run(service.set_autostart(True))
        settings.assert_called_once_with("ms-settings:startupapps")
        self.assertFalse(service.config["autostart"])
        write.assert_not_called()

    def test_this_copy_is_not_from_the_store(self):
        self.assertIsNone(msstore.family())

    def test_family_matches_only_skillbots_package(self) -> None:
        """Ignore other Store packages (such as Microsoft Store Python), while keeping SkillBot's identity."""
        self.addCleanup(msstore.family.cache_clear)

        def fake_api(returned: str) -> Callable[[Any, Any], int]:
            def call(length_ref: Any, buf: Any) -> int:
                value = returned + "\0"
                if buf is None:
                    length_ref._obj.value = len(value)
                    return 122  # ERROR_INSUFFICIENT_BUFFER
                buf.value = value
                return 0

            return call

        fake_kernel32 = SimpleNamespace(GetCurrentPackageFamilyName=fake_api("PythonSoftwareFoundation.Python.3.12_abc"))
        with patch("app.msstore.ctypes.windll", SimpleNamespace(kernel32=fake_kernel32)):
            msstore.family.cache_clear()
            self.assertIsNone(msstore.family())

            # Unfrozen process inside SkillBot's package (as installer/store/check.py runs).
            expected = msstore._package_name()
            self.assertTrue(expected)
            skillbot_family = f"{expected}_abc123"
            fake_kernel32.GetCurrentPackageFamilyName = fake_api(skillbot_family)
            msstore.family.cache_clear()
            self.assertEqual(msstore.family(), skillbot_family)

            # Matching is case-insensitive and requires the _<PublisherId> separator.
            fake_kernel32.GetCurrentPackageFamilyName = fake_api(skillbot_family.lower())
            msstore.family.cache_clear()
            self.assertEqual(msstore.family(), skillbot_family.lower())
            fake_kernel32.GetCurrentPackageFamilyName = fake_api(expected)
            msstore.family.cache_clear()
            self.assertIsNone(msstore.family())

            # Frozen Store build reads AppxManifest.xml next to the executable.
            manifest = self.folder / "AppxManifest.xml"
            manifest.write_text(
                '<Package xmlns="http://schemas.microsoft.com/appx/manifest/foundation/windows10">'
                '<Identity Name="Example.SkillBot" Publisher="CN=Test" Version="1.0.0.0" /></Package>',
                encoding="utf-8",
            )
            with patch.object(sys, "frozen", True, create=True), \
                 patch.object(sys, "executable", str(self.folder / "SkillBot.exe")):
                fake_kernel32.GetCurrentPackageFamilyName = fake_api("Example.SkillBot_xyz789")
                msstore.family.cache_clear()
                self.assertEqual(msstore.family(), "Example.SkillBot_xyz789")
                fake_kernel32.GetCurrentPackageFamilyName = fake_api("Other.App_xyz789")
                msstore.family.cache_clear()
                self.assertIsNone(msstore.family())

    def test_removing_deletes_only_skillbots_own_files(self):
        home = config.home()
        for name in ("docs/Org/A/README.md", "logs/skillbot.log", "window/x", "settings.json", "holiday.jpg"):
            (home / name).parent.mkdir(parents=True, exist_ok=True)
            (home / name).write_text("x")
        with patch("app.config.keyring") as store:
            config.remove_everything()
        self.assertTrue(store.delete_password.call_args.args[0].startswith("SkillBot test "))
        self.assertEqual([c.args[1] for c in store.delete_password.call_args_list], ["relay", "openrouter"])
        self.assertEqual([p.name for p in home.iterdir()], ["holiday.jpg"])


if __name__ == "__main__":
    unittest.main()
