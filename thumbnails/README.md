# Thumbnails: בית המדרש לבוגרי צבא רעננה

YouTube thumbnails (1280×720), one look per series, rendered on this computer: HTML templates → headless Chrome.
The 77 lessons made so far are in `configs/lessons.json` with the stills they were made from.

## Set up a computer (once)

Windows, Chrome (or Edge), `uv`. From the repository root:

```powershell
uv venv thumbnails/.venv --python 3.12
uv pip install -p thumbnails/.venv -r thumbnails/requirements.txt
```

- The environment is separate on purpose: `uv sync` for the pipeline never touches it.
- The first cut downloads the segmentation model (about 170 MB, once).
- **Fonts that are not here** because their licence does not allow it: `HADASAHB.TTF` (Hadassah Friedlaender),
  `DROGB.TTF` (Guttman Drogolin), `GYADBR.TTF` (Guttman Yad-Brush), all in `C:\Windows\Fonts` on a computer with
  Hebrew Microsoft Office. Needed by carlebach, olat, toameyha and maharal; if one is missing the render stops and names it.
  The fonts in `fonts/` are SIL Open Font License 1.1.

- **Rav Carlebach's portrait** (`assets/textures/wc_{river,sunset,grove,sky}_portrait.png`) is made from a photographer's
  poster, so it is not in this public repository. Copy the four files by hand from a computer that has them; without them
  the carlebach series stops with a message, and the other series work.
- **The art of the maharal series** (`assets/textures/mh_*`, made by `tools/maharal_art.py`) comes from two pictures on Wikimedia Commons:
  the lion is cut out and recoloured from [Tombstone Decoration Maharal](https://commons.wikimedia.org/wiki/File:Tombstone_Decoration_Maharal.jpg)
  by DMY, [CC BY 3.0](https://creativecommons.org/licenses/by/3.0/); the tomb is an etching by Ephraim Moses Lilien, public domain.
  The licence asks for credit, so **every maharal video has this line in its YouTube description**:
  `צילום האריה: DMY, ויקימדיה, CC BY 3.0`

## Make thumbnails

Run with `thumbnails\.venv\Scripts\python.exe`:

| Command | What it does |
|---|---|
| `thumbnails/tools/series.py --out thumbnails/out/final [ids…]` | render (no ids = all); writes `<id>_<series>.png` and a `_320.png` preview |
| `thumbnails/tools/stills.py ID [lesson.mp4]` | bring stills, from YouTube or from a video file |
| `thumbnails/tools/faces.py ID…` | sheet of the faces in the stills, to choose from (`out/faces_*.jpg`) |
| `thumbnails/tools/yt_check.py [ids…]` | does YouTube show our picture? compares with `out/final`, changes nothing |

A new lesson: `stills.py`, add an entry to `configs/lessons.json`, `faces.py` to choose its `frame`, `series.py`, then **look at the PNG and at
the 320px preview**.

An entry: `id` (YouTube id or lesson code), `code` (lesson code, when `id` is the YouTube id), `series`, `kicker`,
`headline` (1–2 lines), `ref` (chapter and paragraph, orot), `rabbi` (when it is not the series' own), `frame` (the still,
may come from another lesson of the same rabbi), `palette` (carlebach: river, sunset, grove, sky; a different one each
time). Corrections: `lift` (brighten a dark face), `add` / `drop` / `clear` (mask polygons and boxes, frame pixels),
`waist` (cut a standing speaker at this row), `zoom`, `nudge_x`, `look` (overrides `LOOK` in `series.py`).

## Rules of the approved design (Shalev, December 2026)

- The rabbi is always the front layer. **Open eyes and a good expression**: no closed or half-closed eyes, no odd faces.
- Both logos (beit midrash and צל״ש) on every thumbnail. The headline is the hero, at most 5 words, readable at 320px;
  letters are never hidden behind a hand or a head. Text only from the lesson's own title, nothing added.
- Every series looks different: `orot` = dark blue library, title on both sides of him; `carlebach` = watercolour with
  Rav Carlebach's portrait at the left edge; `likutey` = cream, burgundy and an arch; `olat` = dark green and gold;
  `toameyha` = petrol blue and brown with the טועמיה logo; `maharal` (Rav Binyamin Tavdi) = black stone, a royal-blue plate with
  silver letters and the lion of the Maharal's tomb. Its kicker is two words, one on each side of the lion.
- A series or a rabbi that is not in `lessons.json`: stop and ask. Take nothing from other channels.

## File in Canva

The design ids are in `lessons.json` (`canva`), the folder of each series in `canva_folder_id`. The Canva folder
`thumbnail inspration` is Shalev's: never change it. To replace a picture: `create-upload-url` →
`bash thumbnails/tools/canva_upload.sh "<url>" <file.png>` → media id; `read-design` with `open_transaction` →
`edit-design-v2` with `update_fill` on the one full-page rectangle → look at the preview → `commit`.

## Put on YouTube

vidIQ connector, `vidiq_update_video_thumbnail` (5 credits a video, owner sign-in needed). It takes an HTTPS address:
`export-design` from Canva as JPG 1280×720 gives one. Only when Shalev asks.
Do one, run `yt_check.py` on it, then the rest and `yt_check.py` again. All 77 are set (the last 27 matched on 2026-12-25).
A description (`vidiq_update_video`) also costs 5 credits, and YouTube blocks them for a while after about 11 in a row: go on in small groups.
**After that, `maxresdefault.jpg` of the video is our own thumbnail**, no longer a still of the lesson. This is why the
original stills are kept in `assets/frames`.

## Connect to the pipeline

`answer.py` speaks the thumbnail contract, version 1. In `config.toml`:

```toml
[thumbnail]
mode = "provider"
command = ['thumbnails\.venv\Scripts\python.exe', 'thumbnails\answer.py']
```

It answers only for a lesson that already has an entry in `lessons.json` (looked up by `id` or `code`). For any other it
answers "error" and the pipeline goes on with its placeholder: a headline and a face are chosen by a person. After a
rejection it answers "error" until the entry is changed, so the same picture is never offered as a new one.
