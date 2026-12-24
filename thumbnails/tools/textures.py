"""Procedural textures for the series looks (no stock files needed). Written to assets/textures/.

usage: python tools/textures.py
paper_torn.png   crumpled white paper, torn on the right edge, with a dark torn strip at the bottom
grunge.png       alpha mask with worn-ink specks, for distressed type
halftone.png     black dots that shrink to nothing toward the centre (coloured in CSS through a mask)
branch.png       soft shadow of an olive branch
parchment.jpg    warm uneven parchment
dust.png         out-of-focus light specks
"""
import pathlib

import cv2
import numpy as np

OUT = pathlib.Path(__file__).resolve().parent.parent / "assets" / "textures"
W, H = 1280, 720


def noise(w, h, cell, rng, octaves=4, gain=0.5):
    out, amp, tot = np.zeros((h, w), np.float32), 1.0, 0.0
    for _ in range(octaves):
        gw, gh = max(2, int(w / cell) + 2), max(2, int(h / cell) + 2)
        g = rng.random((gh, gw)).astype(np.float32)
        out += amp * cv2.resize(g, (w, h), interpolation=cv2.INTER_CUBIC)
        tot += amp
        amp *= gain
        cell = max(1.5, cell / 2)
    return out / tot


def crumple(w, h, rng, folds=90):
    """Height field made of many local folds; lighting it gives flat facets and sharp creases."""
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    wx = (noise(w, h, 160, rng, 3) - .5) * 90
    wy = (noise(w, h, 160, rng, 3) - .5) * 90
    x, y = xx + wx, yy + wy
    z = np.zeros((h, w), np.float32)
    for _ in range(folds):
        a = rng.uniform(0, np.pi)
        cx, cy = rng.uniform(0, w), rng.uniform(0, h)
        r = rng.uniform(90, 330)
        d = (x - cx) * np.cos(a) + (y - cy) * np.sin(a)
        win = np.exp(-((x - cx) ** 2 + (y - cy) ** 2) / (2 * r * r))
        z += rng.choice([-1, 1]) * np.abs(d) * win * rng.uniform(.10, .30)
    gx, gy = cv2.Sobel(z, cv2.CV_32F, 1, 0, ksize=3) / 8, cv2.Sobel(z, cv2.CV_32F, 0, 1, ksize=3) / 8
    light = -(gx * .75 + gy * .66)
    light = np.clip(light / (np.abs(light).std() * 4 + 1e-6), -1, 1)
    return cv2.GaussianBlur(light, (0, 0), .8)


def edge(n, rng, rough):
    """1-D torn outline: big wander plus small jagged teeth."""
    e = np.zeros(n, np.float32)
    for cell, amp in ((260, 26), (90, 13), (30, 7), (9, 4), (3, 2.2)):
        pts = rng.uniform(-1, 1, int(n / cell) + 3).astype(np.float32)
        e += amp * cv2.resize(pts[None], (n, 1), interpolation=cv2.INTER_LINEAR)[0]
    return e * rough


def paper_torn():
    rng = np.random.default_rng(11)
    c = crumple(W, H, rng)
    fibre = (noise(W, H, 5, rng, 2) - .5) * 10
    paper = 238 + c * 26 + fibre + (noise(W, H, 400, rng, 2) - .5) * 14
    paper = np.dstack([paper - 7, paper - 2, paper])                       # a touch of warmth (BGR)
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)

    lean = np.linspace(46, -46, H)                                         # the tear leans, wider at the top
    ink = 640 + lean + edge(H, rng, 1.0)                                   # printed face ends here
    rim = ink + 9 + np.abs(edge(H, rng, .55))                              # raw white fibres stick out past it
    d_ink, d_rim = ink[:, None] - xx, rim[:, None] - xx
    alpha = np.clip(d_rim, 0, 1)
    face = np.clip(d_ink, 0, 1)[..., None]
    raw = 250 + (noise(W, H, 4, rng, 2) - .5) * 22
    img = paper * face + np.dstack([raw - 3, raw - 1, raw]) * (1 - face)
    img -= (np.exp(-np.clip(d_ink, 0, None) / 5) * 26 * face[..., 0])[..., None]   # thin fold shade at the tear

    # dark torn strip along the bottom, over the paper
    top = 610 + np.linspace(10, -12, W) + edge(W, rng, .55)
    dark = 30 + crumple(W, H, rng, 120) * 20 + (noise(W, H, 4, rng, 2) - .5) * 16
    band = np.clip(yy - top[None], 0, 1)[..., None]
    lip = np.clip(yy - (top - 5 - np.abs(edge(W, rng, .3)))[None], 0, 1)[..., None]
    img = img * (1 - lip) + np.dstack([raw * .97] * 3) * lip
    img = img * (1 - band) + np.dstack([dark] * 3) * band

    rgba = np.dstack([np.clip(img, 0, 255), alpha * 255]).astype(np.uint8)
    cv2.imwrite(str(OUT / "paper_torn.png"), rgba)


def grunge():
    rng = np.random.default_rng(5)
    fine, mid, big = noise(W, H, 5, rng, 3), noise(W, H, 22, rng, 3), noise(W, H, 190, rng, 2)
    v = fine * .55 + mid * .45
    t = .355 + (big - .5) * .16                                            # patches wear more than others
    a = np.clip((v - t) / .02, 0, 1)
    rgba = np.zeros((H, W, 4), np.uint8)
    rgba[..., 3] = (a * 255).astype(np.uint8)
    cv2.imwrite(str(OUT / "grunge.png"), rgba)


def halftone():
    s, step, ang = 3, 15, np.deg2rad(32)
    yy, xx = np.mgrid[0:H * s, 0:W * s].astype(np.float32) / s
    u = (xx * np.cos(ang) + yy * np.sin(ang)) / step
    v = (-xx * np.sin(ang) + yy * np.cos(ang)) / step
    d = np.hypot(u - np.round(u), v - np.round(v))
    corner = np.clip(1 - np.hypot((W - xx) / 560, (H - yy) / 430), 0, 1)   # dense in the bottom-right corner
    a = np.clip((corner * .92 - d) * step * .9, 0, 1) * (corner > .04)
    a = cv2.resize(a, (W, H), interpolation=cv2.INTER_AREA)
    rgba = np.zeros((H, W, 4), np.uint8)
    rgba[..., 3] = (a * 255).astype(np.uint8)
    cv2.imwrite(str(OUT / "halftone.png"), rgba)


def branch():
    rng = np.random.default_rng(3)
    m = np.zeros((H, W), np.uint8)

    def twig(x, y, a, n, size):
        for i in range(n):
            x2, y2 = x + np.cos(a) * size * .62, y + np.sin(a) * size * .62
            cv2.line(m, (int(x), int(y)), (int(x2), int(y2)), 255, max(2, int(size / 14)), cv2.LINE_AA)
            for side in (-1, 1):
                la = a + side * rng.uniform(.5, .85)
                ln = size * rng.uniform(.85, 1.15)
                c = (int(x2 + np.cos(la) * ln / 2), int(y2 + np.sin(la) * ln / 2))
                cv2.ellipse(m, c, (int(ln / 2), int(ln / 9)), np.rad2deg(la), 0, 360, 255, -1, cv2.LINE_AA)
            x, y, a, size = x2, y2, a + rng.uniform(-.06, .12), size * .955

    twig(-40, 560, -.55, 11, 118)
    twig(-60, 760, -.30, 9, 104)
    soft = cv2.GaussianBlur(m, (0, 0), 7).astype(np.float32)
    far = cv2.GaussianBlur(m, (0, 0), 20).astype(np.float32)
    ramp = np.clip(np.linspace(-.1, 1.2, W), 0, 1)[None]                   # shadow gets softer further away
    a = soft * (1 - ramp) + far * ramp
    rgba = np.zeros((H, W, 4), np.uint8)
    rgba[..., :3] = (22, 40, 62)
    rgba[..., 3] = np.clip(a, 0, 255).astype(np.uint8)
    cv2.imwrite(str(OUT / "branch.png"), rgba)


def parchment():
    rng = np.random.default_rng(8)
    n = (noise(W, H, 330, rng, 4) - .5) * 44 + (noise(W, H, 4, rng, 2) - .5) * 13
    base = np.array([186, 218, 236], np.float32)                           # BGR
    img = base + n[..., None] * np.array([1.25, 1.0, .8], np.float32)
    cv2.imwrite(str(OUT / "parchment.jpg"), np.clip(img, 0, 255).astype(np.uint8), [cv2.IMWRITE_JPEG_QUALITY, 95])


def dust():
    rng = np.random.default_rng(21)
    a = np.zeros((H, W), np.float32)
    for _ in range(170):
        r = float(rng.choice([1.2, 1.8, 2.6, 5, 9], p=[.4, .28, .18, .1, .04]))
        layer = np.zeros((H, W), np.float32)
        cv2.circle(layer, (int(rng.uniform(0, W)), int(rng.uniform(0, H))), int(np.ceil(r)), 1, -1, cv2.LINE_AA)
        a += cv2.GaussianBlur(layer, (0, 0), max(.7, r / 3)) * rng.uniform(.25, .9) * (1 if r < 4 else .35)
    rgba = np.full((H, W, 4), 255, np.uint8)
    rgba[..., :3] = (170, 222, 255)
    rgba[..., 3] = (np.clip(a, 0, 1) * 255).astype(np.uint8)
    cv2.imwrite(str(OUT / "dust.png"), rgba)


def logos():
    """Both logos without their dotted discs: only the coloured marks, trimmed, for a clean lockup."""
    src = OUT.parent / "logos"
    for name, y0, y1 in (("logo_beit_midrash", .30, .62), ("logo_tzava_leshem_shamayim", .14, .84)):
        im = cv2.imread(str(src / f"{name}.png"), cv2.IMREAD_UNCHANGED).astype(np.float32)
        h = im.shape[0]
        im = im[int(h * y0):int(h * y1)]
        sat = im[..., :3].max(2) - im[..., :3].min(2)
        keep = np.clip((sat - 28) / 40, 0, 1)
        im[..., 3] *= keep
        ys, xs = np.nonzero(im[..., 3] > 60)
        im = im[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
        cv2.imwrite(str(src / f"{name}_mark.png"), im.astype(np.uint8))


if __name__ == "__main__":
    OUT.mkdir(parents=True, exist_ok=True)
    for f in (paper_torn, grunge, halftone, branch, parchment, dust, logos):
        f()
        print("ok", f.__name__, flush=True)
