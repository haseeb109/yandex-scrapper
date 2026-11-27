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

Yandex changes what this endpoint needs from time to time, so search_page() tries
several request styles ("strategies") and remembers the first one that returns videos:
    json      the plain JSON call above
    json+ctx  same, plus tmpl_version / serpid / yu taken live from the Yandex page,
              with browser-style headers
    json-nohd json+ctx without the hd=1 filter
    html      the normal search page; results are read from the JSON embedded in it
Empty replies are saved to logs/yandex_raw/ so they can be inspected.

The full field map is in API_MAP.md. Run `python main.py inspect "<keyword>"`
to try every strategy and save each raw reply.
"""
from __future__ import annotations

import html as _html
import json
import random
import re
import time
from datetime import datetime
from pathlib import Path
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
RAW_DIR = Path(__file__).resolve().parent.parent / "logs" / "yandex_raw"
STRATEGIES = ("json", "json+ctx", "json-nohd", "html")
_TMPL_RE = re.compile(r"releases[-/]frontend[-/]video[-/]v\d[\w.\-]*")
_SERPID_RE = re.compile(r'"?serpid"?\s*[:=]\s*"?([0-9a-zA-Z\-]{20,})')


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
        self.ctx: dict[str, str] = {}          # tmpl_version / serpid scraped from the page
        self.strategy: str | None = None       # first strategy that returned videos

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
            r = self.s.get(self.home, timeout=self.timeout, headers=self._html_headers())
            log.debug("warm-up GET %s -> HTTP %s, final url %s, cookies: %s", self.home, r.status_code, r.url,
                      sorted(self.s.cookies.keys()))
            self._learn_ctx(r.text)
        except requests.RequestException as e:
            log.warning("warm-up GET %s failed: %r", self.home, e)
        self._warmed = True

    def _html_headers(self) -> dict:
        return {"Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
                "X-Requested-With": None, "Sec-Fetch-Dest": "document", "Sec-Fetch-Mode": "navigate",
                "Sec-Fetch-Site": "same-origin", "Upgrade-Insecure-Requests": "1"}

    def _learn_ctx(self, page: str):
        """Pull the frontend build id and serp id out of a Yandex HTML page."""
        if not page:
            return
        m = _TMPL_RE.search(page)
        if m:
            self.ctx["tmpl_version"] = m.group(0).replace("/", "-")
        m = _SERPID_RE.search(page)
        if m:
            self.ctx["serpid"] = m.group(1)
        log.debug("page context: %s (page %d bytes)", self.ctx or "nothing found", len(page))

    @staticmethod
    def _save_raw(strategy: str, text: str, query: str, ext: str):
        try:
            RAW_DIR.mkdir(parents=True, exist_ok=True)
            safe = re.sub(r"[^\w]+", "_", query)[:40]
            p = RAW_DIR / f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{strategy.replace('+', '_')}_{safe}.{ext}"
            p.write_text(text, encoding="utf-8")
            files = sorted(RAW_DIR.iterdir())
            for old in files[:-16]:                       # keep the newest 16
                old.unlink(missing_ok=True)
            log.info("saved raw %s reply (%d bytes) to %s", strategy, len(text), p.name)
        except OSError as e:
            log.warning("could not save raw reply: %r", e)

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
                   extra_params: dict | None = None, headers: dict | None = None) -> dict:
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
                resp = self.s.get(self.base, params=params, timeout=self.timeout, headers=headers)
                self.last_text = resp.text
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

    # ------------------------------------------------------------ strategies
    def _html_search(self, text: str, page: int, duration, hd, within) -> dict:
        """Fetch the normal search page and lift the results JSON embedded in it."""
        self._warm_up()
        params: dict[str, Any] = {"text": text, "p": page}
        if duration:
            params["duration"] = duration
        if hd:
            params["hd"] = 1
        if within not in (None, "", "any"):
            params["within"] = within
        self._throttle()
        t0 = time.time()
        resp = self.s.get(self.base, params=params, timeout=self.timeout, headers=self._html_headers())
        self.last_text = resp.text
        log.debug("GET (html) %s params=%s -> HTTP %s in %.2fs, %d bytes, final url=%s", self.base, params,
                  resp.status_code, time.time() - t0, len(resp.content), resp.url[:200])
        self._check_blocked(resp, None)
        self._learn_ctx(resp.text)
        return extract_embedded(resp.text)

    def _run_strategy(self, name: str, text: str, page: int, duration, hd, within) -> dict:
        if name == "html":
            return self._html_search(text, page, duration, hd, within)
        extra, headers = None, None
        if name in ("json+ctx", "json-nohd"):
            self._warm_up()
            yu = self.s.cookies.get("yandexuid")
            extra = {k: v for k, v in {"tmpl_version": self.ctx.get("tmpl_version"), "serpid": self.ctx.get("serpid"),
                                       "yu": yu, "ncrnd": random.randint(1000, 9999), "parent-reqid": ""}.items()
                     if v is not None}
            headers = {"X-Requested-With": None, "Accept": "application/json, text/plain, */*",
                       "Sec-Fetch-Dest": "empty", "Sec-Fetch-Mode": "cors", "Sec-Fetch-Site": "same-origin"}
        return self.raw_search(text, page=page, duration=duration, hd=hd and name != "json-nohd",
                               within=within, extra_params=extra, headers=headers)

    def search_page(self, text: str, page: int = 0, duration: str | None = None, hd: bool = False,
                    within: str | int | None = None) -> tuple[list[Video], bool]:
        """One page of results. Tries strategies until one returns videos, then sticks with it."""
        order = list(STRATEGIES)
        if self.strategy:
            order.remove(self.strategy)
            order.insert(0, self.strategy)
            if page > 0:
                order = [self.strategy]          # later pages: an empty page just means the end
        if not hd:
            order = [s for s in order if s != "json-nohd"]
        last_err: Exception | None = None
        for name in order:
            try:
                data = self._run_strategy(name, text, page, duration, hd, within)
                vids, has_next = self.parse(data, text)
            except YandexBlocked as e:
                if "showcaptcha" in str(e) or "captcha" in str(e).lower():
                    raise                              # a real CAPTCHA: stop, don't hammer Yandex
                last_err, vids, has_next = e, [], False
            except (RuntimeError, ValueError, requests.RequestException) as e:
                log.warning("strategy %s failed for %r: %r", name, text, e)
                last_err, vids, has_next = e, [], False
            log.info("strategy %-9s -> %d videos for %r (page %d)", name, len(vids), text, page)
            if vids:
                if self.strategy != name:
                    log.info("using strategy %r from now on", name)
                self.strategy = name
                return vids, has_next
            if getattr(self, "last_text", ""):
                self._save_raw(name, self.last_text, text, "html" if name == "html" else "json")
        if last_err and not isinstance(last_err, YandexBlocked):
            log.warning("all strategies returned nothing for %r (last error %r)", text, last_err)
        return [], False

    def search(self, text: str, pages: int = 1, **filters) -> list[Video]:
        out: list[Video] = []
        for p in range(pages):
            vids, has_next = self.search_page(text, page=p, **filters)
            out.extend(vids)
            if not has_next or not vids:
                break
        return out


def extract_embedded(page: str) -> dict:
    """Find the results JSON that Yandex embeds in its HTML (in a <script> or a data-attribute).
    Returns {"results": {"clips": …, "search": …}} in the same shape as the JSON API."""
    dec = json.JSONDecoder()
    best: dict | None = None
    for src in (page, _html.unescape(page)):
        for m in re.finditer(r'"clips"\s*:\s*\{', src):
            try:
                obj, _ = dec.raw_decode(src, m.end() - 1)
            except ValueError:
                continue
            if isinstance(obj, dict) and isinstance(obj.get("items"), (list, dict)):
                if best is None or len(obj.get("items") or []) > len(best.get("items") or []):
                    best = obj
        if best and best.get("items"):
            break
    search: dict = {}
    m = re.search(r'"hasNextPage"\s*:\s*(true|false)', page)
    if m:
        search["hasNextPage"] = m.group(1) == "true"
    log.debug("html extract: clips with %d items found", len(best.get("items") or []) if best else 0)
    return {"results": {"clips": best or {"items": [], "dups": []}, "search": search}}
