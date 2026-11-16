"""Build STYLE_GUIDE.md from a list of your past video titles, one per line.

    uv run python tools/build_style_guide.py titles.txt            # writes STYLE_GUIDE.md here
    uv run python tools/build_style_guide.py titles.txt -o other.md

Paste or export the titles of the lessons you were happy with (about 30 to 100 is plenty). Read
the result and edit the rules by hand; the pipeline sends the whole file to the AI. The later,
live-channel version (Phase 14) replaces this file. Nothing here contacts YouTube.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from shiur.metadata.style_guide import build_style_guide  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("titles", type=Path, help="text file, one title per line")
    p.add_argument("-o", "--output", type=Path, default=Path("STYLE_GUIDE.md"))
    args = p.parse_args(argv)
    titles = args.titles.read_text(encoding="utf-8-sig").splitlines()
    args.output.write_text(build_style_guide(titles), encoding="utf-8")
    print(f"Wrote {args.output} from {len([t for t in titles if t.strip()])} titles.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
