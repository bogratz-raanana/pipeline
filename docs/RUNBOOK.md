# RUNBOOK — when something is wrong

Run commands from the project folder with `uv run shiur ...`. Nothing here deletes a recording or a video.

## First look
- `shiur status` — how many lessons are in each state, and which ones need attention.
- `shiur list [--state STATE]` — the lessons, one per line.
- Logs: `<data folder>\logs\` (rotating files). The service writes everything it does there.

## A lesson "needs attention" (halted)
A step failed `max_attempts` times (`[retry]` in the config). Read the error in `shiur status`.
- Cause fixed (disk space, AI key, network)? `shiur retry CODE` gives it a fresh set of attempts.
- A phone that is unplugged or locked never halts a lesson: copying just waits.

## A video was rejected as "not a lesson"
It is kept and never deleted. If it was a lesson: `shiur requeue CODE`.

## A reply was not understood
You get an email with a question. Answer it in the same thread. A reply that is not from your address,
or fails the DMARC check, is ignored silently (no answer, no AI call).

## You want a different cut
Reply "the cut is wrong, ..." and say what you want. The video is cut and uploaded again as a NEW
video and you get a new email with the new link. The OLD video stays private on YouTube: delete it
by hand. Title, playlist and thumbnail stay.

## "Interrupted action" error (an upload, email or publish step that was cut off)
The service refuses to guess whether it happened. Check by hand (YouTube Studio, your Sent folder),
then either let it be (if it happened, the step finds it by itself) or, only if you are SURE it did not
happen, `shiur discard-action KEY` (the key is named in the error).

## The PC was off or the service died
Nothing is lost: every step is written down before and after, and the service continues from the last
finished step. Task Scheduler restarts it (`tools\install_task.ps1` installs the task, `tools\remove_task.ps1` removes it).

## Quiet hours (Shabbat, Yom Tov)
No uploads, emails, reading of replies or publishing. Everything waits and continues after havdalah.

## Low disk space
Copying and rendering pause by themselves below the limit in `[disk]` and continue when space returns.
Nothing is deleted automatically: free space by hand (finished lessons' `work\` folders are the big ones).

## Transcription question
`[transcribe] mode`: `popup` (a window asks when the phone connects, No by default), `wait`
(`shiur choose`), `always`, `never`.

## What is NOT automatic yet
Real iPhone reading, real Gmail and YouTube connections, and the Claude API key are set up once in
Phase 14 (see `PLAN.md`). Until then `shiur service --real` uses a folder as the phone and the fake
YouTube/Gmail, and refuses to start without `ANTHROPIC_API_KEY`.
