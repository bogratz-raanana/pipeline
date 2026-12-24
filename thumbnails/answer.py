"""Answers the pipeline's thumbnail contract, version 1 (src/shiur/thumbnail/contract.py).

usage: python thumbnails/answer.py <folder>/request.json   -> writes response.json next to it

The lesson must already have an entry in configs/lessons.json whose "id" or "code" is the request's
lesson_code, with a headline a person approved and a chosen still. This command never invents a title and
never picks a face: without an entry it answers "error", and the pipeline uses its placeholder and says so.
"""
import hashlib
import json
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "tools"))


def find(code, lessons):
    return next((x for x in lessons if code in (x["id"], x.get("code"))), None)


def make(request):
    data = json.loads((HERE / "configs" / "lessons.json").read_text(encoding="utf-8"))
    lesson = find(request["lesson_code"], data["lessons"])
    if lesson is None:
        raise LookupError(f"{request['lesson_code']} has no entry in thumbnails/configs/lessons.json (headline and still)")
    out = pathlib.Path(request["output_dir"]).resolve()
    out.mkdir(parents=True, exist_ok=True)
    mark = hashlib.sha256(json.dumps(lesson, sort_keys=True).encode()).hexdigest()
    seen = out / "entry.sha256"
    if request.get("feedback") and seen.exists() and seen.read_text() == mark:
        raise ValueError("the thumbnail was rejected and its entry in lessons.json has not changed: edit the entry first")
    import cut
    import series
    from PIL import Image

    if not cut.ready(lesson):
        cut.make(lesson)
    png = series.build(lesson, data["series"][lesson["series"]], out)
    jpg = out / f"thumbnail_v{request.get('revision', 1)}.jpg"
    Image.open(png).convert("RGB").save(jpg, quality=95)    # about 300 KB; the contract allows 2 MB
    for extra in (png, png.with_suffix(".html"), png.with_name(png.stem + "_320.png")):
        extra.unlink(missing_ok=True)
    seen.write_text(mark)
    return jpg


def main():
    path = pathlib.Path(sys.argv[1])
    request = json.loads(path.read_text(encoding="utf-8"))
    answer = {"contract": 1, "request_id": request["request_id"], "status": "ok", "thumbnail_path": None, "error": None}
    try:
        if request.get("contract") != 1:
            raise ValueError(f"unsupported contract version {request.get('contract')!r}")
        answer["thumbnail_path"] = str(make(request))
    except Exception as e:                                  # the contract: a problem is an answer, not a crash
        answer.update(status="error", error=f"{type(e).__name__}: {e}")
    path.with_name("response.json").write_text(json.dumps(answer, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
