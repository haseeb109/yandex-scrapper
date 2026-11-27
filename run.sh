#!/bin/bash
# Yandex Video Scraper launcher.
#   ./run.sh gui             -> the app window
#   ./run.sh install-app     -> put "Yandex Scraper.app" in ~/Applications (once)
#   ./run.sh                 -> terminal menu (search / update / inspect ...)
#   ./run.sh "keyword" ...   -> search + download straight away
#   ./run.sh update          -> pull latest version from GitHub
cd "$(dirname "$0")"

# yt-dlp needs Python 3.10+ (macOS' built-in python3 is often 3.9)
PY=""
for c in python3.13 python3.12 python3.11 python3.10 python3; do
  if command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0 if sys.version_info >= (3,10) else 1)'; then
    PY="$c"; break
  fi
done
if [ -z "$PY" ]; then
  echo "Python 3.10+ not found. Install it with:  brew install python@3.12"; exit 1
fi

if [ ! -x .venv/bin/python ]; then
  echo "First run: setting up (takes ~1 min)…"
  "$PY" -m venv .venv && .venv/bin/pip install -q --disable-pip-version-check -r requirements.txt && touch .venv/.req_stamp || exit 1
fi
# re-install requirements whenever requirements.txt changes (e.g. after an update)
if [ requirements.txt -nt .venv/.req_stamp ]; then
  .venv/bin/pip install -q --disable-pip-version-check -r requirements.txt && touch .venv/.req_stamp
fi
command -v ffmpeg >/dev/null || echo "⚠ ffmpeg missing → run: brew install ffmpeg"

# refresh yt-dlp at most once a day (video sites change often)
if [ -z "$(find .ytdlp_stamp -mtime -1 2>/dev/null)" ]; then
  .venv/bin/pip install -q -U --disable-pip-version-check yt-dlp >/dev/null 2>&1 && touch .ytdlp_stamp
fi

case "$1" in
  gui)         shift; exec .venv/bin/python gui.py "$@" ;;
  install-app) .venv/bin/python -m yvs.macapp && echo "Open it from Launchpad / Applications, or drag it to the Dock." ;;
  *)           exec .venv/bin/python main.py "$@" ;;
esac
