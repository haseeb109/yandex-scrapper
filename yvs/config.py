"""Loads settings.json + .env (API keys)."""
from __future__ import annotations

import json
import os
from copy import deepcopy
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

DEFAULTS = {
    "output_dir": "./downloads",
    "yandex": {
        "domain": "yandex.com",
        "lang": "en",
        "pages_per_query": 2,
        "duration_filter": None,      # null | "short" | "medium" | "long"
        "hd_filter": True,            # sends hd=1
        "within": None,               # date period code, see API_MAP.md (null = any time)
        "family": "moderate",         # off | moderate | strict
        "delay_seconds": [2.5, 5.0],  # random pause between API calls
        "proxy": None,
    },
    "brave": {"enabled": True, "count": 50, "freshness": None, "country": "US"},
    "brain": {
        "enabled": True,
        "model": "deepseek-flash",
        "queries_per_keyword": 4,
        "extra_languages": [],
        "weight": 0.65,
        "criteria": "Original full-length footage that clearly matches the keyword. "
                    "No slideshows, no reaction videos, no heavy watermarks, no shorts.",
    },
    "filters": {
        "min_duration_sec": 60,
        "max_duration_sec": 7200,
        "ideal_duration_sec": None,
        "require_known_duration": False,
        "min_views": 0,
        "max_age_days": None,
        "allowed_hosts": [],
        "blocked_hosts": [],
        "preferred_hosts": ["youtube.com", "vk.com", "vkvideo.ru", "rutube.ru", "dzen.ru", "vimeo.com"],
        "title_must_include_any": [],
        "title_exclude": ["trailer", "reaction", "#shorts"],
    },
    "download": {
        "max_per_keyword": 5,
        "probe_top_n": 15,
        "min_height": 720,
        "max_height": 1080,
        "cookies_from_browser": None,  # e.g. "chrome" if a site needs your login (age-gated etc.)
    },
}


def _merge(base: dict, over: dict) -> dict:
    out = deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load_env(path: Path = ROOT / ".env") -> None:
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def load_settings(path: Path | None = None) -> dict:
    load_env()
    path = path or ROOT / "settings.json"
    # first run: create your personal settings.json from the example (git-ignored, so updates never overwrite it)
    example = ROOT / "settings.example.json"
    if not path.exists() and example.exists() and path == ROOT / "settings.json":
        path.write_text(example.read_text())
    for name in ("keywords.txt",):
        if not (ROOT / name).exists() and (ROOT / "keywords.example.txt").exists():
            (ROOT / name).write_text((ROOT / "keywords.example.txt").read_text())
    user = json.loads(path.read_text()) if path.exists() else {}
    s = _merge(DEFAULTS, user)
    out = Path(os.path.expanduser(s["output_dir"]))
    s["output_dir"] = str(out if out.is_absolute() else (ROOT / out).resolve())
    s["keys"] = {
        "deepseek": os.environ.get("DEEPSEEK_API_KEY", ""),
        "brave": os.environ.get("BRAVE_API_KEY", ""),
    }
    return s
