"""Face check: for every lesson, the face in each still YouTube offers (default, alt1-3), side by side.
usage: python tools/faces.py [ids...]   -> out/faces_<n>.jpg   (yellow frame = the still in use)
Pick stills with open eyes and a good expression; set it as "frame" in configs/lessons.json."""
import json, pathlib, sys
from concurrent.futures import ThreadPoolExecutor
import cv2, numpy as np
from PIL import Image
from rembg import remove
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import cut, series  # noqa: E402
ROOT = pathlib.Path(__file__).resolve().parent.parent
FR = ROOT / "assets/frames"
S = 250


def face(path):
    img = cv2.imread(str(path))
    if img is None:
        return None
    h, w = img.shape[:2]
    if abs(w / h - 16 / 9) > .05:
        nh = w * 9 // 16; t = (h - nh) // 2; img = img[t:t + nh]
    img = cv2.resize(img, (1280, 720), interpolation=cv2.INTER_CUBIC)
    small = Image.fromarray(cv2.cvtColor(cv2.resize(img, (640, 360)), cv2.COLOR_BGR2RGB))
    m = cv2.resize(np.array(remove(small, session=cut.seg_session(), only_mask=True)), (1280, 720))
    n, lab, st, ce = cv2.connectedComponentsWithStats((m > 110).astype(np.uint8))
    if n < 2:
        return cv2.resize(img[60:500, 380:820], (S, S))
    i = max(range(1, n), key=lambda i: st[i, 4] * (1.2 - abs(ce[i][0] - 640) / 640))
    g = series.geometry(np.where(lab == i, 255, 0).astype(np.uint8))
    e = int(np.clip((g["cut"] - g["top"]) * .43, 150, 300)); x, y = int(np.clip(g["hx"] - e / 2, 0, 1280 - e)), g["top"]
    return cv2.resize(img[y:y + e, x:x + e], (S, S), interpolation=cv2.INTER_CUBIC)


def row(l):
    v = l["id"]; use = l.get("frame", f"{v}_maxres.jpg"); r = []
    for k in ("maxres", "alt1", "alt2", "alt3"):
        f = face(FR / f"{v}_{k}.jpg")
        f = np.zeros((S, S, 3), np.uint8) if f is None else f
        if use == f"{v}_{k}.jpg":
            cv2.rectangle(f, (2, 2), (S - 3, S - 3), (0, 255, 255), 5)
        r.append(f)
    r = np.hstack(r); cv2.putText(r, v, (8, S - 10), 0, .6, (0, 0, 0), 4); cv2.putText(r, v, (8, S - 10), 0, .6, (0, 255, 255), 1)
    return r


L = json.load(open(ROOT / "configs/lessons.json", encoding="utf8"))["lessons"]
L = [l for l in L if len(sys.argv) < 2 or l["id"] in sys.argv[1:]]
cut.seg_session()
(ROOT / "out").mkdir(exist_ok=True)
with ThreadPoolExecutor(3) as p:
    R = list(p.map(row, L))
for n in range(0, len(R), 14):
    b = R[n:n + 14]
    if len(b) % 2: b.append(np.zeros_like(b[0]))
    cv2.imwrite(str(ROOT / f"out/faces_{n // 14}.jpg"), np.vstack([np.hstack([b[k], np.full((S, 14, 3), 255, np.uint8), b[k + 1]]) for k in range(0, len(b), 2)]), [1, 90])
