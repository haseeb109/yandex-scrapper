"""
HD downloader built on yt-dlp.

Yandex Video is a search engine: each result points at the real host (YouTube, VK, Rutube,
Dzen, OK.ru, Dailymotion, Vimeo ...). yt-dlp knows how to pull the original streams from
all of them, so we:
  1. probe()     -> list real formats, read the true max resolution + duration
  2. download()  -> best video track within [min_height, max_height] + best audio, merged to MP4
  3. verify()    -> ffprobe the file; if it's shorter than the source, delete and retry once
No --download-sections / no trimming: the whole video is fetched.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import yt_dlp

from .logbook import get as _getlog
from .models import Video

log = _getlog("download")
ytlog = _getlog("yt-dlp")


class Cancelled(Exception):
    """Raised when the user presses Stop."""


class _YtLogger:
    """Sends yt-dlp's own messages into the technical log (progress lines skipped)."""
    def debug(self, msg):
        if not msg.startswith("[download]"):
            ytlog.debug(msg)
    def info(self, msg):
        if not msg.startswith("[download]"):
            ytlog.debug(msg)
    def warning(self, msg): ytlog.warning(msg)
    def error(self, msg): ytlog.error(msg)


def _base_opts(cookies_from_browser: str | None) -> dict:
    o = {
        "quiet": True,
        "no_warnings": True,
        "logger": _YtLogger(),
        "noplaylist": True,
        "retries": 10,
        "fragment_retries": 10,
        "socket_timeout": 30,
        "concurrent_fragment_downloads": 4,
        "continuedl": True,
    }
    if cookies_from_browser:
        o["cookiesfrombrowser"] = (cookies_from_browser,)   # e.g. "chrome" — your own logged-in session
    return o


_last_probe_error = ""


def probe(url: str, cookies_from_browser: str | None = None) -> dict | None:
    global _last_probe_error
    _last_probe_error = ""
    try:
        with yt_dlp.YoutubeDL(_base_opts(cookies_from_browser)) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as e:  # noqa: BLE001  (yt-dlp raises many types)
        _last_probe_error = str(e).replace("ERROR: ", "")[:400]
        log.warning("probe failed for %s: %s", url, _last_probe_error)
        return None
    if info and info.get("_type") == "playlist":
        entries = [e for e in info.get("entries") or [] if e]
        info = entries[0] if entries else None
    if info:
        fmts = info.get("formats") or []
        heights = sorted({f.get("height") for f in fmts if f.get("height") and f.get("vcodec") not in (None, "none")})
        log.debug("probe %s -> extractor=%s id=%s duration=%s formats=%d heights=%s live=%s",
                  url, info.get("extractor_key"), info.get("id"), info.get("duration"), len(fmts), heights,
                  info.get("is_live"))
    return info


def max_video_height(info: dict) -> int:
    heights = [f.get("height") or 0 for f in info.get("formats") or []
               if f.get("vcodec") not in (None, "none")]
    return max(heights or [info.get("height") or 0])


def _format_selector(min_h: int, max_h: int) -> str:
    # 1) separate best video + best audio in range, 2) single muxed file in range
    return (f"bv*[height>={min_h}][height<={max_h}]+ba/"
            f"b[height>={min_h}][height<={max_h}]")


def _ffprobe(path: Path) -> tuple[float | None, int | None]:
    """(duration_seconds, video_height) of a finished file."""
    if not shutil.which("ffprobe"):
        return None, None
    try:
        out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0",
                              "-show_entries", "format=duration:stream=height",
                              "-of", "json", str(path)], capture_output=True, text=True, timeout=60)
        j = json.loads(out.stdout)
        dur = float(j["format"]["duration"])
        h = (j.get("streams") or [{}])[0].get("height")
        return dur, int(h) if h else None
    except Exception as e:  # noqa: BLE001
        log.warning("ffprobe failed on %s: %r", path, e)
        return None, None


def _hook(progress, stop):
    """yt-dlp progress hook -> progress(pct, speed_bytes_s, eta_s, stage); raises Cancelled on Stop."""
    def h(d):
        if stop is not None and stop.is_set():
            raise Cancelled()
        if progress is None or d.get("status") != "downloading":
            return
        total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
        pct = (d.get("downloaded_bytes", 0) / total * 100) if total else None
        fmt = d.get("info_dict") or {}
        stage = "audio" if fmt.get("vcodec") == "none" else "video"
        progress(round(pct, 1) if pct is not None else None, d.get("speed"), d.get("eta"), stage)
    return h


def download(v: Video, out_dir: Path, min_height: int = 720, max_height: int = 1080,
             cookies_from_browser: str | None = None, archive: Path | None = None,
             progress=None, stop=None) -> dict:
    """Returns a result dict: {status, file, height, duration, ...}."""
    if stop is not None and stop.is_set():
        raise Cancelled()
    log.info("download start: %s [%s] want %d-%dp", v.url, v.host, min_height, max_height)
    info = probe(v.url, cookies_from_browser)
    if not info:
        return {"status": "probe_failed", "error": _last_probe_error}
    if info.get("is_live"):
        return {"status": "skipped_live"}
    if archive and archive.exists():
        with yt_dlp.YoutubeDL(_base_opts(None) | {"download_archive": str(archive)}) as ydl:
            if ydl.in_download_archive(info):
                return {"status": "already_downloaded"}
    h = max_video_height(info)
    v.max_height = h or None
    height_unknown = h == 0          # some hosts / direct files don't publish resolution up front
    if not height_unknown and h < min_height:
        log.info("skip not HD: %s max %dp < %dp", v.url, h, min_height)
        return {"status": "not_hd", "height": h}

    out_dir.mkdir(parents=True, exist_ok=True)
    src_dur = info.get("duration") or v.duration
    opts = _base_opts(cookies_from_browser) | {
        "format": "bv*+ba/b" if height_unknown else _format_selector(min_height, max_height),
        # at equal resolution prefer H.264 + AAC: opens cleanly in CapCut / Premiere / DaVinci
        "format_sort": [f"res:{max_height}", "vcodec:h264", "acodec:aac"],
        "merge_output_format": "mp4",
        "outtmpl": str(out_dir / "%(title).120B [%(id)s].%(ext)s"),
        "windowsfilenames": True,
        "writethumbnail": False,
        "postprocessors": [{"key": "FFmpegVideoRemuxer", "preferedformat": "mp4"}],
        "progress_hooks": [_hook(progress, stop)],
    }
    if archive:
        opts["download_archive"] = str(archive)

    log.debug("yt-dlp format=%r sort=%s out=%s", opts["format"], opts["format_sort"], out_dir)
    for attempt in (1, 2):
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                res = ydl.extract_info(v.url, download=True)
                if res is None:
                    return {"status": "already_downloaded"}
                if res.get("_type") == "playlist":
                    res = next((e for e in res.get("entries") or [] if e), res)
                fp = Path(ydl.prepare_filename(res)).with_suffix(".mp4")
        except Cancelled:
            raise
        except yt_dlp.utils.DownloadError as e:
            if stop is not None and stop.is_set():
                raise Cancelled()
            msg = str(e).replace("ERROR: ", "")
            if "has already been recorded in the archive" in msg:
                return {"status": "already_downloaded"}
            log.warning("download attempt %d failed for %s: %s", attempt, v.url, msg[:500])
            if attempt == 2:
                return {"status": "download_failed", "error": msg[:300]}
            continue
        if not fp.exists():
            # extension may differ if remux was not needed
            cands = sorted(out_dir.glob(f"*[[]{res.get('id')}[]].*"))
            fp = cands[0] if cands else fp
        got, real_h = _ffprobe(fp) if fp.exists() else (None, None)
        log.info("finished %s exists=%s size=%s ffprobe duration=%s height=%s source duration=%s",
                 fp.name, fp.exists(), fp.stat().st_size if fp.exists() else 0, got, real_h, src_dur)
        if height_unknown and real_h and real_h < min_height:
            fp.unlink(missing_ok=True)
            return {"status": "not_hd", "height": real_h}
        complete = (src_dur is None or got is None or got >= src_dur * 0.98 - 2)
        if complete:
            return {"status": "ok", "file": str(fp), "height": real_h or res.get("height") or h,
                    "duration": got or src_dur, "source_duration": src_dur}
        log.warning("incomplete file %s (%.0fs of %ss) — re-downloading", fp.name, got or 0, src_dur)
        fp.unlink(missing_ok=True)
        opts["continuedl"] = False
        if archive:
            opts.pop("download_archive", None)
    return {"status": "incomplete", "file": None}
