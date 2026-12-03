"""Command line: shiur status | list | run | requeue | retry | fake-approve."""

from __future__ import annotations

import argparse
import logging
import sys
import threading
import time
from pathlib import Path

from .config import Config, load_config
from .context import build_fake_context
from .db import Database
from .errors import ShiurError
from .locking import InstanceLock
from .models import Lesson, State
from .orchestrator import Orchestrator


def _fmt_time(t: float | None) -> str:
    return "-" if t is None else time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t))


def _open_db(cfg: Config) -> Database:
    return Database(cfg.db_path, code_prefix=cfg.code_prefix)


def _print_lessons(lessons: list[Lesson]) -> None:
    if not lessons:
        print("(no lessons)")
        return
    print(f"{'CODE':<14}{'STATE':<18}{'STATUS':<17}{'TRIES':<6}{'NEXT RETRY':<21}VIDEO / ERROR")
    for l in lessons:
        extra = l.last_error or l.youtube_video_id or ""
        print(
            f"{l.code:<14}{l.state.value:<18}{l.status:<17}{l.attempts:<6}"
            f"{_fmt_time(l.next_retry_at):<21}{extra}"
        )


def cmd_status(cfg: Config, _args: argparse.Namespace) -> int:
    db = _open_db(cfg)
    counts = db.counts_by_state()
    print(f"Data folder: {cfg.data_dir}")
    if not counts:
        print("No lessons yet.")
        return 0
    for state in State:
        if state.value in counts:
            print(f"  {state.value:<18}{counts[state.value]}")
    halted = db.list_lessons(status="needs_attention")
    if halted:
        print("\nNeeds attention (fix the cause, then `shiur retry CODE`):")
        _print_lessons(halted)
    return 0


def cmd_list(cfg: Config, args: argparse.Namespace) -> int:
    db = _open_db(cfg)
    states = [State(args.state.upper())] if args.state else None
    _print_lessons(db.list_lessons(states=states))
    return 0


def cmd_requeue(cfg: Config, args: argparse.Namespace) -> int:
    from .filter.classify import restore_rejected

    restore_rejected(cfg, args.code)  # files first; repeating this is harmless
    lesson = _open_db(cfg).requeue(args.code)
    print(f"{lesson.code}: back in the queue ({lesson.state.value})")
    return 0


def cmd_transcribe(cfg: Config, args: argparse.Namespace) -> int:
    import dataclasses

    from .actions import ActionLog
    from .context import build_transcriber
    from .errors import RetryableError, StillProcessing
    from .transcribe.audio import extract

    engine = args.engine or cfg.transcribe.engine
    tcfg = dataclasses.replace(cfg.transcribe, engine=engine)
    part = "" if args.start is None and args.end is None else f".{args.start or 0:g}-{'end' if args.end is None else format(args.end, 'g')}"
    folder = cfg.work_dir / "transcribe"
    wav = extract(args.file, folder / f"{args.file.stem}{part}.wav", args.start, args.end)
    out = folder / f"{args.file.stem}{part}{'' if engine == 'local' else '.' + engine}.json"
    db = _open_db(cfg)
    transcriber = build_transcriber(tcfg, ActionLog(db))
    began = time.monotonic()
    failures = 0
    while True:  # a lesson sent to Google is waited for here, instead of by the service
        try:
            transcriber.transcribe(wav, out)
            break
        except StillProcessing as waiting:
            failures = 0
            print(f"{waiting} (looking again in {waiting.retry_in:.0f} s)", file=sys.stderr)
            time.sleep(waiting.retry_in)
        except RetryableError as problem:  # a hiccup: try again (nothing is sent twice), but not forever
            failures += 1
            if failures > 8:
                raise
            print(f"{problem} (try {failures} of 8, again in 30 s)", file=sys.stderr)
            time.sleep(30.0)
    print(f"{engine}: {time.monotonic() - began:.0f} s", file=sys.stderr)
    print(out)
    return 0


def cmd_choose(cfg: Config, args: argparse.Namespace) -> int:
    """Answer, for each waiting video, whether to transcribe it (and see how long that takes)."""
    from .transcribe.choice import EDGES, FULL, SKIP, describe, pending, ratio, set_choice

    db = _open_db(cfg)
    waiting = pending(db, cfg)
    if not waiting:
        print("Nothing is waiting for a choice.")
        return 0
    r = ratio(db, cfg.transcribe)
    print(f"Transcribing takes about {r:.2f} x the video's length on this PC "
          f"(a 30-minute video: {describe(30 * 60 * r)}).")
    print("Skipping it: no automatic trim, titles, chapters or Shorts; you write the title in your reply.")
    print("Edges (e): only the start and the end are transcribed, enough to cut them; you write the title.\n")
    forced = FULL if args.all_yes else SKIP if args.all_no else None
    for item in waiting:
        line = f"{item.code}: {item.duration_s / 60:.0f} min video, transcribing takes {describe(item.estimate_s)}"
        choice = forced
        if choice is None and not args.list:
            answer = input(f"{line}. Transcribe? [y/n/e] ").strip().lower()
            choice = {"y": FULL, "yes": FULL, "n": SKIP, "no": SKIP, "e": EDGES, "edges": EDGES}.get(answer)
        else:
            print(line)
        if choice is not None:
            set_choice(db, item.code, choice)
            said = {FULL: "will be transcribed", SKIP: "will NOT be transcribed",
                    EDGES: "only the start and the end will be transcribed"}[choice]
            print(f"  -> {item.code}: {said}")
        elif not args.list:
            print("  -> left waiting (answer y, n or e)")
    return 0


def cmd_popup_demo(cfg: Config, args: argparse.Namespace) -> int:
    """Open the "iPhone connected" question window, to see it and try the buttons."""
    from .popup import ask_connection

    yes = ask_connection(cfg.transcribe.speed_ratio, args.seconds)
    print("Answer: transcribe the videos of this connection" if yes else "Answer: No (do not transcribe)")
    return 0


def cmd_learn(cfg: Config, args: argparse.Namespace) -> int:
    """Teach the system which playlist your past titles went to, or show what it has learned."""
    import hashlib

    from .metadata.catalog import load_catalog

    db = _open_db(cfg)
    names: dict[str, str] = {}
    if args.catalog:
        names = load_catalog(args.catalog).playlists
    if args.file:
        by_label = {**{n.strip(): i for i, n in names.items()}, **{i: i for i in names}}
        learned, unknown = 0, []
        for number, line in enumerate(args.file.read_text(encoding="utf-8-sig").splitlines(), 1):
            if not line.strip():
                continue
            title, _, playlist = line.partition("\t")
            playlist_id = by_label.get(playlist.strip()) if names else playlist.strip() or None
            if not title.strip() or playlist_id is None:
                unknown.append(f"line {number}: {line.strip()[:60]}")
                continue
            key = "import:" + hashlib.sha1(f"{title.strip()}\t{playlist_id}".encode("utf-8")).hexdigest()[:12]
            db.record_title_choice(key, " ".join(title.split()), playlist_id, "imported")
            learned += 1
        print(f"Learned from {learned} title(s).")
        if unknown:
            print(f"Skipped {len(unknown)} line(s) (a title, a TAB, then a playlist from the catalog):")
            for item in unknown[:10]:
                print("  " + item)
    counts = db.title_history_counts()
    print("Learned so far:" if counts else "Nothing learned yet.")
    for pid, n in sorted(counts.items(), key=lambda kv: -kv[1]):
        print(f"  {names.get(pid, pid)}: {n}")
    if args.check:
        from .metadata.playlist_learning import evaluate

        if not names:
            print("--check needs --catalog (the list of playlists).")
            return 1
        hints: dict[str, list[str]] = {}
        for series in load_catalog(args.catalog).series.values():
            if series.playlist_id:
                hints.setdefault(series.playlist_id, []).append(series.name)
        result = evaluate(db.title_history(), names, hints)
        print(f"Self-check on your {result.total} past titles, each guessed from all the others:")
        print(f"  right: {result.right}, wrong: {result.wrong}, no suggestion: {result.none} "
              f"(of the suggestions it makes, {result.precision:.0%} are right)")
    return 0


def cmd_retry(cfg: Config, args: argparse.Namespace) -> int:
    lesson = _open_db(cfg).retry(args.code)
    print(f"{lesson.code}: attempts reset, will run again from {lesson.state.value}")
    return 0


def cmd_discard_action(cfg: Config, args: argparse.Namespace) -> int:
    if _open_db(cfg).discard_action(args.key):
        print(f"Forgot interrupted action {args.key}. Now run `shiur retry CODE` for its lesson.")
        return 0
    print(f"No interrupted action named {args.key} (finished actions cannot be discarded).")
    return 1


def cmd_fake_approve(cfg: Config, args: argparse.Namespace) -> int:
    lesson = _open_db(cfg).set_state(
        args.code, State.PUBLISH_APPROVED, expected=State.AWAITING_REPLY, reason="fake-approve"
    )
    print(f"{lesson.code}: approved for publishing (fake)")
    return 0


def cmd_run(cfg: Config, args: argparse.Namespace) -> int:
    if not args.fake:
        print("Only the fake pipeline exists so far. Use: shiur run --fake")
        return 2
    from .fakes.seed import seed_fake_lessons
    from .steps.fake_steps import build_fake_steps

    # One orchestrator per data folder: a second process could repeat uploads or emails.
    with InstanceLock(cfg.data_dir / "shiur.lock"):
        ctx = build_fake_context(cfg)
        if args.seed:
            created = seed_fake_lessons(ctx.db, args.seed)
            print(f"Seeded {args.seed} fake recordings ({created} new).")
        from .storage.disk_guard import DiskGuard

        guard = DiskGuard(cfg.data_dir, cfg.disk)
        orchestrator = Orchestrator(ctx, build_fake_steps(), cfg.retry, gates=[guard])

        if args.forever:
            stop = threading.Event()
            try:
                orchestrator.run_forever(stop, poll_seconds=args.poll)
            except KeyboardInterrupt:
                stop.set()
            return 0

        steps = orchestrator.run_until_idle()
        while args.auto_approve:
            waiting = ctx.db.list_lessons(states=[State.AWAITING_REPLY])
            if not waiting:
                break
            for lesson in waiting:
                ctx.db.set_state(
                    lesson.code, State.PUBLISH_APPROVED, expected=State.AWAITING_REPLY, reason="auto-approve"
                )
            steps += orchestrator.run_until_idle()
        for code in orchestrator.run_guard():
            print(f"Privacy guard: {code} was not private; set private again.")
        print(f"Ran {steps} steps.")
    return cmd_status(cfg, args)


def cmd_service(cfg: Config, _args: argparse.Namespace) -> int:
    from .service import run_service

    stop = threading.Event()
    try:
        if getattr(_args, "production", False):
            from .context import build_production_context
            from .steps.real_steps import build_real_steps

            return run_service(cfg, stop, build_context=build_production_context, build_steps=build_real_steps)
        if getattr(_args, "real", False):
            from .context import build_real_context
            from .steps.real_steps import build_real_steps

            return run_service(cfg, stop, build_context=build_real_context, build_steps=build_real_steps)
        return run_service(cfg, stop)
    except KeyboardInterrupt:
        stop.set()
        return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="shiur", description="Shiur video pipeline")
    parser.add_argument("--config", type=Path, help="path to config.toml")
    parser.add_argument("--data-dir", type=Path, help="folder for the database and work files")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("service", help="run forever as the background service (Task Scheduler starts this)")
    p.add_argument("--production", action="store_true", help="real Claude, YouTube and Gmail (needs `shiur secrets` and `shiur auth` first)")
    p.add_argument("--real", action="store_true", help="the real steps with the folder/Whisper context from [source]")

    sub.add_parser("status", help="counts per state, and lessons that need attention")

    p = sub.add_parser("list", help="list lessons")
    p.add_argument("--state", help="only this state, e.g. REJECTED")

    p = sub.add_parser("run", help="process lessons")
    p.add_argument("--fake", action="store_true", help="use fake adapters and fake steps")
    p.add_argument("--seed", type=int, default=0, help="(fake) create N pretend recordings first")
    p.add_argument("--auto-approve", action="store_true", help="(fake) approve every waiting lesson")
    p.add_argument("--forever", action="store_true", help="keep running until Ctrl+C")
    p.add_argument("--poll", type=float, default=2.0, help="seconds between checks with --forever")

    p = sub.add_parser("requeue", help="override a rejection and continue the lesson")
    p.add_argument("code")
    p = sub.add_parser("retry", help="give a halted lesson a fresh set of attempts")
    p.add_argument("code")
    p = sub.add_parser(
        "discard-action",
        help="forget an interrupted action AFTER checking by hand that it did not happen",
    )
    p.add_argument("key")
    p = sub.add_parser("fake-approve", help="(fake) approve one waiting lesson for publishing")
    p.add_argument("code")
    p = sub.add_parser("learn", help="teach it which playlist your past titles went to (title TAB playlist per line), or --show")
    p.add_argument("file", type=Path, nargs="?", help="text file: a title, a TAB, a playlist name or id")
    p.add_argument("--catalog", type=Path, help="catalog.json: lets the file use playlist names")
    p.add_argument("--check", action="store_true", help="measure how well it would have guessed your past titles (needs --catalog)")
    p = sub.add_parser("popup-demo", help="open the 'iPhone connected: transcribe?' window to try it")
    p.add_argument("--seconds", type=float, default=120.0, help="no answer after this many seconds counts as No")
    p = sub.add_parser("choose", help="choose, for each new video, whether to transcribe it (shows the time it takes)")
    p.add_argument("--list", action="store_true", help="only show what is waiting")
    p.add_argument("--all-yes", action="store_true", help="transcribe everything that is waiting")
    p.add_argument("--all-no", action="store_true", help="skip transcription for everything that is waiting")
    p = sub.add_parser("transcribe", help="transcribe a video file (or a part of it) and print the JSON path")
    p.add_argument("file", type=Path)
    p.add_argument("--from", dest="start", type=float, default=None, help="start, in seconds")
    p.add_argument("--to", dest="end", type=float, default=None, help="end, in seconds")
    p.add_argument("--engine", choices=("local", "google"), default=None,
                   help="override [transcribe] engine (to compare the two on the same file)")
    p = sub.add_parser("secrets", help="keys and sign-ins in Windows Credential Manager (never printed)")
    sp = p.add_subparsers(dest="action", required=True)
    sp.add_parser("status", help="which secrets are stored (not their values)")
    q = sp.add_parser("anthropic", help="store the Anthropic API key (asked for without echo)")
    q.add_argument("--clipboard", action="store_true", help="take the key from the clipboard (then clear it)")
    q = sp.add_parser("google-client", help="store the Google OAuth client from the downloaded client_secret_....json")
    q.add_argument("file", type=Path)
    q = sp.add_parser("delete", help="remove one stored secret")
    q.add_argument("name", choices=SECRET_NAMES)
    p = sub.add_parser("build-catalog", help="read the channel's playlists (and past titles) into catalog.json")
    p.add_argument("--out", type=Path, default=Path("catalog.json"))
    p.add_argument("--titles", type=Path, help="also write past video titles with their playlist (for `shiur learn`)")
    p = sub.add_parser("doctor", help="check that everything is in place for the real service (nothing is sent)")
    p.add_argument("--online", action="store_true",
                   help="also make one tiny read-only call to Claude, YouTube and Gmail to prove the keys work")
    p = sub.add_parser("auth", help="sign in to Google once in the browser")
    p.add_argument("service", choices=("youtube", "gmail", "gcloud"))
    p = sub.add_parser("shorts", help="hand a finished lesson to the separate Shorts system (or just write its request.json)")
    p.add_argument("code")
    p.add_argument("--request-only", action="store_true", help="only write request.json, do not run the command")
    p = sub.add_parser("pack-setup", help="put config.toml, the catalog, assets (and optionally the database) in one zip, to move to another PC")
    p.add_argument("out", type=Path)
    p.add_argument("--with-state", action="store_true", help="also the database: lessons, learned titles, the review-page secret")
    p.add_argument("--with-secrets", action="store_true",
                   help="also the keys and sign-ins; the whole pack is then sealed with a passphrase you choose")
    p = sub.add_parser("unpack-setup", help="unpack a pack made by pack-setup into this project folder (and the data folder)")
    p.add_argument("zip", type=Path)
    p.add_argument("--force", action="store_true", help="overwrite files, the database and keys that already exist")
    return parser


SECRET_NAMES = ("anthropic", "youtube", "gmail", "gcloud", "google-client")


def _read_clipboard() -> str:
    import subprocess

    import re

    out = subprocess.run(
        ["powershell", "-NoProfile", "-Command", "Get-Clipboard"], capture_output=True, text=True, errors="replace",
    )
    # find the key inside the text: an invisible character or a stray line must not hide it
    found = re.search(r"sk-ant-[A-Za-z0-9_\-]{20,}", out.stdout)
    return found.group(0) if found else ""


def _clear_clipboard() -> None:
    import subprocess

    subprocess.run(["powershell", "-NoProfile", "-Command", "Set-Clipboard -Value ' '"], capture_output=True)


def cmd_secrets(cfg: Config, args: argparse.Namespace) -> int:
    """Keys and tokens live in Windows Credential Manager. This never prints one."""
    import getpass

    from .oauth import store_client_from_json
    from .secrets import default_store

    store = default_store()
    if args.action == "status":
        for name in SECRET_NAMES:
            print(f"{name:14} {'stored' if store.get(name) else 'not set'}")
        return 0
    if args.action == "anthropic":
        if args.clipboard:
            value = _read_clipboard()
            if not value.startswith("sk-ant-"):
                print("No Anthropic key found on the clipboard (a key starts with sk-ant- and is long). Copy it again.")
                return 1
        else:
            value = getpass.getpass("Paste the Anthropic API key (nothing is shown): ").strip()
        if not value:
            print("Nothing entered; nothing stored.")
            return 1
        store.set("anthropic", value)
        if args.clipboard:
            _clear_clipboard()
        print("Stored. It is kept in Windows Credential Manager, not in any file."
              + (" The clipboard was cleared." if args.clipboard else ""))
        return 0
    if args.action == "google-client":
        client = store_client_from_json(store, Path(args.file).read_text(encoding="utf-8"))
        print(f"Stored the Google OAuth client ({client.client_id[:12]}...).")
        return 0
    if args.action == "delete":
        store.delete(args.name)
        print(f"{args.name} removed.")
        return 0
    return 1


def cmd_build_catalog(cfg: Config, args: argparse.Namespace) -> int:
    """Read the channel (read-only): its playlists go into catalog.json, its past titles into a file for `shiur learn`."""
    import json
    import time

    from .oauth import StoredToken, load_client
    from .secrets import default_store
    from .youtube.catalog_export import catalog_json, fetch_playlists, fetch_titles
    from .youtube.http import UrllibTransport

    store, transport = default_store(), UrllibTransport()
    token = StoredToken(load_client(store), store, "youtube", transport=transport, clock=time.time)

    def get(url: str):
        return transport.request("GET", url, {"Authorization": f"Bearer {token.access_token()}"}, None, timeout=60.0)

    playlists = fetch_playlists(get)
    print(f"{len(playlists)} playlists on the channel:")
    for pid, name in playlists.items():
        print(f"  {name}")
    existing = json.loads(args.out.read_text(encoding="utf-8")) if args.out.is_file() else None
    args.out.write_text(catalog_json(playlists, existing), encoding="utf-8")
    print(f"Wrote {args.out}. Rabbis and series (with their playlist) are still yours to add by hand.")
    if args.titles:
        rows = fetch_titles(get, playlists)
        args.titles.write_text("\n".join(f"{t}\t{pid}" for t, pid in rows) + "\n", encoding="utf-8")
        print(f"Wrote {len(rows)} past titles to {args.titles}. Next: shiur learn {args.titles} --catalog {args.out} --check")
    return 0


def cmd_doctor(cfg: Config, args: argparse.Namespace) -> int:
    """Is everything in place for `shiur service --production`? Nothing is sent and no secret is shown."""
    from .doctor import BAD, OK, check
    from .secrets import default_store

    marks = {OK: "[ok]  ", "warn": "[warn]", BAD: "[FIX] "}
    results = check(cfg, default_store())
    for status, text in results:
        print(f"{marks[status]} {text}")
    problems = sum(1 for status, _ in results if status == BAD)
    if args.online:
        from .doctor import check_online

        print("\nLive check (read-only; Claude costs a fraction of a cent):")
        for status, text in check_online(cfg, default_store()):
            print(f"{marks[status]} {text}")
            problems += status == BAD
    print()
    print("Ready." if not problems else f"{problems} thing(s) to fix before `shiur service --production`.")
    return 1 if problems else 0


def cmd_auth(cfg: Config, args: argparse.Namespace) -> int:
    """Sign in once in the browser: `youtube` as the channel account, `gmail` as the bot account."""
    from .oauth import GCLOUD_SCOPES, GMAIL_SCOPES, YOUTUBE_SCOPES, authorize, load_client
    from .secrets import default_store

    store = default_store()
    scopes = {"youtube": YOUTUBE_SCOPES, "gmail": GMAIL_SCOPES, "gcloud": GCLOUD_SCOPES}[args.service]
    who = {"youtube": "the CHANNEL account", "gmail": "the BOT Gmail account",
           "gcloud": "the account that owns the Google Cloud project (billing)"}[args.service]
    print(f"A browser window opens: sign in as {who} and allow access. (An 'unverified app' warning is expected.)")
    authorize(load_client(store), scopes, store, args.service)
    print(f"Signed in for {args.service}. The sign-in is kept in Windows Credential Manager.")
    return 0


def cmd_shorts(cfg: Config, args: argparse.Namespace) -> int:
    """The doorway for the separate Shorts system: build the request for a finished lesson and, when a
    `[shorts] command` is set, run it and keep its answer on the lesson. Never changes the lesson's state."""
    from .metadata.catalog import load_catalog
    from .shorts.contract import ShortsError
    from .shorts.external import ExternalShortsProvider, prepare
    from .shorts.request import build_request

    db = _open_db(cfg)
    lesson = db.get_lesson(args.code)
    catalog_path = Path(cfg.source.catalog_path) if cfg.source.catalog_path else None
    catalog = load_catalog(catalog_path) if catalog_path and catalog_path.is_file() else None
    request = build_request(cfg, db, lesson, catalog)
    if args.request_only or not cfg.shorts.command:
        prepared = prepare(request)
        if isinstance(prepared, ShortsError):
            print(f"Error: {prepared.message}")
            return 1
        print(f"Wrote {prepared[0]} ({len(request.moments)} suggested moment(s)).")
        if not args.request_only:
            print('No [shorts] command is set in config.toml, so nothing was run. Set it to connect the Shorts system, e.g. command = ["python", "D:/shorts/make_shorts.py"].')
        return 0
    result = ExternalShortsProvider(cfg.shorts.command, cfg.shorts.timeout_s).generate(request)
    runs = int((lesson.data.get("shorts") or {}).get("runs", 0)) + 1
    if isinstance(result, ShortsError):
        db.set_lesson_data(lesson.code, {"shorts": {"runs": runs, "error": result.message, "clips": []}})
        print(f"The Shorts system failed: {result.message}")
        return 1
    clips = [{"path": str(c.path), "title": c.title, "start": c.start, "end": c.end} for c in result.clips]
    db.set_lesson_data(lesson.code, {"shorts": {"runs": runs, "error": None, "clips": clips}})
    print(f"{len(clips)} clip(s):")
    for c in clips:
        print(f"  {c['path']}  {c['title']}")
    return 0


def cmd_pack_setup(cfg: Config, args: argparse.Namespace) -> int:
    from .portable import pack

    import getpass

    from .portable import MIN_PASSPHRASE
    from .secrets import default_store

    config_path = args.config or (Path("config.toml") if Path("config.toml").is_file() else None)
    secrets: dict[str, str] = {}
    passphrase = None
    if args.with_secrets:
        store = default_store()
        secrets = {name: value for name in SECRET_NAMES if (value := store.get(name))}
        print(f"Keys and sign-ins found on this PC: {', '.join(sorted(secrets)) or 'none'}")
        print(f"Choose a passphrase (at least {MIN_PASSPHRASE} characters). You will type it again on the new PC;")
        print("it is not stored anywhere, and without it the pack cannot be opened.")
        passphrase = getpass.getpass("Passphrase (nothing is shown): ")
        if len(passphrase) < MIN_PASSPHRASE:
            print(f"Too short: at least {MIN_PASSPHRASE} characters. Nothing written.")
            return 1
        if getpass.getpass("Type it again: ") != passphrase:
            print("The two passphrases differ. Nothing written.")
            return 1
    report = pack(cfg, config_path, args.out, Path.cwd(), with_state=args.with_state, secrets=secrets, passphrase=passphrase)
    print(f"Wrote {args.out}: {len(report.packed)} file(s)" + (" and the database." if report.state else "."))
    for name in report.packed:
        print(f"  {name}")
    if report.secrets:
        print(f"  keys and sign-ins: {', '.join(report.secrets)}")
    for line in report.skipped:
        print(f"  NOT packed: {line}")
    if passphrase:
        print("\nThe pack is sealed with your passphrase: it may go by cloud drive or email, but never send the passphrase with it.")
    else:
        print("\nThe zip holds private data (addresses, titles" + (", lesson history" if report.state else "")
              + "): carry it on a USB stick, not by email.")
        print("Keys and sign-ins do NOT travel. On the new PC run: shiur secrets anthropic, shiur secrets google-client FILE,")
        print("shiur auth youtube, shiur auth gmail, shiur auth gcloud (if the Google engine is used). Stop the service on this PC first.")
    return 0


def cmd_unpack_setup(cfg: Config, args: argparse.Namespace) -> int:
    import getpass

    from .portable import is_sealed, unpack
    from .secrets import default_store

    passphrase, store = None, None
    if is_sealed(args.zip):
        passphrase = getpass.getpass(f"Passphrase of {args.zip.name} (nothing is shown): ")
        store = default_store()
    report = unpack(args.zip, Path.cwd(), cfg.data_dir, force=args.force, passphrase=passphrase,
                    store=store, allowed_secrets=SECRET_NAMES)
    for name in report.written:
        print(f"  wrote {name}")
    for name in report.kept:
        print(f"  kept the existing {name} (use --force to replace it)")
    if report.state:
        print(f"  database: {report.state} in {cfg.data_dir}")
    for name in report.secrets_written:
        print(f"  stored the key/sign-in {name} in Windows Credential Manager")
    for name in report.secrets_kept:
        print(f"  kept the key/sign-in {name} already stored here (use --force to replace it)")
    if passphrase:
        print("\nNext: `uv run shiur doctor --online`. You may now delete the pack file.")
    else:
        print("\nNext: the secrets (see `shiur pack-setup` output), then `uv run shiur doctor --online`.")
    return 0


COMMANDS = {
    "shorts": cmd_shorts,
    "pack-setup": cmd_pack_setup,
    "unpack-setup": cmd_unpack_setup,
    "build-catalog": cmd_build_catalog,
    "doctor": cmd_doctor,
    "secrets": cmd_secrets,
    "auth": cmd_auth,
    "status": cmd_status,
    "list": cmd_list,
    "run": cmd_run,
    "service": cmd_service,
    "requeue": cmd_requeue,
    "retry": cmd_retry,
    "discard-action": cmd_discard_action,
    "fake-approve": cmd_fake_approve,
    "transcribe": cmd_transcribe,
    "choose": cmd_choose,
    "popup-demo": cmd_popup_demo,
    "learn": cmd_learn,
}


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    config_path = args.config
    if config_path is None and Path("config.toml").is_file():
        config_path = Path("config.toml")  # the local settings next to the project
    cfg = load_config(config_path, args.data_dir)
    try:
        return COMMANDS[args.command](cfg, args)
    except (ShiurError, LookupError) as exc:
        print(f"Error: {exc}")
        return 1
