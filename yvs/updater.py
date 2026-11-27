"""
Self-update from GitHub.

How it works:
  1. git fetch origin                    -> learn what's new on GitHub
  2. compare HEAD with origin/<branch>   -> how many commits behind
  3. back up any code files you edited locally into .backup/<time>/
  4. git reset --hard origin/<branch>    -> code now matches GitHub exactly
  5. pip install -r requirements.txt     -> new dependencies, if any
  6. pip install -U yt-dlp               -> site extractors stay current

Your own files are never touched: .env, settings.json and keywords.txt are git-ignored,
and downloads live outside the repo.
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _git(*args: str, timeout: int = 60) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True, timeout=timeout)


def is_git_checkout() -> bool:
    return shutil.which("git") is not None and (ROOT / ".git").exists()


def version() -> str:
    if not is_git_checkout():
        return "unknown (not a git clone)"
    r = _git("log", "-1", "--format=%h · %cd", "--date=format:%d %b %Y %H:%M")
    return r.stdout.strip() or "unknown"


def _branch() -> str:
    b = _git("rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    return b if b and b != "HEAD" else "main"


def check(timeout: int = 15) -> tuple[int, list[str]]:
    """(commits_behind, their subjects). (-1, [error]) if the check failed."""
    if not is_git_checkout():
        return -1, ["Not a git clone — re-install with `git clone` to enable updates."]
    try:
        f = _git("fetch", "--quiet", "origin", timeout=timeout)
    except subprocess.TimeoutExpired:
        return -1, ["GitHub didn't answer in time (offline?)."]
    if f.returncode != 0:
        return -1, [f.stderr.strip()[:200] or "git fetch failed"]
    br = _branch()
    n = _git("rev-list", "--count", f"HEAD..origin/{br}").stdout.strip()
    behind = int(n) if n.isdigit() else 0
    log = _git("log", "--format=  • %s  (%cr)", f"HEAD..origin/{br}").stdout.strip().splitlines()
    return behind, log


def _backup_local_edits() -> Path | None:
    changed = [l[3:] for l in _git("status", "--porcelain", "--untracked-files=no").stdout.splitlines() if l.strip()]
    if not changed:
        return None
    dest = ROOT / ".backup" / datetime.now().strftime("%Y%m%d_%H%M%S")
    for rel in changed:
        rel = rel.split(" -> ")[-1].strip('"')
        src = ROOT / rel
        if src.is_file():
            (dest / rel).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dest / rel)
    return dest


def _pip(*args: str) -> bool:
    r = subprocess.run([sys.executable, "-m", "pip", "install", "-q", "--disable-pip-version-check", *args],
                       capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stderr.strip()[-400:])
    return r.returncode == 0


def update() -> bool:
    """Returns True if new code was installed (caller should restart)."""
    print("\nChecking GitHub for updates…")
    behind, log = check()
    if behind < 0:
        print("  ✗ " + log[0])
        return False
    if behind == 0:
        print(f"  ✓ Already up to date  ({version()})")
        print("  Refreshing yt-dlp…")
        _pip("-U", "yt-dlp")
        return False

    print(f"  {behind} new update(s):")
    print("\n".join(log[:15]))
    backup = _backup_local_edits()
    if backup:
        print(f"  Your local code edits were backed up to {backup.relative_to(ROOT)}")
    r = _git("reset", "--hard", f"origin/{_branch()}")
    if r.returncode != 0:
        print("  ✗ Update failed: " + r.stderr.strip()[:300])
        return False
    print("  Installing requirements…")
    _pip("-r", str(ROOT / "requirements.txt"))
    _pip("-U", "yt-dlp")
    print(f"  ✓ Updated to {version()}")
    return True


def restart() -> None:
    """Re-launch the program so the freshly pulled code is what runs."""
    import os
    os.execv(sys.executable, [sys.executable, str(ROOT / "main.py")])
