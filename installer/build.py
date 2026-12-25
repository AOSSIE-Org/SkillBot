"""Build the Windows app: python installer/build.py --relay https://relay.example.org [--store]

The result is dist/SkillBot-Setup.exe, or with --store the package for the Microsoft Store,
dist/SkillBot.msix. Needs the packages in requirements-build.txt, and Inno Setup 6
(winget install JRSoftware.InnoSetup) or, for the Store, the Windows SDK
(winget install Microsoft.WindowsSDK.10.0.26100).
"""

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from app import VERSION  # noqa: E402

BUILD, DIST, STORE = ROOT / "build", ROOT / "dist", ROOT / "installer/store"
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


def windows_sdk(tool: str) -> Path:
    kits = Path(os.environ["ProgramFiles(x86)"]) / "Windows Kits/10/bin"
    found = sorted(kits.glob(f"10.0.*/x64/{tool}.exe"), key=lambda p: [int(n) for n in p.parts[-3].split(".")])
    return found[-1] if found else sys.exit(
        "The Windows SDK is missing. Install it with: winget install Microsoft.WindowsSDK.10.0.26100")


def build_app(relay: str) -> None:
    """Make dist/SkillBot, a folder with everything the app needs."""
    BUILD.mkdir(exist_ok=True)
    (BUILD / "relay_url.txt").write_text(relay, encoding="utf-8")
    numbers = tuple(int(n) for n in VERSION.split(".")) + (0,)
    (BUILD / "details.txt").write_text(DETAILS.format(numbers=numbers, version=VERSION), encoding="utf-8")
    subprocess.run([
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--log-level", "WARN", "--windowed", "--name", "SkillBot",
        "--paths", str(ROOT), "--icon", str(ROOT / "app/ui/skillbot.ico"), "--version-file", str(BUILD / "details.txt"),
        "--add-data", f"{ROOT / 'app/ui'}{os.pathsep}app/ui", "--add-data", f"{BUILD / 'relay_url.txt'}{os.pathsep}app",
        "--collect-all", "winrt",
        "--specpath", str(BUILD), "--workpath", str(BUILD), "--distpath", str(DIST), str(ROOT / "installer/start.py"),
    ], check=True, cwd=ROOT)


def build_installer() -> Path:
    subprocess.run([str(inno_setup()), "/Qp", f"/DVersion={VERSION}", str(ROOT / "installer/setup.iss")], check=True)
    return DIST / "SkillBot-Setup.exe"


def draw_logos(folder: Path) -> None:
    """Every size Windows asks for, from installer/logo.png."""
    import clr
    clr.AddReference("System.Drawing")
    from System.Drawing import Bitmap, Graphics, Image
    from System.Drawing.Drawing2D import InterpolationMode
    folder.mkdir()
    logo = Image.FromFile(str(ROOT / "installer/logo.png"))
    # name, width, height and how much of the height the logo fills
    sizes = [("StoreLogo", 50, 50, 1), ("Square44x44Logo", 44, 44, 1), ("Square150x150Logo", 150, 150, .6),
             ("Wide310x150Logo", 310, 150, .6)]
    for size in (16, 24, 32, 48, 256):
        for plate in ("", "_altform-unplated", "_altform-lightunplated"):
            sizes.append((f"Square44x44Logo.targetsize-{size}{plate}", size, size, 1))
    for name, width, height, part in sizes:
        picture, side = Bitmap(width, height), int(height * part)
        with_ = Graphics.FromImage(picture)
        with_.InterpolationMode = InterpolationMode.HighQualityBicubic
        with_.DrawImage(logo, (width - side) // 2, (height - side) // 2, side, side)
        with_.Dispose()
        picture.Save(str(folder / f"{name}.png"))


def build_store_package(version: str = VERSION) -> Path:
    """The Store signs the package itself, so this one is not signed."""
    folder, package = BUILD / "store", DIST / "SkillBot.msix"
    shutil.rmtree(folder, ignore_errors=True)
    shutil.copytree(DIST / "SkillBot", folder)
    draw_logos(folder / "Assets")
    details = {**json.loads((STORE / "identity.json").read_text(encoding="utf-8")), "version": version}
    text = (STORE / "AppxManifest.xml").read_text(encoding="utf-8").replace("{these}", "the details")
    for name, value in details.items():
        text = text.replace(f"{{{name}}}", escape(value, {'"': "&quot;"}))
    (folder / "AppxManifest.xml").write_text(text, encoding="utf-8")

    makepri, config = str(windows_sdk("makepri")), BUILD / "priconfig.xml"
    subprocess.run([makepri, "createconfig", "/cf", str(config), "/dq", "en-US", "/o"], check=True, capture_output=True)
    subprocess.run([makepri, "new", "/pr", str(folder), "/cf", str(config), "/of", str(folder / "resources.pri"),
                    "/mn", str(folder / "AppxManifest.xml"), "/o"], check=True, capture_output=True)
    subprocess.run([str(windows_sdk("makeappx")), "pack", "/o", "/d", str(folder), "/p", str(package)],
                   check=True, stdout=subprocess.DEVNULL)
    return package


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--relay", default="http://localhost:8787", help="the relay's public address")
    parser.add_argument("--store", action="store_true", help="make the package for the Microsoft Store")
    options = parser.parse_args()
    relay = options.relay.rstrip("/")
    address = urlparse(relay)
    if address.scheme != "https" and address.hostname != "localhost":
        sys.exit("The relay's address must start with https://")
    windows_sdk("makeappx") if options.store else inno_setup()  # stop now rather than after the long part

    build_app(relay)
    result = build_store_package() if options.store else build_installer()
    print(f"\n{result} ({result.stat().st_size / 1e6:.0f} MB), for the relay at {relay}")
    if address.hostname == "localhost":
        print("This one only works on a computer that runs the relay itself. Use --relay for a real one.")


if __name__ == "__main__":
    main()
