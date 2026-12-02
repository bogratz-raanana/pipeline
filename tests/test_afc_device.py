"""The iPhone reader, without an iPhone: the device logic runs against a fake phone, and the adapter to
`pymobiledevice3` runs against a fake of the library's AFC service. What a real phone does is only known
from the first real run (tools/spike_afc.py)."""

import asyncio
import datetime

import pytest

from shiur.errors import DeviceGone, RetryableError
from shiur.ingest import afc_device as A
from shiur.ingest.afc_device import AfcDevice, IPhoneSession, classify, translate
from shiur.ingest.ingest import DeviceLocked, copy_verified, discover
from shiur.models import RemoteVideo

UDID = "00008140-001A2B3C4D5E6F70"
VIDEO = bytes(range(256)) * 4096  # 1 MiB of recognisable bytes
FILES = {
    "/DCIM/100APPLE/IMG_0001.MOV": VIDEO,
    "/DCIM/100APPLE/IMG_0002.HEIC": b"a photo",
    "/DCIM/101APPLE/IMG_0003.mp4": VIDEO[:300_000],
    "/DCIM/.MISC/notes.txt": b"x",
}


class FakeSession:
    def __init__(self, files, *, udid=UDID, cut_after_reads=None):
        self.files, self.udid, self.closed = files, udid, False
        self.cut_after_reads, self.reads = cut_after_reads, 0

    def listdir(self, path):
        if path == "/DCIM":
            return sorted({p.split("/")[2] for p in self.files})
        return sorted(p.rsplit("/", 1)[1] for p in self.files if p.rsplit("/", 1)[0] == path)

    def isdir(self, path):
        return path.count("/") == 2

    def stat(self, path):
        return len(self.files[path]), 1_000

    def read(self, path, offset, length):
        self.reads += 1
        if self.cut_after_reads is not None and self.reads > self.cut_after_reads:
            raise DeviceGone("the cable came out")
        return self.files[path][offset:offset + length]

    def close(self):
        self.closed = True


class FakeBackend:
    def __init__(self, files=FILES, serials=(UDID,), open_error=None, cut_after_reads=None):
        self.files, self.serials, self.open_error = files, list(serials), open_error
        self.cut_after_reads, self.sessions = cut_after_reads, []

    def usb_serials(self):
        return list(self.serials)

    def open(self, udid):
        if self.open_error:
            raise self.open_error
        session = FakeSession(self.files, cut_after_reads=self.cut_after_reads)
        self.sessions.append(session)
        return session


# ---------------------------------------------------------------- the device

def test_it_lists_videos_in_every_dcim_folder_and_nothing_else():
    device = AfcDevice(FakeBackend())
    videos = device.list_videos()
    assert [(v.path, v.size, v.mtime) for v in videos] == [
        ("/DCIM/100APPLE/IMG_0001.MOV", len(VIDEO), 1_000),
        ("/DCIM/101APPLE/IMG_0003.mp4", 300_000, 1_000),
    ]
    assert {v.device_udid for v in videos} == {UDID}
    assert device.backend.sessions[0].closed  # the connection is always released


def test_a_locked_phone_counts_as_plugged_in_and_an_absent_one_does_not():
    assert AfcDevice(FakeBackend(open_error=DeviceLocked("locked"))).connected()
    assert not AfcDevice(FakeBackend(serials=())).connected()
    assert AfcDevice(FakeBackend(), UDID.replace("-", "")).connected()  # the dash does not matter
    assert not AfcDevice(FakeBackend(), "00000000-0000000000000000").connected()  # another phone is not ours


def test_the_presence_check_never_raises():
    class Broken(FakeBackend):
        def usb_serials(self):
            raise RuntimeError("usbmuxd exploded")

    assert AfcDevice(Broken()).connected() is False


def test_copy_writes_the_whole_video_and_resume_continues_where_it_stopped(tmp_path):
    device = AfcDevice(FakeBackend())
    video = RemoteVideo(UDID, "/DCIM/100APPLE/IMG_0001.MOV", len(VIDEO), 1_000)
    whole = tmp_path / "whole.part"
    device.copy(video, whole)
    assert whole.read_bytes() == VIDEO

    half = tmp_path / "half.part"
    half.write_bytes(VIDEO[:400_000] + b"garbage past the agreed offset")
    device.copy(video, half, resume_from=400_000)
    assert half.read_bytes() == VIDEO


def test_a_cut_cable_keeps_the_partial_file_and_says_how_far_it_got(tmp_path, monkeypatch):
    monkeypatch.setattr(A, "CHUNK", 200_000)  # several reads, so the cut falls in the middle
    backend = FakeBackend(cut_after_reads=1)
    video = RemoteVideo(UDID, "/DCIM/100APPLE/IMG_0001.MOV", len(VIDEO), 1_000)
    part = tmp_path / "x.part"
    with pytest.raises(DeviceGone) as info:
        AfcDevice(backend).copy(video, part)
    assert info.value.done == len(part.read_bytes()) > 0 and info.value.total == len(VIDEO)
    assert 0 < info.value.percent < 100 and backend.sessions[0].closed


def test_copy_verified_finishes_a_cut_copy_on_the_next_try(tmp_path, monkeypatch):
    monkeypatch.setattr(A, "CHUNK", 200_000)  # several reads, so a cut can fall in the middle
    video = RemoteVideo(UDID, "/DCIM/100APPLE/IMG_0001.MOV", len(VIDEO), 1_000)
    dest = tmp_path / "raw" / "IMG_0001.MOV"
    with pytest.raises(DeviceGone):
        copy_verified(AfcDevice(FakeBackend(cut_after_reads=2)), video, dest, redo_bytes=100_000)
    assert not dest.exists() and dest.with_name(dest.name + ".part").exists()
    digest = copy_verified(AfcDevice(FakeBackend()), video, dest, redo_bytes=100_000)
    assert dest.read_bytes() == VIDEO and digest


def test_a_locked_phone_is_a_toast_not_an_error(ctx):
    told = []
    created = discover(ctx.db, AfcDevice(FakeBackend(open_error=DeviceLocked("unlock it"))), now=lambda: 10**9,
                       stable_seconds=0, recheck_seconds=0, sleep=lambda s: None, on_locked=told.append)
    assert created == 0 and told == ["unlock it"]


def test_new_videos_become_lessons_once(ctx):
    kw = dict(now=lambda: 10**9, stable_seconds=0, recheck_seconds=0, sleep=lambda s: None)
    device = AfcDevice(FakeBackend())
    assert discover(ctx.db, device, **kw) == 2
    assert discover(ctx.db, device, **kw) == 0


# ---------------------------------------------------------------- how errors from the phone are sorted

def named(name, *bases):
    return type(name, bases or (Exception,), {})("boom")


@pytest.mark.parametrize("name", ["PasswordRequiredError", "PasscodeRequiredError", "NotTrustedError", "NotPairedError",
                                  "PairingDialogResponsePendingError", "UserDeniedPairingError"])
def test_lock_and_trust_errors_are_toasts(name):
    assert classify(named(name)) == "locked" and isinstance(translate(named(name), "x"), DeviceLocked)


@pytest.mark.parametrize("exc", [named("NoDeviceConnectedError"), named("StreamClosedError", type("ConnectionTerminatedError", (Exception,), {})),
                                 named("MuxException"), ConnectionResetError("reset"), TimeoutError("slow"), EOFError()])
def test_a_phone_that_went_away_is_waited_for(exc):
    assert classify(exc) == "gone" and isinstance(translate(exc, "copying"), DeviceGone)


def test_anything_else_is_a_retryable_error_never_a_crash():
    out = translate(ValueError("odd"), "listing")
    assert type(out) is RetryableError and "ValueError" in str(out)


def test_the_real_librarys_error_names_are_the_ones_sorted_here():
    exceptions = pytest.importorskip("pymobiledevice3.exceptions")

    def instance(name):  # some of the library's errors need constructor arguments we do not have here
        cls = getattr(exceptions, name)
        return cls.__new__(cls)

    for name in sorted(A._LOCKED):
        assert classify(instance(name)) == "locked", name
    for name in ("NoDeviceConnectedError", "DeviceNotFoundError", "NotConnectedError", "ConnectionTerminatedError",
                 "StreamClosedError", "MuxException", "AfcException"):
        assert classify(instance(name)) == "gone", name


# ---------------------------------------------------------------- the adapter to the library, with a fake AFC service

class FakeAfc:
    def __init__(self, data=VIDEO, fail=None):
        self.data, self.fail, self.opened, self.closed = data, fail, 0, []

    async def listdir(self, path):
        return ["100APPLE"]

    async def isdir(self, path):
        return True

    async def stat(self, path):
        return {"st_size": str(len(self.data)), "st_mtime": datetime.datetime.fromtimestamp(1_700_000_000)}

    async def fopen(self, path, mode="r"):
        self.opened += 1
        return 7

    async def pread(self, handle, size, offset):
        if self.fail:
            raise self.fail
        assert handle == 7
        return self.data[offset:offset + size]

    async def fclose(self, handle):
        self.closed.append(handle)

    async def __aexit__(self, *exc):
        return None


def test_the_adapter_turns_the_librarys_answers_into_plain_values():
    afc = FakeAfc()
    session = IPhoneSession(asyncio.new_event_loop(), FakeAfc(), afc, UDID)
    assert session.listdir("/DCIM") == ["100APPLE"] and session.isdir("/DCIM/100APPLE")
    assert session.stat("/DCIM/100APPLE/a.MOV") == (len(VIDEO), 1_700_000_000)  # a datetime becomes epoch seconds
    assert session.read("/DCIM/100APPLE/a.MOV", 10, 5) == VIDEO[10:15] and session.read("/DCIM/100APPLE/a.MOV", 20, 5) == VIDEO[20:25]
    assert afc.opened == 1  # one open for many reads of the same file
    session.close()
    assert afc.closed == [7]


def test_the_adapter_sorts_the_librarys_errors():
    for error, kind in ((named("PasswordRequiredError"), DeviceLocked), (named("ConnectionTerminatedError"), DeviceGone),
                        (ValueError("odd"), RetryableError)):
        session = IPhoneSession(asyncio.new_event_loop(), FakeAfc(), FakeAfc(fail=error), UDID)
        with pytest.raises(kind):
            session.read("/DCIM/100APPLE/a.MOV", 0, 10)
        session.close()
