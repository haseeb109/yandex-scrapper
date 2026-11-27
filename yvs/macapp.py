"""
Creates ~/Applications/Yandex Scraper.app — a tiny app bundle that launches the GUI
from this folder with no Terminal window. Run once:  ./run.sh install-app
Updates don't need a reinstall: the app just points at this folder.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
APP = Path.home() / "Applications" / "Yandex Scraper.app"

PLIST = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>Yandex Scraper</string>
  <key>CFBundleDisplayName</key><string>Yandex Scraper</string>
  <key>CFBundleIdentifier</key><string>com.haseeb.yandexscraper</string>
  <key>CFBundleExecutable</key><string>launch</string>
  <key>CFBundleIconFile</key><string>AppIcon</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>1.0</string>
  <key>LSMinimumSystemVersion</key><string>11.0</string>
  <key>NSHighResolutionCapable</key><true/>
</dict></plist>
"""


def _icns(png: Path, dest: Path) -> bool:
    if not (shutil.which("sips") and shutil.which("iconutil")):
        return False
    with tempfile.TemporaryDirectory() as td:
        iconset = Path(td) / "AppIcon.iconset"
        iconset.mkdir()
        for size in (16, 32, 128, 256, 512):
            for scale in (1, 2):
                px = size * scale
                name = f"icon_{size}x{size}{'@2x' if scale == 2 else ''}.png"
                subprocess.run(["sips", "-z", str(px), str(px), str(png), "--out", str(iconset / name)],
                               capture_output=True)
        r = subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(dest)], capture_output=True)
        return r.returncode == 0


def install() -> Path:
    if sys.platform != "darwin":
        raise SystemExit("The .app launcher is macOS only. Use ./run.sh gui instead.")
    if APP.exists():
        shutil.rmtree(APP)
    macos = APP / "Contents" / "MacOS"
    res = APP / "Contents" / "Resources"
    macos.mkdir(parents=True)
    res.mkdir(parents=True)
    (APP / "Contents" / "Info.plist").write_text(PLIST)
    launcher = macos / "launch"
    log = Path.home() / "Library" / "Logs" / "YandexScraper.log"
    launcher.write_text(
        "#!/bin/bash\n"
        "# Launches the Yandex Scraper GUI from its git folder (so updates apply automatically).\n"
        'export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"\n'
        f'exec "{ROOT / "run.sh"}" gui >> "{log}" 2>&1\n'
    )
    launcher.chmod(0o755)
    _icns(ROOT / "ui" / "icon.png", res / "AppIcon.icns")
    subprocess.run(["touch", str(APP)])  # make Finder pick up the icon
    return APP


if __name__ == "__main__":
    print(f"Installed {install()}")
