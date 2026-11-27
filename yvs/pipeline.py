"""
The search → rank → download pipeline, shared by the CLI (main.py) and the GUI (gui.py).

Everything it reports goes through `emit(event_type, **data)`:
    log        msg                         human-readable line (the CLI prints these)
    phase      keyword, phase              searching | ranking | downloading | done
    queries    keyword, queries
    ranked     keyword, videos[]           top results with scores (for the GUI's grid)
    dl_start   keyword, key
    dl_progress key, pct, speed, eta, stage
    dl_done    key, status, file?, height?, duration?
    keyword_done keyword, downloaded, folder
A threading.Event passed as `stop` cancels between steps and mid-download.
"""
from __future__ import annotations

import csv
import json
import re
import threading
from datetime import datetime
from pathlib import Path
from typing import Callable

from .brain import DeepSeekBrain
from .downloader import Cancelled, download
from .logbook import get as _getlog
from .models import Video
from .ranker import dedupe, passes_filters, score_all
from .yandex_api import YandexBlocked, YandexVideoClient

Emit = Callable[..., None]
log = _getlog("pipeline")


def print_emit(kind: str, **d):
    if kind == "log":
        print(d["msg"])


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
    brain = None
    if use_brain and cfg["brain"]["enabled"] and cfg["keys"]["deepseek"]:
        brain = DeepSeekBrain(cfg["keys"]["deepseek"], model=cfg["brain"]["model"])
    return yc, brain


def collect(keyword: str, cfg: dict, yc, brain, emit: Emit = print_emit,
            stop: threading.Event | None = None) -> list[Video]:
    b, y = cfg["brain"], cfg["yandex"]
    if brain:
        emit("log", msg="  asking DeepSeek for better queries…")
        queries = brain.expand_keywords(keyword, b["criteria"], b["queries_per_keyword"], b["extra_languages"])
    else:
        queries = [keyword]
    emit("queries", keyword=keyword, queries=queries)
    emit("log", msg=f"  queries: {queries}")

    found: list[Video] = []
    for q in queries:
        if stop and stop.is_set():
            break
        try:
            vids = yc.search(q, pages=y["pages_per_query"], duration=y["duration_filter"],
                             hd=y["hd_filter"], within=y["within"])
            emit("log", msg=f"   yandex  '{q}': {len(vids)} results")
            found += vids
        except YandexBlocked as e:
            emit("blocked", url=str(e))
            emit("log", msg=f"\n  !! Yandex is showing a CAPTCHA / block page: {e}\n"
                            f"     Open https://{y['domain']}/video in your normal browser, complete the check there,\n"
                            f"     wait a few minutes, then run again (or raise delay_seconds in settings.json).\n")
            break
    return found


def run_keyword(keyword: str, cfg: dict, yc, brain, dry_run: bool, out_root: Path,
                emit: Emit = print_emit, stop: threading.Event | None = None) -> list[dict]:
    emit("log", msg=f"\n=== {keyword} ===")
    emit("phase", keyword=keyword, phase="searching")
    f, d = cfg["filters"], cfg["download"]
    vids = dedupe(collect(keyword, cfg, yc, brain, emit, stop))
    kept, reasons = [], {}
    for v in vids:
        ok, why = passes_filters(v, f)
        if ok:
            kept.append(v)
        else:
            key = why.split(" (")[0]
            reasons[key] = reasons.get(key, 0) + 1
            log.debug("filtered out: %s — %s [%s]", why, v.title[:80], v.url)
    emit("log", msg=f"  {len(vids)} unique, {len(kept)} pass filters ({len(vids) - len(kept)} dropped)")
    if reasons:
        emit("log", msg="  dropped because: " + ", ".join(f"{k} ×{n}" for k, n in sorted(reasons.items(), key=lambda x: -x[1])))
    log.info("keyword %r: %d unique, %d kept, drop reasons %s", keyword, len(vids), len(kept), reasons)
    kdir = out_root / slug(keyword)
    if not kept or (stop and stop.is_set()):
        emit("keyword_done", keyword=keyword, downloaded=0, folder=str(kdir), found=len(vids))
        return []

    emit("phase", keyword=keyword, phase="ranking")
    score_all(kept, keyword, f)                      # heuristic first, to pick what the brain sees
    kept.sort(key=lambda v: v.score, reverse=True)
    if brain:
        emit("log", msg="  DeepSeek is ranking the results…")
        brain.rank(kept[:60], keyword, cfg["brain"]["criteria"])
        score_all(kept, keyword, f, brain_weight=cfg["brain"]["weight"])
        kept.sort(key=lambda v: v.score, reverse=True)

    emit("ranked", keyword=keyword, videos=[v.to_dict() for v in kept[:max(30, d["probe_top_n"])]])
    emit("log", msg="\n  rank  score  dur      views   host            title")
    for i, v in enumerate(kept[:15], 1):
        emit("log", msg=f"  {i:>3}  {v.score:5.2f}  {fmt_dur(v.duration):>7}  {fmt_views(v.views):>6}  "
                        f"{v.host[:14]:<14}  {v.title[:60]}" + (f"  — {v.brain_reason}" if v.brain_reason else ""))

    kdir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    results = []
    got = 0

    if not dry_run:
        emit("phase", keyword=keyword, phase="downloading")
        emit("log", msg=f"\n  downloading up to {d['max_per_keyword']} videos (≥{d['min_height']}p) into {kdir}")
        for v in kept[:d["probe_top_n"]]:
            if got >= d["max_per_keyword"] or (stop and stop.is_set()):
                break
            emit("dl_start", keyword=keyword, key=v.key)
            emit("log", msg=f"   → {v.title[:70]}  [{v.host}]")

            def on_progress(pct, speed, eta, stage, _k=v.key):
                emit("dl_progress", key=_k, pct=pct, speed=speed, eta=eta, stage=stage)

            try:
                r = download(v, kdir, d["min_height"], d["max_height"], d["cookies_from_browser"],
                             archive=out_root / ".downloaded.txt", progress=on_progress, stop=stop)
            except Cancelled:
                r = {"status": "cancelled"}
            emit("dl_done", key=v.key, **r)
            emit("log", msg=f"      {r['status']}" + (
                f"  {r.get('height')}p  {fmt_dur(r.get('duration'))}  {Path(r['file']).name}" if r.get("file")
                else (f"  (max {r['height']}p)" if r.get("height") else "")))
            if r.get("error"):
                emit("log", msg=f"      reason: {r['error'][:240]}")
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
    emit("log", msg=f"  saved results_{stamp}.json/.csv")
    emit("keyword_done", keyword=keyword, downloaded=got, folder=str(kdir), found=len(vids))
    return results


def run_all(kws: list[str], cfg: dict, dry_run: bool, use_brain: bool,
            emit: Emit = print_emit, stop: threading.Event | None = None) -> int:
    import time
    yc, brain = build_clients(cfg, use_brain)
    emit("log", msg=f"Output: {cfg['output_dir']}")
    emit("log", msg=f"DeepSeek brain: {'on (' + cfg['brain']['model'] + ')' if brain else 'off'}")
    out_root = Path(cfg["output_dir"])
    out_root.mkdir(parents=True, exist_ok=True)
    log.info("run start: keywords=%s preview=%s brain=%s quality=%s-%sp per_keyword=%s length=%s",
             kws, dry_run, bool(brain), cfg["download"]["min_height"], cfg["download"]["max_height"],
             cfg["download"]["max_per_keyword"], cfg["yandex"]["duration_filter"])
    t0, total = time.time(), 0
    for kw in kws:
        if stop and stop.is_set():
            break
        res = run_keyword(kw, cfg, yc, brain, dry_run, out_root, emit, stop)
        total += sum(r["status"] == "ok" for r in res)
    emit("log", msg=f"\nDone in {time.time() - t0:.0f}s — {total} new videos downloaded to {out_root}")
    log.info("run end: %d downloaded in %.0fs, cancelled=%s", total, time.time() - t0, bool(stop and stop.is_set()))
    emit("all_done", downloaded=total, cancelled=bool(stop and stop.is_set()))
    return total
