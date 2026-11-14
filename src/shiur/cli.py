"""Command line: shiur status | list | run | requeue | retry | fake-approve."""

from __future__ import annotations

import argparse
import logging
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
    lesson = _open_db(cfg).requeue(args.code)
    print(f"{lesson.code}: back in the queue ({lesson.state.value})")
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
        orchestrator = Orchestrator(ctx, build_fake_steps(), cfg.retry)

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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="shiur", description="Shiur video pipeline")
    parser.add_argument("--config", type=Path, help="path to config.toml")
    parser.add_argument("--data-dir", type=Path, help="folder for the database and work files")
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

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
    return parser


COMMANDS = {
    "status": cmd_status,
    "list": cmd_list,
    "run": cmd_run,
    "requeue": cmd_requeue,
    "retry": cmd_retry,
    "discard-action": cmd_discard_action,
    "fake-approve": cmd_fake_approve,
}


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.WARNING,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    cfg = load_config(args.config, args.data_dir)
    try:
        return COMMANDS[args.command](cfg, args)
    except (ShiurError, LookupError) as exc:
        print(f"Error: {exc}")
        return 1
