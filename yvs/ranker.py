"""Hard filters + heuristic score. Final score blends in the DeepSeek score when available."""
from __future__ import annotations

import math
import re

from .models import Video, age_days


def dedupe(videos: list[Video]) -> list[Video]:
    best: dict[str, Video] = {}
    for v in videos:
        k = v.key
        cur = best.get(k)
        # keep the copy with the most metadata
        if cur is None or _richness(v) > _richness(cur):
            best[k] = v
    return list(best.values())


def _richness(v: Video) -> int:
    return sum(x is not None and x != "" for x in (v.duration, v.views, v.date, v.channel, v.description))


def passes_filters(v: Video, f: dict) -> tuple[bool, str]:
    title = (v.title or "").lower()
    if v.duration is not None:
        if f.get("min_duration_sec") and v.duration < f["min_duration_sec"]:
            return False, f"too short ({v.duration}s)"
        if f.get("max_duration_sec") and v.duration > f["max_duration_sec"]:
            return False, f"too long ({v.duration}s)"
    elif f.get("require_known_duration"):
        return False, "duration unknown"
    if f.get("min_views") and v.views is not None and v.views < f["min_views"]:
        return False, f"low views ({v.views})"
    if f.get("max_age_days"):
        a = age_days(v.date)
        if a is not None and a > f["max_age_days"]:
            return False, f"too old ({int(a)}d)"
    allowed = [h.lower() for h in f.get("allowed_hosts") or []]
    if allowed and not any(v.host.endswith(h) for h in allowed):
        return False, f"host not allowed ({v.host})"
    if any(v.host.endswith(h.lower()) for h in f.get("blocked_hosts") or []):
        return False, f"host blocked ({v.host})"
    inc = [w.lower() for w in f.get("title_must_include_any") or []]
    if inc and not any(w in title for w in inc):
        return False, "title missing required words"
    for w in f.get("title_exclude") or []:
        if re.search(rf"\b{re.escape(w.lower())}\b", title):
            return False, f"title contains '{w}'"
    return True, ""


def heuristic(v: Video, keyword: str, f: dict) -> float:
    """0-10. Topic overlap + popularity + length fit + freshness + host preference."""
    kw = {w for w in re.findall(r"\w+", keyword.lower()) if len(w) > 2}
    words = set(re.findall(r"\w+", (v.title + " " + v.description).lower()))
    overlap = len(kw & words) / len(kw) if kw else 0.5               # 0-1

    pop = min(1.0, math.log10((v.views or 0) + 1) / 7) if v.views is not None else 0.3  # 10M views -> 1

    target = f.get("ideal_duration_sec")
    if v.duration and target:
        fit = max(0.0, 1 - abs(v.duration - target) / max(target, 1))
    elif v.duration:
        fit = min(1.0, v.duration / 600)                              # longer is better up to 10 min
    else:
        fit = 0.3

    a = age_days(v.date)
    fresh = 0.5 if a is None else max(0.0, 1 - a / 3650)             # linear over ~10 years

    pref = 1.0 if any(v.host.endswith(h.lower()) for h in f.get("preferred_hosts") or []) else 0.0
    hd = 0.2 if v.is_hd else 0.0

    return round(10 * (0.40 * overlap + 0.20 * pop + 0.20 * fit + 0.10 * fresh + 0.10 * pref) + hd, 2)


def score_all(videos: list[Video], keyword: str, f: dict, brain_weight: float = 0.65) -> None:
    for v in videos:
        v.heuristic_score = heuristic(v, keyword, f)
        if v.brain_score is not None:
            v.score = round(brain_weight * v.brain_score + (1 - brain_weight) * v.heuristic_score, 2)
        else:
            v.score = v.heuristic_score
