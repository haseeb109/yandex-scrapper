#!/bin/bash
# Double-click in Finder to update the scraper from GitHub.
cd "$(dirname "$0")" && ./run.sh update
echo; read -n 1 -s -r -p "Press any key to close…"
