"""
Local API behind the GUI. Binds to 127.0.0.1 only; every /api call needs the per-launch
token that is baked into the page, so other websites can't drive it.

GET  /                      the app (ui/index.html with the token injected)
GET  /ui/<file>             static assets
GET  /api/state             version, update badge, keys present, running job
GET  /api/events?since=N    live job events (polled by the page)
POST /api/run               {keywords[], preview, max, quality, length}
POST /api/stop
GET  /api/settings          current settings (+ which keys are set)
POST /api/settings          {settings:{…}, keys:{deepseek?}}
GET  /api/log?since=N        technical log lines (live)
GET  /api/log/report        full diagnostic report text
POST /api/log/copy          copy report to clipboard (pbcopy)
POST /api/log/save          save report to logs/ and show in Finder
GET  /api/keywords          lines of keywords.txt
GET  /api/library           downloaded files grouped by keyword folder
POST /api/open              {path, reveal?}   open / reveal in Finder (only inside the output folder)
GET  /api/update/check
POST /api/update
POST /api/restart
"""
from __future__ import annotations

import io
import json
import os
import secrets
import subprocess
import sys
import threading
import time
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import logbook, updater
from .config import DEFAULTS, ROOT, load_settings
from .pipeline import run_all

log = logbook.get("gui")
UI = ROOT / "ui"
TOKEN = secrets.token_urlsafe(24)
QUALITY = {"720": (720, 1080), "1080": (1080, 1080), "4k": (1080, 2160)}
VIDEO_EXT = {".mp4", ".mkv", ".webm", ".mov"}


class Job:
    def __init__(self):
        self.lock = threading.Lock()
        self.events: list[dict] = []
        self.thread: threading.Thread | None = None
        self.stop = threading.Event()
        self.started = 0.0

    @property
    def running(self) -> bool:
        return bool(self.thread and self.thread.is_alive())

    def emit(self, kind: str, **data):
        with self.lock:
            self.events.append({"seq": len(self.events), "t": time.time(), "type": kind, **data})

    def activity(self) -> list[str]:
        with self.lock:
            return [line for e in self.events if e["type"] == "log" for line in e["msg"].splitlines()]

    def since(self, n: int) -> list[dict]:
        with self.lock:
            return self.events[n:]

    def start(self, kws: list[str], cfg: dict, preview: bool):
        self.events, self.stop, self.started = [], threading.Event(), time.time()

        def work():
            try:
                run_all(kws, cfg, preview, True, emit=self.emit, stop=self.stop)
            except Exception as e:  # noqa: BLE001
                log.exception("search job crashed")
                self.emit("log", msg=f"\n  !! Error: {e!r} (full traceback in the technical log)")
                self.emit("error", msg=str(e))
                self.emit("all_done", downloaded=0, cancelled=False)

        self.thread = threading.Thread(target=work, daemon=True)
        self.thread.start()


JOB = Job()
UPDATE = {"behind": 0, "log": [], "checked": 0.0}


def _check_updates_bg():
    try:
        b, log = updater.check(timeout=8)
        UPDATE.update(behind=max(b, 0), log=log if b > 0 else [], checked=time.time())
    except Exception:  # noqa: BLE001
        pass


# ------------------------------------------------------------------ settings io
def _write_env(keys: dict):
    env = ROOT / ".env"
    lines = env.read_text().splitlines() if env.exists() else []
    names = {"deepseek": "DEEPSEEK_API_KEY"}
    for k, var in names.items():
        if k not in keys or keys[k] is None:
            continue
        val = str(keys[k]).strip()
        lines = [l for l in lines if not l.strip().startswith(var + "=")]
        lines.append(f"{var}={val}")
        os.environ[var] = val
    env.write_text("\n".join(lines) + "\n")


def _save_settings(new: dict):
    path = ROOT / "settings.json"
    cur = json.loads(path.read_text()) if path.exists() else {}
    for section, vals in new.items():
        if section not in DEFAULTS:
            continue
        if isinstance(vals, dict):
            cur.setdefault(section, {})
            for k, v in vals.items():
                if k in DEFAULTS[section]:
                    cur[section][k] = v
        else:
            cur[section] = vals
    path.write_text(json.dumps(cur, indent=2, ensure_ascii=False))


def _library(out: Path) -> list[dict]:
    if not out.exists():
        return []
    groups = []
    for d in sorted([p for p in out.iterdir() if p.is_dir() and not p.name.startswith(".")],
                    key=lambda p: p.stat().st_mtime, reverse=True):
        files = [f for f in d.iterdir() if f.suffix.lower() in VIDEO_EXT and not f.name.endswith(".part")]
        files.sort(key=lambda f: f.stat().st_mtime, reverse=True)
        groups.append({
            "keyword": d.name.replace("_", " "),
            "folder": str(d),
            "files": [{"name": f.name, "path": str(f), "size": f.stat().st_size,
                       "mtime": f.stat().st_mtime} for f in files],
        })
    return groups


def _inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def _open(path: Path, reveal: bool):
    if sys.platform == "darwin":
        subprocess.Popen(["open", "-R", str(path)] if reveal else ["open", str(path)])
    elif os.name == "nt":
        subprocess.Popen(["explorer", "/select,", str(path)] if reveal else ["explorer", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path.parent if reveal else path)])


# ------------------------------------------------------------------ http
class Handler(BaseHTTPRequestHandler):
    server_version = "YandexScraper"

    def log_message(self, *a):  # keep the terminal quiet
        pass

    def _send(self, code: int, body: bytes, ctype: str):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code: int = 200):
        self._send(code, json.dumps(obj, ensure_ascii=False).encode(), "application/json")

    def _authed(self) -> bool:
        if self.headers.get("X-Token") != TOKEN:
            self._json({"error": "bad token — reload the window"}, 403)
            return False
        return True

    def _body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}") if n else {}

    # ---- crash safety: any handler error is logged with traceback and returned as JSON
    def do_GET(self):
        try:
            self._get()
        except Exception as e:  # noqa: BLE001
            log.exception("GET %s failed", self.path.split("?")[0])
            try:
                self._json({"error": f"Internal error: {e}. Copy the log and send it to Claude."}, 500)
            except Exception:  # noqa: BLE001
                pass

    def do_POST(self):
        try:
            self._post()
        except Exception as e:  # noqa: BLE001
            log.exception("POST %s failed", self.path)
            try:
                self._json({"error": f"Internal error: {e}. Copy the log and send it to Claude."}, 500)
            except Exception:  # noqa: BLE001
                pass

    # ---- GET
    def _get(self):
        u = urlparse(self.path)
        if u.path in ("/", "/index.html"):
            html = (UI / "index.html").read_text().replace("__TOKEN__", TOKEN)
            return self._send(200, html.encode(), "text/html; charset=utf-8")
        if u.path.startswith("/ui/"):
            f = (UI / u.path[4:]).resolve()
            if not _inside(f, UI) or not f.is_file():
                return self._send(404, b"not found", "text/plain")
            ctype = {".css": "text/css", ".js": "text/javascript", ".svg": "image/svg+xml",
                     ".png": "image/png"}.get(f.suffix, "application/octet-stream")
            return self._send(200, f.read_bytes(), ctype)
        if not u.path.startswith("/api/") or not self._authed():
            return None if u.path.startswith("/api/") else self._send(404, b"not found", "text/plain")

        q = parse_qs(u.query)
        if u.path == "/api/state":
            cfg = load_settings()
            return self._json({
                "version": updater.version(), "can_update": updater.is_git_checkout(),
                "update_behind": UPDATE["behind"], "update_log": UPDATE["log"],
                "keys": {k: bool(v) for k, v in cfg["keys"].items()},
                "running": JOB.running, "events": len(JOB.events),
                "output_dir": cfg["output_dir"],
            })
        if u.path == "/api/events":
            since = int((q.get("since") or ["0"])[0])
            return self._json({"events": JOB.since(since), "running": JOB.running})
        if u.path == "/api/settings":
            cfg = load_settings()
            keys = {k: bool(v) for k, v in cfg.pop("keys").items()}
            return self._json({"settings": cfg, "keys": keys})
        if u.path == "/api/log":
            lines, nxt = logbook.RING.since(int((q.get("since") or ["0"])[0]))
            return self._json({"lines": lines[-3000:], "next": nxt})
        if u.path == "/api/log/report":
            return self._json({"text": logbook.report(activity=JOB.activity())})
        if u.path == "/api/keywords":
            f = ROOT / "keywords.txt"
            kws = [l.strip() for l in f.read_text().splitlines()
                   if l.strip() and not l.strip().startswith("#")] if f.exists() else []
            return self._json({"keywords": kws})
        if u.path == "/api/library":
            return self._json({"groups": _library(Path(load_settings()["output_dir"]))})
        if u.path == "/api/update/check":
            _check_updates_bg()
            return self._json({"behind": UPDATE["behind"], "log": UPDATE["log"], "version": updater.version(),
                               "can_update": updater.is_git_checkout()})
        return self._json({"error": "unknown endpoint"}, 404)

    # ---- POST
    def _post(self):
        u = urlparse(self.path)
        if not self._authed():
            return
        body = self._body()

        if u.path == "/api/run":
            if JOB.running:
                return self._json({"error": "A search is already running."}, 409)
            kws = [k.strip() for k in body.get("keywords", []) if str(k).strip()]
            if not kws:
                return self._json({"error": "Type at least one keyword."}, 400)
            cfg = load_settings()
            if body.get("max"):
                cfg["download"]["max_per_keyword"] = max(1, min(50, int(body["max"])))
            if body.get("quality") in QUALITY:
                cfg["download"]["min_height"], cfg["download"]["max_height"] = QUALITY[body["quality"]]
            length = body.get("length")
            cfg["yandex"]["duration_filter"] = length if length in ("short", "medium", "long") else None
            log.info("run requested from GUI: %s", {k: v for k, v in body.items()})
            JOB.start(kws, cfg, bool(body.get("preview")))
            return self._json({"ok": True})

        if u.path == "/api/log/copy":
            text = logbook.report(activity=JOB.activity())
            copied = logbook.copy_to_clipboard(text)
            log.info("log copied to clipboard=%s (%d chars)", copied, len(text))
            return self._json({"copied": copied, "text": text, "chars": len(text)})
        if u.path == "/api/log/save":
            p = logbook.save_report(logbook.report(activity=JOB.activity()))
            _open(p, True)
            return self._json({"ok": True, "path": str(p)})
        if u.path == "/api/log/clear":
            logbook.RING.clear()
            log.info("technical log view cleared by user")
            return self._json({"ok": True})

        if u.path == "/api/stop":
            log.info("Stop pressed")
            JOB.stop.set()
            return self._json({"ok": True})

        if u.path == "/api/settings":
            if body.get("keys"):
                _write_env(body["keys"])
            if body.get("settings"):
                _save_settings(body["settings"])
            log.info("settings saved (sections: %s, keys changed: %s)", list((body.get("settings") or {}).keys()),
                     list((body.get("keys") or {}).keys()))
            return self._json({"ok": True})

        if u.path == "/api/open":
            out = Path(load_settings()["output_dir"])
            p = Path(body.get("path") or out)
            if not _inside(p, out):
                return self._json({"error": "That file isn't in your downloads folder."}, 400)
            out.mkdir(parents=True, exist_ok=True)
            _open(p, bool(body.get("reveal")))
            return self._json({"ok": True})

        if u.path == "/api/update":
            if JOB.running:
                return self._json({"error": "Stop the running search before updating."}, 409)
            buf = io.StringIO()
            with redirect_stdout(buf):
                changed = updater.update()
            log.info("update run: changed=%s output=%s", changed, buf.getvalue().strip()[:800])
            if changed:
                UPDATE.update(behind=0, log=[])
            return self._json({"updated": changed, "output": buf.getvalue()})

        if u.path == "/api/restart":
            self._json({"ok": True})
            threading.Timer(0.4, _restart).start()
            return None

        return self._json({"error": "unknown endpoint"}, 404)


def _restart():
    os.execv(sys.executable, [sys.executable, str(ROOT / "gui.py"), *sys.argv[1:]])


def serve(port: int = 8765) -> tuple[ThreadingHTTPServer, int]:
    ThreadingHTTPServer.allow_reuse_address = True
    for p in (port, 0):
        try:
            srv = ThreadingHTTPServer(("127.0.0.1", p), Handler)
            break
        except OSError:
            continue
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    threading.Thread(target=_check_updates_bg, daemon=True).start()
    return srv, srv.server_address[1]
