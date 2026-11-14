"""Phase 0 spike: can this PC read the iPhone's videos over USB, and can an interrupted copy resume?

READ-ONLY on the phone: it lists and reads files, never writes, deletes or changes anything on it.

Run on the OFFICE PC with the iPhone plugged in, unlocked, and "Trust" tapped:

    uv sync --group phase0
    uv run python tools/spike_afc.py                      # list devices and videos only
    uv run python tools/spike_afc.py --copy --limit-mb 300   # copy 300 MB, then stop on purpose
    uv run python tools/spike_afc.py --copy                  # run again: must RESUME, not restart

Also run the first command once with the phone LOCKED, to see which error appears.
The report is printed and saved as spike_afc_report.txt (your Windows user name is masked).
Interface checked against the pymobiledevice3 sources on 2026-11-12; not yet run on a real iPhone.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import os
import sys
import time
import traceback
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

VIDEO_EXTENSIONS = {".mov", ".mp4", ".m4v"}
CHUNK = 4 * 1024 * 1024  # pymobiledevice3 splits larger reads into 4 MB operations anyway

_FRIENDLY = {
    "PasswordRequiredError": "The phone is locked. Unlock it, then run again.",
    "PasscodeRequiredError": "The phone is locked. Unlock it, then run again.",
    "NotTrustedError": "The phone does not trust this PC yet. Tap Trust on the phone, enter its passcode, run again.",
    "NotPairedError": "The phone is not paired with this PC yet. Tap Trust on the phone, then run again.",
    "PairingDialogResponsePendingError": "Waiting for you to answer the Trust dialog on the phone. Answer it, then run again.",
    "UserDeniedPairingError": "Trust was refused on the phone. Unplug, replug, and tap Trust.",
    "NoDeviceConnectedError": "No iPhone found. Check the cable and port, unlock the phone, and try another cable if needed.",
    "DeviceNotFoundError": "That iPhone was not found. Check the cable.",
}


# ---------------------------------------------------------------- pure helpers (tested)


def mask_udid(udid: str | None) -> str:
    return "..." + udid[-4:] if udid else "?"


def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024 or unit == "TB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024
    return str(n)


def plan_resume(part_size: int | None, remote_size: int) -> int:
    """Byte offset to continue from. A partial file longer than the original cannot be trusted."""
    if not part_size or part_size < 0 or part_size > remote_size:
        return 0
    return part_size


def friendly_error(exc: BaseException) -> str | None:
    for cls in type(exc).__mro__:
        if cls.__name__ in _FRIENDLY:
            return _FRIENDLY[cls.__name__]
    return None


def newest_first(videos: list["Video"]) -> list["Video"]:
    return sorted(videos, key=lambda v: v.mtime, reverse=True)


@dataclass(frozen=True)
class Video:
    path: str
    size: int
    mtime: datetime


class Report:
    """Prints and keeps every line; masks the Windows user name before anything is shown."""

    def __init__(self) -> None:
        self.lines: list[str] = []

    def __call__(self, text: str = "") -> None:
        user = os.environ.get("USERNAME")
        if user:
            text = text.replace(user, "<user>")
        self.lines.append(text)
        print(text, flush=True)

    def save(self, path: Path) -> None:
        path.write_text("\n".join(self.lines) + "\n", encoding="utf-8")


# ---------------------------------------------------------------- phone access


async def find_device(say: Report, udid: str | None):
    from pymobiledevice3.usbmux import list_devices

    devices = [d for d in await list_devices() if d.is_usb]
    say(f"USB Apple devices found: {len(devices)}")
    for d in devices:
        say(f"  device {mask_udid(d.serial)} ({d.connection_type})")
    if udid:
        devices = [d for d in devices if d.matches_udid(udid)]
    return devices[0] if devices else None


async def collect_videos(afc) -> list[Video]:
    videos: list[Video] = []
    for folder in sorted(await afc.listdir("/DCIM")):
        folder_path = f"/DCIM/{folder}"
        if not await afc.isdir(folder_path):
            continue
        for name in await afc.listdir(folder_path):
            if Path(name).suffix.lower() in VIDEO_EXTENSIONS:
                info = await afc.stat(f"{folder_path}/{name}")
                videos.append(Video(f"{folder_path}/{name}", int(info["st_size"]), info["st_mtime"]))
    return videos


async def copy_with_resume(afc, say: Report, video: Video, dest: Path, limit_bytes: int | None) -> bool:
    """Copy one video, continuing a partial file if present. Returns True when complete."""
    dest.mkdir(parents=True, exist_ok=True)
    name = Path(video.path).name
    part, final = dest / (name + ".part"), dest / name
    existing = part.stat().st_size if part.exists() else None
    offset = plan_resume(existing, video.size)
    if existing and not offset:
        say(f"  discarding unusable partial file ({human(existing)})")
        part.unlink()
    if offset:
        say(f"  RESUMING at {human(offset)} of {human(video.size)}")
    else:
        say(f"  starting copy of {human(video.size)}")

    start_offset, started = offset, time.perf_counter()
    handle = await afc.fopen(video.path, "r")
    try:
        with open(part, "ab" if offset else "wb") as out:
            while offset < video.size:
                if limit_bytes is not None and offset - start_offset >= limit_bytes:
                    out.flush()
                    say(f"  stopped on purpose after {human(offset - start_offset)}; run again to resume")
                    return False
                data = await afc.pread(handle, min(CHUNK, video.size - offset), offset)
                if not data:
                    raise RuntimeError(f"the phone returned no data at offset {offset}")
                out.write(data)
                offset += len(data)
            out.flush()
            os.fsync(out.fileno())
        elapsed = max(time.perf_counter() - started, 1e-9)
        speed = (offset - start_offset) / elapsed
        say(f"  copied {human(offset - start_offset)} in {elapsed:.0f} s = {human(speed)}/s")
        say(f"  at this speed a 3.6 GB lesson takes about {3.6e9 / speed / 60:.1f} minutes")

        os.replace(part, final)
        say(f"  size on PC {human(final.stat().st_size)}; size on phone {human(video.size)}; "
            f"match: {final.stat().st_size == video.size}")
        # Spot-check the first and last chunk against the phone instead of trusting size alone.
        with open(final, "rb") as local:
            head = local.read(CHUNK)
            local.seek(max(0, video.size - CHUNK))
            tail = local.read(CHUNK)
        same_head = head == await afc.pread(handle, len(head), 0)
        same_tail = tail == await afc.pread(handle, len(tail), max(0, video.size - CHUNK))
        say(f"  first and last chunk identical to the phone: {same_head and same_tail}")
        digest = hashlib.sha256()
        with open(final, "rb") as local:
            for block in iter(lambda: local.read(1024 * 1024), b""):
                digest.update(block)
        say(f"  sha256 of the copy: {digest.hexdigest()}")
        return True
    finally:
        await afc.fclose(handle)


# ---------------------------------------------------------------- main


async def run(args: argparse.Namespace, say: Report) -> None:
    from pymobiledevice3.lockdown import create_using_usbmux
    from pymobiledevice3.services.afc import AfcService

    device = await find_device(say, args.udid)
    if device is None:
        say("No iPhone found over USB.")
        say("  " + _FRIENDLY["NoDeviceConnectedError"])
        return

    async with await create_using_usbmux(serial=device.serial) as lockdown:
        values = lockdown.all_values
        say(f"Model identifier: {values.get('ProductType')}  iOS: {values.get('ProductVersion')}")
        async with AfcService(lockdown) as afc:
            videos = newest_first(await collect_videos(afc))
            say(f"Videos in DCIM: {len(videos)}, total {human(sum(v.size for v in videos))}")
            for v in videos[:10]:
                say(f"  {Path(v.path).name:<18} {human(v.size):>10}  {v.mtime:%Y-%m-%d %H:%M}")
            if args.copy and videos:
                chosen = next((v for v in videos if Path(v.path).name == args.name), None) if args.name else videos[0]
                if chosen is None:
                    say(f"No video named {args.name} on the phone.")
                    return
                say(f"Copying {Path(chosen.path).name} to {args.dest}")
                limit = args.limit_mb * 1024 * 1024 if args.limit_mb else None
                complete = await copy_with_resume(afc, say, chosen, Path(args.dest), limit)
                say("COPY COMPLETE" if complete else "COPY STOPPED (partial file kept)")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--udid", help="only this device (default: first USB iPhone)")
    parser.add_argument("--copy", action="store_true", help="copy one video to the PC")
    parser.add_argument("--name", help="video file name to copy (default: the newest)")
    parser.add_argument("--dest", default="spike_out", help="folder for the copy")
    parser.add_argument("--limit-mb", type=int, help="stop after this many MB, to test resuming")
    parser.add_argument("--report", default="spike_afc_report.txt")
    args = parser.parse_args()

    say = Report()
    say(f"iPhone USB spike, {datetime.now():%Y-%m-%d %H:%M}")
    code = 0
    try:
        asyncio.run(run(args, say))
    except Exception as exc:  # noqa: BLE001 - the point of a spike is to report what failed
        message = friendly_error(exc)
        say(f"FAILED: {type(exc).__name__}: {exc}")
        if message:
            say("  " + message)
        else:
            say(traceback.format_exc())
        code = 1
    finally:
        say.save(Path(args.report))
        print(f"\nReport saved to {args.report}; paste its contents back into the chat.")
    return code


if __name__ == "__main__":
    sys.exit(main())
