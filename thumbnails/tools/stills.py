"""Bring stills of a lesson into assets/frames, to choose the rabbi's best photo from.

usage: python tools/stills.py VIDEO_ID                  the stills YouTube took itself
       python tools/stills.py LESSON_CODE lesson.mp4    four stills from a video file (needs ffmpeg)

Writes <id>_maxres.jpg and <id>_alt1..3.jpg; a file that is already there is kept. Then run tools/faces.py <id>
and set the best one as "frame" in configs/lessons.json: open eyes, good expression, arms not over the title.
Once a video has one of our thumbnails, YouTube's maxresdefault.jpg IS that thumbnail, so only alt1..3 are
fetched from YouTube; the first still of the 50 old lessons is kept in assets/frames.
"""
import pathlib
import subprocess
import sys
import urllib.error
import urllib.request

FRAMES = pathlib.Path(__file__).resolve().parent.parent / "assets" / "frames"


def from_youtube(vid):
    for n in (1, 2, 3):
        for name in (f"maxres{n}", f"hq{n}"):
            try:
                with urllib.request.urlopen(f"https://i.ytimg.com/vi/{vid}/{name}.jpg", timeout=30) as r:
                    yield f"{vid}_alt{n}.jpg", r.read()
                break
            except urllib.error.HTTPError:
                continue


def from_video(vid, video):
    length = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", video],
                                  check=True, capture_output=True, text=True).stdout)
    for name, part in (("maxres", .2), ("alt1", .4), ("alt2", .6), ("alt3", .8)):
        yield f"{vid}_{name}.jpg", subprocess.run(
            ["ffmpeg", "-v", "error", "-ss", f"{length * part:.2f}", "-i", video, "-frames:v", "1",
             "-vf", "scale=1280:720:force_original_aspect_ratio=increase,crop=1280:720",
             "-q:v", "2", "-f", "image2pipe", "-c:v", "mjpeg", "-"], check=True, capture_output=True).stdout


def main():
    if len(sys.argv) not in (2, 3):
        sys.exit(__doc__)
    FRAMES.mkdir(parents=True, exist_ok=True)
    found = 0
    for name, data in from_video(*sys.argv[1:]) if len(sys.argv) == 3 else from_youtube(sys.argv[1]):
        found += 1
        path = FRAMES / name
        if path.exists():
            print("kept", name)
        else:
            path.write_bytes(data)
            print("wrote", name)
    if not found:
        sys.exit("no stills found")


if __name__ == "__main__":
    main()
