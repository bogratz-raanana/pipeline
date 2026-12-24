"""Render YouTube thumbnails (1280x720 PNG) from a JSON config with headless Chrome.

usage: python tools/render.py configs/<lesson>.json
Each entry in "versions" becomes out/<id>_<version>.png plus a 320px preview
(out/<id>_<version>_320.png) for the small-size readability check.
Hebrew is laid out by Chrome (real RTL shaping), not by Pillow.
"""
import html
import json
import pathlib
import string
import subprocess
import sys

from PIL import Image

ROOT = pathlib.Path(__file__).resolve().parent.parent
CHROME_PATHS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
]

PALETTES = {
    # light: warm cream ground, burgundy headline, copper details
    "burgundy": dict(bg="#F2EBDD", bg2="#F8F3E8", accent="#A5562B", accent2="#B4673A", ink="#5A1F2B",
                     sub="#3B2A26", strip_bg="#5A1F2B", strip_ink="#F2EBDD", glow="rgba(255,250,240,.9)",
                     outline="none", arch="#E7DAC3", arch_opacity="1", grain=".18",
                     vignette="rgba(90,31,43,.18)"),
    # ---- light series palettes (same layout as the approved B_cream_arch, colours per series) ----
    "navy_light": dict(bg="#EEEDE7", bg2="#F6F5F0", accent="#B4673A", accent2="#B4673A", ink="#1F2F4A",
                       sub="#1F2F4A", strip_bg="#1F2F4A", strip_ink="#F2EFE6", glow="rgba(180,103,58,.14)",
                       outline="none", arch="rgba(238,237,231,.45)", arch_opacity="1", grain=".16",
                       vignette="rgba(31,47,74,.18)"),
    "forest": dict(bg="#F1ECDD", bg2="#F7F3E8", accent="#A27A22", accent2="#A27A22", ink="#2C4733",
                   sub="#2C4733", strip_bg="#2C4733", strip_ink="#F1ECDD", glow="rgba(162,122,34,.16)",
                   outline="none", arch="rgba(241,236,221,.45)", arch_opacity="1", grain=".16",
                   vignette="rgba(44,71,51,.18)"),
    "teal": dict(bg="#F3EFE4", bg2="#F8F5EC", accent="#B25A33", accent2="#B25A33", ink="#1D474D",
                 sub="#1D474D", strip_bg="#1D474D", strip_ink="#F3EFE4", glow="rgba(178,90,51,.14)",
                 outline="none", arch="rgba(243,239,228,.45)", arch_opacity="1", grain=".16",
                 vignette="rgba(29,71,77,.18)"),
    "charcoal": dict(bg="#F2EEE6", bg2="#F8F5EF", accent="#A0823A", accent2="#A0823A", ink="#262626",
                     sub="#262626", strip_bg="#262626", strip_ink="#F2EEE6", glow="rgba(160,130,58,.16)",
                     outline="none", arch="rgba(242,238,230,.45)", arch_opacity="1", grain=".16",
                     vignette="rgba(38,38,38,.18)"),
    # dark: deep navy ground, cream headline with copper second line
    "navy": dict(bg="#1F2F4A", bg2="#24385A", accent="#D9905E", accent2="#C9804F", ink="#F2EBDD",
                 sub="#F2EBDD", strip_bg="#F2EBDD", strip_ink="#1F2F4A", glow="rgba(201,128,79,.38)",
                 outline="#F2EBDD", arch="#22365A", arch_opacity="1", grain=".10",
                 vignette="rgba(8,14,26,.55)"),
}


def find_chrome():
    for p in CHROME_PATHS:
        if pathlib.Path(p).exists():
            return p
    sys.exit("Chrome/Edge not found")


def speaker_filter(palette, outline):
    grade = "contrast(1.06) saturate(1.08) "
    if outline and palette["outline"] != "none":
        c = palette["outline"]
        return (grade + f"drop-shadow(3px 0 0 {c}) drop-shadow(-3px 0 0 {c}) drop-shadow(0 3px 0 {c}) "
                f"drop-shadow(0 -3px 0 {c}) drop-shadow(0 0 36px rgba(217,144,94,.55))")
    return grade + "drop-shadow(0 10px 22px rgba(60,30,20,.28))"


def make_plate(cfg, out_dir):
    """The room behind the speaker (wall / bookshelves) from the same frame, placed with the
    speaker's own scale and offset so the original speaker sits exactly under the cutout.
    Burned-in channel logos and stray objects are painted out first (plate.inpaint, frame coords)."""
    import cv2
    import numpy as np

    sp, pl = cfg["speaker"], cfg["plate"]
    img = cv2.imread(str(ROOT / pl["frame"]))
    if pl.get("inpaint"):
        m = np.zeros(img.shape[:2], np.uint8)
        for x0, y0, x1, y1 in pl["inpaint"]:
            m[y0:y1, x0:x1] = 255
        img = cv2.inpaint(img, m, 15, cv2.INPAINT_TELEA)
    if pl.get("erase_mask"):
        # paint the speaker out of the room, so no "ghost" of him shows around the cutout
        m = cv2.imread(str(ROOT / pl["erase_mask"]), cv2.IMREAD_GRAYSCALE)
        m = cv2.dilate(m, np.ones((31, 31), np.uint8))
        small = cv2.resize(img, (320, 180), interpolation=cv2.INTER_AREA)
        sm = cv2.resize(m, (320, 180), interpolation=cv2.INTER_NEAREST)
        filled = cv2.inpaint(small, sm, 9, cv2.INPAINT_TELEA)
        filled = cv2.GaussianBlur(cv2.resize(filled, (1280, 720), interpolation=cv2.INTER_CUBIC), (0, 0), 6)
        a = cv2.GaussianBlur(m, (0, 0), 8).astype(np.float32)[..., None] / 255
        img = (filled * a + img * (1 - a)).astype(np.uint8)
    s = sp["scale"]
    M = np.float32([[s, 0, sp["left"]], [0, s, sp["top"]]])
    plate = cv2.warpAffine(img, M, (1280, 720), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REFLECT)
    blur = pl.get("blur", 3)
    if blur:
        plate = cv2.GaussianBlur(plate, (0, 0), blur)
    path = out_dir / f'{cfg["video_id"]}_plate.jpg'
    cv2.imwrite(str(path), plate, [cv2.IMWRITE_JPEG_QUALITY, 95])
    return path


def build_html(cfg, ver):
    pal = dict(PALETTES[ver["palette"]])
    pal.update(ver.get("palette_overrides", {}))
    sp = cfg["speaker"]
    lines = ver["headline"]
    sizes = ver.get("headline_sizes", [ver.get("headline_size", 150)] * len(lines))
    h1 = "".join(
        f'<span class="l{" alt" if i in ver.get("alt_lines", []) else ""}" data-size="{sizes[i]}">'
        f'{html.escape(l)}</span>'
        for i, l in enumerate(lines))
    arch = ver.get("arch", {})
    plate = ver.get("plate", {})
    plate_path = ROOT / (plate.get("path") or f'out/{cfg["video_id"]}_plate.jpg')
    fields = dict(
        plate_src=plate_path.as_uri() if plate and plate_path.exists() else "",
        plate_opacity=plate.get("opacity", 0),
        plate_fade=plate.get("fade", "linear-gradient(to left, #000 42%, rgba(0,0,0,.25) 62%, rgba(0,0,0,.08) 80%)"),
        root=ROOT.as_uri(),
        speaker=(ROOT / sp["cutout"]).as_uri(),
        sp_left=sp["left"], sp_top=sp["top"], sp_w=round(1280 * sp["scale"]),
        sp_filter=speaker_filter(pal, ver.get("outline", False)),
        # an arm reaching toward the headline fades out before the text column (canvas x 600)
        sp_fade="none" if ver.get("no_fade") else (f"linear-gradient(to right, transparent {560 - sp['left']}px, #000 {650 - sp['left']}px)"
                 if sp["left"] < 600 else "none"),
        kicker=html.escape(ver.get("kicker", "")),
        h1_html=h1, h1_size=ver.get("headline_size", 150),
        subtitle=html.escape(ver.get("subtitle", "")),
        rabbi=html.escape(cfg["rabbi"]),
        series=html.escape(cfg.get("series_label", "")),
        brush=(ROOT / ver.get("brush", "assets/brush/brush_burgundy.png")).as_uri(),
        arch_left=arch.get("left", "610px"), arch_top=arch.get("top", "70px"),
        arch_w=arch.get("width", "560px"),
        col_w=ver.get("col_w", 560),
        # series look: signature mark, fonts, name plate (templates/thumb.html .s-<style>)
        style=ver.get("style", "likutey"),
        **pal,
    )
    if not ver.get("show_arch", True):
        fields["arch_opacity"] = "0"
    template = ver.get("template", "thumb.html")
    tpl = string.Template((ROOT / "templates" / template).read_text(encoding="utf-8"))
    return tpl.substitute(fields)


def render(html_path, png_path):
    subprocess.run([
        find_chrome(), "--headless=new", "--disable-gpu", "--hide-scrollbars",
        "--force-device-scale-factor=1", "--window-size=1280,720",
        "--virtual-time-budget=6000", "--allow-file-access-from-files",
        f"--screenshot={png_path}", html_path.as_uri(),
    ], check=True, capture_output=True)
    img = Image.open(png_path).convert("RGB")
    if img.size != (1280, 720):
        img = img.crop((0, 0, 1280, 720))
    img.save(png_path)
    img.resize((320, 180), Image.LANCZOS).save(png_path.with_name(png_path.stem + "_320.png"))


def main():
    cfg = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
    out = ROOT / "out"
    out.mkdir(exist_ok=True)
    only = sys.argv[2:]
    if cfg.get("plate"):
        make_plate(cfg, out)
    for ver in cfg["versions"]:
        if only and ver["name"] not in only:
            continue
        stem = f'{cfg["video_id"]}_{ver["name"]}'
        html_path = out / f"{stem}.html"
        html_path.write_text(build_html(cfg, ver), encoding="utf-8")
        png = out / f"{stem}.png"
        render(html_path, png)
        print("rendered", png)


if __name__ == "__main__":
    main()
