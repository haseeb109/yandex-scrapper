"""
Yandex Video search client — plain HTTP, no browser.

Endpoint (the same one the yandex.com/video web app calls for its results):

    GET https://yandex.com/video/search
        ?text=<query>
        &format=json
        &request={"blocks":[{"block":"video-app","params":{}}]}
        &p=<page, 0-based>
        [&duration=short|medium|long]
        [&hd=1]
        [&within=<period code>]

Response (JSON):
    results.search.currentPage / results.search.hasNextPage   -> pagination
    results.clips.items[i]                                     -> card: title, preview, related_url
    results.clips.dups[i]                                      -> metadata: duration, views, date, host/channel

The full field map is in API_MAP.md. Run `python main.py inspect "<keyword>"`
to dump a live response and regenerate the map on your own machine.
"""
from __future__ import annotations

import json
import random
import time
from typing import Any

import requests

from .logbook import get as _getlog
from .models import (Video, clean_text, dig, host_of, parse_date, parse_duration,
                     parse_views)

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

# family / safe-search is a cookie on Yandex, not a URL param
FAMILY = {"off": 0, "moderate": 1, "strict": 2}

# Filter values as exposed by the Yandex Video filter bar.
DURATION_VALUES = {"short", "medium", "long"}     # <10 min, 10-60 min, >60 min (approx.)


log = _getlog("yandex")


class YandexBlocked(RuntimeError):
    """Yandex returned a CAPTCHA / anti-bot page. We stop instead of trying to get around it."""


class YandexVideoClient:
    def __init__(self, domain: str = "yandex.com", lang: str = "en", family: str = "moderate",
                 delay: tuple[float, float] = (2.0, 5.0), timeout: int = 30,
                 proxy: str | None = None, tmpl_version: str | None = None):
        self.base = f"https://{domain}/video/search"
        self.home = f"https://{domain}/video/"
        self.delay = delay
        self.timeout = timeout
        self.tmpl_version = tmpl_version
        self._last = 0.0
        self.s = requests.Session()
        self.s.headers.update({
            "User-Agent": UA,
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "Accept-Language": f"{lang},en;q=0.8",
            "Referer": self.home,
            "X-Requested-With": "XMLHttpRequest",
        })
        if proxy:
            self.s.proxies = {"http": proxy, "https": proxy}
        exp = int(time.time()) + 365 * 86400
        self.s.cookies.set("yp", f"{exp}.sp.family:{FAMILY.get(family, 1)}", domain=f".{domain}")
        self._warmed = False

    # ------------------------------------------------------------ transport
    def _throttle(self):
        wait = random.uniform(*self.delay) - (time.time() - self._last)
        if wait > 0:
            time.sleep(wait)
        self._last = time.time()

    def _warm_up(self):
        """Load the video home page once so the session gets its normal cookies (yandexuid, etc.)."""
        if self._warmed:
            return
        try:
            r = self.s.get(self.home, timeout=self.timeout,
                           headers={"Accept": "text/html,application/xhtml+xml"})
            log.debug("warm-up GET %s -> HTTP %s, final url %s, cookies: %s", self.home, r.status_code, r.url,
                      sorted(self.s.cookies.keys()))
        except requests.RequestException as e:
            log.warning("warm-up GET %s failed: %r", self.home, e)
        self._warmed = True

    @staticmethod
    def _check_blocked(resp: requests.Response, data: Any):
        if "showcaptcha" in resp.url or "captcha" in resp.url:
            log.warning("CAPTCHA redirect: HTTP %s -> %s", resp.status_code, resp.url)
            raise YandexBlocked(resp.url)
        if isinstance(data, dict) and (data.get("type") == "captcha" or "captcha" in data):
            log.warning("CAPTCHA in JSON body: keys=%s", list(data.keys())[:20])
            raise YandexBlocked(dig(data, "captcha.captcha-page", default=resp.url))

    def raw_search(self, text: str, page: int = 0, duration: str | None = None,
                   hd: bool = False, within: str | int | None = None,
                   extra_params: dict | None = None) -> dict:
        """One API call. Returns the decoded JSON exactly as Yandex sent it."""
        self._warm_up()
        params: dict[str, Any] = {
            "text": text,
            "format": "json",
            "request": json.dumps({"blocks": [{"block": "video-app", "params": {}}]},
                                  separators=(",", ":")),
            "p": page,
            "from": "tabbar",
        }
        if self.tmpl_version:
            params["tmpl_version"] = self.tmpl_version
        if duration:
            if duration not in DURATION_VALUES:
                raise ValueError(f"duration must be one of {sorted(DURATION_VALUES)}")
            params["duration"] = duration
        if hd:
            params["hd"] = 1
        if within not in (None, "", "any"):
            params["within"] = within
        if extra_params:
            params.update(extra_params)

        shown = {k: v for k, v in params.items() if k != "request"}
        for attempt in range(3):
            self._throttle()
            t0 = time.time()
            try:
                resp = self.s.get(self.base, params=params, timeout=self.timeout)
            except requests.RequestException as e:
                log.warning("GET %s params=%s attempt %d failed after %.1fs: %r",
                            self.base, shown, attempt + 1, time.time() - t0, e)
                if attempt == 2:
                    raise
                time.sleep(5 * (attempt + 1))
                continue
            log.debug("GET %s params=%s -> HTTP %s in %.2fs, %d bytes, type=%s, final url=%s",
                      self.base, shown, resp.status_code, time.time() - t0, len(resp.content),
                      resp.headers.get("Content-Type", "?"), resp.url[:200])
            if resp.status_code == 429 or resp.status_code >= 500:
                log.warning("Yandex HTTP %s (attempt %d/3) — backing off", resp.status_code, attempt + 1)
                time.sleep(10 * (attempt + 1))
                continue
            try:
                data = resp.json()
            except ValueError:
                log.error("non-JSON reply HTTP %s, first 500 chars: %r", resp.status_code, resp.text[:500])
                self._check_blocked(resp, None)
                raise RuntimeError(f"Yandex returned non-JSON (HTTP {resp.status_code}). "
                                   f"First 300 chars: {resp.text[:300]!r}")
            if isinstance(data, dict):
                log.debug("JSON top-level keys: %s; results keys: %s", list(data.keys())[:15],
                          list((data.get("results") or {}).keys())[:15] if isinstance(data.get("results"), dict) else "-")
            self._check_blocked(resp, data)
            return data
        raise RuntimeError("Yandex kept returning 429/5xx — slow down (raise delay_seconds) and retry later.")

    # ------------------------------------------------------------ parsing
    @staticmethod
    def _find_clips(data: Any) -> dict | None:
        """Locate the `clips` object wherever it sits (results.clips today; robust to nesting changes)."""
        direct = dig(data, "results.clips", "clips")
        if isinstance(direct, dict) and "items" in direct:
            return direct
        stack = [data]
        while stack:
            cur = stack.pop()
            if isinstance(cur, dict):
                if isinstance(cur.get("clips"), dict) and "items" in cur["clips"]:
                    return cur["clips"]
                stack.extend(cur.values())
            elif isinstance(cur, list):
                stack.extend(cur)
        return None

    @staticmethod
    def _find_search_meta(data: Any) -> dict:
        return dig(data, "results.search", "search", default={}) or {}

    @classmethod
    def parse(cls, data: dict, query: str) -> tuple[list[Video], bool]:
        clips = cls._find_clips(data)
        if clips is None:
            log.error("no results.clips in response for %r. Top-level keys: %s", query,
                      list(data.keys())[:20] if isinstance(data, dict) else type(data).__name__)
            raise YandexBlocked("Response has no results.clips — Yandex may be rate-limiting this IP. "
                                "Wait a few minutes; run `python main.py inspect` to see the raw reply.")
        items = clips.get("items") or []
        dups = clips.get("dups") or []
        dup_by_id = dups if isinstance(dups, dict) else {}

        videos: list[Video] = []
        for i, it in enumerate(items):
            if not isinstance(it, dict):
                continue
            d: dict = {}
            if isinstance(dups, list) and i < len(dups) and isinstance(dups[i], dict):
                d = dups[i]
            elif dup_by_id:
                d = dup_by_id.get(str(it.get("id"))) or {}
            # some builds nest the dup list per item
            if isinstance(d, list):
                d = d[0] if d else {}

            url = dig(it, "relatedParams.related_url", "url", "link") or dig(d, "url", "link", "pageUrl") or ""
            if url.startswith("//"):
                url = "https:" + url
            url = url.replace("http://", "https://", 1)
            if not url:
                continue

            thumb = dig(it, "preview.posterSrc", "preview.src", "thumb", "thumbnail") or dig(d, "thumb", "poster") or ""
            if thumb.startswith("//"):
                thumb = "https:" + thumb

            hd_flag = dig(d, "isHd", "hd", "is_hd", "quality.isHd")
            if hd_flag is None:
                q = str(dig(d, "quality", "quality.text", default="") or "").lower()
                hd_flag = True if any(t in q for t in ("hd", "720", "1080", "4k", "2160")) else None

            videos.append(Video(
                source="yandex",
                query=query,
                title=clean_text(dig(it, "relatedParams.text", "title", "text") or dig(d, "title", "text")),
                url=url,
                host=host_of(url),
                channel=str(dig(d, "host.secondPart.name", "channel.name", "author.name", default="") or ""),
                channel_url=str(dig(d, "host.secondPart.origUrl", "channel.url", "author.url", default="") or ""),
                duration=parse_duration(dig(d, "duration.value", "duration", "durationSec") or dig(it, "duration")),
                views=parse_views(dig(d, "views.value", "views.count", "views.text", "views")),
                date=parse_date(dig(d, "date", "publicationDate", "pubDate", "uploadDate")),
                description=clean_text(dig(it, "description", "snippet") or dig(d, "description")),
                thumbnail=thumb,
                is_hd=bool(hd_flag) if hd_flag is not None else None,
                extra={
                    "yandex_id": it.get("id") or d.get("id"),
                    "host_label": dig(d, "host.firstPart.name", "host.name"),
                    "views_text": dig(d, "views.text"),
                    "duration_text": dig(d, "duration.text"),
                },
            ))
        meta = cls._find_search_meta(data)
        has_next = bool(meta.get("hasNextPage", len(items) > 0))
        missing = {f: sum(getattr(v, f) in (None, "") for v in videos) for f in ("duration", "views", "date", "thumbnail")}
        log.info("parsed %r: %d items, %d dups -> %d videos, hasNextPage=%s, missing fields %s",
                 query, len(items), len(dups) if hasattr(dups, "__len__") else 0, len(videos), has_next, missing)
        if items and not videos:
            log.error("items present but none parsed — field names may have changed. First item keys: %s; first dup keys: %s",
                      list(items[0].keys())[:30] if isinstance(items[0], dict) else type(items[0]).__name__,
                      list(dups[0].keys())[:30] if isinstance(dups, list) and dups and isinstance(dups[0], dict) else "-")
        return videos, has_next

    def search(self, text: str, pages: int = 1, **filters) -> list[Video]:
        out: list[Video] = []
        for p in range(pages):
            data = self.raw_search(text, page=p, **filters)
            vids, has_next = self.parse(data, text)
            out.extend(vids)
            if not has_next or not vids:
                break
        return out
