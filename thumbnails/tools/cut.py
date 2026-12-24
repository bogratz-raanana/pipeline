"""Cut the rabbi out of a lesson's still.

usage: python tools/cut.py [video_id ...]        (no ids = every lesson in configs/lessons.json)
       tools/series.py does this by itself for any lesson whose cut is missing or whose "frame" changed.

The still (lesson "frame", default <id>_maxres.jpg in assets/frames) is brought to 1280x720 and the
speaker is separated with a human-segmentation model (rembg u2net_human_seg, about 170 MB, downloaded
once per computer). Writes assets/frames/<id>_norm.jpg, _mask.png, _cutout.png and _cut.txt (its still).
"""
import json
import pathlib
import sys

import cv2
import numpy as np

ROOT = pathlib.Path(__file__).resolve().parent.parent
FRAMES = ROOT / "assets" / "frames"

_session = None


def seg_session():
    global _session
    if _session is None:
        from rembg import new_session
        _session = new_session("u2net_human_seg")
    return _session


def normalise(vid, src_name):
    src = FRAMES / src_name
    img = cv2.imread(str(src))
    h, w = img.shape[:2]
    if abs(w / h - 16 / 9) > 0.05:            # 4:3 sddefault with letterbox bars
        nh = w * 9 // 16
        t = (h - nh) // 2
        img = img[t:t + nh]
    img = cv2.resize(img, (1280, 720), interpolation=cv2.INTER_CUBIC)
    out = FRAMES / f"{vid}_norm.jpg"
    cv2.imwrite(str(out), img, [cv2.IMWRITE_JPEG_QUALITY, 96])
    return out, img


def cutout(vid, img):
    from rembg import remove
    from PIL import Image
    pil = Image.fromarray(cv2.cvtColor(img, cv2.COLOR_BGR2RGB))
    mask = np.array(remove(pil, session=seg_session(), only_mask=True))
    fg = (mask > 110).astype(np.uint8) * 255
    # the speaker = the biggest blob whose centre is near the middle of the frame
    n, labels, stats, cents = cv2.connectedComponentsWithStats(fg)
    best, best_score = 0, -1
    for i in range(1, n):
        area = stats[i, cv2.CC_STAT_AREA]
        dist = abs(cents[i][0] - 640) / 640
        score = area * (1.2 - dist)
        if area > 4000 and score > best_score:
            best, best_score = i, score
    fg = np.where(labels == best, 255, 0).astype(np.uint8)
    contours, _ = cv2.findContours(fg, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    fg = cv2.drawContours(np.zeros_like(fg), contours, -1, 255, cv2.FILLED)
    # soft edge from the model's own alpha, inside the chosen blob
    alpha = np.where(fg > 0, np.maximum(mask, 0), 0).astype(np.uint8)
    alpha = cv2.GaussianBlur(alpha, (3, 3), 0)

    ys, xs = np.nonzero(fg)
    top, bottom = int(ys.min()), int(ys.max())
    # cut line: lowest row that is still a solid band of body (ignores single hands dangling lower)
    widths = (fg > 0).sum(axis=1)
    solid = np.nonzero(widths > widths.max() * 0.45)[0]
    cut = int(min(bottom, solid.max() if len(solid) else bottom))
    alpha[cut + 1:, :] = 0
    # head = highest mask point near the torso's axis; raised hands sit off to the sides
    mid = (top + cut) // 2
    torso_x = float(np.median(np.nonzero(fg[mid:cut + 1])[1]))
    band = fg[:, int(max(0, torso_x - 110)):int(min(1280, torso_x + 110))]
    band_rows = np.nonzero(band.any(axis=1))[0]
    head_top = int(band_rows.min()) if len(band_rows) else top
    head_rows = band[head_top:head_top + max(12, (cut - head_top) // 7)]
    hx = float(np.nonzero(head_rows)[1].mean() + max(0, torso_x - 110))
    top = head_top
    cv2.imwrite(str(FRAMES / f"{vid}_mask.png"), fg)
    body = fg[:cut + 1]
    bx0 = int(np.nonzero(body.any(axis=0))[0].min())
    bx1 = int(np.nonzero(body.any(axis=0))[0].max())

    rgba = cv2.cvtColor(img, cv2.COLOR_BGR2BGRA)
    rgba[:, :, 3] = alpha
    out = FRAMES / f"{vid}_cutout.png"
    cv2.imwrite(str(out), rgba)
    return out, dict(top=top, cut=cut, hx=hx, bx0=bx0, bx1=bx1)


def frame_of(lesson):
    return lesson.get("frame", f"{lesson['id']}_maxres.jpg")


def ready(lesson):
    """is there a cut, made from the still the lesson names now?"""
    vid, note = lesson["id"], FRAMES / f"{lesson['id']}_cut.txt"
    return (all((FRAMES / f"{vid}_{k}").exists() for k in ("norm.jpg", "mask.png", "cutout.png"))
            and note.exists() and note.read_text(encoding="utf-8").strip() == frame_of(lesson))


def make(lesson):
    vid, name = lesson["id"], frame_of(lesson)
    if not (FRAMES / name).exists():
        raise FileNotFoundError(f"assets/frames/{name} is missing (tools/stills.py brings stills)")
    cutout(vid, normalise(vid, name)[1])
    (FRAMES / f"{vid}_cut.txt").write_text(name, encoding="utf-8")


def main():
    data = json.loads((ROOT / "configs" / "lessons.json").read_text(encoding="utf-8"))
    for lesson in data["lessons"]:
        if sys.argv[1:] and lesson["id"] not in sys.argv[1:]:
            continue
        make(lesson)
        print("cut", lesson["id"], flush=True)


if __name__ == "__main__":
    main()
