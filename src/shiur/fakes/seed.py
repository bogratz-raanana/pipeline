"""Pretend recordings for `shiur run --fake --seed N`.

Deterministic on purpose: seeding twice finds the same recordings and creates no new lessons.
Every third recording is a "nonlesson" so the reject path is exercised too, and the recordings
cycle through four different ways of shooting so every processing decision is exercised.
"""

from __future__ import annotations

from ..capture import CaptureProfile
from ..db import Database

FAKE_UDID = "FAKE-IPHONE"
_BASE_MTIME = 1_700_000_000

FAKE_PROFILES = (
    # 1080p 30 fps, the chosen setting: nothing to do
    CaptureProfile(1920, 1080, 30.0, "hevc", 8, "bt709", False, 0, False, 3600.0, 8_000_000, 3_600_000_000, True, 2),
    # 4K 60 fps SDR, the old setting: heavy, scaled down and frame rate halved
    CaptureProfile(3840, 2160, 60.0, "hevc", 8, "bt709", False, 0, False, 3600.0, 53_000_000, 24_000_000_000, True, 2),
    # 4K 30 fps HDR (HLG + Dolby Vision) held upright: tone-mapped and padded
    CaptureProfile(2160, 3840, 30.0, "hevc", 10, "arib-std-b67", True, 270, False, 3600.0, 30_000_000, 13_500_000_000, True, 2),
    # 1080p at 59.94 fps, variable, no sound: frame rate converted, warning about audio
    CaptureProfile(1920, 1080, 59.94, "h264", 8, "bt709", False, 0, True, 3600.0, 12_000_000, 5_400_000_000, False, 0),
)


def seed_fake_lessons(db: Database, count: int) -> int:
    created = 0
    for i in range(count):
        name = "nonlesson" if i % 3 == 2 else "lesson"
        lesson, is_new = db.register_recording(
            FAKE_UDID,
            f"DCIM/100APPLE/IMG_{i:04d}_{name}.MOV",
            size=1_000_000 + i,
            mtime=_BASE_MTIME + i,
        )
        recording_id = db.recordings_for(lesson.id)[0]["id"]
        db.set_recording_profile(recording_id, FAKE_PROFILES[i % len(FAKE_PROFILES)])
        created += int(is_new)
    return created
