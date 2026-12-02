"""Rebuild assets/overlay.png: the logo layer laid over every lesson (1920x1080, transparent).

Layout, copied from the channel's existing videos (assets/example.png):
  * top left: the round logo of the organisation, left as it is;
  * top right: the joint logo of the organisation and the beit midrash in its cream box, pushed
    against the right edge so that the organisation's small logo inside the box falls outside the
    frame (it would otherwise show a second time next to the round one).

Usage (from the project folder):
    uv run python tools/build_overlay.py [--old assets/overlay.png] [--box "assets/<joint logo>.png"]
                                         [--out assets/overlay.png]
The left half is taken from the old overlay unchanged; only the right side is rebuilt.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from PIL import Image

W, H = 1920, 1080
BOX_TOP = 27  # lines up with the round logo's top edge (28)
BOX_HEIGHT = 138  # as measured on the channel's own videos (about 12.8% of the frame height)
VISIBLE_WIDTH = 315  # how much of the box stays in the frame; the rest, with the small logo, is off the edge
LEFT_KEEP = 400  # pixels of the old overlay kept on the left (the round logo)


def build(old: Path, box: Path, out: Path) -> Path:
    base = Image.open(old).convert("RGBA")
    if base.size != (W, H):
        raise SystemExit(f"{old} must be {W}x{H}, it is {base.size}")
    layer = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    layer.paste(base.crop((0, 0, LEFT_KEEP, H)), (0, 0))

    joint = Image.open(box).convert("RGBA")
    width = round(joint.width * BOX_HEIGHT / joint.height)
    joint = joint.resize((width, BOX_HEIGHT), Image.LANCZOS)
    layer.alpha_composite(joint.crop((0, 0, min(width, VISIBLE_WIDTH), BOX_HEIGHT)), (W - VISIBLE_WIDTH, BOX_TOP))
    layer.save(out)
    return out


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--old", default="assets/overlay.png")
    p.add_argument("--box", default="assets/עיצוב ללא שם (2).png")
    p.add_argument("--out", default="assets/overlay.png")
    a = p.parse_args()
    print(build(Path(a.old), Path(a.box), Path(a.out)))


if __name__ == "__main__":
    main()
