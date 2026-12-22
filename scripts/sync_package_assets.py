"""Sync built frontend static assets into `src/forkmanta/` for standalone wheel builds."""
from pathlib import Path
import shutil

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "src" / "forkmanta"
DIST = ROOT / "frontend" / "dist"
STATIC_UI = PKG / "static_ui"

def sync_static_ui() -> int:
    if not (DIST / "index.html").exists():
        raise FileNotFoundError(f"Built frontend not found at {DIST}. Run `npm.cmd run build` in frontend/ first.")
    if STATIC_UI.exists():
        shutil.rmtree(STATIC_UI)
    shutil.copytree(DIST, STATIC_UI)
    files = list(STATIC_UI.rglob("*"))
    return sum(1 for f in files if f.is_file())


if __name__ == "__main__":
    print(f"Synced {sync_static_ui()} static UI files to {STATIC_UI}")
