"""`shiur service`: the long-running process that Task Scheduler starts at logon.

One instance per data folder (the same OS-held file lock as `shiur run`, which vanishes if the
process dies, so a crashed run never blocks the restart). Logs rotate under `<data>/logs`. The PC
is kept awake only while a step is actually running. Disk-low and quiet windows come in as gates
on the orchestrator.

Until Phase 14 the adapters are the fakes; `build_context` and `build_steps` are the seams where
the real ones get wired.
"""

from __future__ import annotations

import logging
import shutil
import threading
from typing import Callable, Mapping

from .config import Config
from .context import Context, build_fake_context
from .errors import NetworkDown
from .locking import InstanceLock
from .logging_setup import setup_logging
from .models import State
from .mail.compose import Addresses
from .notify import DigestSchedule, toast
from .orchestrator import Orchestrator, Step
from .power import KeepAwake
from .quiet import QuietGate
from .steps.fake_steps import build_fake_steps
from .storage.disk_guard import DiskGuard, DiskLevel
from .ingest.watcher import CutOffNotice, DeviceGate, PlugInWatcher
from .transcribe.choice import TranscribeChoiceGate

log = logging.getLogger("shiur")


def _disk_toast(level: DiskLevel, free_bytes: int) -> None:
    gb = free_bytes / 1e9
    if level == DiskLevel.WARN:
        toast("שיעורים: מעט מקום בדיסק", f"נותרו {gb:.1f} ג״ב. בקרוב העיבוד ייעצר.")
    elif level == DiskLevel.PAUSE:
        toast("שיעורים: העיבוד נעצר", f"נותרו {gb:.1f} ג״ב בלבד. פנו מקום והעיבוד יימשך מעצמו.")


def _run_hooks(hooks, offline: set | None = None) -> None:
    """Each hook on its own: one that keeps failing must not keep the others from running.
    `offline` holds the hooks already reported as waiting for the network (one line per outage)."""
    offline = set() if offline is None else offline
    for hook in hooks:
        try:
            hook()
        except NetworkDown as exc:  # the PC is offline: not a bug, no traceback every cycle
            if hook not in offline:
                log.warning("a service hook is waiting for the network: %r: %s", hook, exc)
            offline.add(hook)
        except Exception:  # noqa: BLE001
            log.exception("a service hook failed: %r", hook)
        else:
            offline.discard(hook)


def _reply_poller(cfg: Config, ctx: Context, quiet: Callable[[], bool]):
    """Reads the owner's replies (needs the AI to understand them; with none, replies are not read)."""
    if ctx.llm is None:
        return None
    from .approval.interpreter import ReplyInterpreter
    from .approval.poller import ReplyPoller
    from .approval.policy import REQUIRED_FOR_PUBLISH, PolicyConfig

    m = cfg.mail
    required = REQUIRED_FOR_PUBLISH if cfg.thumbnail.mode == "provider" else tuple(
        i for i in REQUIRED_FOR_PUBLISH if i != "thumbnail")  # YouTube's own thumbnail: nothing of ours to approve
    policy = PolicyConfig(
        owner_addresses=frozenset({m.to.lower()}), require_dmarc=m.require_dmarc,
        trusted_authserv=m.trusted_authserv or None, required_items=required,
    )
    return ReplyPoller(
        ctx, ReplyInterpreter(ctx.llm), policy, Addresses(m.sender, m.to, m.message_id_domain),
        every_s=m.reply_poll_s, quiet=quiet,
    )


def run_service(
    cfg: Config,
    stop: threading.Event | None = None,
    build_context: Callable[[Config], Context] = build_fake_context,
    build_steps: Callable[[], Mapping[State, Step]] = build_fake_steps,
    poll_seconds: float = 2.0,
) -> int:
    stop = stop or threading.Event()
    setup_logging(cfg.data_dir / "logs")
    with InstanceLock(cfg.data_dir / "shiur.lock"):
        ctx = build_context(cfg)
        try:
            quiet_gate = QuietGate(cfg.quiet, ctx.clock)
            gates = [DiskGuard(cfg.data_dir, cfg.disk, on_change=_disk_toast), quiet_gate]
            if ctx.transcriber is not None and cfg.transcribe.mode == "wait":
                gates.append(TranscribeChoiceGate(cfg, ctx.db, toast))  # parks lessons until `shiur choose`
            if ctx.device is not None:
                gates.append(DeviceGate(ctx.device))  # no phone: copying waits, nothing fails
            cut_notice = CutOffNotice(toast, ctx.clock) if ctx.device is not None else None
            watcher = (
                PlugInWatcher(
                    ctx, notify=toast, on_connect=cut_notice.resumed, quiet=quiet_gate.quiet_now, background_ask=True,
                ) if cut_notice else None
            )
            replies = _reply_poller(cfg, ctx, quiet_gate.quiet_now)
            digest = DigestSchedule(
                ctx, cfg.digest, Addresses(cfg.mail.sender, cfg.mail.to, cfg.mail.message_id_domain),
                cfg.quiet.timezone, quiet=quiet_gate.quiet_now,
                free_bytes=lambda: shutil.disk_usage(cfg.data_dir).free,
            )
            cycle_hooks = [h for h in (watcher.tick if watcher else None, replies, digest) if h is not None]
            offline_hooks: set = set()
            awake = KeepAwake()
            orchestrator = Orchestrator(ctx, build_steps(), cfg.retry, gates=gates, on_wait=cut_notice)
            log.info("service started, data folder %s", cfg.data_dir)
            try:
                orchestrator.run_forever(
                    stop, poll_seconds=poll_seconds, on_busy=awake.set,
                    before_cycle=(lambda: _run_hooks(cycle_hooks, offline_hooks)) if cycle_hooks else None,
                )
            finally:
                awake.set(False)
                log.info("service stopped")
        finally:
            ctx.db.close()
    return 0
