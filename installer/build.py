"""Build the Windows installer: python installer/build.py --relay https://relay.example.org

Needs Inno Setup 6 (winget install JRSoftware.InnoSetup) and the packages in requirements-build.txt.
The result is dist/SkillBot-Setup.exe.
"""

import argparse
import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app import VERSION  # noqa: E402

BUILD, DIST = ROOT / "build", ROOT / "dist"
DETAILS = """VSVersionInfo(ffi=FixedFileInfo(filevers={numbers}, prodvers={numbers}), kids=[
  StringFileInfo([StringTable("040904B0", [
    StringStruct("CompanyName", "SkillBot"), StringStruct("FileDescription", "SkillBot"),
    StringStruct("FileVersion", "{version}"), StringStruct("ProductName", "SkillBot"),
    StringStruct("ProductVersion", "{version}"), StringStruct("OriginalFilename", "SkillBot.exe")])]),
  VarFileInfo([VarStruct("Translation", [0x0409, 1200])])])
"""


def inno_setup() -> Path:
    places = [Path(os.environ[v]) / p / "Inno Setup 6" / "ISCC.exe"
              for v, p in (("LOCALAPPDATA", "Programs"), ("ProgramFiles(x86)", ""), ("ProgramFiles", ""))
              if v in os.environ]
    found = next((p for p in places if p.exists()), None)
    return found or sys.exit("Inno Setup 6 is missing. Install it with: winget install JRSoftware.InnoSetup")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--relay", default="http://localhost:8787", help="the relay's public address")
    relay = parser.parse_args().relay.rstrip("/")
    address = urlparse(relay)
    if address.scheme != "https" and address.hostname != "localhost":
        sys.exit("The relay's address must start with https://")
    compiler = inno_setup()

    BUILD.mkdir(exist_ok=True)
    (BUILD / "relay_url.txt").write_text(relay, encoding="utf-8")
    numbers = tuple(int(n) for n in VERSION.split(".")) + (0,)
    (BUILD / "details.txt").write_text(DETAILS.format(numbers=numbers, version=VERSION), encoding="utf-8")

    subprocess.run([
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--log-level", "WARN", "--windowed", "--name", "SkillBot",
        "--paths", str(ROOT), "--icon", str(ROOT / "app/ui/skillbot.ico"), "--version-file", str(BUILD / "details.txt"),
        "--add-data", f"{ROOT / 'app/ui'}{os.pathsep}app/ui", "--add-data", f"{BUILD / 'relay_url.txt'}{os.pathsep}app",
        "--specpath", str(BUILD), "--workpath", str(BUILD), "--distpath", str(DIST), str(ROOT / "installer/start.py"),
    ], check=True, cwd=ROOT)
    subprocess.run([str(compiler), "/Qp", f"/DVersion={VERSION}", str(ROOT / "installer/setup.iss")], check=True)

    setup = DIST / "SkillBot-Setup.exe"
    print(f"\n{setup} ({setup.stat().st_size / 1e6:.0f} MB), for the relay at {relay}")
    if address.hostname == "localhost":
        print("This one only works on a computer that runs the relay itself. Use --relay for a real one.")


if __name__ == "__main__":
    main()
