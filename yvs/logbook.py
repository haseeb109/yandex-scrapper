"""
Technical log: every request, decision and error, with full tracebacks.

  - logs/app.log        rotating file (2 MB x 5), survives restarts
  - in-memory buffer    last 5000 lines, shown live in the GUI's "Technical" tab
  - report()            one block of text to paste to Claude: system info + settings
                        (keys masked) + the log. Copy log / ./run.sh log produce this.

API keys and your Mac username are scrubbed from every line before it is stored.
"""
from __future__ import annotations

import logging
import os
import platform
import re
import shutil
import subprocess
import sys
import threading
import traceback
from collections import deque
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOG_DIR = ROOT / "logs"
LOG_FILE = LOG_DIR / "app.log"

log = logging.getLogger("yvs")

_HOME = str(Path.home())
_KEY_RE = re.compile(r"\b(sk-[A-Za-z0-9_\-]{6})[A-Za-z0-9_\-]+")
_BEARER_RE = re.compile(r"(Bearer\s+)[A-Za-z0-9_\-\.]+", re.I)


def scrub(text: str) -> str:
    """Remove API keys and the home-folder username from text."""
    if not text:
        return text
    for var in ("DEEPSEEK_API_KEY",):
        val = os.environ.get(var, "")
        if len(val) >= 8:
            text = text.replace(val, val[:5] + "…[hidden]")
    text = _KEY_RE.sub(r"\1…[hidden]", text)
    text = _BEARER_RE.sub(r"\1[hidden]", text)
    if _HOME and _HOME not in ("/", "/root"):
        text = text.replace(_HOME, "~")
    return text


class _ScrubFormatter(logging.Formatter):
    def format(self, record):
        return scrub(super().format(record))


class _Ring(logging.Handler):
    """Keeps the last N formatted lines with a running sequence number for live polling."""

    def __init__(self, size: int = 5000):
        super().__init__()
        self.lines: deque[tuple[int, str]] = deque(maxlen=size)
        self.seq = 0
        self.lock_ = threading.Lock()

    def emit(self, record):
        try:
            msg = self.format(record)
        except Exception:  # noqa: BLE001
            return
        with self.lock_:
            for line in msg.splitlines() or [""]:
                self.lines.append((self.seq, line))
                self.seq += 1

    def since(self, n: int) -> tuple[list[str], int]:
        with self.lock_:
            return [l for s, l in self.lines if s >= n], self.seq

    def tail(self, n: int) -> list[str]:
        with self.lock_:
            return [l for _, l in list(self.lines)[-n:]]

    def clear(self):
        with self.lock_:
            self.lines.clear()


RING = _Ring()
_configured = False
SESSION_START = datetime.now()


def setup(console: bool = False, level: int = logging.DEBUG) -> logging.Logger:
    """Idempotent. console=True also prints WARNING+ to the terminal."""
    global _configured
    if _configured:
        return log
    _configured = True
    LOG_DIR.mkdir(exist_ok=True)
    fmt = _ScrubFormatter("%(asctime)s.%(msecs)03d %(levelname)-7s %(name)-14s %(message)s", "%H:%M:%S")
    log.setLevel(level)
    log.propagate = False

    fh = RotatingFileHandler(LOG_FILE, maxBytes=2_000_000, backupCount=5, encoding="utf-8")
    fh.setFormatter(_ScrubFormatter("%(asctime)s %(levelname)-7s %(name)-14s %(message)s"))
    log.addHandler(fh)

    RING.setFormatter(fmt)
    log.addHandler(RING)

    if console:
        ch = logging.StreamHandler(sys.stderr)
        ch.setLevel(logging.WARNING)
        ch.setFormatter(fmt)
        log.addHandler(ch)

    # crashes anywhere (main thread or worker threads) land in the log with a traceback
    def _excepthook(exc_type, exc, tb):
        log.critical("Uncaught exception:\n%s", "".join(traceback.format_exception(exc_type, exc, tb)))
        sys.__excepthook__(exc_type, exc, tb)

    def _thread_hook(args):
        log.critical("Uncaught exception in thread %s:\n%s", args.thread.name if args.thread else "?",
                     "".join(traceback.format_exception(args.exc_type, args.exc_value, args.exc_traceback)))

    sys.excepthook = _excepthook
    threading.excepthook = _thread_hook
    log.info("──── session start %s ────", SESSION_START.strftime("%Y-%m-%d %H:%M:%S"))
    return log


def get(name: str) -> logging.Logger:
    return log.getChild(name)


# ------------------------------------------------------------------ report
def _tool_version(cmd: list[str]) -> str:
    if not shutil.which(cmd[0]):
        return "not installed"
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=10).stdout.strip()
        return out.splitlines()[0][:80] if out else "installed"
    except Exception:  # noqa: BLE001
        return "installed (version unknown)"


def system_info() -> dict:
    try:
        import yt_dlp
        ytv = yt_dlp.version.__version__
    except Exception:  # noqa: BLE001
        ytv = "not installed"
    try:
        import webview  # noqa: F401
        wv = getattr(webview, "__version__", "installed")
    except Exception:  # noqa: BLE001
        wv = "not installed"
    mac = platform.mac_ver()[0]
    return {
        "app version": _git_version(),
        "os": f"macOS {mac} ({platform.machine()})" if mac else f"{platform.system()} {platform.release()} ({platform.machine()})",
        "python": sys.version.split()[0],
        "yt-dlp": ytv,
        "ffmpeg": _tool_version(["ffmpeg", "-version"]),
        "pywebview": wv,
        "session started": SESSION_START.strftime("%Y-%m-%d %H:%M:%S"),
    }


def _git_version() -> str:
    try:
        from . import updater
        return updater.version()
    except Exception:  # noqa: BLE001
        return "unknown"


def _settings_summary() -> list[str]:
    try:
        from .config import load_settings
        cfg = load_settings()
    except Exception as e:  # noqa: BLE001
        return [f"(could not load settings: {e})"]
    keys = cfg.pop("keys", {})
    lines = [f"deepseek key: {'set' if keys.get('deepseek') else 'NOT SET'}"]
    for section in ("yandex", "brain", "filters", "download"):
        vals = cfg.get(section, {})
        lines.append(f"{section}: " + ", ".join(f"{k}={v!r}" for k, v in vals.items() if k != "criteria"))
    lines.append(f"output_dir: {cfg.get('output_dir')}")
    return lines


def report(max_lines: int = 1500, activity: list[str] | None = None) -> str:
    """The text block for 'Copy log'. Safe to paste: keys and username removed."""
    info = system_info()
    parts = ["===== YANDEX SCRAPER LOG =====",
             f"copied: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}", ""]
    parts += [f"{k}: {v}" for k, v in info.items()]
    parts += ["", "----- settings -----", *_settings_summary()]
    if activity:
        parts += ["", "----- activity (what the app showed) -----", *activity[-400:]]
    lines = RING.tail(max_lines)
    if not lines and LOG_FILE.exists():  # e.g. CLI `log` command in a fresh process: read the file
        lines = LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines()[-max_lines:]
    parts += ["", f"----- technical log (last {len(lines)} lines) -----", *lines,
              "===== END ====="]
    return scrub("\n".join(parts))


def copy_to_clipboard(text: str) -> bool:
    """macOS pbcopy / Linux xclip / Windows clip. Returns False if none available."""
    for cmd in (["pbcopy"], ["xclip", "-selection", "clipboard"], ["wl-copy"], ["clip"]):
        if shutil.which(cmd[0]):
            try:
                subprocess.run(cmd, input=text, text=True, timeout=10, check=True)
                return True
            except Exception:  # noqa: BLE001
                continue
    return False


def save_report(text: str) -> Path:
    LOG_DIR.mkdir(exist_ok=True)
    p = LOG_DIR / f"report_{datetime.now().strftime('%Y%m%d_%H%M%S')}.txt"
    p.write_text(text, encoding="utf-8")
    return p
