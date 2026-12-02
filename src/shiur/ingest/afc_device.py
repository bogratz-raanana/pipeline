"""The real iPhone over USB, read-only, through Apple's file service (AFC) and `pymobiledevice3`.

`AfcDevice` follows the same `DeviceSource` rules as `FolderDevice`: it lists the videos in `/DCIM`,
copies one from a byte offset (so a cut cable resumes), and never writes, renames or deletes anything
on the phone. The library is touched only in `PyMobileBackend`; everything else here is plain code
that is tested with a fake backend.

Three kinds of trouble, three different outcomes (see `classify`):
  * the phone is locked or does not trust this PC  -> `DeviceLocked`: one toast, no error loop;
  * the phone went away (cable, sleep, no driver)    -> `DeviceGone`: lessons wait, nothing is used up;
  * anything else the phone says                     -> `RetryableError`: retried with the usual back-off.

Written against pymobiledevice3 11.52.1 (read from its sources, 2026-12-02). NOT yet run on a real
iPhone: `tools/spike_afc.py` is the first real run, and it needs Apple's driver (Apple Devices app).
"""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from typing import Any, Protocol

from ..errors import DeviceGone, PermanentError, RetryableError
from ..models import RemoteVideo
from .ingest import DeviceLocked

log = logging.getLogger("shiur")

VIDEO_EXTENSIONS = {".mov", ".mp4", ".m4v"}
CHUNK = 4 * 1024 * 1024
PAIR_TIMEOUT_S = 20.0  # how long the first "Trust this computer?" dialog is waited for; then a toast asks the owner

# Class names of pymobiledevice3's errors (matched by name along the class hierarchy, so this module
# imports nothing from the library).
_LOCKED = frozenset({
    "PasswordRequiredError", "PasscodeRequiredError", "NotTrustedError", "NotPairedError", "PairingError",
    "PairingDialogResponsePendingError", "UserDeniedPairingError", "InvalidHostIDError", "FatalPairingError",
})
_GONE = frozenset({
    "NoDeviceConnectedError", "DeviceNotFoundError", "NotConnectedError", "ConnectionTerminatedError",
    "StreamClosedError", "ChannelClosedError", "MuxException", "ConnectionFailedError", "AfcException",
})


def classify(exc: BaseException) -> str | None:
    """"locked", "gone" or None (unknown) for an error raised by the phone's side."""
    names = {cls.__name__ for cls in type(exc).__mro__}
    if names & _LOCKED:
        return "locked"
    if names & _GONE or isinstance(exc, (ConnectionError, TimeoutError, EOFError, asyncio.TimeoutError)):
        return "gone"
    return None


def translate(exc: BaseException, what: str) -> Exception:
    """The error of ours that the pipeline knows how to wait out."""
    kind = classify(exc)
    detail = f"{type(exc).__name__}: {exc}".strip(": ")
    if kind == "locked":
        return DeviceLocked(f"the iPhone is locked or does not trust this PC yet ({detail})")
    if kind == "gone":
        return DeviceGone(f"the iPhone went away while {what} ({detail})")
    return RetryableError(f"the iPhone could not be read while {what} ({detail})")


# ---------------------------------------------------------------- what the device logic needs from a phone

class PhoneSession(Protocol):
    """One open connection to one phone. Errors it raises are already `DeviceLocked`/`DeviceGone`/`RetryableError`."""

    udid: str

    def listdir(self, path: str) -> list[str]: ...
    def isdir(self, path: str) -> bool: ...
    def stat(self, path: str) -> tuple[int, int]: ...  # (size in bytes, modified time as epoch seconds)
    def read(self, path: str, offset: int, length: int) -> bytes: ...
    def close(self) -> None: ...


class PhoneBackend(Protocol):
    def usb_serials(self) -> list[str]:
        """Serials of the iPhones plugged in by USB: cheap, needs no pairing, never raises."""

    def open(self, udid: str | None) -> PhoneSession: ...


# ---------------------------------------------------------------- the device

class AfcDevice:
    def __init__(self, backend: PhoneBackend, udid: str | None = None) -> None:
        self.backend = backend
        self.wanted = udid or None  # None: the first iPhone found
        self.udid = udid or "IPHONE"

    def connected(self) -> bool:
        """Plugged in (a locked phone counts as plugged in)."""
        try:
            serials = self.backend.usb_serials()
        except Exception:  # noqa: BLE001 - a presence check must never raise
            return False
        if self.wanted is None:
            return bool(serials)
        wanted = self.wanted.replace("-", "")
        return any(s.replace("-", "") == wanted for s in serials)

    def list_videos(self) -> list[RemoteVideo]:
        session = self.backend.open(self.wanted)
        try:
            found: list[RemoteVideo] = []
            for folder in sorted(session.listdir("/DCIM")):
                base = f"/DCIM/{folder}"
                if not session.isdir(base):
                    continue
                for name in session.listdir(base):
                    if Path(name).suffix.lower() in VIDEO_EXTENSIONS:
                        size, mtime = session.stat(f"{base}/{name}")
                        found.append(RemoteVideo(session.udid, f"{base}/{name}", size, mtime))
            return found
        finally:
            session.close()

    def copy(self, video: RemoteVideo, dest: Path, resume_from: int = 0) -> None:
        """Append the bytes of `video` from `resume_from` onward to `dest` (a `.part` file). A cut-off
        raises `DeviceGone` with how far it got; the partial file is kept for the next call."""
        session = self.backend.open(self.wanted)
        offset = resume_from
        try:
            with open(dest, "ab" if resume_from else "wb") as out:
                if resume_from:
                    out.truncate(resume_from)  # never trust bytes past the offset we agreed on
                    out.seek(resume_from)
                while offset < video.size:
                    data = session.read(video.path, offset, min(CHUNK, video.size - offset))
                    if not data:
                        raise DeviceGone(f"{video.path}: the iPhone returned no data at byte {offset}")
                    out.write(data)
                    offset += len(data)
                out.flush()
                os.fsync(out.fileno())
        except DeviceGone as e:
            raise DeviceGone(str(e), done=offset, total=video.size) from e
        finally:
            session.close()


# ---------------------------------------------------------------- the real library, in one place

class IPhoneSession:
    """One lockdown + AFC connection, driven from a private event loop (the service itself is synchronous)."""

    def __init__(self, loop: asyncio.AbstractEventLoop, lockdown: Any, afc: Any, udid: str) -> None:
        self._loop, self._lockdown, self._afc, self.udid = loop, lockdown, afc, udid
        self._handle: tuple[str, int] | None = None  # (path, AFC file handle) of the file being read

    def _run(self, coro, what: str):
        try:
            return self._loop.run_until_complete(coro)
        except (DeviceLocked, DeviceGone, RetryableError):
            raise
        except Exception as e:  # noqa: BLE001 - mapped to one of ours
            raise translate(e, what) from e

    def listdir(self, path: str) -> list[str]:
        return list(self._run(self._afc.listdir(path), "listing the videos"))

    def isdir(self, path: str) -> bool:
        return bool(self._run(self._afc.isdir(path), "listing the videos"))

    def stat(self, path: str) -> tuple[int, int]:
        info = self._run(self._afc.stat(path), "reading a video's details")
        mtime = info["st_mtime"]
        return int(info["st_size"]), int(mtime.timestamp() if hasattr(mtime, "timestamp") else mtime)

    def read(self, path: str, offset: int, length: int) -> bytes:
        if self._handle is None or self._handle[0] != path:
            self._close_file()
            self._handle = (path, self._run(self._afc.fopen(path, "r"), "opening a video"))
        return self._run(self._afc.pread(self._handle[1], length, offset), "copying a video")

    def _close_file(self) -> None:
        if self._handle is not None:
            handle, self._handle = self._handle[1], None
            try:
                self._loop.run_until_complete(self._afc.fclose(handle))
            except Exception:  # noqa: BLE001 - the connection may already be gone
                log.debug("could not close the file on the iPhone", exc_info=True)

    def close(self) -> None:
        self._close_file()
        for service in (self._afc, self._lockdown):
            try:
                self._loop.run_until_complete(service.__aexit__(None, None, None))
            except Exception:  # noqa: BLE001
                log.debug("could not close the iPhone connection cleanly", exc_info=True)
        self._loop.close()


class PyMobileBackend:
    """The only place that imports `pymobiledevice3`."""

    def __init__(self) -> None:
        try:
            import pymobiledevice3  # noqa: F401
        except ImportError as e:
            raise PermanentError("the iPhone library is not installed: run `uv sync --group phase0`") from e

    def usb_serials(self) -> list[str]:
        from pymobiledevice3.usbmux import list_devices

        loop = asyncio.new_event_loop()
        try:
            return [d.serial for d in loop.run_until_complete(list_devices()) if d.is_usb]
        except Exception:  # noqa: BLE001 - no usbmuxd (Apple's driver missing) is simply "no phone"
            log.debug("could not ask the iPhone service who is plugged in", exc_info=True)
            return []
        finally:
            loop.close()

    def open(self, udid: str | None) -> IPhoneSession:
        from pymobiledevice3.lockdown import create_using_usbmux
        from pymobiledevice3.services.afc import AfcService
        from pymobiledevice3.usbmux import list_devices

        loop = asyncio.new_event_loop()
        lockdown = afc = None
        try:
            devices = [d for d in loop.run_until_complete(list_devices()) if d.is_usb]
            if udid:
                devices = [d for d in devices if d.matches_udid(udid)]
            if not devices:
                raise DeviceGone("no iPhone is plugged in")
            serial = devices[0].serial
            lockdown = loop.run_until_complete(create_using_usbmux(serial=serial, pair_timeout=PAIR_TIMEOUT_S))
            lockdown = loop.run_until_complete(lockdown.__aenter__())
            afc = AfcService(lockdown)
            loop.run_until_complete(afc.__aenter__())
            return IPhoneSession(loop, lockdown, afc, serial)
        except (DeviceLocked, DeviceGone, RetryableError):
            _abandon(loop, afc, lockdown)
            raise
        except Exception as e:  # noqa: BLE001
            _abandon(loop, afc, lockdown)
            raise translate(e, "connecting") from e


def _abandon(loop: asyncio.AbstractEventLoop, *services: Any) -> None:
    """Close what was opened before a connection attempt failed."""
    for service in services:
        if service is not None:
            try:
                loop.run_until_complete(service.__aexit__(None, None, None))
            except Exception:  # noqa: BLE001
                log.debug("could not close a half-open iPhone connection", exc_info=True)
    loop.close()
