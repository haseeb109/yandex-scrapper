"""
Brave Search video API — optional second source (only used if BRAVE_API_KEY is set).

GET https://api.search.brave.com/res/v1/videos/search?q=...&count=50&freshness=pw
Header: X-Subscription-Token: <key>
"""
from __future__ import annotations

import requests

from .models import Video, clean_text, host_of, parse_date, parse_duration, parse_views

URL = "https://api.search.brave.com/res/v1/videos/search"


class BraveVideoClient:
    def __init__(self, api_key: str, country: str = "US", search_lang: str = "en", timeout: int = 30):
        self.key = api_key
        self.country = country
        self.search_lang = search_lang
        self.timeout = timeout

    def search(self, q: str, count: int = 50, freshness: str | None = None,
               safesearch: str = "moderate") -> list[Video]:
        params = {"q": q, "count": min(count, 50), "country": self.country,
                  "search_lang": self.search_lang, "safesearch": safesearch}
        if freshness:
            params["freshness"] = freshness  # pd | pw | pm | py | YYYY-MM-DDtoYYYY-MM-DD
        r = requests.get(URL, params=params, timeout=self.timeout,
                         headers={"Accept": "application/json", "X-Subscription-Token": self.key})
        r.raise_for_status()
        out = []
        for res in r.json().get("results", []):
            v = res.get("video") or {}
            url = res.get("url") or ""
            if not url:
                continue
            out.append(Video(
                source="brave", query=q,
                title=clean_text(res.get("title")),
                url=url,
                host=host_of(url),
                channel=v.get("creator") or "",
                duration=parse_duration(v.get("duration")),
                views=parse_views(v.get("views")),
                date=parse_date(res.get("page_age")),
                description=clean_text(res.get("description")),
                thumbnail=(res.get("thumbnail") or {}).get("src", ""),
                extra={"publisher": v.get("publisher"), "age": res.get("age")},
            ))
        return out
