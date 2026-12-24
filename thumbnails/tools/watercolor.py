"""Watercolour ground, ink texture, brush banner and the Rav Carlebach portrait for the Carlebach series.
usage: python tools/watercolor.py [palette ...]   -> assets/textures/wc_<palette>_{ground,ink,banner,portrait}.png
Only needed for a new palette; it reads the portrait from assets/reference/carlebach_poster.jpg, a photographer's
poster that is deliberately not in this repository. A lesson picks one with "palette" in configs/lessons.json (default: river)."""
import pathlib
import sys
from functools import lru_cache

import cv2
import numpy as np

ROOT = pathlib.Path(__file__).resolve().parent.parent
T = ROOT / "assets" / "textures"
W, H = 1280, 720
hexc = lambda h: np.array([int(h[i:i + 2], 16) for i in (1, 3, 5)], np.float32) / 255
ss = lambda x, a, b: (lambda t: t * t * (3 - 2 * t))(np.clip((x - a) / (b - a), 0, 1))


# wash = colours of the 12 washes in ground(): 3 pale ones behind the words, then the rich ones behind the rabbi.
# warm and cool washes meet on bare paper as much as possible, so the glazes stay clean
PALETTES = {
    "river":  dict(wash=["#fbe3c0", "#f4b9a0", "#a9dcd8", "#4fb3bd", "#2f7fb5", "#8fd0c4", "#4a62b0", "#f6c25a", "#f08a6a", "#e8637a", "#8a4fa3", "#f9cf7a"],
                   ink=["#0f4f63", "#1d3f7d", "#7a2a5e"], band="#c2482f", face=["#17506b", "#a8452f", "#f0cfae"], dots=["#d9694f", "#1f6f8f"]),
    "sunset": dict(wash=["#fdeccb", "#bfe0da", "#fbd9a0", "#f0935a", "#c9404a", "#f9c768", "#8c2f4f", "#f7d27a", "#5fb3b0", "#e2684a", "#5a2a50", "#8fcfc6"],
                   ink=["#7a1f2e", "#a83a22", "#4a1b45"], band="#17696f", face=["#7d2434", "#c06a24", "#f3d3a4"], dots=["#1f7f84", "#a8323c"]),
    "grove":  dict(wash=["#f6edc4", "#f8d79a", "#cfe3b4", "#6fae6a", "#1f7a63", "#b9cf6c", "#1d5a66", "#f3c84e", "#f0a24e", "#8cbf5e", "#2f6f8f", "#e4dd8a"],
                   ink=["#164a3c", "#1c5f4a", "#174e66"], band="#b8571b", face=["#1b5a47", "#a2621c", "#ecdcae"], dots=["#c97a24", "#1f6f58"]),
    "sky":    dict(wash=["#e3f0f6", "#fbd3cf", "#bfe3f3", "#4c94d8", "#27479f", "#7cc8ea", "#1d2f72", "#8fdcd8", "#f58f8c", "#f06f86", "#3a3f94", "#fbd08c"],
                   ink=["#182c66", "#1c4a92", "#8a2350"], band="#c22f55", face=["#1f3a7a", "#b8405a", "#d5dfee"], dots=["#e8697c", "#2a5fb0"]),
}


def fbm(rng, w, h, base=220, octaves=6, gain=.55):
    out = np.zeros((h, w), np.float32)
    amp = 1.0
    for o in range(octaves):
        s = max(1.5, base / 2 ** o)
        n = rng.normal(size=(int(h / s) + 4, int(w / s) + 4)).astype(np.float32)
        out += amp * cv2.resize(n, (w, h), interpolation=cv2.INTER_CUBIC)
        amp *= gain
    return out / out.std()


def wash(rng, w, h, cx, cy, rx, ry, rough=.30, soft=.10, edge=.35):
    """one translucent wash: pigment density 0..1 with a wet, uneven body and a darker dried edge"""
    y, x = np.mgrid[0:h, 0:w].astype(np.float32)
    x += 26 * fbm(rng, w, h, 160, 4)
    y += 26 * fbm(rng, w, h, 160, 4)
    f = 1 - np.sqrt(((x - cx) / rx) ** 2 + ((y - cy) / ry) ** 2) + rough * fbm(rng, w, h, 130, 7, .6) * .55
    body = ss(f, 0, soft)
    rim = np.exp(-((f - soft * .55) / (soft * .5)) ** 2)
    flow = np.clip(.62 + .22 * fbm(rng, w, h, 240, 5), .15, 1.1)       # blooms and granulation
    return np.clip(body * flow + rim * edge * body, 0, 1.15)


def lay(img, dens, color, k):
    """glaze (multiply) a pigment over the paper"""
    return img * (1 - (1 - color) * (dens * k)[..., None])


def grain(rng, w=W, h=H):
    n = cv2.GaussianBlur(rng.normal(size=(h, w)).astype(np.float32), (0, 0), 1.3)
    n = n / n.std() + .8 * fbm(rng, w, h, 9, 2)
    gx = cv2.Sobel(n, cv2.CV_32F, 1, 1, ksize=3)
    return gx / gx.std()


def ground(pal, seed=7):
    rng = np.random.default_rng(seed)
    img = np.ones((H, W, 3), np.float32) * hexc("#f8f3ec")
    G = [  # cx, cy, rx, ry, strength
        (250, 330, 470, 330, .55), (90, 640, 330, 170, .55), (60, 90, 250, 170, .60),
        (980, 250, 400, 320, .85), (1160, 130, 270, 230, .72), (850, 110, 250, 170, .60),
        (1210, 420, 210, 200, .55), (720, 470, 210, 200, .72), (600, 640, 250, 130, .62),
        (1010, 640, 330, 170, .60), (1230, 650, 170, 150, .55), (560, 60, 210, 110, .50),
    ]
    P = [(*g[:4], c, g[4]) for g, c in zip(G, pal["wash"])]
    for cx, cy, rx, ry, c, k in P:
        img = lay(img, wash(rng, W, H, cx, cy, rx, ry), hexc(c), k)
    # a few fine splatters
    sp = np.zeros((H, W), np.float32)
    for _ in range(70):
        x, y = rng.uniform(0, W), rng.uniform(0, H)
        cv2.circle(sp, (int(x * 8), int(y * 8)), int(8 * rng.exponential(1.7) + 5), float(rng.uniform(.3, .9)), -1, cv2.LINE_AA, 3)
    hue = ss(np.mgrid[0:H, 0:W][1].astype(np.float32) + 160 * fbm(rng, W, H, 300, 2), 420, 760)[..., None]
    img = img * (1 - (1 - (hexc(pal["dots"][0]) * (1 - hue) + hexc(pal["dots"][1]) * hue)) * (sp * .6)[..., None])
    img = img * (1 + .020 * grain(rng)[..., None])
    return np.clip(img, 0, 1)


def ink(pal, seed=3):
    """deep pigment for the headline: three deep hues with uneven density"""
    rng = np.random.default_rng(seed)
    a, b = fbm(rng, W, H, 300, 3, .4), fbm(rng, W, H, 260, 3, .4)
    m1, m2 = ss(a, -.7, .9)[..., None], ss(b, .3, 1.6)[..., None]
    c = hexc(pal["ink"][0]) * (1 - m1) + hexc(pal["ink"][1]) * m1
    c = c * (1 - m2) + hexc(pal["ink"][2]) * m2
    return np.clip(c * (1 + .07 * fbm(rng, W, H, 60, 5)[..., None]) * (1 + .03 * grain(rng)[..., None]), 0, 1)


def banner(pal, w=640, h=110, seed=12):
    """a dry brush stroke, like the band on the book covers"""
    rng = np.random.default_rng(seed)
    y, x = np.mgrid[0:h, 0:w].astype(np.float32)
    e = lambda s, k: k * cv2.resize(rng.normal(size=(1, int(w / s))).astype(np.float32), (w, 1), interpolation=cv2.INTER_CUBIC)
    top, bot = 11 + e(40, 2.2) + e(7, 1.4), h - 11 + e(40, 2.2) + e(7, 1.4)
    rowl = cv2.resize(rng.normal(size=(h // 4, 1)).astype(np.float32), (1, h), interpolation=cv2.INTER_CUBIC)
    left, right = 15 + 4.5 * rowl, w - 15 + 5 * rowl[::-1]
    a = ss(np.minimum(np.minimum(y - top, bot - y), np.minimum(x - left, right - x)), -.8, 1.2)
    streak = cv2.GaussianBlur(rng.normal(size=(h, w)).astype(np.float32), (0, 0), sigmaX=70, sigmaY=2.0)
    streak /= streak.std()
    ends = np.clip(1 - np.minimum(x - 16, w - 16 - x) / 70, 0, 1)
    a *= 1 - ss(streak + ends * 1.5, 2.4, 3.6) * .6
    c = hexc(pal["band"]) * (1 + .06 * streak[..., None] + .07 * fbm(rng, w, h, 90, 5)[..., None])
    return np.dstack([np.clip(c, 0, 1), np.clip(a, 0, 1)])


@lru_cache
def pigment():
    """where the paint of the portrait sits: density, soft body, warm/cool mix"""
    src = cv2.imread(str(ROOT / "assets/reference/carlebach_poster.jpg"))[170:930, 60:760]
    from PIL import Image
    from rembg import new_session, remove
    m = np.array(remove(Image.fromarray(src[..., ::-1]), session=new_session("u2net_human_seg"), only_mask=True)).astype(np.float32) / 255
    h, w = src.shape[:2]
    rng = np.random.default_rng(5)
    paint = cv2.edgePreservingFilter(src, flags=1, sigma_s=22, sigma_r=.28)
    g = cv2.cvtColor(paint, cv2.COLOR_BGR2GRAY).astype(np.float32) / 255
    loc = cv2.GaussianBlur(g, (0, 0), 60)
    g = np.clip(.5 + (g - loc) * 1.55 + (loc - loc.mean()) * .35, 0, 1)      # even out the coloured poster light
    det = cv2.cvtColor(src, cv2.COLOR_BGR2GRAY).astype(np.float32) / 255
    g = np.clip(g + .9 * (det - cv2.GaussianBlur(det, (0, 0), 4)), 0, 1)
    # head and collar only; hair edge soft, everything below melts away
    keep = wash(rng, w, h, 385, 250, 330, 330, rough=.34, soft=.42, edge=0)
    keep = np.clip(keep * 1.5, 0, 1) * cv2.GaussianBlur(m, (0, 0), 2.5)
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    keep *= 1 - ss(yy, 330, 372) * (1 - ss(xx, 212, 262))                  # the poster's own caption on his shoulder
    y = np.mgrid[0:h, 0:w][0].astype(np.float32) + 22 * fbm(rng, w, h, 120, 5)
    keep *= 1 - ss(y, 430, 600)
    dens = (1 - ss(g, .16, .96)) * keep * 1.08
    dens *= np.clip(.95 + .13 * fbm(rng, w, h, 110, 6), .6, 1.15)
    t = ss(fbm(rng, w, h, 260, 4), -.9, 1.1)[..., None]
    return np.clip(dens, 0, 1)[..., None], np.clip(cv2.GaussianBlur(keep, (0, 0), 4) * .22, 0, 1)[..., None], t


def portrait(pal):
    """repaint him as a two-pigment watercolour that dissolves into the paper (white = paper, used with multiply)"""
    dens, halo, t = pigment()                                # halo: a faint body colour so the face holds together
    a, b, skin = map(hexc, pal["face"])
    return np.clip((1 - (1 - (a * (1 - t) + b * t)) * dens) * (1 - (1 - skin) * halo), 0, 1)


def save(name, rgb, **k):
    a = (rgb * 255).astype(np.uint8)
    a = a[..., ::-1] if a.shape[2] == 3 else a[..., [2, 1, 0, 3]]
    cv2.imwrite(str(T / name), a)


if __name__ == "__main__":
    for name in sys.argv[1:] or PALETTES:
        for part in (ground, ink, banner, portrait):
            save(f"wc_{name}_{part.__name__}.png", part(PALETTES[name]))
