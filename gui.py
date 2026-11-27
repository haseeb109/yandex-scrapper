#!/usr/bin/env python3
"""
Yandex Scraper GUI.

Opens a native macOS window (pywebview, frosted "vibrancy" background).
If pywebview isn't available it opens the same UI in your default browser.

    ./run.sh gui            or double-click "Yandex Scraper.command"
    python gui.py --browser   force the browser version
"""
from __future__ import annotations

import sys
import time
import webbrowser

from yvs.config import load_settings
from yvs.gui_server import serve


def main():
    load_settings()  # creates settings.json / keywords.txt on first launch
    srv, port = serve()
    url = f"http://127.0.0.1:{port}/"

    if "--browser" not in sys.argv:
        try:
            import webview  # pywebview
            webview.create_window(
                "Yandex Scraper", url + "?native=1",
                width=1240, height=820, min_size=(900, 600),
                vibrancy=True, text_select=True,
            )
            webview.start()
            return
        except Exception as e:  # noqa: BLE001
            print(f"Native window unavailable ({e}); opening in your browser instead.")

    print(f"Yandex Scraper running at {url}  (Ctrl+C to quit)")
    webbrowser.open(url)
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        srv.shutdown()


if __name__ == "__main__":
    main()
