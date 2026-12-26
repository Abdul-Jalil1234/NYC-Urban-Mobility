#!/usr/bin/env python3
"""Regenerate public/assets/bg/manifest.json after adding or removing background photos.

On Vercel the `public/` folder is served by the CDN, not by the Python function, so the
function cannot list the folder at request time. The slideshow reads this static manifest instead.
"""

import json
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BG_DIR = PROJECT_ROOT / "public" / "assets" / "bg"
EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".avif"}


def main() -> None:
    images = sorted(
        f"/assets/bg/{p.name}"
        for p in BG_DIR.iterdir()
        if p.is_file() and p.suffix.lower() in EXTENSIONS
    )
    out = BG_DIR / "manifest.json"
    out.write_text(json.dumps({"images": images}, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {len(images)} images to {out}")


if __name__ == "__main__":
    main()
