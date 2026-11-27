#!/usr/bin/env python3
"""
Yandex Video Scraper — keywords in, full HD videos out.

  python main.py "rocket launch" "f-16 takeoff"     # search, rank, download
  python main.py --file keywords.txt                 # one keyword per line
  python main.py                                     # menu (search, update, inspect …)
  python main.py update                              # pull the latest version from GitHub
  python main.py "rocket launch" --dry-run           # search + rank only, no downloads
  python main.py inspect "rocket launch"             # dump raw Yandex response + field map
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from yvs import updater
from yvs.brain import DeepSeekBrain
from yvs.brave_api import BraveVideoClient
from yvs.config import ROOT, load_settings
from yvs.downloader import download
from yvs.models import Video
from yvs.ranker import dedupe, passes_filters, score_all
from yvs.schema_map import to_markdown
from yvs.yandex_api import YandexBlocked, YandexVideoClient


def slug(s: str) -> str:
    return re.sub(r"[^\w\-]+", "_", s.strip().lower()).strip("_")[:60] or "keyword"


def fmt_dur(s):
    if not s:
        return "  ?  "
    h, r = divmod(int(s), 3600)
    m, sec = divmod(r, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


def fmt_views(n):
    if n is None:
        return "?"
    for unit, d in (("B", 1e9), ("M", 1e6), ("K", 1e3)):
        if n >= d:
            return f"{n / d:.1f}{unit}"
    return str(n)


def build_clients(cfg: dict, use_brain: bool):
    y = cfg["yandex"]
    yc = YandexVideoClient(domain=y["domain"], lang=y["lang"], family=y["family"],
                           delay=tuple(y["delay_seconds"]), proxy=y["proxy"])
    brave = None
    if cfg["brave"]["enabled"] and cfg["keys"]["brave"]:
        brave = BraveVideoClient(cfg["keys"]["brave"], country=cfg["brave"]["country"])
    brain = None
    if use_brain and cfg["brain"]["enabled"] and cfg["keys"]["deepseek"]:
        brain = DeepSeekBrain(cfg["keys"]["deepseek"], model=cfg["brain"]["model"])
    return yc, brave, brain


def collect(keyword: str, cfg: dict, yc, brave, brain) -> list[Video]:
    b, y = cfg["brain"], cfg["yandex"]
    if brain:
        queries = brain.expand_keywords(keyword, b["criteria"], b["queries_per_keyword"], b["extra_languages"])
    else:
        queries = [keyword]
    print(f"  queries: {queries}")

    found: list[Video] = []
    for q in queries:
        try:
            vids = yc.search(q, pages=y["pages_per_query"], duration=y["duration_filter"],
                             hd=y["hd_filter"], within=y["within"])
            print(f"   yandex  '{q}': {len(vids)} results")
            found += vids
        except YandexBlocked as e:
            print(f"\n  !! Yandex is showing a CAPTCHA / block page: {e}\n"
                  f"     Open https://{y['domain']}/video in your normal browser, complete the check there,\n"
                  f"     wait a few minutes, then run again (or raise delay_seconds in settings.json).\n")
            break
        if brave:
            try:
                bv = brave.search(q, count=cfg["brave"]["count"], freshness=cfg["brave"]["freshness"])
                print(f"   brave   '{q}': {len(bv)} results")
                found += bv
            except Exception as e:  # noqa: BLE001
                print(f"   brave   '{q}': failed ({e})")
    return found


def run_keyword(keyword: str, cfg: dict, yc, brave, brain, dry_run: bool, out_root: Path) -> list[dict]:
    print(f"\n=== {keyword} ===")
    f, d = cfg["filters"], cfg["download"]
    vids = dedupe(collect(keyword, cfg, yc, brave, brain))
    kept, dropped = [], 0
    for v in vids:
        ok, why = passes_filters(v, f)
        if ok:
            kept.append(v)
        else:
            dropped += 1
    print(f"  {len(vids)} unique, {len(kept)} pass filters ({dropped} dropped)")
    if not kept:
        return []

    score_all(kept, keyword, f)                      # heuristic first, to pick what the brain sees
    kept.sort(key=lambda v: v.score, reverse=True)
    if brain:
        shortlist = kept[:60]
        brain.rank(shortlist, keyword, cfg["brain"]["criteria"])
        score_all(kept, keyword, f, brain_weight=cfg["brain"]["weight"])
        kept.sort(key=lambda v: v.score, reverse=True)

    print("\n  rank  score  dur      views   host            title")
    for i, v in enumerate(kept[:15], 1):
        print(f"  {i:>3}  {v.score:5.2f}  {fmt_dur(v.duration):>7}  {fmt_views(v.views):>6}  "
              f"{v.host[:14]:<14}  {v.title[:60]}" + (f"  — {v.brain_reason}" if v.brain_reason else ""))

    kdir = out_root / slug(keyword)
    kdir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    results = []

    if not dry_run:
        got = 0
        print(f"\n  downloading up to {d['max_per_keyword']} videos (≥{d['min_height']}p) into {kdir}")
        for v in kept[:d["probe_top_n"]]:
            if got >= d["max_per_keyword"]:
                break
            print(f"   → {v.title[:70]}  [{v.host}]")
            r = download(v, kdir, d["min_height"], d["max_height"], d["cookies_from_browser"],
                         archive=out_root / ".downloaded.txt")
            print(f"      {r['status']}" + (f"  {r.get('height')}p  {fmt_dur(r.get('duration'))}  {Path(r['file']).name}"
                                            if r.get("file") else (f"  (max {r['height']}p)" if r.get("height") else "")))
            results.append({"url": v.url, "title": v.title, **r})
            if r["status"] == "ok":
                got += 1

    # save everything we found so you can re-run downloads by hand later
    rows = [v.to_dict() for v in kept]
    (kdir / f"results_{stamp}.json").write_text(json.dumps(
        {"keyword": keyword, "candidates": rows, "downloads": results}, indent=2, ensure_ascii=False))
    with open(kdir / f"results_{stamp}.csv", "w", newline="", encoding="utf-8") as fh:
        cols = ["score", "brain_score", "heuristic_score", "title", "url", "host", "channel",
                "duration", "views", "date", "max_height", "brain_reason", "source", "query"]
        w = csv.DictWriter(fh, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    print(f"  saved results_{stamp}.json/.csv")
    return results


def cmd_inspect(keyword: str, cfg: dict):
    y = cfg["yandex"]
    yc = YandexVideoClient(domain=y["domain"], lang=y["lang"], family=y["family"],
                           delay=tuple(y["delay_seconds"]), proxy=y["proxy"])
    dbg = ROOT / "debug"
    dbg.mkdir(exist_ok=True)
    data = yc.raw_search(keyword, page=0, duration=y["duration_filter"], hd=y["hd_filter"], within=y["within"])
    (dbg / "raw_response.json").write_text(json.dumps(data, indent=2, ensure_ascii=False))
    (dbg / "field_map.md").write_text(f"# Field map for '{keyword}'\n\n" + to_markdown(data))
    vids, has_next = YandexVideoClient.parse(data, keyword)
    print(f"{len(vids)} videos parsed, hasNextPage={has_next}")
    for v in vids[:10]:
        print(f"  {fmt_dur(v.duration):>7}  {fmt_views(v.views):>6}  {v.host:<14} {v.title[:70]}")
    print(f"\nRaw JSON → {dbg / 'raw_response.json'}\nField map → {dbg / 'field_map.md'}")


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

    cfg = load_settings(Path(a.settings) if a.settings else None)
    if a.out:
        cfg["output_dir"] = str(Path(a.out).expanduser().resolve())
    if a.max:
        cfg["download"]["max_per_keyword"] = a.max

    if a.keywords and a.keywords[0] == "inspect":
        cmd_inspect(" ".join(a.keywords[1:]) or "test", cfg)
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
        elif choice in ("0", "q", "exit"):
            return
        input("\n  Press Enter for the menu…")


def run_all(kws: list[str], cfg: dict, dry_run: bool, use_brain: bool):
    yc, brave, brain = build_clients(cfg, use_brain)
    print(f"Output: {cfg['output_dir']}")
    print(f"DeepSeek brain: {'on (' + cfg['brain']['model'] + ')' if brain else 'off'}   "
          f"Brave: {'on' if brave else 'off'}")
    out_root = Path(cfg["output_dir"])
    out_root.mkdir(parents=True, exist_ok=True)

    t0 = time.time()
    total = 0
    for kw in kws:
        res = run_keyword(kw, cfg, yc, brave, brain, dry_run, out_root)
        total += sum(r["status"] == "ok" for r in res)
    print(f"\nDone in {time.time() - t0:.0f}s — {total} new videos downloaded to {out_root}")


if __name__ == "__main__":
    main()
