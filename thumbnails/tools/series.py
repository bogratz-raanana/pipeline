"""Series looks, second generation: every series has its own visual language (templates/series/<series>.html).

usage: python tools/series.py [--out DIR] <video_id ...>      (no ids = every lesson)

For each lesson two full-canvas layers are prepared from the original frame:
  bg.jpg       the real room, burned-in logos patched, speaker erased, blurred a little for depth, graded
  speaker.png  the rabbi, same warp, graded + rim light; the template always draws him on top
A lesson without a cut (or whose "frame" changed) is cut out first (tools/cut.py).
"""
import json
import pathlib
import re
import string
import sys
from concurrent.futures import ThreadPoolExecutor

import cv2
import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import cut as cutter  # noqa: E402
import render  # noqa: E402

ROOT = render.ROOT
FRAMES = ROOT / "assets" / "frames"
LAYERS = ROOT / "out" / "layers"
W, H = 1280, 720

# where the rabbi stands per look: head centre x, head top y, room blur
LOOK = {
    "orot":      dict(head_x=640, head_top=112, blur=2.2),
    "likutey":   dict(head_x=890, head_top=62, blur=4.0, column=590, max_x=965),
    "carlebach": dict(head_x=915, head_top=58, blur=1.2, column=590, max_x=985),
    "olat":      dict(head_x=900, head_top=66, blur=2.4, column=580, max_x=975),
    "toameyha":  dict(head_x=900, head_top=48, blur=7.0, column=600, max_x=960),
    "maharal":   dict(head_x=930, head_top=60, blur=2.0, column=600, max_x=1000),
}


def load_cut(lesson):
    """the cutout with the lesson's hand corrections (frame px): add = polygons the model missed, drop = wall it kept"""
    cut = cv2.imread(str(FRAMES / f"{lesson['id']}_cutout.png"), cv2.IMREAD_UNCHANGED)
    a = cut[:, :, 3].copy()
    for key, v in (("drop", 0), ("add", 255)):
        for poly in lesson.get(key, []):
            cv2.fillPoly(a, [np.array(poly, np.int32)], v)
    cut[:, :, 3] = a
    for x0, y0, x1, y1 in lesson.get("clear", []):              # bits of wall the model kept: drop the bright ones
        box = cut[y0:y1, x0:x1]
        box[..., 3][box[..., :3].min(-1) > 105] = 0
    if lesson.get("waist"):                                     # a standing speaker: stop at the waist so he fills the frame
        cut[lesson["waist"]:, :, 3] = 0
    return cut


def geometry(a):
    fg = a > 128
    ys = np.nonzero(fg.any(axis=1))[0]
    top, cut = int(ys.min()), int(ys.max())
    mid = (top + cut) // 2
    tx = float(np.median(np.nonzero(fg[mid:cut + 1])[1]))
    lo, hi = int(max(0, tx - 110)), int(min(W, tx + 110))
    head_top = int(np.nonzero(fg[:, lo:hi].any(axis=1))[0].min())
    rows = fg[head_top:head_top + max(12, (cut - head_top) // 7), lo:hi]
    return dict(top=head_top, cut=cut, hx=float(np.nonzero(rows)[1].mean() + lo))


def patch_logos(img):
    """cover the burned-in logos with the mirrored neighbouring shelf / wall"""
    out = img.astype(np.float32)
    for (x0, y0, x1, y1), src0 in (((0, 0, 136, 136), 136), ((1050, 0, 1280, 126), 820)):
        donor = img[y0:y1, src0:src0 + (x1 - x0)][:, ::-1].astype(np.float32)
        m = np.zeros((H, W), np.float32)
        m[y0:y1, x0:x1] = 1
        m = cv2.GaussianBlur(cv2.erode(m, np.ones((9, 9)), borderValue=1), (0, 0), 3)[y0:y1, x0:x1, None]
        out[y0:y1, x0:x1] = donor * m + out[y0:y1, x0:x1] * (1 - m)
    return out.astype(np.uint8)


def erase_speaker(img, mask, grow):
    m = cv2.dilate(mask, np.ones((grow, grow), np.uint8))
    small = cv2.resize(img, (320, 180), interpolation=cv2.INTER_AREA)
    fill = cv2.inpaint(small, cv2.resize(m, (320, 180), interpolation=cv2.INTER_NEAREST), 9, cv2.INPAINT_TELEA)
    fill = cv2.GaussianBlur(cv2.resize(fill, (W, H), interpolation=cv2.INTER_CUBIC), (0, 0), 6)
    a = cv2.GaussianBlur(m, (0, 0), 6 if grow > 20 else 2).astype(np.float32)[..., None] / 255
    return (fill * a + img * (1 - a)).astype(np.uint8)


# ---- grading (float RGB 0..1) ----
def luma(x):
    return (x * [.299, .587, .114]).sum(-1, keepdims=True)


def sat(x, s):
    g = luma(x)
    return g + (x - g) * s


def contrast(x, c, pivot=.45):
    return (x - pivot) * c + pivot


def split_tone(x, shadow, light, amt):
    g = np.clip(luma(x), 0, 1)
    tint = np.array(shadow) * (1 - g) + np.array(light) * g
    return x * (1 - amt) + (tint * (0.35 + 1.3 * g)) * amt


def grade(x, style, who):
    if style == "orot":
        if who == "bg":
            return split_tone(contrast(sat(x, .95), 1.08) * .92, (.07, .17, .34), (1.0, .86, .64), .26)
        return contrast(sat(x, 1.08), 1.10) * 1.04
    if style == "carlebach":
        return x if who == "bg" else contrast(sat(x, 1.22), 1.12) * np.array([1.07, 1.03, .98])
    if style == "likutey":
        return x                                            # templates/thumb.html grades him itself
    if style == "olat":
        if who == "bg":
            return split_tone(contrast(sat(x, .85), 1.1) * .62, (.03, .13, .14), (.70, .80, .72), .52)
        return contrast(sat(x, 1.12), 1.12) * 1.03
    if style == "maharal":                                  # his room is not shown: the tomb is behind him
        return x if who == "bg" else contrast(sat(x, 1.08), 1.12) * np.array([1.0, 1.02, 1.05])
    if style == "toameyha":
        if who == "bg":
            return split_tone(contrast(x, 1.05) * .74, (.01, .24, .31), (.98, .74, .48), .66)
        return contrast(sat(x, 1.1), 1.16) * 1.04
    return x


RIM = {  # side light on the rabbi's edge: colour from the left, colour from the right, strength
    "orot": ((1.0, .80, .50), (.55, .75, 1.0), .30),
    "olat": ((1.0, .82, .48), (.45, .90, .88), .22),
    "maharal": ((.35, .68, 1.0), (.45, .78, 1.0), .42),
    "toameyha": ((.45, .85, .95), (1.0, .80, .55), .30),
}


def rim_light(rgb, a, style):
    if style not in RIM:
        return rgb
    cl, cr, k = RIM[style]
    soft = cv2.GaussianBlur(a, (0, 0), 7)
    sh = lambda d: cv2.warpAffine(soft, np.float32([[1, 0, d], [0, 1, 5]]), (W, H), borderMode=cv2.BORDER_REPLICATE)
    left = np.clip(a - sh(11), 0, 1)[..., None] * k
    right = np.clip(a - sh(-11), 0, 1)[..., None] * k
    for c, e in ((cl, left), (cr, right)):
        rgb = 1 - (1 - np.clip(rgb, 0, 1)) * (1 - np.array(c) * e)
    return rgb


def layers(lesson, look):
    vid, style = lesson["id"], lesson["series"]
    img = patch_logos(cv2.imread(str(FRAMES / f"{vid}_norm.jpg")))
    mask = cv2.imread(str(FRAMES / f"{vid}_mask.png"), 0)
    cut = load_cut(lesson)
    g = geometry(cut[:, :, 3])
    s = float(np.clip((H + 14 - look["head_top"]) / (g["cut"] - g["top"]), .9, 1.9)) * lesson.get("zoom", 1)
    hx = look["head_x"] + lesson.get("nudge_x", 0)
    if look.get("column"):
        # how far left he reaches (above the table) decides how far right he stands, then how big he is
        solid = cut[: int(g["cut"] - 90 / s), :, 3] > 128
        reach = g["hx"] - float(np.nonzero(solid.any(axis=0))[0].min())
        hx = max(hx, min(look["column"] + reach * s, look["max_x"]))
        s = max(s * .84, min(s, (hx - look["column"]) / max(reach, 1)))
    M = np.float32([[s, 0, hx - g["hx"] * s], [0, s, H + 26 - g["cut"] * s]])
    warp = lambda i, b: cv2.warpAffine(i, M, (W, H), flags=cv2.INTER_CUBIC, borderMode=b)

    bg = warp(erase_speaker(img, mask, 31 if look["blur"] > 5 else 13), cv2.BORDER_REFLECT)
    bg = cv2.GaussianBlur(bg, (0, 0), look["blur"])[..., ::-1].astype(np.float32) / 255
    bg = np.clip(grade(bg, style, "bg"), 0, 1)

    a = warp(cut[:, :, 3], cv2.BORDER_CONSTANT).astype(np.float32) / 255
    # the model's mask is stair-stepped and a hair too wide: round the contour, pull it in, feather 1 px
    round_ = np.clip((cv2.GaussianBlur(a, (0, 0), 3.2) - .50) / .22, 0, 1)
    a = cv2.GaussianBlur(np.minimum(round_, np.clip((a - .1) / .6, 0, 1)), (0, 0), .8)
    sp = warp(img, cv2.BORDER_REFLECT)
    sp = cv2.addWeighted(sp, 1.55, cv2.GaussianBlur(sp, (0, 0), 1.6), -.55, 0)
    sp = sp[..., ::-1].astype(np.float32) / 255
    sp = sp ** (1 / lesson.get("lift", 1))                      # a dark still: open the face up
    sp = np.clip(rim_light(grade(sp, style, "sp"), a, style), 0, 1)

    # silhouette per 8 px row: where he starts (from the left), and the head/body run around the head axis
    hit = a > .35
    left, run = [], []
    for y in range(0, H, 8):
        row = hit[y:y + 8].any(axis=0)
        xs = np.nonzero(row)[0]
        left.append(int(xs.min()) if len(xs) else W)
        c = int(hx)
        l = r = c
        if row[c]:
            gaps = np.nonzero(~row)[0]
            l = int(gaps[gaps < c].max()) if (gaps < c).any() else 0
            r = int(gaps[gaps > c].min()) if (gaps > c).any() else W
        run.append([l, r])
    grid = ["".join("1" if hit[y:y + 8, x:x + 8].any() else "0" for x in range(0, W, 8)) for y in range(0, H, 8)]

    d = LAYERS / vid
    d.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(d / "bg.jpg"), (bg[..., ::-1] * 255).astype(np.uint8), [cv2.IMWRITE_JPEG_QUALITY, 95])
    cv2.imwrite(str(d / "speaker.png"),
                np.dstack([(sp[..., ::-1] * 255), a * 255]).astype(np.uint8))
    return d, dict(headX=hx, headTop=g["top"] * s + float(M[1, 2]), scale=s, left=left, run=run, grid=grid)


WINFONTS = pathlib.Path("C:/Windows/Fonts")


def need_fonts(tpl):
    """a missing font would quietly change the approved look: stop instead"""
    gone = [f for f in re.findall(r'\$winfonts/([^"]+)', tpl) if not (WINFONTS / f).exists()]
    if gone:
        raise FileNotFoundError(f"fonts missing in {WINFONTS}: {', '.join(gone)} (see README: they come with Office Hebrew)")


def build(lesson, series, out):
    style = lesson["series"]
    d, geo = layers(lesson, {**LOOK[style], **lesson.get("look", {})})
    if style == "likutey":
        return likutey(lesson, series, d, geo, out)
    data = dict(ref=lesson.get("ref", ""), variant=lesson.get("variant", ""), lines=lesson["headline"], kicker=lesson.get("kicker", ""),
                rabbi=lesson.get("rabbi") or series["rabbi"], **geo)
    tpl = (ROOT / "templates" / "series" / f"{style}.html").read_text(encoding="utf-8")
    need_fonts(tpl)
    if style == "carlebach":
        portrait = ROOT / f'assets/textures/wc_{lesson.get("palette", "river")}_portrait.png'
        if not portrait.exists():                           # it would quietly vanish from the picture
            raise FileNotFoundError(f"{portrait.name} is missing in assets/textures (see README: not in the repository)")
    html = string.Template(tpl).safe_substitute(
        root=ROOT.as_uri(), layers=d.as_uri(), data=json.dumps(data, ensure_ascii=False),
        winfonts=WINFONTS.as_uri(), palette=lesson.get("palette", "river"),
        common=(ROOT / "templates/series/common.js").as_uri())
    page = out / f'{lesson["id"]}_{style}.html'
    page.write_text(html, encoding="utf-8")
    png = page.with_suffix(".png")
    render.render(page, png)
    return png


def likutey(lesson, series, d, geo, out):
    """the approved cream + arch look (templates/thumb.html); the rabbi is whole, on top, never faded"""
    rel = lambda p: str(p.relative_to(ROOT)).replace("\\", "/")
    cfg = dict(video_id=lesson["id"], rabbi=lesson.get("rabbi") or series["rabbi"],
               speaker=dict(cutout=rel(d / "speaker.png"), scale=1, left=0, top=0))
    reach = min(geo["left"][120 // 8:600 // 8])
    aw = 560
    left = int(min(max(geo["headX"] - aw / 2, 612), W - aw - 70))
    ver = {"palette": "burgundy", "palette_overrides": {"arch": "rgba(242,235,221,.45)"}, "headline_size": 150,
           "style": "likutey", "no_fade": True, "col_w": int(np.clip(reach - 48 - 14, 440, 560)),
           "headline": lesson["headline"], "alt_lines": [1], "kicker": lesson["kicker"],
           "arch": dict(left=f"{left}px", top=f'{int(np.clip(geo["headTop"] + 18, 40, 170))}px', width=f"{aw}px"),
           "plate": dict(opacity=.45, path=rel(d / "bg.jpg"))}
    page = out / f'{lesson["id"]}_likutey.html'
    page.write_text(render.build_html(cfg, ver), encoding="utf-8")
    render.render(page, page.with_suffix(".png"))
    return page.with_suffix(".png")


def main():
    args = sys.argv[1:]
    over = {}                                                # --palette NAME: try another colour set
    if "--palette" in args:
        i = args.index("--palette")
        over, args = {"palette": args[i + 1]}, args[:i] + args[i + 2:]
    out = ROOT / "out"
    if args[:1] == ["--out"]:
        out = pathlib.Path(args[1]).resolve()
        args = args[2:]
    out.mkdir(parents=True, exist_ok=True)
    data = json.loads((ROOT / "configs" / "lessons.json").read_text(encoding="utf-8"))
    todo = [x for x in data["lessons"] if not args or x["id"] in args]

    for lesson in todo:                                      # one at a time: the model already uses every core
        if not cutter.ready(lesson):
            cutter.make(lesson)

    def one(lesson):
        try:
            print("done", build({**lesson, **over}, data["series"][lesson["series"]], out), flush=True)
        except Exception as e:  # keep going; the log shows what failed
            print("FAILED", lesson["id"], repr(e), flush=True)

    with ThreadPoolExecutor(4) as pool:
        list(pool.map(one, todo))


if __name__ == "__main__":
    main()
