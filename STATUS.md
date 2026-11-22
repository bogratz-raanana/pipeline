# STATUS.md — where the work stopped

Written 2026-11-22 for a handoff. The facts below were checked against git and `uv run pytest` (1342 passed) on 2026-11-18/19. Re-check `git status`, `uv run shiur status` and the service before acting. Branch `phase1-skeleton`.

**HOLD:** Phase 16 (Google Speech-to-Text as a second transcription engine) is planned and approved, written in `PLAN.md`; the plan file is `C:\Users\shale\.claude\plans\polished-crunching-sundae.md`. No code yet: wait for Shalev's "continue" / "תמשיך". Open questions for him: commit the uncommitted work first (recommended)? Is the OAuth app in Testing or In production mode? Resubmit or halt when an operation is lost after a crash (I recommend resubmit)? Do NOT overwrite the uncommitted work listed under Git; Phase 16 touches `config.py`, `errors.py`, `orchestrator.py`, `cli.py` on top of it.

## Git
- Pushed: up to `34247af`. Committed, NOT pushed: `4b07973` (review fixes: real Gmail Message-ID/thread, sign-in expiry, limit errors, reply charsets, short last chapter).
- NOT committed (tests pass), waiting for Shalev's "commit":
  - Upload fix: `YouTubeClient.find_by_code` returns None while an upload session is stored. YouTube lists a video as soon as an upload starts, so a half-uploaded file was taken as finished (`youtube/client.py`, test in `tests/test_youtube.py`).
  - "edges" transcription choice: only the first and last `[trim] head_minutes`/`tail_minutes` are transcribed (`transcribe/choice.py`, `faster_whisper_local.py`, `real_steps.py`, `_he.j2`, `shiur choose` answer `e`). Metadata (titles, chapters, Shorts) still needs the full transcript, so the owner writes the title.
  - Network outage wait: `errors.NetworkDown`; the orchestrator waits (30 s growing to 300 s) without using attempts; one warning per outage (`http.py`, `claude.py`, `orchestrator.py`, `poller.py`, `service.py`, `tests/test_network_down.py`).

## Live system (Phase 14, with Shalev)
- Done: Anthropic key, bot Gmail, Google Cloud OAuth, secrets in Credential Manager, `auth youtube|gmail`, `doctor --online` all OK, `build-catalog` run (13 playlists, 290 titles, 7 rabbis and 3 series added by hand), `STYLE_GUIDE.md` from 244 titles, intro = outro = `assets/intro_el3_3d_cream.mp4`, both logos combined into `assets/overlay.png` (placed like `assets/example.png`). `uv run shiur doctor` says Ready.
- Local, git-ignored: `config.toml` (`[mail]`, `[source]` with `device_folder = "phone_folder"`, glossary `initial_prompt`, `[trim]` 5/5 min, `[transcribe] mode = "always"`, `[edit]` intro/outro/logo), `catalog.json`, `STYLE_GUIDE.md`, `past_titles.txt`, `assets/`, `phone_folder/`.
- Task Scheduler task `ShiurPipeline` runs `python -m shiur service --production` at logon (script now passes `--production`). It was running the OLD code (started 2026-11-18 14:35). Restart it after committing: `Stop-ScheduledTask` then `Start-ScheduledTask`, only when no step is running.
- First real lesson `BM-2026-0001` (a 48-min lesson by Rav Peretz): AWAITING_REPLY. Video `eVNkcnvtQZo` is private; the file was resumed to 100% by hand on 2026-11-18 but YouTube processing was not yet confirmed. The lesson is stored as `transcribe=skip` (a stale popup answer from the old process), so it has no cut and no AI title. Shalev's first reply ("title 1") was recognised and answered with a clarification email, which proves the Gmail thread/Message-ID fix works live (Gmail DOES replace our Message-ID).
- Decision waiting for Shalev: finish this lesson as is (reply `כותרת משלי: … פרסם`) or reset it to redo the cut (re-render + upload, about 40 min plus upload).

## Not tested live / open
- Publish step (title, description, playlist, thumbnail, then public). Risks: `thumbnails.set` needs a phone-verified channel; new API projects may keep uploads private until audited. Ask Shalev if the channel is verified.
- The placeholder thumbnail is a plain blue image; the real thumbnail provider is not built.
- iPhone reader (`ingest/afc_device.py`, needs the Phase 0 spike and Apple Devices app) not built; a folder plays the phone.
- Review notes not fixed: duplicate lesson codes across data folders (finding 3, low risk now), expired upload session plus lagging playlist (finding 10), `retrim_done` email text still says chapters were rebuilt for edges lessons, `_learn` runs outside the reply transaction, the "main recording" rule is copied in four places, the per-lesson network-wait count is only in memory.
- Windows setup left: power settings, reboot test, three supervised lessons (one rejected title, one rejected cut).

## Next, in this order (after Shalev's planned changes)
1. Shalev's go-ahead, then commit (and push) the uncommitted work, restart the service.
2. Settle BM-2026-0001 (see above), then run the next lesson with `mode = "edges"` or `"always"` and check cut, upload, email, reply, publish.
3. Update `PLAN.md` for Phase 14 progress.

## Rules to remember
- Never ask Shalev to paste secrets in chat; never print keys. Commit and push only when he asks. Answer in the language he writes (English so far). Questions go at the end of a report.
