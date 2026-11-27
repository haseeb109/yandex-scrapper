# Yandex Video: API map

**Status:** this map comes from the endpoint the current yandex.com/video web app uses, as implemented in open-source Yandex scrapers. It has **not been confirmed against live traffic yet**: Claude in Chrome was offline during the build. To regenerate the map from a real response on your own machine, run:

```
./run.sh inspect "any keyword"
```

That writes `debug/raw_response.json` (the exact reply) and `debug/field_map.md` (every JSON path with its type, how often it appears, and a sample value).

---

## 1. Search endpoint

```
GET https://yandex.com/video/search
```

| Param | Value | Notes |
|---|---|---|
| `text` | your query | required |
| `format` | `json` | switches the page into JSON (API) mode |
| `request` | `{"blocks":[{"block":"video-app","params":{}}]}` | asks only for the results block |
| `p` | `0`, `1`, `2` … | page number, 0-based |
| `from` | `tabbar` | same value the web UI sends |
| `tmpl_version` | frontend build id | optional; set `yandex.tmpl_version` only if Yandex starts requiring it |

**Session.** One normal GET to `https://yandex.com/video/` before searching, so the session gets its usual cookies (`yandexuid`, etc.).

## 2. Filters

| Filter | How it is sent | Values | Where to set it |
|---|---|---|---|
| Duration | `duration=` | `short` (~<10 min), `medium` (~10–60 min), `long` (~>60 min) | `yandex.duration_filter` |
| HD only | `hd=1` | on/off | `yandex.hd_filter` |
| Upload date | `within=` | period code from the filter bar (exact codes still to confirm live) | `yandex.within` |
| Safe search | **cookie** `yp=<expiry>.sp.family:N` | `0` off, `1` moderate, `2` strict | `yandex.family` |

The Yandex-side `within` codes aren't confirmed yet, so the date filter is also applied locally. `filters.max_age_days` always works.

## 3. Response

```
results
├── search
│   ├── currentPage        int
│   └── hasNextPage        bool       → keep paging while true
└── clips
    ├── items[i]           result card
    └── dups[i]            metadata for items[i] (same index)
```

### Fields we use

| Our field | JSON path | Type | Example |
|---|---|---|---|
| title | `clips.items[i].relatedParams.text` | str | "F-16 Takeoff Full Cockpit View" |
| url (source page) | `clips.items[i].relatedParams.related_url` | str | https://youtube.com/watch?v=… |
| description | `clips.items[i].description` | str | snippet |
| thumbnail | `clips.items[i].preview.posterSrc` | str (`//…`) | //avatars.mds.yandex.net/… |
| duration (s) | `clips.dups[i].duration.value` | int | 845 |
| duration text | `clips.dups[i].duration.text` | str | "14:05" |
| views | `clips.dups[i].views.text` | str | "1.2M views", "3,4 тыс." |
| upload date | `clips.dups[i].date` | ISO str or unix ms | 2023-05-01T10:00:00Z |
| channel name | `clips.dups[i].host.secondPart.name` | str | AirForceChannel |
| channel url | `clips.dups[i].host.secondPart.origUrl` | str | https://youtube.com/@… |
| host | taken from the url | str | youtube.com, vk.com, rutube.ru, dzen.ru |
| HD flag | `dups[i].isHd` / `dups[i].quality` (if present) | bool/str | not always sent |

**Resolution.** The search response doesn't reliably include it, so before downloading, every candidate is **probed with yt-dlp**. That reads the real list of formats from the host and gives the true maximum height. The "≥720p" rule is enforced from this probe, not from Yandex's label.

## 4. Blocks and CAPTCHA

When Yandex suspects automation, it redirects to `…/showcaptcha?…` or returns JSON without `results.clips`. The tool then **stops and tells you**. It never tries to solve or get around the CAPTCHA. To recover:

1. Open yandex.com/video in your normal browser and complete the check yourself.
2. Wait a few minutes.
3. Raise `yandex.delay_seconds` (for example to `[5, 10]`) and run again.

## 5. Brave Search: optional second source

```
GET https://api.search.brave.com/res/v1/videos/search?q=…&count=50&freshness=pw
Header: X-Subscription-Token: <BRAVE_API_KEY>
```

| Our field | Path |
|---|---|
| title / url / description | `results[].title` / `.url` / `.description` |
| duration | `results[].video.duration` ("03:45:00") |
| views | `results[].video.views` |
| channel | `results[].video.creator` |
| platform | `results[].video.publisher` |
| thumbnail | `results[].thumbnail.src` |
| freshness filter | `pd` / `pw` / `pm` / `py` / `YYYY-MM-DDtoYYYY-MM-DD` |
