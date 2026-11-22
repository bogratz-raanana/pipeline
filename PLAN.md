# PLAN.md — Automatic shiur pipeline (iPhone → edit → YouTube → email approval)

Planned 2026-11-11, approved the same day. Section 6 was checked against live documentation on 2026-11-11. The PC the system will run on has not been inspected yet; that is the first step of Phase 0. No implementation code yet.

## Context

Today an editor opens each lesson in CapCut, adds two logos, an intro and an outro, and uploads by hand. The goal is a Windows background system that takes lessons off the iPhone over USB, filters out non-lessons, edits with FFmpeg, uploads as private, drafts Hebrew metadata with Claude, and publishes only after an explicit "publish" in an email reply.

Answers from Step 1 that shape the design:

| Question | Answer | Consequence |
|---|---|---|
| Office PC (inventory run on it, 2026-11-12) | Desktop, Intel Core i5-7500T (4 cores / 4 threads, 2.7 GHz, 7th generation), 16 GB RAM, Intel HD Graphics 630, no NVIDIA GPU. Windows 11 Home 25H2. Internal 238 GB SSD (C:, 152.6 GB free) and an external 1.86 TB SanDisk SSD (F:, 91.9 GB free, already holds your Otzar Hahochma library). No sleep states at all (hibernate or shut down only). Python 3.12.10 installed; no `uv`, no FFmpeg, no Apple software | The CPU is the tightest resource: transcription must share four modest cores with everything else, so Phase 0 benchmarks decide local versus cloud transcription. Disk is the second: see "Local disk space" in the cost table and the storage decision in the defaults below |
| Volume | 6–15 lessons/week | Real job queue, YouTube quota budget, and local disk space become design items |
| Recording | One file per lesson, needs trimming | Transcribe the raw file first, then plan the trim, then edit |
| Video format | Not sure, can change | Recommend 1080p 30 fps, HDR off; the pipeline still detects and tone-maps HDR defensively |
| Google | One personal Gmail | OAuth app is "External"; token-expiry and audit rules must be checked (Section 6) |
| Phone | iPhone 17 Pro with about 500 GB of storage, filming 1080p at 30 fps with HDR off (decided 2026-11-12). iOS version not given yet | At about 3.6 GB per hour the phone holds roughly 130 hours of lessons, so its own storage is not a constraint. Whether a Pro model copies faster over USB than a standard iPhone is not verified; the Phase 0 spike measures the real speed |
| OneDrive | Deferred to the very end (your decision, 2026-11-11): not a must-have. When added, a synced folder on the office PC | Nothing in Phases 0–14 depends on it. Until Phase 15 every file stays on the local disk and the pipeline deletes nothing |
| Claude | Anthropic API key | Pay per use (recurring cost, flagged below) |
| Model split | Split by job | Claude plans and integrates, Codex builds self-contained modules and reviews, Gemini reads large inputs. Sonnet briefs are in Section 3 |

Defaults I chose that you may want to overrule:

1. **A dedicated bot Gmail account** sends and reads the approval emails, so the system never gets read access to your personal mailbox. Replies are accepted only from your address.
2. **"Publish" with a rejected item** (e.g. "Thumbnail no. Publish.") is held: approved items are applied, the new thumbnail is emailed, and the video goes public when you approve it. Config switch if you prefer "publish now, swap later".
3. **Shabbat and Yom Tov quiet window**: no emails, uploads or publishing during those hours (Hebrew calendar library, Ra'anana times). Local processing may continue or pause, configurable.
4. **Nothing is ever deleted from the phone.** The weekly digest lists videos that are copied to the PC and hash-verified, so you can clear them from the phone by hand.
5. **OneDrive archiving is deferred to the end** (Phase 15, optional). Until then the pipeline deletes no file anywhere; the PC's disk is watched and you are warned before it fills.
6. **Decided 2026-11-12: the iPhone will record 1080p at 30 fps instead of 4K at 60 fps.** At 4K 60 fps (the old setting) Apple's published size is about 400 MB per minute, about 24 GB of raw video per lesson hour. The output is 1080p, so the extra resolution is thrown away. Assuming one-hour lessons and about 3 GB for each edited file (both my assumptions, lesson length is not known yet), ten lessons a week would add:

   | iPhone setting | Raw per hour | New files per week (10 lessons) | C: (152.6 GB free) lasts |
   |---|---|---|---|
   | 4K 60 fps (old setting) | about 24 GB | about 270 GB | under a week |
   | 4K 30 fps | about 10 GB | about 130 GB | about 1 week |
   | 1080p 60 fps | about 5.4 GB | about 84 GB | under 2 weeks |
   | **1080p 30 fps (chosen)** | about 3.6 GB | about 66 GB | about 2 weeks |

   **The change is made on the phone by hand** (Settings, Camera, Record Video; keep the "High Efficiency" format and HDR off). It cuts storage about 6 times and speeds up every step; the published video is 1080p anyway. Even so C: lasts only about 2 weeks, so a storage decision is still needed: bring the archive phase (OneDrive or an external drive) forward so originals leave the PC after approval, add disk space, or delete old raw files by hand. I have not chosen for you. Phases 1 to 14 do not depend on it.

---

## 1. Architecture

### Components and data flow

```
 iPhone (USB, AFC)                                   Windows PC, one Python process ("shiur")
 ────────────────                                    started at logon by Task Scheduler
        │
        ▼
 ┌─────────────┐   new files only    ┌──────────────┐
 │ 1 INGEST    │────────────────────▶│  work\raw\   │
 │ device poll │  copy+resume+sha256 └──────┬───────┘
 └─────────────┘                            ▼
                                   ┌─────────────────┐  too short / not a lesson
                                   │ 2 FILTER        │─────────────▶ rejected\ (+ reason, listed, never deleted)
                                   │ length + sample │
                                   │ transcript + AI │
                                   └────────┬────────┘
                                            ▼
                                   ┌─────────────────┐
                                   │ 3 TRANSCRIBE    │  full raw audio, Hebrew, word timestamps
                                   │ faster-whisper  │──▶ transcript.json (raw timeline)
                                   └────────┬────────┘
                                            ▼
                                   ┌─────────────────┐
                                   │ 4 TRIM PLAN     │  Claude + silence detection ──▶ edl.json
                                   └────────┬────────┘
                                            ▼
                                   ┌─────────────────┐
                                   │ 5 EDIT (FFmpeg) │  trim, 2 logos, intro+outro, denoise, loudness
                                   └────────┬────────┘──▶ work\edited\<id>.mp4
                                            ▼
        ┌───────────────────────────────────┼─────────────────────────────┐
        ▼                                   ▼                             ▼
 ┌──────────────┐                  ┌─────────────────┐            ┌───────────────┐
 │ 6 UPLOAD     │                  │ 7 METADATA      │            │ 8 THUMBNAIL   │
 │ YouTube      │                  │ Claude: rabbi,  │            │ external Canva│
 │ PRIVATE,     │                  │ series,playlist,│            │ project via   │
 │ resumable    │                  │ 3 titles, desc+ │            │ JSON contract │
 └──────┬───────┘                  │ chapters, Shorts│            │ (placeholder) │
        │                          └────────┬────────┘            └───────┬───────┘
        └───────────────────────────────────┼─────────────────────────────┘
                                            ▼
                                   ┌─────────────────┐   Gmail (bot account)
                                   │ 9 APPROVAL MAIL │──────────────▶ you
                                   └────────┬────────┘
                                            │   ◀────────── your short reply
                                            ▼
                                   ┌─────────────────┐  ambiguous ─▶ clarification email
                                   │ 10 REPLY HANDLER│  rejected  ─▶ regenerate item ─▶ new email (loop to 9)
                                   │ Claude parse +  │  approved  ─▶ YouTube API update
                                   │ rule engine     │  explicit "publish" ─▶ PUBLIC + confirmation email
                                   └────────┬────────┘
                                            ▼
                                   ┌─────────────────┐
                                   │ 11 ARCHIVE      │  OPTIONAL, LAST PHASE (15): copy raw+edited to
                                   │ + CLEANUP       │  OneDrive/other folder, verify, then delete local
                                   └─────────────────┘

 Cross-cutting: ORCHESTRATOR (picks next runnable step per video) · STATE STORE (SQLite)
                NOTIFIER (Windows toast + daily/weekly digest email) · CLI (status, list, retry, requeue)
```

Every external system sits behind an interface with a local fake, so the whole flow runs with no accounts:

| Interface | Local fake (build and test) | Real adapter (wired at the end) |
|---|---|---|
| `DeviceSource` | a folder that acts as the phone | iPhone over AFC |
| `Transcriber` | real local engine (no account needed) | same |
| `LLM` | recorded fixtures, or `claude -p` using your existing Claude Code login | Anthropic API |
| `VideoHost` | fake YouTube: JSON files in a folder | YouTube Data API |
| `Mailbox` | outbox folder of `.html` files, inbox folder where you drop a `.txt` reply | Gmail API |
| `ThumbnailProvider` | placeholder (frame grab + logos) | Canva project |
| `Archiver` | not used until Phase 15; then any plain folder | OneDrive synced folder (Phase 15, optional) |

### State store

SQLite in WAL mode at `%LOCALAPPDATA%\ShiurPipeline\state.db`. It is kept outside OneDrive because sync clients corrupt live databases.

| Table | Holds |
|---|---|
| `lessons` | one row per lesson: public code `BM-2026-0142`, main state, archive state, YouTube video ID, chosen title, playlist, retry count, next retry time |
| `recordings` | one row per source file: device UDID, phone path, size, modified time, sha256, angle (always `A` now; a second camera adds rows, not a redesign), and its capture profile (how it was shot) |
| `artifacts` | every produced file: kind, path, sha256 |
| `proposals` | each item offered for approval (titles, playlist, description, thumbnail, trim, Shorts), with version number and status |
| `messages` | every email sent or received: Gmail message ID, thread ID, processed flag |
| `actions` | each external side effect (upload, update, publish, delete) with an idempotency key and result |
| `quota` | YouTube units used per Pacific-time day |
| `events` | append-only audit log |

Main state per lesson:

```
DISCOVERED → COPIED → ACCEPTED → TRANSCRIBED → TRIM_PLANNED → EDITED → UPLOADED_PRIVATE
          ↘ REJECTED (kept, listed; `shiur requeue` overrides)
→ READY_FOR_REVIEW → AWAITING_REPLY ⇄ REVISING → PUBLISH_APPROVED → PUBLISHED
Any state → FAILED(step, attempts, next_retry) → back to the same step, or NEEDS_ATTENTION after N attempts
```

Archive state runs in parallel and exists in the database from the start, but stays at `NONE` until Phase 15: `NONE → IN_ONEDRIVE_FOLDER → CLOUD_VERIFIED → LOCAL_DELETED`. Adding it later needs no database change.

Rules that make every step safe to re-run:

- A step writes to a temp file, renames it atomically, then records the artifact and the new state in one transaction. A crash before the commit means the step simply runs again.
- New phone files are identified by (device UDID, path, size, modified time) and confirmed by sha256 after copy, so a file is never ingested twice even if names wrap around.
- Every external call has an idempotency key in `actions`. Upload stores the resumable session URL before sending bytes; on restart it asks YouTube how far it got. As a second guard, the upload carries the lesson code, and recovery checks the channel's uploads list for that code before uploading again.
- Each Gmail message ID is processed exactly once.
- Publishing is a separate step that re-reads state from the database and from YouTube immediately before acting.

---

## 2. Tech choices

Language: Python 3.12 in its own virtual environment managed by `uv` (a pinned version, so a newer system Python cannot break the speech and iPhone libraries). Config in one `config.toml`. Secrets in Windows Credential Manager through `keyring`.

| Decision | Choice | Rejected alternative | Why |
|---|---|---|---|
| USB access to the iPhone | `pymobiledevice3` reading `DCIM` over AFC, using the Apple driver that comes with the Apple Devices app | Windows Explorer/WPD (the "Apple iPhone\Internal Storage" view) driven through COM | WPD copies of multi-GB files fail often with "device unreachable", give no resume and no reliable file identity. AFC gives exact size, timestamps, ranged reads for resume, and clear "locked" errors. Needs verification on iOS 26 (Section 6) |
| Phone detection | Poll the device list every 10 s inside the service | Windows device-arrival events | Polling is simple, survives sleep/resume, and costs nothing |
| Hebrew transcription | `faster-whisper` on CPU with the ivrit.ai Hebrew fine-tuned turbo model, int8 | Cloud speech API (OpenAI, ElevenLabs, Groq) | Free, audio stays on the PC, and ivrit.ai models are tuned for Hebrew. On the office PC's 4-core i5-7500T (a 2017 chip) I expect the turbo model to be slow, perhaps around real time or worse; that is my guess, not a measurement, so Phase 0 benchmarks it first. If one hour of audio takes more than about 1.5 hours, the options in order are: a smaller or more compressed model, running transcription overnight, or a paid cloud transcription service (recurring cost). The cloud engine stays available behind the same interface if the benchmark fails (recurring cost in that case) |
| Trim detection | Claude reads the timestamped transcript and proposes start/end, snapped to the nearest silence from FFmpeg `silencedetect`, with 2 s padding | Silence detection alone | Setup chatter is not silent; only the transcript shows where the lesson begins. Trim points appear in the approval email and can be corrected by reply |
| Different ways of shooting | Every recording is probed once with `ffprobe` and its **capture profile** (resolution as displayed, frame rate, codec, HDR kind, rotation, variable frame rate, audio, size) is stored with it. A normalization plan then decides what that recording needs: tone-mapping HDR to SDR, padding portrait or odd-shaped pictures (never cropping), scaling, changing the frame rate. The output is always one format, 1080p 30 fps SDR by default (configurable) | Assume one fixed camera setting | You will not always film the same way: 4K 60 fps today, 1080p 30 fps from now on, sometimes HDR or upright, and later a second phone for another angle. Built and tested in Phase 1 (`src/shiur/capture.py`); warnings are codes that the Hebrew email templates turn into text |
| Editing | One FFmpeg pass driven by an edit list (`edl.json`): trim, overlay logos, concat intro/outro, `highpass` + `afftdn` noise reduction, two-pass `loudnorm` to −14 LUFS | Stream-copy concat of a separately rendered body | One pass avoids glitches at the joins; intro and outro are short, so re-encoding them costs little. The edit list is what a second camera will plug into later |
| Encoder | Intel Quick Sync hardware decoding and encoding (`h264_qsv`) on the HD 630, output 1080p at 30 fps (a 4K 60 fps source is scaled down and its frame rate halved), constant frame rate; automatic fallback to `libx264` | `libx264` software encoding as the default | Software encoding would take the same four cores that transcription needs, and the HD 630 can encode H.264 in hardware. Quality per file size is a little lower than `libx264` but fine for lessons. The phone now records 1080p at 30 fps, so decoding is light (Intel rates the HD 630 for hardware decoding of 4K 60 fps HEVC, which covers this with room to spare). If anyone still films at 4K 60 fps, software decoding would likely run slower than real time on this CPU (my expectation, not measured). Needs an FFmpeg build with Quick Sync support (not installed yet); Phase 0 compares both on a real lesson and keeps `libx264` if Quick Sync looks worse or will not start |
| Claude calls | Anthropic Python SDK with structured outputs (`output_config.format`); `claude-haiku-5-5` for the lesson filter, `claude-sonnet-5-5` for trim, metadata and reply parsing; style guide sent with prompt caching | Forcing a tool call to get JSON | Forced tool choice is rejected by the current Sonnet; structured outputs are the supported way and can be validated in code before anything touches YouTube. Opus 5.5 is a config switch if Hebrew quality needs it (about twice the price) |
| Playlist and rabbi detection | Claude picks from a closed catalog (`catalog.json`: rabbis, series, playlist IDs) built once from the channel | Free-form playlist names | Code rejects any playlist ID not in the catalog, which removes one class of wrong-playlist errors. "New series" is a flagged suggestion, never auto-created |
| Email transport | Gmail API on a dedicated bot account, scopes `gmail.send` + `gmail.readonly` | IMAP/SMTP with an app password on your personal account | An app password grants full mailbox access. The bot account's mailbox contains only pipeline mail |
| Reply parsing | Strip quoted text → Claude returns a structured decision with a supporting quote per item → deterministic rule engine applies it | Fixed keyword grammar | You asked for free text. The rule engine supplies the safety: publish needs Claude's "yes" **and** a publish word in your new text, a valid sender, and a matching thread. Any doubt produces a clarification email |
| Scheduling | One long-running process started by Task Scheduler "at log on", restart on failure, internal timers (device 10 s, Gmail 3 min) | A true Windows service (NSSM) | A service runs in session 0, where your user profile, credential store and toast notifications are not available |
| State | SQLite | JSON files per video | Transactions are what make restart-safety provable |
| OneDrive verification (Phase 15, optional) | Copy into the synced folder, re-hash the copy, wait until Windows reports the file as synced, then release local space | Microsoft Graph upload with server-side hash | Graph needs an Azure app registration and possibly admin consent. Trade-off: sync state is weaker proof than a server hash (Section 6) |
| Thumbnail contract | A command configured in `config.toml`, called with a request JSON, returns a response JSON | Importing the other project as a Python library | The two projects stay independent in language and release cycle |

Thumbnail contract, version 1:

```
request.json   { "contract": 1, "request_id", "lesson_code", "video_path", "transcript_path",
                 "rabbi", "series", "output_dir", "revision": 1, "feedback": "optional reply text" }
response.json  { "contract": 1, "request_id", "status": "ok" | "error",
                 "thumbnail_path": "...jpg|png, 1280x720, under 2 MB", "error": "message or null" }
```

Timeout and non-zero exit count as an error; the lesson continues with the placeholder and the email says so.

Recurring costs:

| Item | Cost |
|---|---|
| Anthropic API | The only certain recurring cost. At current prices (Sonnet 5.5: $2 in / $10 out per million tokens; Haiku 5.5: $0.10 / $0.50) a one-hour lesson costs roughly $0.25, so about $10–20/month at this volume. My estimate, not a quote |
| Local disk space | **Tight on the office PC.** C: has 152.6 GB free. The external F: has 91.9 GB free and already holds your library, so the pipeline does not use it. With the iPhone on 1080p 30 fps (chosen) a one-hour lesson is about 3.6 GB raw, roughly 66 GB of new files a week at ten lessons (my assumptions: one-hour lessons, about 3 GB per edited file), so C: lasts about 2 weeks. The old 4K 60 fps setting would have been about 270 GB a week. See default 6 in the Context section. The real size per lesson comes from the first sample video. The disk guard warns first, but a storage decision is needed before go-live |
| OneDrive storage (only if Phase 15 is built) | The same volume against your OneDrive allowance: at 1080p 30 fps (about 66 GB a week) a 1 TB allowance would fill in about 15 weeks (about 4 weeks at the old 4K 60 fps setting). Needs a retention decision or more storage |
| Cloud transcription | Zero unless the CPU benchmark fails |
| YouTube, Gmail, FFmpeg, Whisper, Task Scheduler | Free |

---

## 3. Phases

Builder key: **Main** = the strongest Claude model (design-heavy or safety-critical). **Sonnet** = routine, brief included. **Codex** reviews each finished phase; Gemini is used only for large documentation reads.

All phases through 13 use the fakes. Nothing is authorized or deployed before Phase 14.

### Phase 0 — Feasibility spikes (Main)
- **Goal:** prove the three assumptions that could change the architecture.
- **Done so far:** the PC inventory ran on the office PC on 2026-11-12 (results in the Context table and Section 6). **Order of the rest, with your OK before each install:** (1) install the Apple Devices app from the Microsoft Store and run the iPhone spike; (2) install FFmpeg (a full build with Quick Sync) and run the encode benchmark; (3) install `uv`, then run the transcription benchmark on a real lesson, which decides local versus cloud transcription.
- **Files:** `tools/check_pc.ps1` (read-only hardware and software inventory; already run on the office PC), `tools/spike_afc.py`, `tools/bench_transcribe.py`, `tools/bench_encode.py` (all three written 2026-11-12 and their logic tested, including copy-and-resume against a fake phone; none has run on real hardware yet. Install their libraries with `uv sync --group phase0`; usage is in each file's header. Each saves a report with your Windows user name masked).
- **Hand test:** plug in the phone, tap Trust, run the AFC spike; run both benchmarks on one real lesson.
- **Acceptance:** a real lesson file (about 3.6 GB for an hour at 1080p 30 fps) copies off the phone with matching size and an interrupted copy resumes, and one 4K 60 fps clip of about 24 GB is tried once as a worst case; one hour of Hebrew audio transcribes in under about 1.5 hours with readable quality (overnight batches are acceptable; slower than that triggers the options in Section 2); one hour of real 1080p 30 fps footage is encoded to the final 1080p 30 fps in under one hour and looks clean, with Quick Sync confirmed working; a short 4K 60 fps clip is also tested once as a worst case. All of this is measured on the office PC, not on a development machine. A failure switches that one choice to its alternative before anything else is built.

### Phase 1 — Skeleton, state store, orchestrator (Main) — BUILT 2026-11-12
- **Status:** built on branch `phase1-skeleton` and tested (108 tests, including 38 that kill the real process at every step and compare the result with an undisturbed run). A read-only Codex review found 14 points; the real ones are fixed: errors while committing no longer stop the orchestrator, nested transactions use savepoints, an interrupted action that cannot be checked is not repeated (the lesson halts instead), re-publishing after a cancel works, a **privacy guard** puts any video that is public without being published back to private, and a **single-instance lock** stops two runs from working on the same data folder. Added after the review: files are flushed to disk before the database records them, with a write-through rename on Windows. Also built: **capture profiles**, so recordings shot differently (4K 60 fps, 1080p 30 fps, HDR, portrait, variable frame rate, no audio, a second camera angle) each get their own stored profile and processing decisions. The ffprobe samples in the tests are hand-written, not captured from a real phone.
- **Goal:** the state machine, retry logic and fakes that everything else plugs into.
- **Files:** `config.py`, `db.py`, `models.py`, `ports.py`, `orchestrator.py`, `cli.py`, `tests/test_state.py`.
- **Hand test:** `shiur run --fake` with dummy steps; kill it mid-run; start again; `shiur status`.
- **Acceptance:** after a kill at any step, the lesson resumes at that step with no duplicate rows or files.

### Phase 2 — Ingest (Main) — PARTLY BUILT 2026-11-14 (everything except the real iPhone connection)
- **Status:** built and tested (10 tests, against a folder standing in for the phone): `ingest/folder_device.py`, `ingest/ingest.py` (`discover`, `copy_verified`, real `step_discovered`), `tests/test_ingest.py`; `Context` gained optional `device` and `ffprobe`. Covered: one lesson per video and nothing new on replug; a file still being recorded (recent or growing) is skipped; resume of an interrupted copy; exact size and sha256 check; a locked phone goes to an `on_locked` callback instead of raising; no video stream is a permanent error.
- **Still to do:** `ingest/afc_device.py` (needs the Phase 0 iPhone spike first); wiring `on_locked` to a toast and `discover` into the service loop; the real step is not yet in `build_steps` (the fake still is); real `ffprobe` path untested (FFmpeg not installed).
- **Goal:** detect the device, copy only new videos, survive unplugging and a locked phone. After each copy, probe the file with `ffprobe` and store its capture profile (`CaptureProfile.from_ffprobe` and `db.set_recording_profile` already exist); a file with no video stream is a permanent error, not a retry.
- **Files:** `ingest/folder_device.py`, `ingest/afc_device.py`, `ingest/ingest.py`.
- **Hand test:** plug in, watch new videos appear in `work\raw`; unplug mid-copy and replug; plug in again with no new videos.
- **Acceptance:** each video is copied exactly once with a verified hash; a file still being recorded is skipped until its size is stable; a locked phone raises a toast, not an error loop.

### Phase 3 — Transcription (Sonnet) — BUILT 2026-11-14; run for real on the laptop with a short synthetic clip
- **Status:** built and tested (13 tests with a fake `ffmpeg` and a stub model): `transcribe/audio.py` (`extract`: 16 kHz mono WAV, optional window, temp name then rename, skip if done, below-normal priority on Windows, no audio track is permanent), `transcribe/faster_whisper_local.py` (`FasterWhisperTranscriber`: Hebrew, VAD, word timestamps, int8 CPU; an existing valid output is returned without loading the model; a failure mid-run leaves no file; real `step_accepted`), `[transcribe]` in config (default `ivrit-ai/whisper-large-v3-turbo-ct2`, 4 threads, optional `initial_prompt` glossary), `shiur transcribe FILE --from --to`.
- **Tried for real (laptop, Shalev approved the install and the ~1.5 GB model download):** `faster-whisper` 1.2.1 and the ivrit.ai turbo model; a 13 s English speech clip (no Hebrew voice exists on the laptop) went through `shiur transcribe`: valid JSON, language `he`, 4 segments with word timestamps; 24 s including the first model load; running it again took 0 s (no work). The model even rendered the English sentence as plausible Hebrew words. Bug found and fixed: PyAV 19 broke faster-whisper's own file decoding, so the WAV is now read by us and passed as an array. `faster-whisper` and `numpy` moved to the main dependencies.
- **Tried on a real lesson (2026-11-15, laptop):** Shalev's channel lesson "הרב פרץ איינהורן — בבחינת מוסיף והולך" (25:07; audio taken with `uvx yt-dlp`, nothing installed system-wide; kept only in the scratchpad). The whole file took **1141 s, about 0.76 times real time**, on this laptop (CPU, int8, 4 threads); 433 segments, 3407 words with timestamps, 189 pauses of 0.6 s or more (so snapping cuts to pauses has plenty to work with). Quality: the Hebrew is readable and the teaching is followed correctly, with some errors: Hebrew phrases such as "מי כמוך בעמך ישראל" came out garbled ("מי כמוך ביילים אשם"), abbreviations are spelled out ("צהל" for צה"ל), a few verse words are wrong ("לסוח", "קריח"), and speakers' names are unreliable. Good enough for the filter, the trim and for titles; not good enough to quote or to publish as subtitles. The `initial_prompt` glossary is the first thing to try for names and terms.
- **Owner's choice, asked when the phone connects (added 2026-11-15; Shalev: "46 min is too long, let me choose", then "No by default, pop up a screen", then "ask the moment I connect the phone, so you know the following video transfers belong to the same connection"):** transcribing the whole lesson is optional and **No is the default**. `[transcribe] mode = "popup"` (default). A **connection** lasts from the moment the phone becomes reachable until it is unplugged (a locked phone counts as connected). The service checks presence every 3 s (`connect_check_s`; devices offer a cheap `connected()`, `FolderDevice` has one, the future iPhone adapter must too, otherwise the watcher falls back to listing the videos) and **the moment a connection starts, one window opens** (`popup_window.py`, tkinter, always on top, its own process), **in Hebrew, right to left** ("האייפון חובר. לתמלל את הסרטונים שיועתקו בחיבור הזה?"), with the time it takes (a 30-minute video: about 23 minutes). Buttons: "לא – בלי תמלול (ברירת מחדל)" (rightmost, focused; Enter and Escape also mean No) and "כן – לתמלל". The window uses Hebrew words only (an English word such as Shorts inside a wrapped Hebrew line made the reading order doubtful). The toasts for a locked phone and for a lesson waiting in `wait` mode are Hebrew too. **That one answer covers every video of the connection**, including ones found later (the video list is read every `device_check_s` = 30 s); each lesson is tagged with its answer and a connection id, and a lesson never takes the answer of a later connection. **Unplug and plug in again = a new connection and a new question.** **Closing the window, no answer within `popup_timeout_s` (120 s), no screen, or any failure all mean No** and never block the pipeline. Other modes: `"wait"` (each lesson waits for `shiur choose`, with a toast), `"always"`, `"never"`. `shiur popup-demo` opens the window to try. **Time:** on the laptop about 0.76 x the video's length (a 25-minute one took 19 minutes); the shown figure is learned from this PC's real runs. **Skipping means:** no full transcript, no automatic trim (flag `not_transcribed`), no AI titles, chapters or Shorts; the approval email says so in Hebrew and asks for a title ("כותרת משלי") and a playlist. The filter's two-minute sample is transcribed either way, because it is how a non-lesson is recognised. Built: `popup.py`, `popup_window.py`, `ingest/watcher.py` (`PlugInWatcher`, wired into `run_service` through the new `before_cycle` hook of `run_forever`), `transcribe/choice.py`, `TranscribeChoiceGate` (wait mode), `db.set_lesson_data`, `tests/test_popup.py` (16 tests), `tests/test_transcribe_choice.py`. **Tried by hand on the laptop:** the real window's Return, Escape, No, Yes and timeout (programmatically), `shiur popup-demo` (timed out to No), and the Hebrew layout was rendered to an image with `PrintWindow` and looked at (right-aligned, buttons in the right order; Shalev has not looked at it on his own screen yet). **Not tried:** a screen capture of the live screen (it failed in this session), closing it with the X itself, the service opening it for a real iPhone (needs the real phone adapter, Phase 2 `afc_device.py`, with a cheap `connected()`), a very short unplug and replug between two 3 s checks is counted as one connection, and the window appearing for a service started by Task Scheduler (it must run in the logged-in user's session, not as a hidden background session).
- **Not tried yet:** a one-hour lesson on the office PC (its 4-core i5-7500T is probably several times slower than this laptop; this laptop's 0.76 means about 46 minutes for an hour, so the office PC may need 2 to 4 hours, to be measured in Phase 0), Aramaic quotations specifically, memory on a one-hour WAV (about 230 MB as float32, expected fine), the larger `whisper-large-v3-ct2` model for comparison.

### Phase 4 — Filter (Sonnet) — BUILT 2026-11-14 (against fakes; needs Phase 3's `audio.extract` to run for real)
- **Status:** built and tested (15 tests): `filter/classify.py` (`classify`, `reject_file`, `restore_rejected`, real `step_copied`), `llm/prompts/is_lesson.md`, `[filter]` in config (`FilterConfig`, `cfg.rejected_dir`), `Context` gained `transcriber` and `llm`, `shiur requeue` now moves the files back first. Covered: too short is rejected without transcribing or asking the AI; not-a-lesson and low confidence are rejected; any AI failure or malformed answer is retryable, never a rejection; the transcript goes into the prompt as one escaped JSON string; rejected files are moved to `rejected\<code>\` with `.reason.json`, never deleted.
- **Still to do:** the real step is not in `build_steps` yet; `extract` defaults to `transcribe.audio.extract`, which is Phase 3; the AI prompt is untested against real Claude and real transcripts; the default `min_minutes = 20` and `min_confidence = 0.7` are my guesses, for Shalev to set. `shiur list --state REJECTED` is the list command (not `list rejected`).
- **Goal:** reject by length and by AI check on a transcript sample; rejected files are moved aside with a reason.
- **Files:** `filter/classify.py`, `llm/prompts/is_lesson.md`, `tests/test_filter.py`.
- **Hand test:** feed one real lesson, one 30-second clip and one non-lesson video; run `shiur list rejected`.
- **Acceptance:** the three land correctly; rejected files exist in `rejected\` with a sidecar reason; `shiur requeue <code>` returns one to the queue.

> **Brief (Sonnet), Phase 4.** Implement `src/shiur/filter/classify.py` with `classify(recording, cfg, transcriber, llm) -> Verdict`. Step 1: read duration with `ffprobe`; below `cfg.filter.min_minutes` return `Verdict(accepted=False, reason="too_short")`. Step 2: extract the window `cfg.filter.sample_start_s`..`sample_end_s` (default 60–180) with `audio.extract`, transcribe it, and call `llm.complete_json(prompt, schema)` using `src/shiur/llm/prompts/is_lesson.md`. Schema: `{"is_lesson": bool, "confidence": 0-1, "reason_he": str}`. Accept only if `is_lesson` and confidence ≥ `cfg.filter.min_confidence`; if the LLM call fails, raise a retryable error (never reject on failure). On rejection move the file to `cfg.paths.rejected`, write `<name>.reason.json`, never delete. Write the prompt in English, instructing the model that the audio is a Hebrew Torah lesson candidate and that prayers, announcements, casual talk and tests are not lessons. Tests in `tests/test_filter.py` use the fixture LLM in `src/shiur/llm/fixtures.py`. Do not modify `ports.py` or the orchestrator.

### Phase 5a — FFmpeg renderer (Sonnet) — BUILT 2026-11-14; run on real FFmpeg 9.0.2 (laptop, synthetic clips) the same day
- **Tried for real (laptop, FFmpeg 9.0.2 full build installed with Shalev's OK, synthetic `lavfi` clips):** plain 1080p30, 4K 60 fps, HDR (HLG, 10-bit HEVC), portrait, and no audio, each with intro, outro and logo. All five render to 1080p, 30 fps, square pixels, BT.709, with the right duration and **−14.0 LUFS** (−14.2 for the silent one); Quick Sync (`h264_qsv`) works on this laptop; a portrait frame was looked at: padded, not cropped, logo at the configured spot. Real bugs found and fixed: a silent body measured `-inf` and `loudnorm` refused it (now skipped); frames came out without colour tags (now `setparams`); FFmpeg 9 words the "no audio" error differently (`audio.extract` now recognises it). Regression tests added.
- **Not tried yet:** a real phone recording (only synthetic clips), variable frame rate, Dolby Vision, a long file (speed and size), HDR colour judged by eye on real footage, joins judged by ear/eye, the office PC's Quick Sync, a second camera angle.
- **Status:** built (27 tests of command text and of the render flow with a fake runner): `edit/edl.py` (EDL, validation, JSON round trip, `edl_from_trim`), `edit/audio_chain.py` (high-pass, `afftdn`, two-pass `loudnorm` to −14 LUFS / −1.5 TP, parsing the measurement), `edit/render.py` (`build_graph`, `build_command`, `render`: measure, then encode; `h264_qsv` with automatic fallback to `libx264`; temp name then rename; skipped when the output's `.sha256` sidecar still matches), `[edit]` in config (logo positions are placeholders). Frame rate is reduced first, then HDR is tone-mapped (`zscale`+`tonemap`, hable), then scale (or scale-and-pad, never crop), square pixels. A source with no audio gets matching silence. A graph label checker in the tests verifies every stream is defined once and used once.
- **Still to do (important):** run it for real. The plan's acceptance needs real FFmpeg on matching samples (4K 60 fps, HDR, portrait, variable frame rate, no audio), checking logo positions, clean joins, −14 LUFS ±1 and Quick Sync. Expect small fixes to the filter text. Also: the real step (`TRIM_PLANNED → EDITED`), intro, outro and logo files (placeholders), and the multi-angle case (only segments from one source are exercised).
- **Goal:** turn an edit list into the finished video.
- **Files:** `edit/edl.py`, `edit/render.py`, `edit/audio_chain.py`, `tests/test_render.py`.
- **Hand test:** render a 3-minute sample with placeholder logos, intro and outro; watch it; check loudness with `ffmpeg -af ebur128`.
- **Acceptance:** logos sit at the configured positions; the joins are clean; integrated loudness is −14 LUFS ±1; an HDR or portrait source produces a correct SDR 1080p file; re-running skips existing output.

> **Brief (Sonnet), Phase 5a.** Implement `src/shiur/edit/edl.py`, `render.py`, `audio_chain.py`. `edl.json` schema: `{"version":1,"segments":[{"source":"A","in":float,"out":float}],"intro":path,"outro":path,"logos":[{"path","x","y","width","opacity"}]}` where x/y/width are fractions of frame size. `render(edl, sources, out_path, cfg)` takes the `NormalizationPlan` that `shiur.capture.plan_normalization` already produces for each source (read its docstring: it decides tone-mapping, padding for portrait or odd shapes without ever cropping, downscaling and frame-rate change; you only turn those decisions into FFmpeg filters, and each must be tested on a real FFmpeg with matching sample files: 4K 60 fps, HDR, portrait, variable frame rate, no audio) and builds one FFmpeg command with `filter_complex`: trim each segment, scale/pad to 1920x1080, force constant `cfg.edit.fps`, set SAR 1, overlay each logo, concat intro + body + outro (video and audio). If `ffprobe` shows transfer `smpte2084` or `arib-std-b67`, insert `zscale`+`tonemap` to BT.709 before overlays. Audio for the body: `highpass=f=80`, `afftdn` with strength from config, then two-pass `loudnorm` (first pass measures, second applies measured values) to I=−14, TP=−1.5; intro and outro are loudness-matched to the same target. Encode with the encoder named in config (`h264_qsv` by default on the office PC, with automatic fallback to `libx264` if it fails to initialize; quality and preset from config), `yuv420p`, AAC 192k, `+faststart`. Write to a temp name and rename atomically; skip if the output exists and its recorded sha256 matches. Return the intro duration and body duration (needed for chapter offsets). Logo positions are placeholders in config until the real layout arrives. Tests generate synthetic clips with `lavfi` sources. Do not call any LLM or the database.

### Phase 5b — Trim planner (Main) — BUILT 2026-11-14 (against fakes)
- **Status:** built and tested (19 tests, including a 300-round random check that no word on the lesson side of the AI's boundary is ever cut): `edit/trim_planner.py` (`plan_trim`, `TrimPlan`), `llm/prompts/trim.md`, `[trim]` in config (`TrimConfig`). The AI reads only the first and last 10 minutes and gives a start and end with a confidence each; code then moves each cut to a real pause between words (start earlier, end later, within 20 s). Not sure, no pause near, or a plan that keeps under half the video: that side is not cut and a flag is returned (`low_confidence_start/end`, `no_pause_near_start/end`, `implausible_trim`) for the email. A broken AI answer is retryable, never a silent "no trim".
- **Still to do:** the real step (writes the EDL; waits for Phase 5a); pauses come from the transcript's word gaps, not from audio silence detection (that needs FFmpeg); the prompt is untested against real Claude; the three-real-lessons hand test.
- **Goal:** propose lesson start and end from the transcript, snapped to silence.
- **Files:** `edit/trim_planner.py`, `llm/prompts/trim.md`.
- **Hand test:** run on three real lessons; compare the proposed cut points with where you would cut.
- **Acceptance:** no proposed cut removes lesson speech in the test set; low confidence yields "no trim" plus a flag in the email.

### Phase 6 — Metadata generation (Main) — BUILT 2026-11-14 (against fakes; `tools/build_catalog.py` not built)
- **Status:** built and tested (35 tests): `metadata/catalog.py` (closed catalog, `catalog.json` format in its docstring), `metadata/chapters.py` (`final = intro + raw − trim_start`, first chapter at 00:00, at least 3, at least 10 s apart), `metadata/style_guide.py`, `metadata/generate.py` (`generate_metadata`), `llm/prompts/metadata.md`, `tools/build_style_guide.py` (title list in, `STYLE_GUIDE.md` out). Broken AI answers (titles not three, repeated, over 100 characters or with `<>`; unusable chapters; empty description) are retryable. Ids outside the catalog are dropped with a flag (`rabbi_not_in_catalog`, `series_not_in_catalog`, `playlist_not_in_catalog`), also `low_confidence_playlist`, `playlist_from_series`, `playlist_differs_from_series`. A new series is only a suggestion. Shorts outside the kept part or not 15 to 60 s are dropped.
- **The owner chooses the title; the playlist is worked out from it and learned (added 2026-11-15, Shalev: "let me choose the name, afterwards try to figure the right playlist by the name I chose, study them along the way"):** `metadata/playlist_learning.py` (`predict_playlist`, `evaluate`) compares a title with every earlier choice, the playlist names and the series names (Hebrew-aware: no vowel marks or quotes, final letters unified, up to two prefix letters stripped, rarer words weigh more, three-letter pieces catch related forms such as ברכה and ברכות), and suggests a playlist only when the evidence is strong and clearly ahead of the runner-up; otherwise it stays silent. No AI, no network, always from the closed list. **Flow:** when the owner writes a title of their own and no playlist is offered (for example after skipping transcription), `approval/apply.py` stores the suggestion as the offered playlist and the confirmation email says so in Hebrew with the similar earlier titles it relied on ("כדי לאשר כתבו ‘פלייליסט בסדר’"). **It is only a suggestion**: the playlist is applied, and publishing allowed, only after the owner confirms it (the existing rule), and it never overrides a playlist the AI offered or the owner named. **Learning:** every title+playlist pair the owner has confirmed is stored (`title_history` table, one row per lesson, a later choice replaces the earlier one, a repeated email learns nothing twice); the owner's own playlist beats the suggestion. `shiur learn FILE [--catalog catalog.json]` teaches it from past titles (title, TAB, playlist name or id per line), `shiur learn --catalog ... --check` measures, leave-one-out, how many of the owner's past titles it would have guessed right, wrong or left to him, and plain `shiur learn` shows what has been learned. Tests: `tests/test_playlist_learning.py`, `tests/test_playlist_flow.py`. **Not tried on real data**: it has only been checked on titles written for the tests. Run `--check` once the channel's titles are imported (Phase 14), and tune `min_score` / `min_margin` there. An AI-assisted second opinion (the few most similar earlier titles shown to Claude) is possible later, only if the plain method proves too weak.
- **Still to do:** `tools/build_catalog.py` and the first `catalog.json` and `STYLE_GUIDE.md` (need your titles and playlists; live channel in Phase 14); the real step (needs the EDL from Phase 5a for intro length); the Hebrew-quality hand test on five past lessons (needs real Claude); the style guide is not sent with prompt caching (the `LLM` port has no such option yet).
- **Goal:** rabbi, series, playlist, three titles, description with chapters, Shorts moments, all in polished Hebrew.
- **Files:** `metadata/catalog.py`, `metadata/style_guide.py`, `metadata/generate.py`, `metadata/chapters.py`, `tools/build_catalog.py`, `tools/build_style_guide.py`, `STYLE_GUIDE.md`.
- **Hand test:** generate for five past lessons and compare with the titles you actually used. The style guide is first built from a pasted or exported title list; the live-channel version comes in Phase 14.
- **Acceptance:** output passes schema checks (title ≤ 100 characters, playlist ID in catalog, first chapter at 00:00, at least three chapters, chapter times converted with `final = intro_duration + raw − trim_start`); you rate the Hebrew acceptable on at least four of five.

### Phase 7 — Thumbnail contract and placeholder (Sonnet) — BUILT 2026-11-14
- **Status:** `src/shiur/thumbnail/` (`contract.py`, `external.py`, `placeholder.py`) and `tests/test_thumbnail.py`, passing. Not committed yet.
- **Still to do:** the hand test with a real video and a real error script; the placeholder needs FFmpeg, which is not installed on the office PC yet.
- **Goal:** the contract in Section 2, an external-command adapter, and a placeholder.
- **Files:** `thumbnail/contract.py`, `thumbnail/external.py`, `thumbnail/placeholder.py`, `tests/test_thumbnail.py`.
- **Hand test:** run with the placeholder; then point the config at a small script that returns an error.
- **Acceptance:** valid image on success; on error or timeout the lesson continues and the error is recorded.

> **Brief (Sonnet), Phase 7.** Implement the thumbnail contract exactly as specified in PLAN.md Section 2 ("Thumbnail contract, version 1"). `contract.py`: dataclasses and JSON (de)serialization with validation for request and response. `external.py`: `ExternalThumbnailProvider` writes `request.json` into a fresh directory, runs the command from `cfg.thumbnail.command` with the request path as its only argument, waits up to `cfg.thumbnail.timeout_s`, reads `response.json`, and validates that the image exists, is JPEG or PNG, 1280x720, under 2 MB. Timeout, non-zero exit, missing or invalid response all return a `ThumbnailError` value (do not raise). `placeholder.py`: `PlaceholderThumbnailProvider` grabs a frame at 20% of the video with FFmpeg, scales to 1280x720, overlays the two logos from config, saves JPEG. No text rendering. Both implement `ThumbnailProvider` in `ports.py`. Tests cover success, timeout, bad JSON and oversize image using small stub scripts.

### Phase 8 — YouTube adapter (Main) — BUILT 2026-11-14 (real client untested until Phase 14)
- **Status:** `src/shiur/youtube/` (`client.py`, `http.py`, `quota.py`), the fake YouTube server in `tests/fake_youtube.py`, the in-memory fake in `src/shiur/fakes/video_host.py` (not `youtube/fake.py` as first planned), and `tests/test_youtube.py`, passing. Not committed yet.
- **Still to do:** the real client has only run against the fake server; first real use is Phase 14. Kill-mid-upload hand test not done by hand.
- **Goal:** fake and real `VideoHost`: resumable private upload, update, playlist add, thumbnail set, privacy change, quota ledger.
- **Files:** `youtube/fake.py`, `youtube/client.py`, `youtube/quota.py`.
- **Hand test:** against the fake: upload, kill mid-upload, restart; confirm one video record.
- **Acceptance:** exactly one video per lesson after any crash point; the quota ledger blocks an upload that would exceed the daily budget and schedules it for the next day. The real client is written but first exercised in Phase 14.

### Phase 9 — Approval email (Sonnet) — MOSTLY BUILT 2026-11-14 (everything except the real Gmail connection)
- **Status:** `src/shiur/mail/` composes three Hebrew emails, all in one thread: the numbered **approval** email (seven sections, right-to-left, text and HTML versions, inline thumbnail, a "reply above this line" marker, a worked example reply, and from the second version a "what changed" box), a **clarification** email (every reason the reply policy can give has Hebrew wording, enforced by a test), and a **confirmation** email stating what was understood and done. All wording is in `templates/`; a test checks that no Hebrew appears in the Python. Subjects, Message-IDs and the quoting behaviour are tested, including a round trip: our own email quoted back by a reply is never mistaken for the owner's words. The fake mailbox also reads replies dropped into an inbox folder (UTF-8 `.txt`, with headers), end to end through the reply handler. Jinja2 was added as a dependency.
- **Still to do:** the Gmail adapter itself (sending, polling, reading the real `Authentication-Results` header). It cannot be tested without the accounts, so it waits for the final setup. Wiring "send a clarification or confirmation email after each reply" into the state machine is a small follow-up. The Hebrew wording has not yet been read by a native speaker; it should be, before go-live.
- **Goal:** compose and send the seven-section Hebrew email; file-based and Gmail mailboxes. The email also tells you, in Hebrew, anything unusual about how the lesson was shot (the warning codes in `lesson.data["warnings"]`: HDR converted, portrait padded, no sound, heavy source, and so on).
- **Files:** `mail/compose.py`, `mail/templates/approval.html.j2`, `mail/file_mailbox.py`, `mail/gmail.py`, `tests/test_mail.py`.
- **Hand test:** open the generated `.html` from the outbox folder on PC and phone.
- **Acceptance:** right-to-left layout is correct with mixed numbers and English; subject contains the lesson code; thumbnail shows inline; sending twice for the same proposal version produces one message.

> **Brief (Sonnet), Phase 9.** Implement `src/shiur/mail/compose.py`, `templates/approval.html.j2`, `file_mailbox.py`, `gmail.py`. `compose.approval(lesson, proposals) -> EmailMessage` builds a multipart message: subject `[{lesson.code}] לאישור: {working title}`, HTML body `dir="rtl" lang="he"` with numbered sections in this order: 1 video name + private preview link, 2 playlist, 3 three titles, 4 thumbnail (inline CID image), 5 description, 6 Shorts moments with timestamps, 7 publish yes/no, then a short line explaining how to reply and the trim points used. Also include a plain-text alternative. Set a deterministic `Message-ID` from lesson code + proposal version so duplicates can be detected. All Hebrew strings live in the template, none in Python. `FileMailbox` implements `Mailbox` from `ports.py`: `send()` writes `.eml` and `.html` into `cfg.mail.outbox_dir`; `fetch_new()` reads `.txt` files from `cfg.mail.inbox_dir` whose first line is the subject. `GmailMailbox` implements the same protocol with `google-api-python-client` (`users.messages.send`, `users.messages.list` with a subject query, `users.messages.get`), loading credentials through `src/shiur/secrets.py`; it must return sender address, `Authentication-Results` header, thread ID, message ID and body. Do not write any OAuth flow or setup code. Tests use `FileMailbox` only.

### Phase 10 — Reply handling (Main) — BUILT 2026-11-12 (the core; email transport is Phase 9)
- **Status:** `src/shiur/approval/` is built and tested. Claude reads the reply into structured data; plain code decides. **A publish needs all of these together:** the sender is the owner and the mail passes DMARC; the lesson is waiting for a reply and the reply answers the latest email; Claude says "publish" and quotes words that really occur in the reply; the plain words contain a clear instruction (no negation, hedge, question, condition or "I'll do it myself", in Hebrew or English); title, playlist and thumbnail are approved; nothing was rejected in the same reply. Anything doubtful becomes a clarification question and nothing is applied. Unknown senders are ignored without a reply.
- **Decisions I made (change them if you disagree):** a held publish ("Thumbnail no. Publish.") does not carry over to the next version, so each new email asks again; description and Shorts do not need explicit approval to publish, title, playlist and thumbnail do; when a sentence mixes "publish" with any hedge word the plan holds it, because a false hold costs one question and a false publish costs a public video.
- **Tested:** 65 replies (24 genuine instructions, 29 hedged, 12 silent) each plain and under four kinds of quoted original (Gmail English, Gmail Hebrew, our own marker); a hostile AI that always says "publish" and one that always says "no" can never make a hedged reply publish; forged senders, DMARC failure, stale threads, replies processed twice, an AI that is down, garbage from the AI; invisible characters (zero-width, vowel points, full-width letters) cannot hide a negation. Nine safety rules were each switched off in turn and the tests caught every one.
- **Independent review (Codex), 2026-11-14:** 11 findings, all checked against the code, all real, all fixed and each now has a test: (1) every verdict must quote words that name its item, so an AI cannot build approvals out of the word "Publish"; (2) the words are read independently, so a rejection the AI forgot ("Thumbnail no") stops the publish; (3) only imperative forms count ("Unpublish", "published", "פרסמתי", "אפרסם" do not), and EVERY sentence that mentions publishing must be a clean command, so "Publish. Actually, don't publish." is not one; (4) modal and unpunctuated forms ("Should we publish", "Please avoid publishing") are held; (5) forwarded-message and Outlook header blocks are cut like other quotes; (6) a reply must name the latest of our emails in `In-Reply-To` and match the mail thread when known; (7) DMARC is read strictly: exactly one result, a pass, for the sender's own domain, optionally from one trusted receiver (`trusted_authserv`); (8) the sender must be exactly one valid address; (9) the reply goes into the AI prompt as an escaped JSON string; (10) words that mix alphabets (a Cyrillic "о" inside "don't") make the reply unclear; (11) the test corpus now separates "clear instruction" from "instruction plus a rejected item". The break-tests grew from 9 to 19 and caught every one (one gap, an authenticated stranger, was found by them and closed).
- **Known costs of being cautious:** "You can publish", "I want you to publish" and a sentence like "Title 2 and thumbnail no" in one breath may get a clarification question where a human would not need one. Approving by number alone ("2") needs the word "title". A reply that approves "everything" without naming the items holds the publish and asks which.
- **Regeneration (BUILT 2026-11-15):** `step_revising` in `steps/real_steps.py`. Redoes only the rejected items: title, description, Shorts and playlist through the AI (the owner's words are passed in as data), the thumbnail through the thumbnail provider. Each version is stored (`metadata.v{n}.json`) before the email is sent, so a crash cannot make the stored version differ from the emailed one; the next email is threaded under the first. A rejected trim IS redone (BUILT 2026-11-16, Shalev's choice): REVISING -> TRANSCRIBED with `data.retrim`; the trim planner gets the owner's words and the earlier cut (the never-cut-lesson-speech rules and pause snapping still apply), the video is rendered again and uploaded as a NEW video (YouTube cannot replace a file; code `CODE-rN`, action key `upload:CODE:rN`); the old video stays private and the email says to delete it; title, playlist and thumbnail are kept, description/chapters/Shorts are made again for the new cut, and other items rejected in the same reply are applied in the same next email. With no transcript the AI is not asked (the email says so). Tests: `tests/test_revising.py`, and REVISING is in the kill-and-resume test.
- **Not proven:** how well Claude reads real replies (no API access yet; see Section 6, item 16). The DMARC check trusts the header the Gmail adapter passes in: it must pass only the header added by Google's own receiving server (Section 6, items 17 and 18).
- **Goal:** interpret replies, apply changes, regenerate rejected items, publish only on explicit instruction.
- **Files:** `approval/reply_parser.py`, `approval/policy.py`, `approval/apply.py`, `llm/prompts/parse_reply.md`, `tests/replies/*.txt`.
- **Hand test:** drop reply files into the inbox folder: your example reply, a custom title, "thumbnail no" only, a vague "looks fine", a reply containing "don't publish yet", a reply from an unknown sender.
- **Acceptance:** a test set of at least 40 Hebrew and English replies yields zero false publishes; vague replies produce a clarification email; a forged sender is ignored and logged; every applied change is followed by a confirmation email stating what was understood.

### Phase 11 — Disk guard (Main; replaces the earlier archive phase, which moved to Phase 15) — BUILT 2026-11-14
- **Status:** `src/shiur/storage/disk_guard.py`, `[disk]` in `config.example.toml`, wired into `shiur run --fake` and `shiur service` through the orchestrator's new `gates`. Pauses ingest (DISCOVERED) and rendering (TRIM_PLANNED) below 2.5x the largest file, warns below 5x; resumes by itself. `tests/test_disk_guard.py`, passing. Not committed yet.
- **Still to do:** the hand test on the real disk; the digest line for disk space is part of Phase 12's digest.
- **Goal:** keep the PC from filling up while nothing is deleted automatically.
- **Files:** `storage/disk_guard.py`, a free-space line in the digest, thresholds in `config.toml` (pause new ingest and renders when free space is below 2.5 times the largest expected file, warn at twice that; the largest expected file comes from the sample video, about 3.6 GB for an hour at 1080p 30 fps).
- **Hand test:** set the thresholds above the current free space and watch the warning, then the pause; lower them and watch it resume.
- **Acceptance:** at the warning level a toast and a digest line appear; at the pause level ingest and rendering stop with no half-written files and resume by themselves when space returns; no code path in the pipeline deletes a recording, a rendered video or a rejected file.

### Phase 12 — Service wrapper and notifications (Sonnet) — BUILT 2026-11-14 (not tried on the office PC)
- **Status:** `service.py` (`shiur service`), `notify.py` (toast with `winotify`, Hebrew digest), `quiet.py` (Shabbat/Yom Tov via `hdate`, Ra'anana), `logging_setup.py`, `power.py` (keep awake), `tools/install_task.ps1` and `tools/remove_task.ps1`, `tests/test_service.py`, passing. Single instance uses the existing file lock (`locking.py`) instead of a named mutex. The orchestrator gained `gates` and an `on_busy` hook. Not committed yet.
- **Still to do:** not tried for real: the scheduled task (reboot, restart within a minute), a visible toast, the PC really staying awake. The digest is now sent on a schedule (2026-11-16: `notify.DigestSchedule`, `[digest]` in config: daily after 08:00 local, the weekly one on Sundays, never in quiet hours, once per day even across restarts); it still needs real mail addresses in config (Phase 14).
- **Goal:** auto-start, keep the PC awake while work is queued, logs, toasts, digests, quiet windows.
- **Files:** `service.py`, `notify.py`, `logging_setup.py`, `quiet.py`, `tools/install_task.ps1`.
- **Hand test:** reboot the PC and check the process is running; queue a job and confirm the PC does not sleep; check the digest in the outbox.
- **Acceptance:** the process restarts within a minute of being killed; one instance only; logs rotate.

> **Brief (Sonnet), Phase 12.** Implement `src/shiur/service.py` (entry point `shiur service`): take a single-instance lock via a named Windows mutex, configure rotating file logging under `%LOCALAPPDATA%\ShiurPipeline\logs`, then call `orchestrator.run_forever()`. While the orchestrator reports queued work, call `SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)` and clear it when idle. `notify.py`: `toast(title, body)` using a Windows toast library, and `digest(kind)` that builds a Hebrew summary (waiting for approval, rejected, failed, copied and verified on the PC so safe to clear from the phone, plus free disk space) and sends it through the `Mailbox` port. `quiet.py`: `is_quiet(now, cfg) -> bool` true during Shabbat and Yom Tov for the configured location using a Hebrew calendar library, plus optional fixed hours from config. `tools/install_task.ps1`: register a Task Scheduler task that runs `shiur service` at logon of the current user, restarts on failure every minute up to 999 times, no execution time limit, does not stop on battery; a second script removes it. Do not change orchestrator logic. Tests cover `is_quiet` with fixed dates and the single-instance lock.

### Phase 13 — Local dress rehearsal (Main) — FIRST RUN DONE 2026-11-14 (laptop, synthetic clip; not the full acceptance)
- **Built:** `steps/real_steps.py` (`build_real_steps`: real DISCOVERED, COPIED, ACCEPTED, TRANSCRIBED (trim plan + EDL), TRIM_PLANNED (render), EDITED (private upload through the port), UPLOADED_PRIVATE (metadata + thumbnail), READY_FOR_REVIEW (the real Hebrew approval email)); `Context` gained `catalog`, `style_guide`, `thumbnails`; `[mail]` and `intro_path`/`outro_path`/`logo_path` in config; `tests/test_real_steps.py` (3 tests, without FFmpeg or Whisper).
- **Rehearsal run (a script kept outside the repo):** an 80 s synthetic lesson on a folder standing in for the phone went through ALL those steps with **real FFmpeg, real Whisper (ivrit.ai turbo), real ingest, render, thumbnail and email**, a scripted AI, and fake YouTube and Gmail: 8 steps, 184 s, ended in AWAITING_REPLY with no error. The AI's start cut at 14.0 s snapped to 12.68 s at a pause; chapters began at 00:00; the email was read and is correct Hebrew. It found two email template bugs (line breaks swallowed after the playlist list and the Shorts list), fixed with a regression test.
- **Kill-and-resume with the real steps (2026-11-15):** `tests/real_rig.py` (a deterministic stand-in of the whole pipeline: real ingest, filter, transcription step, trim planner, EDL, metadata, thumbnail, approval email, orchestrator and database; stand-ins only for FFmpeg, the Whisper model, the AI, YouTube and Gmail; three videos, one a non-lesson) and `tests/test_crash_real.py`: the process is killed with `os._exit` at each of 9 states x 4 moments (before the step, after its effect, before and after the commit) and then resumed; the result must equal an undisturbed run in every database row, artifact hash, video, email and send attempt, with no `.tmp` or `.part` file left. **38 scenarios pass.** It found one real bug, now fixed with regression tests: killed right after a rejected video was moved aside (before the database recorded it), the resumed run could not find the video and halted the lesson; the step now finishes the rejection from the reason file. Also: the reason file now stores the original path relative to the data folder. Crash points ("after_effect") were added to the real steps. **What this does not prove:** the stand-ins hide anything FFmpeg or Whisper do mid-run (a real FFmpeg killed mid-render leaves a temp file that the next run overwrites, by design, but it has not been tried).
- **Done since (2026-11-15/16):** REVISING and PUBLISH_APPROVED are real steps too (`step_revising`, `step_publish_approved`: approved title, description, playlist and thumbnail go on the private video, then it is made public) and both are in the kill-and-resume test (REVISING among the killed states; the test also checks what ended up on each video); `shiur service --real` builds the real context (`[source]` config) and uses `build_real_steps`.
- **Reply reading (2026-11-16):** the service now fetches the owner's replies (`approval/poller.py`), applies them and sends the confirmation or question; before this nothing read the inbox. A rejected trim is now redone as a new video (see Phase 10).
- **Not done:** the reply half was not run through the real steps with a real AI (the poller is tested with a scripted AI); the real iPhone, real Gmail and real YouTube (Phase 14); the AI is scripted, not real Claude (`shiur service --real` refuses to start until there is one); real Hebrew speech and a one-hour lesson; the service has not run for real under Task Scheduler.
- **Goal:** the full flow on fakes with real video, plus forced crashes.
- **Files:** `tools/chaos_test.py`, `docs/RUNBOOK.md`.
- **Hand test:** process three real lessons from the phone to "published" in the fake; approve by dropping reply files.
- **Acceptance:** the chaos script kills the process at every step for one lesson and the final state shows one upload, one email per version, one publish, no lost files.

### Phase 14 — Production setup and supervised go-live (Main, with you)
- **Goal:** the one-time setup in Section 5, then three real lessons end to end.
- **Acceptance:** three lessons published correctly from real email replies; a reboot mid-pipeline recovers; the pipeline deletes nothing.

### Phase 15 — OneDrive archive and cleanup (optional, last; Main)
Built only if you want it after the system has run for a while. Everything above works without it.
- **Goal:** copy originals and edited files to the OneDrive folder, verify, and delete the local copies only when verified and the video is approved.
- **Files:** `archive/onedrive.py`, `archive/cleanup.py`; the `Archiver` interface already exists. A plain-folder archiver (for example an external disk) uses the same interface and is the quick alternative.
- **First step:** test whether Windows file attributes reliably show "upload finished" on this OneDrive version (Section 6, item 9); if not, use Microsoft Graph or a fixed local retention period instead. Also check the OneDrive storage quota.
- **Hand test:** with a plain folder as the fake: archive, corrupt the copy, re-run; try cleanup on an unapproved lesson.
- **Acceptance:** a hash mismatch blocks deletion; an unapproved or unverified lesson is never deleted; rejected videos are archived too, never deleted; existing local lessons are archived in a one-time backfill that can be stopped and resumed.
- **Note (Phase 16):** `work/<code>/transcript.json` (raw timeline, with `engine`/`model`) must be archived and never deleted: subtitles, Shorts and summaries (Phases 17-19) need it.

### Phase 16 — Cloud transcription with Google Speech-to-Text, next to the local engine (Main) — PLANNED 2026-11-22 (approved by Shalev; no code yet; waiting for "continue")
- **Goal:** a second `Transcriber` engine, chosen by one line (`[transcribe] engine = "local" | "google"`, default local). It writes the same `transcript.json` (segments + words, raw timeline) as `faster_whisper_local.py`, so filter, trim planner, metadata and edges mode see no difference. Local stays for the day a strong GPU PC arrives.
- **Decisions (Shalev):** OAuth like YouTube/Gmail (`shiur auth gcloud`, scope `cloud-platform`, no new library); short audio (filter sample, edges) uses sync `Recognize` in pieces of up to 55 s, no bucket; full lessons use standard batch, `dynamic_batch = true` optional; the existing GCP project.
- **Facts checked against Google's docs 2026-11-22:** chirp_3 `iw-IL` is Preview, regions `us`/`eu` only; BatchRecognize takes `gs://` only; **20 min per file with word timestamps**; adaptation up to 1,000 phrases; dynamic batching supported. **Changed from the brief: BatchRecognize allows 5 files per request (15 before, going to 1), so one request per piece.** Sync Recognize: 1 min / 10 MB, inline. **Not verified:** the chirp_3 price, FLAC via `autoDecodingConfig`, whether `operations.list` shows the file URI (step 1 checks). `silencedetect` does not exist in the project yet (the trim planner uses word gaps).
- **Config:** `[transcribe.google]` with `project_id`, `location` (eu), `bucket`, `model` (chirp_3), `language` (iw-IL), `dynamic_batch`, `piece_minutes` (15), `sync_max_minutes` (6), `extra_phrases`, `poll_seconds` (30).
- **Flow (full lesson):** silencedetect, pieces of at most 15 min cut at pauses (FLAC mono 16 kHz) → upload to `gs://bucket/CODE/pieceN` with `ifGenerationMatch=0` → `ActionLog.perform("stt:CODE:N")` submits one BatchRecognize per piece, operation name saved before any wait (`<out>.stt/state.json`) → poll; not done raises new `errors.StillProcessing(retry_in)` (waits without using attempts, like `DeviceGone`) → each piece's result in its own file, object deleted from the bucket → merge with time offsets → `transcript.json`. Unfindable operation after a crash: resubmit (at worst one extra piece charge), logged. Bucket lifecycle rule (1 day) as a safety net.
- **Errors:** no connection → `NetworkDown`; 401 → invalidate and retry once; `invalid_grant` → `SignInExpired`; 403 (API off, no billing, no bucket access) and 400 → `PermanentError` saying what to enable; 429/5xx/408 and operation codes 14/4/13 → `RetryableError`.
- **Files:** new `transcribe/silence.py`, `transcribe/gcs.py`, `transcribe/google_stt.py`, `tests/fake_google_cloud.py`, `tests/test_silence.py`, `tests/test_google_stt.py`, `tools/compare_transcripts.py`; changed `config.py`, `config.example.toml`, `errors.py`, `orchestrator.py`, `context.py` (`build_transcriber` by engine), `oauth.py`, `cli.py` (`auth gcloud`, `transcribe --engine`), `transcribe/choice.py` (speed ratio per engine), `doctor.py` (offline config checks; `--online`: bucket + a 1 s sync Recognize), `docs/GO_LIVE.md` (enable APIs, EU bucket, billing, 1-day lifecycle rule, budget alert, OAuth publishing status, `auth gcloud`).
- **Work order:** 1 verify the REST reference (fields, offsets, FLAC, price, URI in operations); 2 silence + tests; 3 config + `StillProcessing` + orchestrator; 4 gcs + fake; 5 sync path; 6 batch path + crash/resume tests; 7 `auth gcloud`, context, doctor; 8 GO_LIVE, full `uv run pytest`, docs; 9 Shalev sets up GCP, `doctor --online`; 10 comparison on the Rav Peretz Einhorn lesson in `phone_folder` (local vs google: names, terms, time, cost, cut points) with `tools/compare_transcripts.py`.
- **Cost (unverified price):** 1,300-3,250 min/month; standard about $21-52, dynamic about $4-10, plus about $1-2 for filter samples; edges mode cuts lesson cost about 80%.
- **Risks:** Hebrew is Preview and word timestamps degrade accuracy (the experiment decides; local is the fallback); shrinking batch limits; a cut in mid-word without a nearby pause; broad OAuth scope; OAuth app in Testing expires every 7 days; a budget alert does not stop spending (a daily-minutes guard is possible, not in this phase).
- **Acceptance:** with fakes: same JSON schema from both engines, edges and filter sample work with google, a crash at any point never submits twice, bucket emptied, every error class mapped. Live: `doctor --online` passes and the comparison report is read by Shalev.

### Phases 17-19 — built on the transcript (designed only, separate future steps)
- **17 YouTube subtitles:** edited time = raw time − cut start + intro length, only words inside the kept range (from `transcript.json` + `edl.json`), split into lines, uploaded as a caption track (Hebrew RTL). Needs word timestamps (why the format is fixed in Phase 16).
- **18 Shorts generator:** the AI picks moments from the transcript; cut from the raw recording by word times; 9:16.
- **19 Lesson summaries:** from the full transcript, into the description, the email or a page.

### Later — Second camera (design only)
The pieces already in place: `recordings` rows per angle, ingest keyed by device UDID, and a renderer that consumes an edit list. The later work adds a sync module (audio cross-correlation gives the offset between phones) and an angle-switching module that writes a multi-angle edit list. Nothing in Phases 1–13 needs to change shape.

---

## 4. Risks

| Failure mode | Detection | Handling |
|---|---|---|
| Phone locked or not trusted | AFC returns a lock or pairing error | Toast "unlock the phone"; retry every 10 s; no state change |
| Cable pulled mid-copy | Read error or size mismatch | Partial file kept; copy resumes from where it stopped on reconnect (BUILT 2026-11-15: the last 8 MB are copied again, since after a power cut the tail can be wrong while the length is right); while the phone is away the lesson just waits (no failed attempt, never halted); size, and hash when the source gives one, checked at the end |
| File still being recorded | Size or modified time changes between two polls | Skipped until stable |
| PC asleep or restarted | Process start-up scan finds unfinished steps | Sleep blocked while work is queued; unfinished steps re-run from their last committed state |
| PC restarts and nobody is signed in (power cut, or a Windows Update restart on Home edition) | Daily digest missing | The system starts when you sign in, so decide on Windows auto-logon in setup, and set active hours so updates avoid lesson time. Unfinished work resumes by itself |
| Disk full | Free-space check before every copy and render (needs 2.5× the file size) | Pause when free space is below 2.5 times the largest expected file, and warn at twice that (Phase 11): about 10 GB and 20 GB at the chosen 1080p 30 fps setting (about 60 GB and 120 GB if anyone films 4K 60 fps). Resumes when space returns. Nothing is deleted automatically. At 1080p 30 fps C: lasts about 2 weeks, so the storage decision in the Context section is still needed before go-live |
| Windows 11 on a CPU Microsoft does not officially support (7th-generation Intel) | A future Windows feature update fails or is blocked | Not checked in Microsoft's documentation, from a search result only. Keep the PC's current Windows version working, avoid forcing upgrades, and test the pipeline after each Windows update |
| Transcription too slow for the weekly volume | Phase 0 benchmark, then the queue length shown in `shiur status` | Smaller model, overnight processing, or cloud transcription (Section 2). Lessons wait in the queue; nothing is lost |
| Upload fails | HTTP error or timeout | Resumable session continues; exponential backoff; `NEEDS_ATTENTION` after N attempts |
| Duplicate upload after a crash | Session status query plus lesson-code lookup in the channel's uploads | Existing video adopted, no second upload |
| YouTube quota exhausted | Local ledger and `quotaExceeded` error | Unlikely at this volume (100 uploads/day; 10,000 units/day for everything else, about 150–250 units per lesson). If hit, work queues for the next Pacific-time day |
| **Upload goes public by accident** | Since 2 Nov 2026 the API default for a missing privacy field is `public` | Every upload sets `privacyStatus: private` explicitly; the adapter refuses to send a request without it; after upload the status is read back, and a non-private video is set private at once and reported |
| OAuth token expired or revoked | 401 / `invalid_grant` | Pipeline pauses external steps, toast + digest, `shiur auth` to re-authorize |
| Wrong playlist | Playlist ID validated against the catalog; low confidence flagged | Playlist is applied only after your approval; reply "playlist: X" corrects it |
| Wrong rabbi or series | Confidence score from Claude | Shown in the email; low confidence is marked "please check" |
| Misread reply | Per-item supporting quote; rule engine cross-check; confirmation email | Publish needs two independent signals; optional 10-minute grace period before going public, during which "בטל" cancels; after that, "בטל" returns the video to private |
| Ambiguous reply | Claude lists ambiguities, or rule engine and Claude disagree | Clarification email; nothing applied |
| Forged or stray email | Sender allow-list, DMARC pass, thread match, lesson code | Ignored and logged |
| Quoted text misread as instructions | Quote stripping before parsing | Only the new text is parsed |
| Trim cuts lesson content | Low confidence, or cut lands inside speech | Conservative padding; trim points shown in the email; "start at 2:50" re-renders and re-uploads; the old private upload is removed only after the new one is approved |
| Lesson wrongly rejected | Rejected list in the digest | `shiur requeue`; nothing is deleted |
| Non-lesson wrongly accepted | You see it in the approval email | Reply "לא שיעור" moves it to rejected and removes the private upload |
| Poor transcript (Aramaic, names) | Not automatically detectable | Glossary of rabbis and common terms fed to Whisper as a prompt and to Claude; you approve all text |
| Claude API down or out of credit | API error | Retry with backoff; lessons wait; nothing is guessed |
| Thumbnail system fails | Contract error or timeout | Placeholder used and labelled in the email |
| OneDrive full or sync stuck (only after Phase 15) | File not reported as synced after N hours | Local files kept; alert in the digest |
| HDR or odd format from the phone | `ffprobe` on ingest | Tone-map and normalize; digest reminds to fix the phone setting |
| Phone storage fills | Not visible to the system | Digest lists videos copied to the PC and hash-verified, safe to clear from the phone by hand |

---

## 5. Production setup (one time, at the end, in this order)

1. **iPhone:** Settings → Camera → Record Video: change from 4K at 60 fps to 1080p HD at 30 fps (decided: about 6 times less storage and faster processing, and the published video is 1080p anyway; keep HDR Video off and the "High Efficiency" format). Do this by hand on every phone that films lessons. Photos → Transfer to Mac or PC → Keep Originals. Plug in, tap Trust.
2. **PC software:** Python 3.12.10 is already installed (the project pins 3.12). Still to install, each with your OK: the Apple Devices app from the Microsoft Store (none of Apple's software is installed now), FFmpeg (a full build with `zscale` and Intel Quick Sync support), `uv`, the project, and the Whisper model.
3. **Assets:** place the two logo PNGs, intro and outro; set logo positions in `config.toml` from your example frame; render a test clip and confirm the look.
4. **Anthropic:** create an API key with a monthly spend limit; store it with `shiur secrets set anthropic`.
5. **Bot Gmail account:** you create it (I cannot create accounts or enter passwords); turn on 2-step verification.
6. **Google Cloud project:** create the project; enable YouTube Data API v3 and Gmail API; configure the OAuth consent screen (External) with only these scopes: `youtube.upload`, `youtube.force-ssl`, `gmail.send`, `gmail.readonly`; create a Desktop OAuth client; set the publishing status to "In production" without submitting for verification (personal-use exception; you click through an "unverified app" warning once per account).
7. **YouTube compliance audit:** not needed. Google removed the private lock on unaudited projects on 2 November 2026 (Section 6, item 1).
8. **Authorize:** `shiur auth youtube` signed in as the channel account, `shiur auth gmail` signed in as the bot account. Tokens go to Windows Credential Manager. Confirm the channel is phone-verified so custom thumbnails are allowed.
9. **Channel data:** run `tools/build_catalog.py` and `tools/build_style_guide.py` against the live channel (plus vidIQ data through its MCP server if useful); you review `catalog.json` and `STYLE_GUIDE.md`.
10. **Disk space:** set the warning and pause thresholds in config from the Phase 0 inventory. OneDrive is not set up now; it belongs to the optional Phase 15, with its own setup then (signed-in business account, Files On-Demand, archive folder, quota check, retention rule).
11. **Windows:** the office PC is a desktop with no sleep states at all (hibernate or shut down only), so the keep-awake call is only a safety net; set hibernate to never, set Windows active hours so updates do not restart it during a lesson, and turn Fast Startup off (it can leave the Apple driver in a stale state after a restart; needs your OK); decide on auto-logon; run `tools/install_task.ps1`; reboot and confirm the service is running.
12. **Switch adapters** from fake to real in `config.toml` and run Phase 14: three supervised lessons.

---

## 6. Verification results (checked 2026-11-11)

Status key: **Confirmed** = read in the official documentation. **Partly** = main point confirmed, a detail still open. **Open** = not settled from documentation; settled by a named test.

| # | Item | Status | Finding | Effect on the plan |
|---|---|---|---|---|
| 1 | YouTube private lock on unaudited API projects | Confirmed | Removed on 2 Nov 2026. Uploads from unaudited projects are no longer forced private. If the privacy field is omitted, the default is now `public` | No audit needed; go-live is not blocked. New rule: always send `private` explicitly and read it back |
| 2 | YouTube quota | Confirmed | `videos.insert` costs 1 unit in its own bucket, default 100 uploads/day. Everything else shares 10,000 units/day: `videos.update` 50, `thumbnails.set` 50, `playlistItems.insert` 50, `videos.delete` 50, list calls 1. Resets at midnight Pacific | Quota is not a constraint at 6–15 lessons/week. A per-channel daily upload cap was not found in the API docs |
| 3 | Google OAuth on a personal Gmail | Partly | "Testing" status gives refresh tokens that expire after 7 days. `gmail.send` is a sensitive scope; `gmail.readonly` is restricted. Google documents a personal-use exception from verification when you are the only user; such apps show an "unverified app" screen. Tokens also die after 6 months unused | Publish the app as "In production", unverified. The docs do not spell out token lifetime for exactly this combination, so Phase 14 confirms the token survives past day 7. Fallback: the bot account uses IMAP/SMTP with an app password (harmless there, since that mailbox holds only pipeline mail) |
| 4 | `pymobiledevice3` on Windows | Partly | AFC is a classic lockdown service: it works over USB on all iOS versions with no tunnel and no developer mode, and needs the Apple driver, an unlocked device and "Trust". The office PC has no Apple software (Apple Devices app, iTunes and Apple Mobile Device Service are all absent), so the driver arrives with the Apple Devices app install, and the iPhone was not detected during the inventory. Nothing found names iOS 26 specifically, and locked-phone behavior is not documented | Choice stands. Release 11.52.1 resolves for Python 3.12 (it pulls in about 100 packages, so it is kept in the separate `phase0` group). Its interface is asynchronous, and AFC can read from an offset (`pread`), which is how a copy resumes (its built-in `pull` cannot resume). The Phase 0 spike with the real iPhone 17 Pro is the proof. Fallback: the Windows portable-device (WPD) route |
| 5 | iPhone recording settings on iOS 26 | Open | Not checked in Apple's documentation | Confirm the menu names on the phone during setup. Whether AFC always returns the stored original is confirmed in the Phase 0 spike |
| 6 | ivrit.ai models | Confirmed | `ivrit-ai/whisper-large-v3-turbo-ct2`, Apache-2.0, built for faster-whisper, listed by ivrit.ai as the Hebrew model for fast transcription on GPU or CPU (updated Oct 2025). `whisper-large-v3-ct2` is the more accurate, slower option | Turbo is the default; large is a config switch. Real speed on the office PC's CPU is unknown until the Phase 0 benchmark |
| 7 | Anthropic API | Confirmed | Model IDs `claude-haiku-5-5` ($0.10 / $0.50 per million tokens), `claude-sonnet-5-5` ($2 / $10), `claude-opus-5-5` ($4 / $20). Structured outputs via `output_config.format`. Forced tool choice is rejected on Sonnet 5.5 and Opus 5.5. Prompt caching is available | Tech choice updated; cost estimate about $10–20/month |
| 8 | FFmpeg on the office PC | Confirmed | FFmpeg is not installed. The Intel HD 630 can encode H.264 in hardware (Quick Sync); NVIDIA and AMD encoders cannot work here | Install a full build in setup; Phase 0 checks that it has `h264_qsv`, `libx264`, `zscale`, `afftdn`, `loudnorm` and that Quick Sync actually starts |
| 9 | OneDrive (deferred to optional Phase 15; not needed for go-live) | Partly | Whether the office PC is signed in to the business OneDrive is not known yet. Windows marks cloud files with pinned/unpinned and placeholder attributes, but Microsoft does not document a supported "upload finished" signal for other programs. Tenant storage quota not checked | Verification by sync state is weaker than I assumed. Phase 11 starts with a test of the attribute method on this OneDrive version; if unreliable, the fallback is Microsoft Graph (needs an app registration) or keeping local copies for a fixed number of days. You check the storage quota in OneDrive settings |
| 10 | YouTube content rules | Partly | Title max 100 characters; description max 5,000 bytes (Hebrew letters take 2 bytes, so about 2,500 Hebrew characters); no `<` or `>`. Chapters: first at 00:00, at least 3, ascending, each at least 10 seconds. Thumbnail upload max is now 50 MB, JPEG or PNG. `selfDeclaredMadeForKids` and `containsSyntheticMedia` are settable. `notifySubscribers` exists only on upload | Description limit is enforced in bytes. Upload sets made-for-kids to false. Open: whether subscribers are notified when a private video is later made public, and whether the channel needs phone verification for custom thumbnails; both checked on the first real video |
| 11 | Resumable upload session lifetime | Partly | Google states only that a session "eventually expires"; an expired session returns 404 and the upload restarts. Status check and resume work as planned | On 404 the adapter first looks for the lesson code among the channel's uploads, then restarts the upload |
| 12 | Gmail API | Confirmed | `messages.list` 5 units, `messages.get` 20–60, `messages.send` 100; limit 6,000 units per minute per user. A reply joins a thread when `threadId`, `References`, `In-Reply-To` and a matching subject are set | A 3-minute poll uses a negligible share. The subject stays identical across versions of one lesson's email |
| 13 | vidIQ | Partly | vidIQ offers an official MCP server (`mcp.vidiq.com/mcp`) with channel and video statistics tools. No CSV export or public REST API found | Used once, interactively, when building the style guide. Not a runtime dependency |
| 14 | Sleep behavior | Confirmed | The office PC reports no sleep states (S1, S2, S3, hybrid sleep and Modern Standby are all unavailable); only hibernate and Fast Startup exist. It is a desktop with no battery. Likely cause is sleep turned off in the BIOS, not checked | Background programs are not suspended by sleep, so keeping the PC awake is simple. Set hibernate to never and turn Fast Startup off; the keep-awake call is a second layer, tested in Phase 12 |
| 15 | Hebrew calendar library | Open | Not checked | Compared against a published Ra'anana calendar for several dates in Phase 12 |
| 16 | How well Claude reads real replies | Open | Not measured: the tests use hand-written and hostile stand-ins for the AI. The policy holds anything doubtful, so a weak reading costs questions, not wrong publishes | When an API key exists, run the 65-reply corpus plus about 20 of your real replies through `ReplyInterpreter` and review every miss. Cost is a few cents |
| 18 | Message-ID of sent mail | Open | Our emails carry deterministic Message-IDs so a retry is recognised. Not checked whether Gmail keeps the ID we set or assigns its own when sending through the API; replies carry whatever ID Gmail actually used | The Gmail adapter must read back the real Message-ID (and thread ID) after sending and store them as `sent_message_ids` and `thread_id`; the reply checks compare against those. Test in Phase 14 |
| 17 | Authentication-Results header from Gmail | Open | The DMARC check trusts this header. Not checked how Gmail's API presents it, or how duplicate headers behave | Test in Phase 14 with a real reply and a deliberately forged one; read only the header Gmail itself added |

Note: rows 4, 8 and 14 now use the inventory run on the office PC on 2026-11-12; every other row comes from documentation. An earlier draft of this plan wrongly used the specs of the machine the planning session ran on; those were removed.

Sources: [videos.insert reference](https://developers.google.com/youtube/v3/docs/videos/insert) · [YouTube API revision history](https://developers.google.com/youtube/v3/revision_history) · [quota costs](https://developers.google.com/youtube/v3/determine_quota_cost) · [videos resource](https://developers.google.com/youtube/v3/docs/videos) · [thumbnails.set](https://developers.google.com/youtube/v3/docs/thumbnails/set) · [resumable uploads](https://developers.google.com/youtube/v3/guides/using_resumable_upload_protocol) · [YouTube chapters help](https://support.google.com/youtube/answer/9884579) · [Google OAuth 2.0](https://developers.google.com/identity/protocols/oauth2) · [OAuth verification exceptions](https://support.google.com/cloud/answer/13464323) · [restricted scope verification](https://developers.google.com/identity/protocols/oauth2/production-readiness/restricted-scope-verification) · [Gmail scopes](https://developers.google.com/workspace/gmail/api/auth/scopes) · [Gmail quota](https://developers.google.com/workspace/gmail/api/reference/quota) · [Gmail threads](https://developers.google.com/workspace/gmail/api/guides/threads) · [pymobiledevice3](https://github.com/doronz88/pymobiledevice3) · [pymobiledevice3 Python API guide](https://github.com/doronz88/pymobiledevice3/blob/master/docs/guides/python-api.md) · [ivrit.ai turbo model](https://huggingface.co/ivrit-ai/whisper-large-v3-turbo-ct2) · [ivrit.ai on Hugging Face](https://huggingface.co/ivrit-ai) · [vidIQ MCP](https://vidiq.com/mcp/) · Anthropic model list and prices from the Claude API reference bundled with Claude Code (cached 2026-11-03).
