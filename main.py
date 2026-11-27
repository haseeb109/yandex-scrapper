#!/usr/bin/env python3
"""
Yandex Video Scraper — keywords in, full HD videos out.

  python main.py "rocket launch" "f-16 takeoff"     # search, rank, download
  python main.py --file keywords.txt                 # one keyword per line
  python main.py                                     # menu (search, update, inspect …)
  python main.py update                              # pull the latest version from GitHub
  python main.py log                                 # copy the log (to paste to Claude)
  python main.py "rocket launch" --dry-run           # search + rank only, no downloads
  python main.py inspect "rocket launch"             # dump raw Yandex response + field map
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

from yvs import logbook, updater
from yvs.config import ROOT, load_settings
from yvs.pipeline import fmt_dur, fmt_views, run_all
from yvs.schema_map import to_markdown
from yvs.yandex_api import YandexVideoClient


def cmd_inspect(keyword: str, cfg: dict):
    """Try every request strategy against Yandex and save each raw reply to debug/."""
    from yvs.yandex_api import STRATEGIES
    y = cfg["yandex"]
    yc = YandexVideoClient(domain=y["domain"], lang=y["lang"], family=y["family"],
                           delay=tuple(y["delay_seconds"]), proxy=y["proxy"])
    dbg = ROOT / "debug"
    dbg.mkdir(exist_ok=True)
    print(f"Testing every request style for '{keyword}'…\n")
    best = None
    for name in STRATEGIES:
        try:
            data = yc._run_strategy(name, keyword, 0, y["duration_filter"], y["hd_filter"], y["within"])
            vids, has_next = YandexVideoClient.parse(data, keyword)
        except Exception as e:  # noqa: BLE001
            print(f"  {name:<10} failed: {e}")
            continue
        raw = getattr(yc, "last_text", "")
        (dbg / f"raw_{name.replace('+', '_')}.{'html' if name == 'html' else 'json'}").write_text(raw)
        print(f"  {name:<10} {len(vids):>3} videos   ({len(raw)} bytes)")
        if vids and best is None:
            best = (name, data, vids)
    print(f"\nRaw replies saved in {dbg}")
    if best:
        name, data, vids = best
        (dbg / "field_map.md").write_text(f"# Field map for '{keyword}' (strategy {name})\n\n" + to_markdown(data))
        print(f"Working style: {name}. Field map → {dbg / 'field_map.md'}")
        for v in vids[:10]:
            print(f"  {fmt_dur(v.duration):>7}  {fmt_views(v.views):>6}  {v.host:<14} {v.title[:70]}")
    else:
        print("No style returned videos. Press Copy log and send it to Claude.")

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("keywords", nargs="*")
    ap.add_argument("--file", help="text file, one keyword per line")
    ap.add_argument("--settings", help="path to settings.json")
    ap.add_argument("--out", help="override output folder")
    ap.add_argument("--max", type=int, help="max downloads per keyword")
    ap.add_argument("--dry-run", action="store_true", help="search + rank only")
    ap.add_argument("--no-brain", action="store_true", help="skip DeepSeek")
    a = ap.parse_args()
    logbook.setup()
    logbook.get("cli").info("CLI start: args=%s", sys.argv[1:])

    cfg = load_settings(Path(a.settings) if a.settings else None)
    if a.out:
        cfg["output_dir"] = str(Path(a.out).expanduser().resolve())
    if a.max:
        cfg["download"]["max_per_keyword"] = a.max

    if a.keywords and a.keywords[0] == "inspect":
        cmd_inspect(" ".join(a.keywords[1:]) or "test", cfg)
        return
    if a.keywords and a.keywords[0] == "log":
        cmd_copy_log()
        return
    if a.keywords and a.keywords[0] == "update":
        if updater.update():
            print("Restart the tool to use the new version.")
        return

    kws = list(a.keywords)
    if a.file:
        kws += read_keyword_file(Path(a.file))
    if not kws:
        menu(cfg, a)
        return
    run_all(kws, cfg, a.dry_run, not a.no_brain)


def cmd_copy_log():
    text = logbook.report()
    path = logbook.save_report(text)
    copied = logbook.copy_to_clipboard(text)
    print(f"\n  {'✓ Log copied to clipboard — paste it to Claude (⌘V).' if copied else 'Could not reach the clipboard.'}")
    print(f"  Also saved to {path}")


def read_keyword_file(p: Path) -> list[str]:
    return [l.strip() for l in p.read_text().splitlines() if l.strip() and not l.strip().startswith("#")]


MENU = """
╔══════════════════════════════════════════════╗
║            YANDEX VIDEO SCRAPER              ║
╚══════════════════════════════════════════════╝
  version: {ver}{upd}

  [1] Search + download          (type keywords)
  [2] Search only, no download   (preview ranking)
  [3] Download from keywords.txt
  [4] Update tool{upd_short}
  [5] Inspect Yandex API response
  [6] Open downloads folder
  [7] Copy log (to send to Claude)
  [0] Quit
"""


def menu(cfg: dict, a):
    behind, _ = updater.check(timeout=6)     # quick background check so the menu can flag updates
    while True:
        upd = f"\n  ★ {behind} update(s) available — press 4" if behind > 0 else ""
        print(MENU.format(ver=updater.version(), upd=upd, upd_short="   ← NEW" if behind > 0 else ""))
        choice = input("  Choose: ").strip()
        if choice == "1" or choice == "2":
            raw = input("  Keywords (comma separated): ")
            kws = [k.strip() for k in raw.split(",") if k.strip()]
            if kws:
                run_all(kws, cfg, choice == "2", not a.no_brain)
        elif choice == "3":
            kws = read_keyword_file(ROOT / "keywords.txt")
            print(f"  {len(kws)} keywords in keywords.txt")
            if kws:
                run_all(kws, cfg, a.dry_run, not a.no_brain)
        elif choice == "4":
            if updater.update():
                input("\n  Press Enter to restart with the new version…")
                updater.restart()
            behind = 0
        elif choice == "5":
            kw = input("  Keyword to inspect: ").strip() or "test"
            try:
                cmd_inspect(kw, cfg)
            except Exception as e:  # noqa: BLE001
                print(f"  inspect failed: {e}")
        elif choice == "6":
            out = Path(cfg["output_dir"])
            out.mkdir(parents=True, exist_ok=True)
            opener = "open" if sys.platform == "darwin" else ("explorer" if os.name == "nt" else "xdg-open")
            subprocess.run([opener, str(out)])
        elif choice == "7":
            cmd_copy_log()
        elif choice in ("0", "q", "exit"):
            return
        input("\n  Press Enter for the menu…")


if __name__ == "__main__":
    main()
