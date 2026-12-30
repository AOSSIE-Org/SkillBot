"""Tests for automatic start, one copy at a time and closing the window on Linux. They use their own
folders, so they never touch an installed SkillBot."""

import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

from app import autostart, config
from app.ai import Ollama
from app.service import Service


@unittest.skipUnless(sys.platform == "linux", "Linux only")
class LinuxTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.use(patch.dict(os.environ, SKILLBOT_HOME=str(self.folder / "SkillBot"),
                            XDG_CONFIG_HOME=str(self.folder / "config"), XDG_RUNTIME_DIR=str(self.folder)))
        os.environ.pop("APPIMAGE", None)

    def use(self, place):
        self.addCleanup(place.stop)
        return place.start()

    def installed(self):
        self.use(patch.object(sys, "frozen", True, create=True))

    def test_autostart_begins_when_setup_is_finished_and_stays_off_when_turned_off(self):
        self.installed()
        service = Service(self.folder, "http://localhost", secrets={})
        service.start_with_computer()
        self.assertFalse(autostart.is_on())  # setup isn't finished
        service.config.save(owner="Org")
        service.choose_ai("ollama")
        self.assertTrue(autostart.is_on())
        self.assertIn(f'Exec="{sys.executable}" --background\n', autostart._file().read_text())
        autostart.turn(False)
        service.config.save(autostart=False)
        service.start_with_computer()  # what the next start does
        self.assertFalse(autostart.is_on())

    def test_autostart_respects_the_switch_in_the_desktops_own_settings(self):
        self.installed()
        for line in ("Hidden=true", "X-GNOME-Autostart-enabled=false"):
            autostart.turn(True)
            with autostart._file().open("a") as file:
                file.write(line + "\n")
            self.assertFalse(autostart.is_on())
            autostart.register()  # the next start of the app leaves it off
            self.assertFalse(autostart.is_on())
            autostart.turn(True)  # the switch in SkillBot turns it on again
            self.assertTrue(autostart.is_on())

    def test_autostart_starts_the_appimage_and_follows_it_when_it_is_moved(self):
        self.installed()
        for place in ("/home/a/My Apps/SkillBot.AppImage", "/home/a/SkillBot.AppImage"):
            with patch.dict(os.environ, APPIMAGE=place):  # not the folder it is unpacked in, which changes
                autostart.register()
            self.assertIn(f'TryExec={place}\nExec="{place}" --background\n', autostart._file().read_text())

    def test_unusual_folder_names_cannot_change_the_command(self):
        entry = autostart._entry('/a"b`c$d\\e%f')
        self.assertIn(r'Exec="/a\\"b\\`c\\$d\\\\e%%f" --background' + "\n", entry)

    def test_running_from_source_never_starts_automatically(self):
        self.assertIsNone(autostart.is_on())
        autostart.register()
        autostart.turn(True)
        self.assertFalse(autostart._file().exists())

    def test_a_second_copy_opens_or_closes_the_first(self):
        from app.linux import OnlyOne
        first, opened = OnlyOne("SkillBot test"), threading.Event()
        self.assertTrue(first.claim())
        code = ("from app.linux import OnlyOne; o = OnlyOne('SkillBot test'); "
                "print(o.claim()); o.tell('open'); print(o.close_running(300))")
        result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30)
        self.assertEqual(result.stdout.split(), ["False", "False"], result.stderr)  # the first is still there
        first.listen("open", opened.set)  # it asked before anyone listened, and that still counts
        self.assertTrue(opened.wait(2))

    def test_the_place_is_free_again_after_a_crash(self):
        from app.linux import OnlyOne
        code = "import os; from app.linux import OnlyOne; print(OnlyOne('SkillBot test').claim(), flush=True); os._exit(1)"
        result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30)
        self.assertEqual(result.stdout.strip(), "True", result.stderr)
        self.assertTrue(OnlyOne("SkillBot test").claim())

    def closing(self, set_up=True, quitting=False):
        from app.linux import Desktop
        service = Service(self.folder, "http://localhost", secrets={})
        service.config.save(**({"owner": "Org", "ai": "ollama"} if set_up else {}))
        desktop = Desktop(MagicMock(), service)
        desktop.quitting, desktop._say = quitting, Mock()
        return desktop._closing(), desktop._closing(), desktop.window.hide.called, desktop._say.call_count

    def test_closing_the_window(self):
        self.assertEqual(self.closing(), (False, False, True, 1))  # hidden, and explained only once
        self.assertEqual(self.closing(quitting=True), (True, True, False, 0))

    def test_closing_before_setup_is_finished_really_closes(self):
        self.assertEqual(self.closing(set_up=False), (True, True, False, 0))

    def test_programs_we_start_use_the_systems_libraries(self):
        from app.linux import Browser, for_other_programs
        self.installed()
        for before, after in (({}, None), ({"LD_LIBRARY_PATH_ORIG": "/theirs"}, "/theirs")):
            ours = {"LD_LIBRARY_PATH": "/opt/skillbot", "QTWEBENGINE_CHROMIUM_FLAGS": "--use-fake-ui-for-media-stream"}
            with patch.dict(os.environ, {**ours, **before}):
                theirs = for_other_programs()
                self.assertEqual(os.environ["LD_LIBRARY_PATH"], "/opt/skillbot")  # our own window needs it
                with patch("subprocess.Popen") as start, patch.object(Path, "glob", return_value=[]), \
                        patch.object(Ollama, "installed", return_value=Path("/usr/bin/ollama")):
                    Browser().open("https://example.org")
                    Ollama(None).start()
            self.assertEqual(theirs.get("LD_LIBRARY_PATH"), after)
            self.assertFalse({"LD_LIBRARY_PATH_ORIG", "QTWEBENGINE_CHROMIUM_FLAGS"} & theirs.keys())
            self.assertEqual([call.kwargs["env"] for call in start.call_args_list], [theirs, theirs])

    def test_ollama_is_left_to_the_system_when_the_system_starts_it(self):
        with patch.object(Path, "glob", return_value=[Path("ollama.service")]), patch("subprocess.Popen") as start:
            Ollama(None).start()
        start.assert_not_called()

    def test_a_message_that_cannot_be_sent_does_not_close_skillbot(self):
        from app.linux import Desktop
        service = Service(self.folder, "http://localhost", secrets={})
        service.config.save(owner="Org", ai="ollama")
        desktop = Desktop(MagicMock(), service)
        desktop.bus = Mock(send=Mock(side_effect=ConnectionResetError))
        with self.assertLogs("skillbot.linux", "ERROR"):
            self.assertIs(desktop._closing(), False)

    def test_looking_for_the_panel_survives_a_lost_connection(self):
        from app.linux import Desktop
        desktop = Desktop(MagicMock(), None)
        desktop.bus = Mock(send_and_get_reply=Mock(side_effect=TimeoutError))
        with self.assertLogs("skillbot.linux", "WARNING"):
            self.assertIs(desktop._panel_is_there(), False)

    def test_skillbot_starts_even_if_automatic_start_cannot_be_turned_on(self):
        self.installed()
        (self.folder / "config").write_text("a file where the folder should be")
        service = Service(self.folder, "http://localhost", secrets={})
        service.config.save(owner="Org", ai="ollama")
        with self.assertLogs("skillbot", "ERROR"):
            service.start_with_computer()

    def remove(self):
        from app.__main__ import main
        with patch.object(sys, "argv", ["skillbot", "--remove"]):
            main()

    def test_removing_says_when_skillbot_is_still_running(self):
        (config.home() / "docs").mkdir(parents=True)
        with patch("app.linux.OnlyOne.close_running", return_value=False), patch("app.config.keyring") as store:
            with self.assertRaisesRegex(SystemExit, "still running"):
                self.remove()
        store.delete_password.assert_not_called()
        self.assertTrue((config.home() / "docs").exists())

    def test_removing_says_when_the_keys_could_not_be_deleted(self):
        with patch("app.config.keyring") as store, self.assertLogs("skillbot", "ERROR"):
            store.delete_password.side_effect = [RuntimeError, None]
            with self.assertRaisesRegex(SystemExit, "password store"):
                self.remove()
        self.assertEqual(store.delete_password.call_count, 2)  # it still tries the other one

    def test_removing_deletes_what_skillbot_saved(self):
        self.installed()
        autostart.register()
        (config.home() / "docs").mkdir(parents=True)
        (config.home() / "holiday.jpg").write_text("x")
        with patch("app.config.keyring") as store:
            self.remove()
        self.assertEqual([c.args[1] for c in store.delete_password.call_args_list], ["relay", "openrouter"])
        self.assertEqual([p.name for p in config.home().iterdir()], ["holiday.jpg"])
        self.assertFalse(autostart._file().exists())


if __name__ == "__main__":
    unittest.main()
