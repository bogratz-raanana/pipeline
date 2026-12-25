# STATUS.md — where the work stopped

Updated 2026-12-03 (beit midrash PC set up, first real iPhone run; see below). Written 2026-12-02. Branch `phase1-skeleton`, pushed up to `00deba9`. Commit `d17d03f` (Phase 20: corrections + review page) is committed locally but NOT pushed (GitHub kept answering "Connection was reset"; Shalev approved the push, retry it). Re-check `git status`, `uv run shiur status` and the service before acting.

## Thumbnail system, 2026-12-24 (branch `thumbnails`, pushed, not merged)
- `thumbnails/`: the renderer of the channel's approved thumbnails (50 lessons, five series looks), with its own Python environment, `requirements.txt` and guide (`thumbnails/README.md`). It needs Chrome and three Office fonts that are not in the repo; the four Carlebach portrait files are also left out (a photographer's picture, public repo) and must be copied by hand. Five lessons rendered from a clean checkout are pixel-identical to the approved pictures.
- New `[thumbnail] command` and `timeout_s` (`config.py`, `context.py`): the external provider existed but nothing connected it. `thumbnails/answer.py` answers contract v1, tried end to end on one lesson. It answers only for a lesson with an entry in `thumbnails/configs/lessons.json`; otherwise the placeholder is used.
- All 50 are set on YouTube since 2026-12-24 (through Canva and vidIQ, not by the pipeline); `thumbnails/tools/yt_check.py` compares YouTube with the rendered files.
- Suite: 1494 passed, 1 skipped, 1 failed (`test_the_cable_needs_no_phone_folder`: pymobiledevice3 is not installed on this PC, as before).
- The live `config.toml` still says `mode = "youtube"`: nothing changes there until Shalev sets `mode = "provider"` and the command. Not tried in a real service run.

## New intro and Shorts outro, 2026-12-24 (built, not committed; this PC only)
- `[edit] intro_path` and `outro_path` = `assets/intro_bm_2026.mp4` (8 s, 1920x1080 50 fps, made in `fast_intro/`). Old: `assets/intro_el3_3d_cream.mp4`.
- New `[shorts] outro_path` = `assets/shorts_outro.mp4` (3 s, 1080x1920 card fan, Shalev chose it; sound = ElevenLabs Music take "el2", boom on the logo at 1.463 s, -16 LUFS. Source: `fast_intro/outro_short_B_el2.mp4`, script `fast_intro/work/make_outro_el.py`). It goes out as `outro_path` in `request.json` (absolute, null when missing); the Shorts system must append it. Code: `config.py` (ShortsConfig), `shorts/contract.py`, `shorts/request.py`, `doctor.py`, `portable.py`, docs + 2 tests. Suite: 1484 passed, 1 failed (`test_the_cable_needs_no_phone_folder`: pymobiledevice3 not installed on this PC).
- Committed and pushed to `pipeline` (147b7cb code, 05e0269 the two mp4s; `.gitignore` now lets only these two through `assets/`). The beit midrash PC still needs `git pull`, the three config lines (`[edit] intro_path`/`outro_path`, `[shorts] outro_path`), `shiur doctor` and a service restart. Instructions were queued 2026-12-24 for its Remote Control session "Pipeline setup on beis midrash PC" (offline then): check there whether it ran.

## Decisions of Shalev, 2026-12-02 (recorded in `PLAN.md`)
No OneDrive archive (Phase 15) and no subtitles (Phase 17). Shorts: HE will build a separate Shorts system and connect it later, so this project only leaves a doorway: `shiur shorts CODE [--request-only]`, `[shorts] command` in config, `src/shiur/shorts/`, `docs/SHORTS_CONTRACT.md`, `tests/test_shorts.py` (built, not committed; tried read-only on BM-2026-0002's real data, nothing written there).

## Security review of the review page (2026-12-02), fixes committed (`6f758cb`) and live; the service was restarted with them at 20:31
An independent reviewer (security-reviewer agent) found: (1) an old version's code could count as the latest when a later email went out without a link: now `reply_tokens` has one entry per version ("" when no link) and the last entry must match; (2) the code worked wherever it stood in the unquoted text: now only on a new mail (no In-Reply-To), exactly one code; (3) a crafted link can name another recipient: link fields are validated (one address, 32-hex code), the recipient is shown above the send button, not fully preventable; (4) clickjacking: new `web/review/_headers` (**Shalev must drag the `web/review` folder to Netlify again for it to take effect**); (5) "publish" is no longer restored from the browser's memory and the memory is per link. Checked in a real Chrome with a booby-trapped link: nothing injected. New tests in `tests/test_review_page.py`.

## Beit midrash PC, set up 2026-12-03 (`GO_LIVE.md` section 10, steps 3 and 9)
Cloned to `Desktop\youtube-puller` (branch `phase1-skeleton` at `9ed9b2f`; `d17d03f` is on GitHub after all). Installed: Git 2.56.1, FFmpeg 9.1 full build (`h264_qsv` test encode OK), Apple Devices; `uv sync --group phase0`; 1477 tests pass. `shiur doctor`: 8 to fix, all config and sign-ins: `unpack-setup` of the zip from the old PC has NOT been done, and no keys or `shiur auth` yet. The service/scheduled task is not installed here.
**Built and committed 2026-12-03 (pushed): the sealed move pack.** `pack-setup --with-secrets` (keys and sign-ins from Credential Manager, whole pack sealed with AES-256-GCM under a scrypt passphrase key; `src/shiur/portable.py` `seal`/`open_sealed`), `unpack-setup` asks the passphrase and stores the keys (only `SECRET_NAMES`, kept unless `--force`), `tools/move_out.ps1` (old PC: pull, stop+disable `ShiurPipeline`, write `transfer\shiur-move-<date>.pack`), `cryptography` now a direct dependency, `.gitignore` `transfer/`, `*.pack`. 8 new tests in `tests/test_portable.py`; round trip through the real Credential Manager tried here with throwaway names. Never run on the old PC yet. Next: Shalev runs `git pull` and `tools\move_out.ps1` on the old PC, brings the `.pack` file here, then `uv run shiur unpack-setup transfer\<file>` and `shiur doctor --online`.

## The iPhone reader (Phase 2, committed `234d1df`): first real run 2026-12-03 on the beit midrash PC
`tools/spike_afc.py` against Shalev's iPhone (iPhone18,1, iOS 27.2.1, 110 videos in DCIM): listing works; copied IMG_1604.MOV (3.6 GB) with `--limit-mb 300`, then RESUMED at 300 MB; size, first and last chunk match the phone, 29 MB/s (about 2 min per 3.6 GB lesson). The USB connection dropped twice by itself (`ConnectionTerminatedError`: once mid-copy at 1 GB, which then resumed; once at `fclose` after the copy). `afc_device.py` already maps that to DeviceGone and resumes, so it is expected, but watch how often it happens. Not tried yet: a locked phone, `[source] device = "iphone"` in the service. Not decided: copy `state.db` here or start fresh with another `code_prefix`.

Also 2026-12-02, not committed: `shiur pack-setup OUT.zip [--with-state]` / `shiur unpack-setup ZIP [--force]` (`src/shiur/portable.py`, `tests/test_portable.py`, `docs/GO_LIVE.md` section 10) to move the setup to the beit midrash PC: config, catalog, style guide, assets, optionally the database; never the keys; a zip cannot write outside the project. Tried on the real setup (6 files). Shalev has no iPhone and no beit midrash PC at hand right now, so the phone run and the move wait.

## Built and committed locally (`d17d03f`, Phase 20, details in `PLAN.md`)
Shalev's notes on the dry run of lesson BM-2026-0002 (real Google engine, whole pipeline up to the approval email):
- **Frame rate:** the lesson keeps the rate it was filmed in, up to 60 (`[edit] fps = 0`, `max_fps = 60`).
- **Logo layer:** `assets/overlay.png` rebuilt by `tools/build_overlay.py` (round logo left; joint box flush right so the small logo is cut off). Old one: `assets/overlay_before_fix.png`. Preview: `assets/preview_overlay.jpg`. Shalev has seen the preview; the layout matches the frames of the example video he shared (https://youtu.be/L_bLWd6aLio), measured from its public frames.
- **Guest rabbis:** a rabbi not in `catalog.json` is a guest: name in every title, playlist `guest_playlist_id` (set in the local `catalog.json` to the "רבנים אורחים" playlist `PLad2SJvie7D4VN48iWKdtDJDMnECN6QA6`). Unknown name: flag `guest_name_unknown`, the owner writes the title.
- **Thumbnail:** `[thumbnail] mode = "youtube"` in the local `config.toml`: nothing made, shown, uploaded or required.
- **Unsure trim:** `TrimPlan.proposed_start/end` kept; the review page asks.
- **Review page:** `web/review/` + `src/shiur/review/payload.py` + `[mail] review_page_url` (empty in `config.toml` until hosted: the email is then as before) + a per-email code `קוד אישור` accepted by `policy.pre_checks` in place of the mail thread. Tested in a real Chrome (phone size, light/dark, clicks, mailto) and with Node against the Python policy. **Not hosted, never used from a phone.**
- Files changed: see `git status` (src/shiur: approval, capture, config, edit/trim_planner, ingest, llm/prompts/metadata.md, mail, metadata, review (new), service, steps; tests: test_review_page.py (new) and 6 edited; tools/build_overlay.py (new); web/ (new); PLAN.md; config.example.toml).
- Full suite after all of this: 1418 passed (2026-12-01). The page is hosted on Netlify at https://gregarious-chaja-9ca2ec.netlify.app (re-deployed 2026-12-02 with the security fixes and `_headers`, whose headers were seen live; the older site https://sweet-haupia-89fecc.netlify.app has the old page and can be deleted; on the free plan Netlify injects its own badge script and iframe into index.html, which cannot be switched off: it is Netlify's code and was read, it does not touch the link), `review_page_url` is set in the local `config.toml`, and the service was restarted with the new code on 2026-12-02 14:52 (`schtasks /End` + `/Run`). The email of BM-2026-0002 was sent before this and has no link or code: a page reply to it would be refused, so the page's first real use is the next lesson.

## Live system
- BM-2026-0002 ("הרב אוהד תירוש - ספירת העומר המפתח לחירות", 48 min, 60 fps source) is in AWAITING_REPLY: a DRY RUN, Shalev said do not touch it (no reply, no re-cut). Its video was rendered at 30 fps with the old overlay; it stays as it is. Delete its files (`work\BM-2026-0002\`) only if Shalev says. `BM-2026-0001` is REJECTED (its YouTube video deleted; local files kept).
- Google engine proven end to end on this lesson (about 4 minutes for 49 minutes). Still never run live: publish (title, description, playlist, thumbnail, public).
- Answers from Shalev 2026-11-26: the Google OAuth app is NOT in Testing; the channel IS phone-verified.
- The PC network drops several times a day (`getaddrinfo failed`, WinError 10013); the service waits it out.

## Next, in this order
1. (done 2026-12-02) host `web/review/`, set `review_page_url`, restart the service.
2. A new real lesson (guest rabbi, 60 fps, new overlay, review page): check cut questions, title with the rabbi's name, playlist, the page on his phone, the reply, publish.
3. Commit when Shalev says (nothing above is committed).

## Open / not tested
- Gmail may rewrite very long links (this one is about 2.5 KB); the plain-text part carries the same link.
- Review notes not fixed (older): duplicate lesson codes across data folders, expired upload session plus lagging playlist, `_learn` outside the reply transaction, the "main recording" rule copied in four places, per-lesson network-wait count only in memory.
- Windows setup left: power settings, reboot test, three supervised lessons. iPhone reader not built (`phone_folder` plays the phone). Phase 15 (archive; never delete `transcript.json`) and 17-19 not started. No independent review of Phase 16 or 20 yet (`/code-review`).

## Rules to remember
- Never ask Shalev to paste secrets in chat; never print keys. Commit and push only when he asks. Answer in the language he writes (Hebrew now). Questions go at the end of a report. Model split for this project: Claude only.
