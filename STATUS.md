# STATUS.md — where the work stopped

Written 2026-11-22 for a handoff. The facts below were checked against git and `uv run pytest` (1342 passed) on 2026-11-18/19. Re-check `git status`, `uv run shiur status` and the service before acting. Branch `phase1-skeleton`.

**Phase 16 (Google Speech-to-Text as a second transcription engine, `[transcribe] engine = "local"|"google"`) is BUILT against a simulated Google (2026-11-25), NOT committed, never tried with the real Google.** Details in `PLAN.md` Phase 16. Google Cloud is set up (project `braided-circuit-514918-u6`, bucket `shiur-stt-sahsah`, `auth gcloud` done, 1 s Recognize works; `config.toml` has `[transcribe.google]` and, since 2026-11-25, `engine = "google"` by Shalev's decision: local is set aside, not removed; the local-vs-Google comparison was stopped and was not finished. The service was restarted that day with this code (1395 tests pass). chirp_3 rejects word timestamps + phrases together, so `use_phrases = false`. Next: the real comparison on the Rav Peretz Einhorn lesson (`shiur transcribe FILE --engine local|google`, `tools/compare_transcripts.py`). Unverified: the chirp_3 price. Shalev's open question: is the Google OAuth app in Testing (sign-ins expire in 7 days) or In production?

## Git
- Pushed: up to `34247af`. Committed, NOT pushed (3 commits): `4b07973` (review fixes), `1558979` (upload-resume fix, edges mode, network wait), `7e0e945` (Phase 16 plan, STATUS).
- NOT committed: Phase 16 code and tests (`transcribe/silence.py gcloud.py gcs.py google_stt.py`, `errors.py` StillProcessing, `orchestrator.py`, `config.py`, `context.py`, `cli.py`, `oauth.py`, `doctor.py`, `choice.py`, `faster_whisper_local.py`, `config.example.toml`, `docs/GO_LIVE.md`, `tools/compare_transcripts.py`, `tests/fake_google_cloud.py`, `tests/test_silence.py test_google_stt.py test_google_wiring.py test_compare_transcripts.py`).
- Model split: Claude only. Gemini was tried for a review, hung twice, and Shalev said "drop gemini". Phase 16 has had no independent review yet.

## Live system (Phase 14, with Shalev)
- Done: Anthropic key, bot Gmail, Google Cloud OAuth, secrets in Credential Manager, `auth youtube|gmail`, `doctor --online` all OK, `build-catalog` run (13 playlists, 290 titles, 7 rabbis and 3 series added by hand), `STYLE_GUIDE.md` from 244 titles, intro = outro = `assets/intro_el3_3d_cream.mp4`, both logos combined into `assets/overlay.png` (placed like `assets/example.png`). `uv run shiur doctor` says Ready.
- Local, git-ignored: `config.toml` (`[mail]`, `[source]` with `device_folder = "phone_folder"`, glossary `initial_prompt`, `[trim]` 5/5 min, `[transcribe] mode = "always"`, `[edit]` intro/outro/logo), `catalog.json`, `STYLE_GUIDE.md`, `past_titles.txt`, `assets/`, `phone_folder/`.
- Task Scheduler task `ShiurPipeline` runs `python -m shiur service --production` at logon (script now passes `--production`). It was running the OLD code (started 2026-11-18 14:35). Restart it after committing: `Stop-ScheduledTask` then `Start-ScheduledTask`, only when no step is running.
- First real lesson `BM-2026-0001` (Rav Peretz, 48 min) was only a test. 2026-11-25, on Shalev's word ("delete it, it was just a test"): its private YouTube video `eVNkcnvtQZo` was DELETED (it had processed fine, PT48M57S) and the lesson set to REJECTED. Its local files (`work\BM-2026-0001\`: raw video, final.mp4 1.3 GB) are kept; the raw video is the input of the local-vs-Google comparison, so delete them only after it. The live run proved: Claude, Whisper, render with intro/outro/logos, private upload, Gmail send/reply, DMARC, Message-ID/thread handling. Still never run live: publish (title, description, playlist, thumbnail, public).

## Not tested live / open
- Fixed 2026-11-25: the privacy guard logged a traceback every minute for a video deleted by hand on YouTube. `youtube/client.py` now raises `errors.VideoNotFound`, and `guard.py` skips such a video and says so once (test in `tests/test_network_down.py`). The service must be restarted to load this fix.
- Publish step (title, description, playlist, thumbnail, then public). Risks: `thumbnails.set` needs a phone-verified channel; new API projects may keep uploads private until audited. Ask Shalev if the channel is verified.
- The placeholder thumbnail is a plain blue image; the real thumbnail provider is not built.
- iPhone reader (`ingest/afc_device.py`, needs the Phase 0 spike and Apple Devices app) not built; a folder plays the phone.
- Review notes not fixed: duplicate lesson codes across data folders (finding 3, low risk now), expired upload session plus lagging playlist (finding 10), `retrim_done` email text still says chapters were rebuilt for edges lessons, `_learn` runs outside the reply transaction, the "main recording" rule is copied in four places, the per-lesson network-wait count is only in memory.
- Windows setup left: power settings, reboot test, three supervised lessons (one rejected title, one rejected cut).

## Next, in this order (after Shalev's planned changes)
1. Shalev's go-ahead, then commit (and push) the uncommitted work, restart the service.
2. Run the next real lesson (engine local or google, `mode = "always"` or `"edges"`) and check cut, upload, email, reply, publish. Restart the service (`Stop-ScheduledTask` / `Start-ScheduledTask` ShiurPipeline) after the Phase 16 changes are committed and the suite passes; the running one (started 2026-11-24) has no Phase 16 code, which only matters for engine = google.
3. Update `PLAN.md` for Phase 14 progress.

## Rules to remember
- Never ask Shalev to paste secrets in chat; never print keys. Commit and push only when he asks. Answer in the language he writes (English so far). Questions go at the end of a report.
