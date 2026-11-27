"""Shared data model + small parsing helpers."""
from __future__ import annotations

import re
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse, urlunparse, parse_qsl, urlencode


@dataclass
class Video:
    source: str                    # "yandex" | "brave"
    query: str                     # the search query that found it
    title: str
    url: str                       # page URL on the hosting site (youtube, vk, rutube, dzen...)
    host: str = ""                 # e.g. youtube.com
    channel: str = ""
    channel_url: str = ""
    duration: int | None = None    # seconds
    views: int | None = None
    date: str | None = None        # ISO-8601 (UTC) if known
    description: str = ""
    thumbnail: str = ""
    is_hd: bool | None = None      # what the search engine claims (re-checked by yt-dlp before download)
    extra: dict[str, Any] = field(default_factory=dict)
    # filled in later by ranker / downloader
    heuristic_score: float = 0.0
    brain_score: float | None = None
    brain_reason: str = ""
    score: float = 0.0
    max_height: int | None = None  # real max resolution from yt-dlp probe

    @property
    def key(self) -> str:
        return normalize_url(self.url)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["key"] = self.key
        return d


# ---------------------------------------------------------------- helpers

_TRACKING = {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
             "feature", "si", "from", "pp", "ab_channel"}


def normalize_url(url: str) -> str:
    """Canonical form used for de-duplication."""
    if not url:
        return ""
    if url.startswith("//"):
        url = "https:" + url
    p = urlparse(url.replace("http://", "https://", 1))
    host = p.netloc.lower().removeprefix("www.").removeprefix("m.")
    # youtu.be/<id>  ->  youtube.com/watch?v=<id>
    if host == "youtu.be":
        return f"https://youtube.com/watch?v={p.path.strip('/')}"
    if host.endswith("youtube.com") and p.path.startswith("/shorts/"):
        return f"https://youtube.com/watch?v={p.path.split('/')[2]}"
    q = [(k, v) for k, v in parse_qsl(p.query) if k not in _TRACKING]
    return urlunparse(("https", host, p.path.rstrip("/"), "", urlencode(q), ""))


def host_of(url: str) -> str:
    if not url:
        return ""
    if url.startswith("//"):
        url = "https:" + url
    return urlparse(url).netloc.lower().removeprefix("www.").removeprefix("m.")


_MULT = {"k": 1e3, "тыс": 1e3, "m": 1e6, "млн": 1e6, "b": 1e9, "млрд": 1e9}


def parse_views(v: Any) -> int | None:
    """'1.2M views' / '12K' / '3,4 тыс. просмотров' / 15400 -> int."""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return int(v)
    s = str(v).lower().replace("\xa0", " ").replace(",", ".")
    m = re.search(r"(\d+(?:\.\d+)?)\s*(k|m|b|тыс|млн|млрд)?", s)
    if not m:
        return None
    num = float(m.group(1))
    if m.group(2):
        num *= _MULT[m.group(2)]
    elif "." in m.group(1) and len(m.group(1).split(".")[-1]) == 3:
        num = float(m.group(1).replace(".", ""))  # "15.400" thousands separator
    return int(num)


def parse_duration(v: Any) -> int | None:
    """Accepts seconds, 'HH:MM:SS', 'MM:SS', 'PT1H2M3S'."""
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return int(v)
    s = str(v).strip()
    if s.isdigit():
        return int(s)
    if s.upper().startswith("PT"):
        h = re.search(r"(\d+)H", s.upper()); mi = re.search(r"(\d+)M", s.upper()); se = re.search(r"(\d+)S", s.upper())
        return (int(h.group(1)) * 3600 if h else 0) + (int(mi.group(1)) * 60 if mi else 0) + (int(se.group(1)) if se else 0)
    parts = [p for p in s.split(":") if p.isdigit()]
    if not parts:
        return None
    total = 0
    for p in parts:
        total = total * 60 + int(p)
    return total


def parse_date(v: Any) -> str | None:
    """Unix seconds / ms / ISO string -> ISO UTC string."""
    if v is None or v == "":
        return None
    try:
        if isinstance(v, (int, float)) or (isinstance(v, str) and v.isdigit()):
            n = float(v)
            if n > 1e12:  # milliseconds
                n /= 1000
            return datetime.fromtimestamp(n, tz=timezone.utc).isoformat()
        s = str(v).replace("Z", "+00:00")
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.isoformat()
    except (ValueError, OSError, OverflowError):
        return None


def age_days(iso: str | None) -> float | None:
    if not iso:
        return None
    try:
        return (datetime.now(timezone.utc) - datetime.fromisoformat(iso)).total_seconds() / 86400
    except ValueError:
        return None


def dig(obj: Any, *paths: str, default=None):
    """First non-empty value among dotted paths. dig(d, 'a.b.c', 'x.y')."""
    for path in paths:
        cur = obj
        ok = True
        for part in path.split("."):
            if isinstance(cur, dict) and part in cur:
                cur = cur[part]
            elif isinstance(cur, list) and part.isdigit() and int(part) < len(cur):
                cur = cur[int(part)]
            else:
                ok = False
                break
        if ok and cur not in (None, "", [], {}):
            return cur
    return default


def clean_text(s: Any) -> str:
    if not s:
        return ""
    s = re.sub(r"<[^>]+>", "", str(s))          # strip highlight tags like <b>
    s = s.replace("\u0007[", "").replace("\u0007]", "")  # yandex highlight markers
    return re.sub(r"\s+", " ", s).strip().rstrip("…").rstrip(".").strip()
