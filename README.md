# Yandex Video Scraper

Give it keywords. It searches Yandex Video, has DeepSeek pick the best results, and downloads each **full video in HD** (720p–1080p, never trimmed) into your folder.

## Install (once, on your Mac)

```bash
brew install ffmpeg python@3.12
cd ~
git clone https://github.com/haseeb109/yandex-scrapper.git
cd yandex-scrapper
cp .env.example .env && open -e .env      # paste your DeepSeek key, save, close
./run.sh                                  # first run sets everything up, then shows the menu
```

## Use

Double-click **`Yandex Scraper.command`** in Finder, or run `./run.sh`. Either one opens this menu:

```
  [1] Search + download          (type keywords)
  [2] Search only, no download   (preview ranking)
  [3] Download from keywords.txt
  [4] Update tool
  [5] Inspect Yandex API response
  [6] Open downloads folder
  [0] Quit
```

You can also skip the menu:

```bash
./run.sh "f-16 takeoff cockpit" "aircraft carrier landing"
./run.sh --file keywords.txt
./run.sh "tank convoy" --dry-run       # rank only
./run.sh "tank convoy" --max 10
./run.sh inspect "tank convoy"         # raw API reply + field map → debug/
```

## Updating

When new code is pushed to GitHub, update in any one of these ways:
- menu option **[4] Update tool** (the menu shows ★ when an update is waiting)
- double-click **`Update.command`**
- `./run.sh update`

An update pulls the latest code, installs any new requirements, refreshes yt-dlp, and restarts the tool.

**Never touched by an update:** `.env`, `settings.json`, `keywords.txt` and your downloads. These files are git-ignored. If you edited a code file on the Mac itself, it's backed up to `.backup/` before being replaced.

## What happens for each keyword

1. **Brain (DeepSeek):** expands the keyword into 3–5 better queries.
2. **Search:** calls the Yandex Video JSON API for each query (2 pages each), plus Brave if you added a key.
3. **De-duplicate:** the same video found by different queries is kept once.
4. **Hard filters** from `settings.json`: length, views, age, hosts, banned title words.
5. **Rank:** a heuristic score (topic match, views, length, freshness, host), then DeepSeek scores the top 60 against your `brain.criteria`.
6. **HD check:** yt-dlp reads the real formats of each top result, and anything below `min_height` is skipped.
7. **Download:** best video track plus best audio, merged to MP4. H.264 is preferred so the files open cleanly in CapCut or Premiere.
8. **Completeness check:** ffprobe compares the file's length with the source. If the file is short, it's deleted and downloaded again.
9. **Report:** writes `results_<time>.json` and `.csv` next to the videos, listing every ranked candidate with its URL.

Downloaded videos are logged in `.downloaded.txt`, so re-running a keyword never fetches the same video twice.

## Output

```
~/Movies/Yandex Downloads/
  f-16_takeoff_cockpit/
    F-16 Takeoff Full Cockpit View [abc123].mp4
    results_20261127_0530.csv
  aircraft_carrier_landing/
    ...
```

To use a different folder, change `output_dir` in `settings.json` or pass `--out ~/path`.

## Settings you'll actually change (`settings.json`, created on first run)

| Setting | What it does |
|---|---|
| `brain.criteria` | Plain-English description of a good video for you. DeepSeek ranks against it. |
| `download.max_per_keyword` | How many videos to download per keyword |
| `download.min_height` / `max_height` | `720`/`1080` means HD only. Use `1080`/`2160` for Full HD to 4K. |
| `filters.min_duration_sec` / `max_duration_sec` | Length window |
| `filters.blocked_hosts` / `allowed_hosts` | For example `["youtube.com"]` to take YouTube only |
| `filters.title_exclude` | Words that reject a result |
| `yandex.duration_filter` | `short` / `medium` / `long`, applied on Yandex's side |
| `yandex.delay_seconds` | Pause between API calls. Raise it if Yandex shows a CAPTCHA. |
| `brain.extra_languages` | For example `["Russian"]`: Yandex has a lot of RU-hosted footage |
| `download.cookies_from_browser` | `"chrome"` if a video needs your own login (age-gated, etc.) |

## Notes

- If Yandex shows a CAPTCHA, the tool stops and says so. Complete the check in your normal browser, wait a few minutes, and run again with a bigger `delay_seconds`.
- Check that you have the right to reuse a clip before putting it in a monetised upload.
- See `API_MAP.md` for the endpoint, filters and full response map.
