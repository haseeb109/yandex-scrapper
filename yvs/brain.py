"""
DeepSeek "brain".

Two jobs:
  1. expand_keywords(): one keyword -> several search queries that surface better footage
  2. rank():            score every candidate 0-10 against your criteria, with a one-line reason

DeepSeek is OpenAI-compatible:  POST https://api.deepseek.com/chat/completions
response_format={"type":"json_object"} forces valid JSON back.
"""
from __future__ import annotations

import json
import time

import requests

from .models import Video

API = "https://api.deepseek.com/chat/completions"


class DeepSeekBrain:
    def __init__(self, api_key: str, model: str = "deepseek-flash", timeout: int = 90):
        self.key = api_key
        self.model = model
        self.timeout = timeout

    def _ask_json(self, system: str, user: str, max_tokens: int = 3000) -> dict:
        body = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "response_format": {"type": "json_object"},
            "temperature": 0.2,
            "max_tokens": max_tokens,
            "stream": False,
        }
        last_err = None
        for attempt in range(3):
            try:
                r = requests.post(API, json=body, timeout=self.timeout,
                                  headers={"Authorization": f"Bearer {self.key}"})
                if r.status_code in (429, 500, 502, 503):
                    time.sleep(4 * (attempt + 1))
                    continue
                r.raise_for_status()
                content = r.json()["choices"][0]["message"]["content"] or "{}"
                return json.loads(content.strip() or "{}")
            except (requests.RequestException, KeyError, json.JSONDecodeError) as e:
                last_err = e
                time.sleep(3)
        raise RuntimeError(f"DeepSeek call failed: {last_err}")

    # ------------------------------------------------------------------ 1
    def expand_keywords(self, keyword: str, criteria: str, n: int = 4,
                        extra_languages: list[str] | None = None) -> list[str]:
        langs = ", ".join(extra_languages or [])
        system = ("You write search queries for a VIDEO search engine (Yandex Video). "
                  "Goal: find long, high-quality, full-length source videos for reuse as footage. "
                  "Return JSON only: {\"queries\": [\"...\"]}.")
        user = (f"Keyword: {keyword}\n"
                f"What a good video looks like: {criteria}\n"
                f"Write {n} distinct queries (2-7 words each). Mix: the literal keyword, a more specific "
                f"variant, a synonym variant, and a 'full / raw / uncut / HD footage' variant. "
                + (f"Also add one query translated into each of: {langs}. " if langs else "")
                + "No quotes or operators.")
        try:
            qs = self._ask_json(system, user, 600).get("queries", [])
        except RuntimeError:
            qs = []
        seen, out = set(), []
        for q in [keyword, *qs]:
            q = str(q).strip()
            if q and q.lower() not in seen:
                seen.add(q.lower())
                out.append(q)
        return out

    # ------------------------------------------------------------------ 2
    def rank(self, videos: list[Video], keyword: str, criteria: str, batch: int = 25) -> None:
        """Writes brain_score / brain_reason onto each Video in place."""
        system = ("You are a footage researcher. Score each search result 0-10 for how well it fits the "
                  "keyword and criteria. Penalise: slideshows, still images with music, reaction videos, "
                  "re-uploads with big watermarks, clickbait, compilations when a single source is wanted, "
                  "shorts/clips under the wanted length, off-topic results. Reward: original source, "
                  "long continuous footage, clear topical match. "
                  "Return JSON only: {\"scores\": [{\"i\": <index>, \"score\": <0-10>, \"reason\": \"<max 12 words>\"}]}")
        for start in range(0, len(videos), batch):
            chunk = videos[start:start + batch]
            rows = [{
                "i": start + j,
                "title": v.title[:160],
                "desc": v.description[:200],
                "host": v.host,
                "channel": v.channel,
                "duration_sec": v.duration,
                "views": v.views,
                "date": (v.date or "")[:10],
            } for j, v in enumerate(chunk)]
            user = f"Keyword: {keyword}\nCriteria: {criteria}\nResults:\n{json.dumps(rows, ensure_ascii=False)}"
            try:
                scores = self._ask_json(system, user, 2500).get("scores", [])
            except RuntimeError:
                continue
            for s in scores:
                try:
                    idx = int(s["i"])
                    if start <= idx < start + len(chunk):
                        videos[idx].brain_score = max(0.0, min(10.0, float(s["score"])))
                        videos[idx].brain_reason = str(s.get("reason", ""))[:120]
                except (KeyError, TypeError, ValueError):
                    continue
