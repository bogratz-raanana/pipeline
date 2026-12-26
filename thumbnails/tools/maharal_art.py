"""Art for the maharal look (templates/series/maharal.html), made once from the two pictures in assets/maharal.
Only needed to change the art: the two originals are not in the repository, they are on Wikimedia Commons under these names.

usage: python tools/maharal_art.py

  Tombstone_Decoration_Maharal.jpg      the lion on the Maharal's tomb, Prague. Photo: DMY, CC BY 3.0 (credit needed)
  Tombstone_of_the_maharal_of_Prague.jpg  the tomb, etching by Ephraim Moses Lilien. Public domain
Writes assets/textures/mh_lion.png (silver lion on blue), mh_scene.jpg (the etching at night), mh_plate.jpg, mh_black.jpg.
"""
import pathlib

import cv2
import numpy as np

ROOT = pathlib.Path(__file__).resolve().parent.parent
SRC, OUT = ROOT / "assets" / "maharal", ROOT / "assets" / "textures"

LION = [(488, 250), (505, 238), (540, 232), (575, 245), (595, 275), (601, 320), (592, 370), (580, 410), (571, 450), (561, 490),
        (549, 530), (546, 556), (560, 582), (576, 606), (600, 611), (624, 598), (631, 570), (625, 535), (632, 500), (634, 480),
        (630, 445), (644, 412), (670, 400), (692, 414), (690, 450), (667, 480), (651, 500), (649, 540), (653, 580), (645, 606),
        (620, 630), (592, 643), (574, 642), (555, 657), (536, 680), (520, 700), (547, 718), (576, 743), (597, 770), (601, 800),
        (562, 802), (521, 795), (500, 770), (479, 742), (462, 715), (468, 690), (466, 668), (440, 676), (400, 682), (350, 696),
        (300, 706), (250, 699), (235, 682), (255, 664), (290, 654), (330, 661), (368, 648), (384, 620), (405, 592), (418, 562),
        (408, 540), (380, 545), (340, 560), (302, 560), (272, 580), (236, 576), (215, 546), (210, 520), (235, 509), (270, 504),
        (305, 510), (345, 523), (374, 518), (385, 490), (395, 460), (388, 430), (356, 416), (344, 395), (329, 365), (305, 322),
        (289, 290), (298, 266), (292, 244), (320, 244), (350, 260), (368, 290), (373, 330), (386, 365), (410, 384), (450, 380),
        (485, 370), (501, 352), (480, 336), (473, 316), (495, 326), (516, 352), (531, 342), (521, 311), (496, 297), (474, 290),
        (491, 270)]                                         # traced on the photo's crop at 0.4


def ramp(g, stops):
    """grey 0..1 -> colour through (position, '#rrggbb') stops; returns BGR 0..255"""
    p = [s[0] for s in stops]
    c = np.array([[int(s[1][i:i + 2], 16) for i in (5, 3, 1)] for s in stops], float)
    return np.dstack([np.interp(g, p, c[:, k]) for k in range(3)])


def relief(gray, sigma, gain):
    """the carving only: local light and shade, without the stone's own colour"""
    return np.clip(.5 + (gray - cv2.GaussianBlur(gray, (0, 0), sigma)) * gain, 0, 1)


def oval(shape, c, r, tilt, soft):
    m = np.zeros(shape, np.float32)
    cv2.ellipse(m, c, r, tilt, 0, 360, 1, -1, cv2.LINE_AA)
    return cv2.GaussianBlur(m, (0, 0), soft)


def main():
    photo = cv2.imread(str(SRC / "Tombstone_Decoration_Maharal.jpg"))
    crop = cv2.resize(photo[420:2960, 60:2260], None, fx=.4, fy=.4, interpolation=cv2.INTER_AREA)
    g = cv2.cvtColor(crop, cv2.COLOR_BGR2GRAY).astype(np.float32) / 255
    lion = np.zeros(g.shape, np.float32)
    cv2.fillPoly(lion, [np.array(LION, np.int32)], 1, cv2.LINE_AA)
    lion = np.clip((cv2.GaussianBlur(lion, (0, 0), 5) - .42) / .16, 0, 1)
    ring_out, field = oval(g.shape, (438, 495), (412, 466), -3, 1.2), oval(g.shape, (455, 488), (352, 390), -2, 2)
    fine, wide = relief(g, 14, 2.4), relief(g, 40, 1.8)
    blue = ramp(np.clip(fine * .55 + wide * .45, 0, 1), [(0, "#04142e"), (.45, "#0d56b4"), (.62, "#1f7fe0"), (1, "#9ed2ff")])
    steel = [(0, "#1b2230"), (.35, "#8c98aa"), (.55, "#d5dce6"), (1, "#ffffff")]
    beast, ring = ramp(np.clip(fine + .06, 0, 1), steel), ramp(np.clip(fine * .5 + g * .62, 0, 1), steel)
    shade = 1 - .62 * np.clip(cv2.GaussianBlur(lion, (0, 0), 9) - lion, 0, 1)            # he stands off the blue
    img = blue * shade[..., None]
    img = img * (1 - lion[..., None]) + beast * lion[..., None]
    img = ring * (1 - field[..., None]) + img * field[..., None]
    cv2.imwrite(str(OUT / "mh_lion.png"), np.dstack([img, ring_out * 255]).astype(np.uint8))

    etch = cv2.imread(str(SRC / "Tombstone_of_the_maharal_of_Prague.jpg"))[8:-8, 8:-8]
    e = cv2.cvtColor(cv2.resize(etch, None, fx=2.2, fy=2.2, interpolation=cv2.INTER_LANCZOS4), cv2.COLOR_BGR2GRAY)
    e = np.clip((e.astype(np.float32) / 255 - .10) / .68, 0, 1)
    e = np.hstack([e, e[:, -420:][:, ::-1]])                 # more trees on the right (no letters there to mirror)
    cv2.imwrite(str(OUT / "mh_scene.jpg"), ramp(e, [(0, "#03060d"), (.3, "#0a2148"), (.65, "#2566ad"), (1, "#a9d3f7")]),
                [cv2.IMWRITE_JPEG_QUALITY, 94])

    stone = cv2.cvtColor(photo[2450:2940, 0:640], cv2.COLOR_BGR2GRAY).astype(np.float32) / 255
    stone = relief(stone, 6, 3.6)
    cv2.imwrite(str(OUT / "mh_plate.jpg"), ramp(stone, [(0, "#0a3f8c"), (.5, "#1465c0"), (1, "#3b8fe2")]), [1, 94])
    stone = np.hstack([stone, stone[:, ::-1]])
    stone = np.vstack([stone, stone[::-1]])[:720]
    cv2.imwrite(str(OUT / "mh_black.jpg"), ramp(stone, [(0, "#020305"), (.5, "#0d1118"), (1, "#39424f")]), [1, 94])


if __name__ == "__main__":
    main()
