"""Everything a step needs, bundled so steps stay plain functions."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable

from .actions import ActionLog
from .config import Config
from .db import Database
from .ports import Mailbox, VideoHost


@dataclass
class Context:
    db: Database
    cfg: Config
    clock: Callable[[], float]
    video_host: VideoHost
    mailbox: Mailbox
    actions: ActionLog


def build_fake_context(cfg: Config, clock: Callable[[], float] = time.time) -> Context:
    from .fakes.mailbox import FakeMailbox
    from .fakes.video_host import FakeVideoHost

    db = Database(cfg.db_path, clock=clock, code_prefix=cfg.code_prefix)
    return Context(
        db=db,
        cfg=cfg,
        clock=clock,
        video_host=FakeVideoHost(cfg.fake_dir / "videos"),
        mailbox=FakeMailbox(cfg.fake_dir / "outbox"),
        actions=ActionLog(db),
    )
