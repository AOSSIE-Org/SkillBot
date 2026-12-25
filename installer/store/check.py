"""Checks the Store package: python installer/store/check.py use|certify

`use` installs it the way the Store would, then uses, updates and removes it. `certify` runs the Windows App
Certification Kit, the tests Microsoft runs on every app sent to the Store.

Only for GitHub's own Windows computers (.github/workflows/windows-app.yml): it trusts a test
certificate and closes any running SkillBot. Discord and Ollama are stand-ins.
"""

import asyncio
import json
import os
import subprocess
import sys
import time
import winreg
import xml.etree.ElementTree as ElementTree
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "installer")]
import build  # noqa: E402
from aiohttp import web  # noqa: E402

from app.msstore import Keys  # noqa: E402
from relay.server import Relay  # noqa: E402
from relay.store import Store  # noqa: E402

if not os.getenv("GITHUB_ACTIONS"):
    sys.exit("This changes Windows' settings and is only for GitHub's own computers.")
IDENTITY = json.loads((build.STORE / "identity.json").read_text(encoding="utf-8"))
OUT = ROOT / "dist/check"
failed, started = [], time.time()


def check(text: str, ok, more="") -> None:
    failed.extend([] if ok else [text])
    print(f"{time.time() - started:6.1f}s {'ok  ' if ok else 'FAIL'} {text} {more}", flush=True)


def powershell(command: str) -> str:
    # GitHub runs this from PowerShell 7, whose modules Windows PowerShell can't load.
    env = {name: value for name, value in os.environ.items() if name.upper() != "PSMODULEPATH"}
    done = subprocess.run(["powershell", "-NoProfile", "-Command", "$ErrorActionPreference='Stop'; " + command],
                          capture_output=True, text=True, env=env)
    if done.returncode:
        print(done.stderr[-1500:], flush=True)
    return done.stdout.strip()


def sign(package: Path) -> None:
    """The Store does this itself. Here, a certificate that only this computer trusts."""
    thumbprint = powershell(f"""
        $c = Get-ChildItem Cert:\\CurrentUser\\My | Where-Object Subject -eq '{IDENTITY["publisher"]}' | Select-Object -First 1
        if (-not $c) {{
            $c = New-SelfSignedCertificate -Type Custom -Subject '{IDENTITY["publisher"]}' -KeyUsage DigitalSignature `
                -CertStoreLocation Cert:\\CurrentUser\\My -FriendlyName SkillBot `
                -TextExtension @('2.5.29.37={{text}}1.3.6.1.5.5.7.3.3', '2.5.29.19={{text}}')
            Export-Certificate -Cert $c -FilePath "$env:TEMP\\skillbot.cer" | Out-Null
            Import-Certificate "$env:TEMP\\skillbot.cer" -CertStoreLocation Cert:\\LocalMachine\\TrustedPeople | Out-Null
        }}
        $c.Thumbprint""")
    subprocess.run([str(build.windows_sdk("signtool")), "sign", "/q", "/fd", "SHA256", "/sha1", thumbprint,
                    str(package)], check=True)


def pids() -> list[int]:
    out = subprocess.run(["tasklist", "/fi", "imagename eq SkillBot.exe", "/fo", "csv", "/nh"],
                         capture_output=True, text=True).stdout
    return [int(line.split('","')[1]) for line in out.splitlines() if line.startswith('"SkillBot')]


def close() -> None:
    for pid in pids():
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)


def picture(name: str) -> None:
    import clr
    clr.AddReference("System.Drawing")
    clr.AddReference("System.Windows.Forms")
    from System.Drawing import Bitmap, Graphics, Point
    from System.Windows.Forms import Screen
    size = Screen.PrimaryScreen.Bounds.Size
    screen = Bitmap(size.Width, size.Height)
    Graphics.FromImage(screen).CopyFromScreen(Point(0, 0), Point(0, 0), size)
    screen.Save(str(OUT / f"{name}.png"))


async def until(condition, seconds: float = 40) -> bool:
    end = time.time() + seconds
    while time.time() < end:
        if condition():
            return True
        await asyncio.sleep(0.25)
    return False


class Discord:
    posted = []

    def channels(self, _):
        return [{"id": "50", "name": "help"}]

    async def deliver(self, question, answer):
        self.posted.append(answer)
        return True


async def serve(routes, port: int):
    app = routes if isinstance(routes, web.Application) else web.Application()
    if app is not routes:
        app.add_routes(routes)
    runner = web.AppRunner(app, shutdown_timeout=0.1)
    await runner.setup()
    await web.TCPSite(runner, "localhost", port).start()


async def answers(data):
    return lambda _: asyncio.sleep(0, web.json_response(data))


def signed_package() -> Path:
    OUT.mkdir(parents=True, exist_ok=True)
    package = OUT / "SkillBot.msix"
    package.write_bytes((build.DIST / "SkillBot.msix").read_bytes())
    sign(package)
    return package


def certify() -> None:
    kit = Path(os.environ["ProgramFiles(x86)"]) / "Windows Kits/10/App Certification Kit/appcert.exe"
    package, report = signed_package(), OUT / "certification.xml"
    subprocess.run([str(kit), "reset"], capture_output=True)
    done = subprocess.run([str(kit), "test", "-appxpackagepath", str(package), "-reportoutputpath", str(report)],
                          capture_output=True, text=True)
    if not report.exists():
        return check("the kit makes a report", False, (done.returncode, done.stdout[-3000:], done.stderr[-1000:]))
    root = ElementTree.parse(report).getroot()
    for test in root.iter("TEST"):
        result, optional = test.findtext("RESULT", "").strip(), test.get("OPTIONAL", "").upper() == "TRUE"
        notes = [m.get("TEXT", "") for m in test.iter("MESSAGE")] if result != "PASS" else []
        check(test.get("NAME"), result != "FAIL" or optional, " ".join([result, "(optional)" * optional, *notes])[:1500])
    check("Microsoft's tests as a whole", root.get("OVERALL_RESULT") in ("PASS", "WARNING"), root.get("OVERALL_RESULT"))


async def use() -> None:
    store, discord = Store(), Discord()
    relay = Relay(store, "id", "secret", "http://localhost:8787", discord)
    await serve(relay.web_app(), 8787)
    await serve([web.get("/api/version", await answers({"version": "1"})),
                 web.get("/api/tags", await answers({"models": [{"name": "llama3.2:latest"}]})),
                 web.post("/api/chat", await answers({"message": {"content": "Read the README."}}))], 11434)

    powershell(f"Add-AppxPackage '{signed_package()}'")
    family = powershell(f"(Get-AppxPackage {IDENTITY['name']}).PackageFamilyName")
    check("installs", family, family)
    if not family:
        return
    home = Path(os.environ["LOCALAPPDATA"]) / "Packages" / family / "LocalState"
    keys, settings = Keys(home), home / "settings.json"

    def start() -> None:
        subprocess.run(["explorer.exe", rf"shell:AppsFolder\{family}!SkillBot"])

    def startup_state():
        place = (r"Software\Classes\Local Settings\Software\Microsoft\Windows\CurrentVersion\AppModel"
                 rf"\SystemAppData\{family}\SkillBot")
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, place) as key:
                return winreg.QueryValueEx(key, "State")[0]
        except FileNotFoundError:
            return None

    start()
    check("opens and reaches the relay", await until(lambda: relay.sockets), pids())
    if not relay.sockets:
        picture("failed")
        for log in home.rglob("*.log"):
            print(log.read_text(encoding="utf-8", errors="replace")[-3000:])
        return
    app = next(iter(relay.sockets))
    await asyncio.sleep(15)  # the very first time, Windows needs a while to draw the page
    picture("first-start")
    token = keys.get_password("", "relay")
    check("its key is encrypted in its own folder", token and store.app_for_token(token) == app and not any(
        token.encode() in f.read_bytes() for f in home.rglob("*") if f.is_file() and "window" not in f.parts))
    check("nothing is written outside its folder", not (Path(os.environ["LOCALAPPDATA"]) / "SkillBot").exists()
          and "SkillBot" not in powershell("cmdkey /list"))
    check("no automatic start before setup is finished", startup_state() in (None, 0), startup_state())

    close()
    settings.write_text(json.dumps({"owner": "AOSSIE-Org", "ai": "ollama",
                                    "repos": [{"name": "SkillBot", "branch": "main"}]}), encoding="utf-8")
    store.link_server(900, app, "Test Server")
    await until(lambda: not relay.sockets)
    start()
    check("is the same app after a restart", await until(lambda: app in relay.sockets))
    check("starts with Windows once setup is finished", await until(lambda: startup_state() == 2), startup_state())
    await relay.send_question(app, store.add_question(900, 50, 1, 7, "How do I contribute to SkillBot?"))
    check("answers a question from the docs", await until(lambda: discord.posted, 60)
          and discord.posted[0].startswith("Read the README."), discord.posted[:1])
    await asyncio.sleep(3)
    picture("running")

    report = OUT / "inside.json"
    inside = OUT / "inside.py"
    inside.write_text(f"""import json, subprocess, sys
sys.path.insert(0, {str(ROOT)!r})
from app import msstore
if "child" in sys.argv:
    sys.exit(print(msstore.family()))
r = dict(family=msstore.family(), on=msstore.starts_with_windows())
r["turned off"] = msstore.start_with_windows(False) and not msstore.starts_with_windows()
r["turned on"] = msstore.start_with_windows(True) and msstore.starts_with_windows()
r["another program"] = subprocess.run([sys.executable, __file__, "child"], capture_output=True, text=True).stdout.strip()
open({str(report)!r}, "w").write(json.dumps(r))
""", encoding="utf-8")
    powershell(f"Invoke-CommandInDesktopPackage -PackageFamilyName '{family}' -AppId SkillBot "
               f"-Command '{sys.executable}' -Args '{inside}'")
    await until(report.exists, 30)
    await asyncio.sleep(1)
    found = json.loads(report.read_text()) if report.exists() else {}
    check("the switch in the app turns it off and on", found.get("turned off") and found.get("turned on"), found)
    check("programs it starts, like Ollama, are not part of it", found.get("another program") == "None")

    newer, old = build.build_store_package("1.0.99"), pids()
    sign(newer)
    powershell(f"Add-AppxPackage '{newer}' -DeferRegistrationWhenPackagesAreInUse")
    await asyncio.sleep(5)
    check("keeps running while an update waits", pids() == old and app in relay.sockets, (old, pids()))
    close()
    await until(lambda: not relay.sockets)
    start()
    check("is the same app after the update", await until(lambda: app in relay.sockets))
    check("is the new version", powershell("(Get-Process SkillBot).Path").count("_1.0.99.0_"))
    check("keeps its key, settings and automatic start", keys.get_password("", "relay") == token
          and json.loads(settings.read_text(encoding="utf-8"))["owner"] == "AOSSIE-Org" and startup_state() == 2)

    close()
    powershell(f"Remove-AppxPackage (Get-AppxPackage {IDENTITY['name']}).PackageFullName")
    check("removing it leaves nothing behind", await until(lambda: not home.exists(), 20) and not pids()
          and "SkillBot" not in powershell("cmdkey /list"))


certify() if sys.argv[1:] == ["certify"] else asyncio.run(use())
print("FAILED:" if failed else "ALL OK", failed or "")
sys.exit(bool(failed))
