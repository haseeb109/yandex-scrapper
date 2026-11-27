# Yandex Video Scraper

Give it keywords. It searches Yandex Video, has DeepSeek pick the best results, and downloads each **full video in HD** (720p–1080p, never trimmed) into your folder.

## Install (once, on your Mac)

```bash
brew install ffmpeg python@3.12
cd ~
git clone https://github.com/haseeb109/yandex-scrapper.git
cd yandex-scrapper
cp .env.example .env && open -e .env      # paste your DeepSeek key, save, close
./run.sh install-app                      # first run sets everything up, then installs the app
```

## Open the app

```bash
./run.sh install-app      # once: puts "Yandex Scraper.app" in your Applications folder
```

After that, open **Yandex Scraper** from Launchpad, Spotlight or the Dock, like any other app. There's no Terminal window, and it follows your Mac's light or dark mode.

Other ways to open it: double-click `Yandex Scraper.command`, or run `./run.sh gui`.

| Section | What it does |
|---|---|
| **Search** | Type keywords (comma-separated) or load `keywords.txt`, then pick quality (720p+ / 1080p / up to 4K), length, and how many videos per keyword. Press **Find and download**. Results come in as a grid with DeepSeek's score and reason on each card, plus a live progress bar while each video downloads. Click a saved video to show it in Finder. Turn on **Preview only** to see the ranking without downloading. |
| **Library** | Everything you've downloaded, grouped by keyword, with Play and Show in Finder |
| **Settings** | API keys, what a good video looks like for you, download folder, filters, Yandex speed. Saves to `.env` and `settings.json`. |
| **Update** | Shows a red badge when there's new code on GitHub. Press **Update now** and the app updates and restarts. |

Keyboard shortcuts: ⌘1 Search, ⌘2 Library, ⌘3 Settings, ⌘4 Update.

## Logs: when something goes wrong

The **Logs** drawer at the bottom of Search has two tabs:
- **Activity:** what the app is doing, step by step: queries, result counts, why results were dropped, and each download's outcome and reason.
- **Technical:** every Yandex request (status, time, size), every DeepSeek call, every yt-dlp message, and full error tracebacks. Warnings are amber, errors red. A red dot means a new error came in.

Press **Copy log**, either in the drawer or **Copy log for Claude** in the sidebar, then paste it into your chat with Claude. What gets copied:
- app version, macOS, Python, yt-dlp and ffmpeg versions
- your settings
- the activity and technical logs

Your API key and Mac username are removed before anything is copied.

**Save log** writes the same report to `logs/` and shows it in Finder. The full history is kept in `logs/app.log`. From Terminal, `./run.sh log` copies it too.

## Terminal (optional)

```bash
./run.sh                               # terminal menu
./run.sh "f-16 takeoff cockpit" "aircraft carrier landing"
./run.sh --file keywords.txt
./run.sh "tank convoy" --dry-run       # rank only
./run.sh inspect "tank convoy"         # raw API reply + field map → debug/
./run.sh log                           # copy the log to paste to Claude
```

## Updating

When new code is pushed to GitHub, update in any one of these ways:
- in the app: **Update**, then **Update now** (a red badge means an update is waiting)
- terminal menu option **[4] Update tool**
- double-click **`Update.command`**
- `./run.sh update`

An update pulls the latest code, installs any new requirements, refreshes yt-dlp, and restarts the tool.

**Never touched by an update:** `.env`, `settings.json`, `keywords.txt` and your downloads. These files are git-ignored. If you edited a code file on the Mac itself, it's backed up to `.backup/` before being replaced.

## What happens for each keyword

1. **Brain (DeepSeek):** expands the keyword into 3–5 better queries.
2. **Search:** calls the Yandex Video JSON API for each query (2 pages each).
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
