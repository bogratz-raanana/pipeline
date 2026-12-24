# CLAUDE.md — YOUTUBE PULLER (shiur-pipeline)

Automatic shiur pipeline: iPhone → FFmpeg edit → private YouTube upload → Hebrew approval email → publish only on an explicit reply. The full design, phases and acceptance criteria are in `PLAN.md`. The current state of the work is in `STATUS.md`.

## Session start (every time, before anything else)

1. Read `STATUS.md`. It is short and tells you where we stopped.
2. Check it against reality: `git status`, `git log --oneline -5`, and the current branch. If they disagree, trust git and fix `STATUS.md`.
3. Read only the `PLAN.md` section of the phase you are about to work on, not the whole file (it is long).
4. Tell Shalev in 3–5 lines: where we stopped, what is built but not committed, and the next step you propose. Then wait for his go-ahead, or for "continue" / "תמשיך", before you change code.

Thumbnails (`thumbnails/`, a self-contained system with its own Python environment): read `thumbnails/README.md` before touching it or making one.

## While working

- Work in the order of `PLAN.md` section 3 unless Shalev says otherwise.
- After every finished phase, or a meaningful piece of one: run `uv run pytest`. Only when the tests pass, mark the phase in `PLAN.md` in the existing format (`— BUILT YYYY-MM-DD` in the heading, plus **Status:** and **Still to do:** lines), and update `STATUS.md`.
- Commits: Shalev decides. Right now the rule is "commit everything at the end", so do not commit unless he asks. Every built but uncommitted phase must appear in `STATUS.md` under "Built, not committed".
- Local only: everything through Phase 13 runs against the fakes. No real Google/YouTube/Gmail authorization, no API keys, no deployment before Phase 14 (production setup is done once, at the end, with Shalev).
- Do not install system software (FFmpeg, uv, Apple Devices, etc.) without asking first.

## Before stopping (keeps the work waiting where it stopped)

Update `STATUS.md` before any of these:
- Shalev says he is stopping ("עוצרים", "סיימנו להיום", "handoff", "stop for today").
- You are about to run `/compact`, or the context is getting full.
- A phase is finished.

`STATUS.md` must be enough for a fresh session with no memory to continue: what was done, what is half done (file and function), the exact next step, and open questions for Shalev. Keep it under about 60 lines and overwrite it; history belongs in git and `PLAN.md`.

## Communication

Shalev may write in Hebrew or English; answer in the language he used. Keep summaries short and say plainly what is not tested.
