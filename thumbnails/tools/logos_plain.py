"""Box-free logos that sit straight on a photo.
writes assets/logos/{emblem,wordmark}_{light,color}.png and toameyha_{light,color}.png
light = olive parts in cream, gold parts in light gold (for dark or colourful grounds)."""
import pathlib
import numpy as np
from PIL import Image

D = pathlib.Path(__file__).resolve().parent.parent / "assets" / "logos"
OLIVE, GOLD = np.array([107, 110, 54.]), np.array([204, 160, 42.])
for src, name in (("logo_tzava_leshem_shamayim_mark", "emblem"), ("logo_beit_midrash_mark", "wordmark")):
    im = np.array(Image.open(D / f"{src}.png").convert("RGBA")).astype(float)
    rgb, a = im[..., :3], im[..., 3] / 255
    pale = np.clip((rgb.min(-1) - 95) / 90, 0, 1)            # whitish fringe left from the old white ground
    a = np.clip(a * (1 - pale) * 1.08, 0, 1)
    is_gold = (np.linalg.norm(rgb - GOLD, axis=-1) < np.linalg.norm(rgb - OLIVE, axis=-1))[..., None]
    for kind, c1, c2 in (("light", (251, 246, 234), (240, 196, 98)), ("color", (92, 96, 44), (196, 146, 30))):
        out = np.where(is_gold, np.array(c2, float), np.array(c1, float))
        Image.fromarray(np.dstack([out, a * 255]).astype(np.uint8)).save(D / f"{name}_{kind}.png")

t = Image.open(D / "toameyha_master.png").convert("RGBA").crop((96, 595, 1903, 1235))
im = np.array(t).astype(float)
sub = Image.fromarray(im.astype(np.uint8))
nikud = (im[..., 0] > im[..., 2])[..., None]
light = np.where(nikud, np.array([222, 178, 126.]), np.array([252, 246, 234.])) * (.86 + .14 * im[..., :3].mean(-1, keepdims=True) / 110).clip(0, 1)
for k, rgb in (("color", im[..., :3]), ("light", light)):
    o = Image.fromarray(np.dstack([rgb, im[..., 3]]).clip(0, 255).astype(np.uint8))
    o.save(D / f"toameyha_{k}.png")
