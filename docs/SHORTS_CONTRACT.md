# Connecting a Shorts system (contract version 1)

The pipeline does not cut Shorts itself. A separate system (yours) does, and this page is everything it
needs to know to plug in. Today the connection is manual: `uv run shiur shorts BM-2026-0002` (nothing calls it
by itself yet, so a Short problem can never touch a lesson). Later it can be called after a lesson is published.

## How it is called

1. `uv run shiur shorts CODE --request-only` writes `<data folder>\work\CODE\shorts\request.json` and stops. Your
   system can read that file by itself, from any language.
2. With a command in `config.toml` the pipeline also runs it and reads the answer:

       [shorts]
       command = ["python", "D:/shorts/make_shorts.py"]   # gets the path of request.json as its last argument
       timeout_s = 1800

   The command must write `response.json` next to `request.json`. The pipeline keeps the clips on the lesson
   (`shiur list`/the database: `data.shorts = {runs, error, clips}`); it never uploads them.

## request.json

    {
      "contract": 1,
      "request_id": "BM-2026-0002-shorts-1",     // new for every run; echo it back
      "lesson_code": "BM-2026-0002",
      "title": "the chosen (or first suggested) title",
      "video_path": ".../work/BM-2026-0002/final.mp4",   // finished: intro + lesson + outro, 1080p
      "raw_video_path": ".../work/BM-2026-0002/raw/<file>.mp4",  // the recording as it came from the phone (may be null)
      "transcript_path": ".../work/BM-2026-0002/transcript.json", // words with times, on the RAW timeline (may be null)
      "intro_seconds": 7.0, "cut_start": 0.0, "cut_end": 2897.2,
      "output_dir": ".../work/BM-2026-0002/shorts",
      "rabbi": "הרב ..." , "series": "..." ,       // null when unknown
      "outro_path": ".../assets/shorts_outro.mp4", // put this clip at the end of every Short (null = none)
      "moments": [                                // the AI's suggestions: use them or ignore them
        {"start": 903.0, "end": 943.0, "raw_start": 900.0, "raw_end": 940.0, "title": "...", "why": "..."}
      ]
    }

Timelines: `start`/`end` are seconds on the finished video, `raw_start`/`raw_end` on the recording;
`raw = finished - intro_seconds + cut_start`. Cut from the recording if you want the original quality and
a vertical crop (the finished video carries the intro and the logo layer).

`transcript.json`: `{"language", "duration", "engine", "model", "segments": [{"start", "end", "text",
"words": [{"start", "end", "word"}]}]}`, Hebrew, from Google Speech-to-Text or Whisper. Names and terms can be
wrong; word times are repaired but are not frame exact.

## response.json

    {"contract": 1, "request_id": "<the same>", "status": "ok",
     "clips": [{"path": ".../shorts/short1.mp4", "title": "...", "start": 903.0, "end": 943.0}],
     "error": null}

or `{"contract": 1, "request_id": "...", "status": "error", "error": "what went wrong"}`.

A clip is accepted only if: its file is inside `output_dir`, ends in `.mp4`, `.mov` or `.m4v`, exists and is not
empty; at most 10 clips; the `request_id` matches. Anything else is recorded as an error on the lesson
and nothing else happens. A non-zero exit, a timeout or a missing `response.json` are errors too.

## A minimal system (to try the connection)

    import json, pathlib, sys
    request = json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
    out = pathlib.Path(request["output_dir"])
    clips = []
    for i, m in enumerate(request["moments"], 1):
        clip = out / f"short{i}.mp4"
        # ... cut request["raw_video_path"] from m["raw_start"] to m["raw_end"] here (ffmpeg) ...
        clips.append({"path": str(clip), "title": m["title"], "start": m["start"], "end": m["end"]})
    (out / "response.json").write_text(json.dumps(
        {"contract": 1, "request_id": request["request_id"], "status": "ok", "clips": clips}), encoding="utf-8")

## Open for later (not built)

Calling it automatically after publishing, showing the clips in the approval page, uploading them as YouTube
Shorts (with their own titles and the lesson link). Say when the system exists and how it should be triggered.
