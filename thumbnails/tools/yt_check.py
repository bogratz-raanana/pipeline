"""Compare the thumbnails YouTube shows with our final pictures (out/final/<id>_<series>.png).
usage: python tools/yt_check.py [ids...]   (no ids = every lesson in configs/lessons.json; reads only, changes nothing)
Exit code 1 when a thumbnail differs, or can not be compared (not rendered here, no answer from YouTube)."""
import json, pathlib, sys, time, urllib.request
from concurrent.futures import ThreadPoolExecutor
import cv2, numpy as np
ROOT = pathlib.Path(__file__).resolve().parent.parent
LIMIT = 6   # mean pixel difference; our own picture after YouTube's compression gives about 1, another one far more


def small(data):
    img = cv2.imdecode(np.frombuffer(data, np.uint8), 1)
    return cv2.resize(img, (320, 180), interpolation=cv2.INTER_AREA).astype(float)


def check(lesson):
    png = ROOT / "out/final" / f"{lesson['id']}_{lesson['series']}.png"
    if not png.exists():
        return "not rendered here: tools/series.py --out out/final " + lesson["id"]
    url = f"https://i.ytimg.com/vi/{lesson['id']}/maxresdefault.jpg?t={time.time_ns()}"
    try:
        live = urllib.request.urlopen(url, timeout=20).read()
    except OSError as e:
        return f"no thumbnail from YouTube ({e})"
    d = float(np.abs(small(live) - small(png.read_bytes())).mean())
    return None if d <= LIMIT else f"different picture on YouTube (difference {d:.1f})"


if __name__ == "__main__":
    lessons = json.loads((ROOT / "configs/lessons.json").read_text(encoding="utf8"))["lessons"]
    ids = sys.argv[1:]
    unknown = set(ids) - {l["id"] for l in lessons}
    if unknown:
        sys.exit("not in configs/lessons.json: " + " ".join(sorted(unknown)))
    lessons = [l for l in lessons if not ids or l["id"] in ids]
    with ThreadPoolExecutor(8) as ex:
        res = list(ex.map(check, lessons))
    bad = [(l["id"], r) for l, r in zip(lessons, res) if r]
    print(f"{len(lessons) - len(bad)}/{len(lessons)} match")
    for i, r in bad:
        print(f"  {i}: {r}")
    sys.exit(1 if bad else 0)
