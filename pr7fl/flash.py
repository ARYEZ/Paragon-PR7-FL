"""Writing an image to drives and checking it (no Qt), the way balenaEtcher does.

The source is read once, in CHUNK pieces; each piece goes to every target at the same time (one thread per drive), and
a BLAKE2 checksum of what was read is kept. Then every drive is read back and its checksum compared ("verifying").
A drive that fails is reported and the others carry on.

The first chunk (the partition table lives there) is written to each drive LAST: once a partition table is on a drive,
Windows may notice its partitions and mount them while the rest is still being written, and writes into a mounted
volume are refused.

Targets: `WindowsDisk` (\\\\.\\PhysicalDriveN through the Win32 API: the disk cleaned with diskpart first, as Etcher
does; unbuffered, sector-aligned writes, so the read-back comes from the drive and not Windows' cache) and `FileTarget`
(a Linux block device, or an ordinary file: what the tests write to).
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from .source import Source, open_stream, read_exactly

CHUNK = 4 * 1024 * 1024
FIRST = CHUNK                      # held back and written last (partition tables)


class Cancelled(Exception):
    pass


class TargetError(OSError):
    """A drive that can't be opened, cleaned, written or read: the message is a sentence to show."""


@dataclass
class Result:
    device: str
    name: str = ""
    ok: bool | None = None          # None: written but not verified (verification off or skipped)
    error: str = ""
    written: int = 0
    verified: bool = False

    def to_dict(self) -> dict:
        return dict(self.__dict__)


@dataclass
class Progress:
    phase: str                       # "starting" | "flashing" | "verifying" | "finishing"
    done: int = 0
    total: int | None = None
    speed: float = 0.0               # bytes a second (written to each drive)
    eta: float | None = None         # seconds
    failed: list = field(default_factory=list)

    @property
    def fraction(self) -> float | None:
        return min(1.0, self.done / self.total) if self.total else None

    def to_dict(self) -> dict:
        return dict(self.__dict__)


# ---------------------------------------------------------------------------------------------------- targets
class FileTarget:
    """An ordinary file or a Linux / macOS device node, through os.read / os.write at an offset."""

    sector = 1

    def __init__(self, device: str, mounts=()):
        self.device, self.mounts = device, tuple(mounts)
        self.fd = None

    def prepare(self) -> None:
        for m in self.mounts:                     # a mounted partition would be written under the file system's feet
            if sys.platform.startswith("linux") and m.startswith("/"):
                r = subprocess.run(["umount", m], capture_output=True)
                if r.returncode != 0:
                    raise TargetError(f"{m} couldn't be unmounted ({r.stderr.decode(errors='replace').strip()}).")
        try:
            self.fd = os.open(self.device, os.O_RDWR | getattr(os, "O_BINARY", 0))
        except OSError as e:
            raise TargetError(f"{self.device} can't be opened for writing ({e.strerror or e}).") from e

    @property
    def size(self) -> int:
        return os.lseek(self.fd, 0, os.SEEK_END)

    def write(self, offset: int, data: bytes) -> None:
        if hasattr(os, "pwrite"):
            n = os.pwrite(self.fd, data, offset)
        else:
            os.lseek(self.fd, offset, os.SEEK_SET)
            n = os.write(self.fd, data)
        if n != len(data):
            raise TargetError(f"only {n} of {len(data)} bytes were written at {offset}.")

    def flush(self) -> None:
        os.fsync(self.fd)
        if hasattr(os, "posix_fadvise"):          # the read-back must come from the drive, not the page cache
            os.posix_fadvise(self.fd, 0, 0, os.POSIX_FADV_DONTNEED)

    def read(self, offset: int, n: int) -> bytes:
        if hasattr(os, "pread"):
            return os.pread(self.fd, n, offset)
        os.lseek(self.fd, offset, os.SEEK_SET)
        return os.read(self.fd, n)

    def close(self) -> None:
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None


class WindowsDisk:
    """A whole Windows disk (\\\\.\\PhysicalDriveN): cleaned with diskpart (its partitions removed, so no volume of it
    is mounted), then opened unbuffered and write-through. Needs administrator rights."""

    def __init__(self, device: str, mounts=()):
        import ctypes
        from ctypes import wintypes
        self.ctypes, self.wt = ctypes, wintypes
        self.k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k = self.k32
        k.CreateFileW.restype = wintypes.HANDLE
        k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                  wintypes.DWORD, wintypes.HANDLE]
        k.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p,
                                      wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
        k.SetFilePointerEx.argtypes = [wintypes.HANDLE, ctypes.c_longlong, ctypes.c_void_p, wintypes.DWORD]
        k.WriteFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                                ctypes.c_void_p]
        k.ReadFile.argtypes = k.WriteFile.argtypes
        k.VirtualAlloc.restype = ctypes.c_void_p
        k.VirtualAlloc.argtypes = [ctypes.c_void_p, ctypes.c_size_t, wintypes.DWORD, wintypes.DWORD]
        k.VirtualFree.argtypes = [ctypes.c_void_p, ctypes.c_size_t, wintypes.DWORD]
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        k.FlushFileBuffers.argtypes = [wintypes.HANDLE]
        self.device, self.mounts = device, tuple(mounts)
        self.number = int(device.rsplit("PhysicalDrive", 1)[1])
        self.handle = None
        self.sector = 512
        self._size = 0
        self.buf = None
        self.buf_size = CHUNK + 65536

    def _fail(self, what: str):
        code = self.ctypes.get_last_error()
        msg = self.ctypes.FormatError(code).strip() if code else "unknown error"
        raise TargetError(f"{what} ({msg}).")

    def _ioctl(self, code: int, out=None):
        got = self.wt.DWORD()
        ok = self.k32.DeviceIoControl(self.handle, code, None, 0,
                                      self.ctypes.byref(out) if out is not None else None,
                                      self.ctypes.sizeof(out) if out is not None else 0, self.ctypes.byref(got), None)
        return bool(ok)

    def clean(self) -> None:
        """diskpart's "clean": the partition table goes, and with it every mounted volume of the disk (Etcher's way
        of making sure Windows lets the whole disk be written). Tried twice: a just-plugged drive may not be ready."""
        script = f"select disk {self.number}\nclean\nrescan\n"
        fd, path = tempfile.mkstemp(suffix=".txt")
        with os.fdopen(fd, "w") as f:
            f.write(script)
        try:
            for attempt in range(2):
                r = subprocess.run(["diskpart", "/s", path], capture_output=True, timeout=120,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                if r.returncode == 0:
                    return
                time.sleep(2)
            raise TargetError(f"Windows couldn't clear disk {self.number} for writing (diskpart: "
                              f"{r.stdout.decode('utf-8', 'replace').strip().splitlines()[-1:] or r.returncode}).")
        finally:
            os.remove(path)

    def prepare(self) -> None:
        self.clean()
        GENERIC_READ, GENERIC_WRITE, SHARE = 0x80000000, 0x40000000, 0x3
        NO_BUFFERING, WRITE_THROUGH = 0x20000000, 0x80000000
        h = self.k32.CreateFileW(self.device, GENERIC_READ | GENERIC_WRITE, SHARE, None, 3, NO_BUFFERING | WRITE_THROUGH,
                                 None)
        if h in (None, self.ctypes.c_void_p(-1).value):
            self._fail(f"Disk {self.number} can't be opened for writing")
        self.handle = h

        class Geometry(self.ctypes.Structure):
            _fields_ = [("cylinders", self.ctypes.c_longlong), ("media", self.wt.DWORD), ("tracks", self.wt.DWORD),
                        ("sectors", self.wt.DWORD), ("bytes", self.wt.DWORD)]
        g = Geometry()
        if self._ioctl(0x00070000, g) and g.bytes:          # IOCTL_DISK_GET_DRIVE_GEOMETRY
            self.sector = int(g.bytes)
        length = self.ctypes.c_longlong()
        if self._ioctl(0x0007405C, length):                  # IOCTL_DISK_GET_LENGTH_INFO
            self._size = int(length.value)
        # unbuffered I/O needs a page-aligned buffer: VirtualAlloc gives one
        self.buf = self.k32.VirtualAlloc(None, self.buf_size, 0x3000, 0x04)
        if not self.buf:
            self._fail("No memory for the write buffer")

    @property
    def size(self) -> int:
        return self._size

    def _seek(self, offset: int):
        if not self.k32.SetFilePointerEx(self.handle, offset, None, 0):
            self._fail(f"Disk {self.number}: can't move to byte {offset}")

    def write(self, offset: int, data: bytes) -> None:
        n = len(data)
        self.ctypes.memmove(self.buf, data, n)
        self._seek(offset)
        done = self.wt.DWORD()
        if not self.k32.WriteFile(self.handle, self.buf, n, self.ctypes.byref(done), None) or done.value != n:
            self._fail(f"Writing to disk {self.number} failed at byte {offset}")

    def flush(self) -> None:
        self.k32.FlushFileBuffers(self.handle)

    def read(self, offset: int, n: int) -> bytes:
        self._seek(offset)
        done = self.wt.DWORD()
        if not self.k32.ReadFile(self.handle, self.buf, n, self.ctypes.byref(done), None):
            self._fail(f"Reading disk {self.number} failed at byte {offset}")
        return self.ctypes.string_at(self.buf, done.value)

    def close(self) -> None:
        if self.handle is not None:
            self._ioctl(0x00070140)                          # IOCTL_DISK_UPDATE_PROPERTIES: read the new partitions
            self.k32.CloseHandle(self.handle)
            self.handle = None
        if self.buf:
            self.k32.VirtualFree(self.buf, 0, 0x8000)
            self.buf = None


def open_target(device: str, mounts=()):
    if device.startswith("\\\\.\\PhysicalDrive"):
        return WindowsDisk(device, mounts)
    return FileTarget(device, mounts)


class DriveReader:
    """A drive read from its start in order, for cloning (sector-aligned reads on Windows)."""

    def __init__(self, device: str):
        self.target = open_target(device)
        if isinstance(self.target, WindowsDisk):
            self.target.clean = lambda: None                 # reading: the source drive is left as it is
        self.target.prepare()
        self.pos = 0

    def read(self, n: int) -> bytes:
        size = self.target.size
        n = min(n, size - self.pos) if size else n
        if n <= 0:
            return b""
        data = self.target.read(self.pos, _round_up(n, self.target.sector))[:n]
        self.pos += len(data)
        return data

    def close(self):
        self.target.close()


def _round_up(n: int, k: int) -> int:
    return n if k <= 1 else (n + k - 1) // k * k


def _pad(data: bytes, sector: int) -> bytes:
    return data + b"\0" * (_round_up(len(data), sector) - len(data))


# ---------------------------------------------------------------------------------------------------- the work
class Speed:
    """Bytes a second over the last few seconds (what Etcher shows), and the time left."""

    def __init__(self, clock=time.monotonic, window: float = 3.0):
        self.clock, self.window = clock, window
        self.points: list[tuple[float, int]] = []

    def add(self, done: int) -> float:
        now = self.clock()
        self.points.append((now, done))
        while len(self.points) > 2 and now - self.points[0][0] > self.window:
            self.points.pop(0)
        (t0, d0), (t1, d1) = self.points[0], self.points[-1]
        return (d1 - d0) / (t1 - t0) if t1 > t0 else 0.0


def _eta(done, total, speed):
    return (total - done) / speed if total and speed > 0 else None


def flash(src: Source, targets, verify: bool = True, progress=None, cancelled=lambda: False, skip=lambda: False,
          opener=open_target, reader=None, chunk: int = CHUNK, clock=time.monotonic) -> list[Result]:
    """Write `src` to every target in `targets` ((device, name, mounts) each), then verify. `progress(Progress)` is
    called after every chunk; `cancelled()` stops everything (Cancelled is raised), `skip()` ends verifying early."""
    say = progress or (lambda p: None)
    results = [Result(d, n) for d, n, _m in targets]
    live: dict[int, object] = {}
    say(Progress("starting"))
    for i, (device, _name, mounts) in enumerate(targets):
        try:
            t = opener(device, mounts)
            t.prepare()
            if src.size is not None and t.size and t.size < src.size:
                t.close()
                raise TargetError("The drive is smaller than the image.")
            live[i] = t
        except (OSError, ValueError) as e:
            results[i].ok, results[i].error = False, str(e)
    if not live:
        return results
    pool = ThreadPoolExecutor(max_workers=len(live))
    stream = None
    try:
        stream = open_stream(src, opener=reader or DriveReader)
        digest = hashlib.blake2b()
        first = b""
        pos = 0
        speed = Speed(clock)
        unknown = src.size is None

        def each(fn):
            """fn(target) on every live drive at once; a drive that fails drops out with its message."""
            jobs = {i: pool.submit(fn, t) for i, t in live.items()}
            for i, job in jobs.items():
                try:
                    job.result()
                except (OSError, ValueError) as e:
                    results[i].ok, results[i].error = False, str(e)
                    try:
                        live[i].close()
                    except OSError:
                        pass
                    del live[i]
            if not live:
                raise TargetError("Every drive failed.")

        while True:
            if cancelled():
                raise Cancelled()
            data = read_exactly(stream, chunk)
            if not data:
                break
            digest.update(data)
            if pos < FIRST:
                first += data
                if len(first) > FIRST:                     # chunks smaller than FIRST (tests): keep just the start
                    rest, first = first[FIRST:], first[:FIRST]
                    at = FIRST
                    each(lambda t, at=at, rest=rest: t.write(at, _pad(rest, t.sector)))
            else:
                each(lambda t, at=pos, data=data: t.write(at, _pad(data, t.sector)))
            pos += len(data)
            if unknown and src.compressed_size:
                done, total = stream.consumed, src.compressed_size
            else:
                done, total = pos, src.size
            rate = speed.add(pos)
            say(Progress("flashing", done, total, rate, _eta(done, total, rate),
                         [r.device for r in results if r.ok is False]))
        if first:
            each(lambda t: t.write(0, _pad(first, t.sector)))
        say(Progress("finishing", pos, pos))
        each(lambda t: t.flush())
        for i in live:
            results[i].written = pos
        if verify and pos:
            want = digest.digest()
            done_by = {i: 0 for i in live}
            speed = Speed(clock)

            def check(i, t):
                h = hashlib.blake2b()
                at = 0
                while at < pos:
                    if cancelled():
                        raise Cancelled()
                    if skip():
                        return None
                    n = min(chunk, pos - at)
                    h.update(t.read(at, _round_up(n, t.sector))[:n])
                    at += n
                    done_by[i] = at
                    total_done = sum(done_by.values()) // len(done_by)
                    rate = speed.add(total_done)
                    say(Progress("verifying", total_done, pos, rate, _eta(total_done, pos, rate),
                                 [r.device for r in results if r.ok is False]))
                return h.digest() == want

            jobs = {i: pool.submit(check, i, t) for i, t in live.items()}
            for i, job in jobs.items():
                try:
                    same = job.result()
                except Cancelled:
                    raise
                except (OSError, ValueError) as e:
                    results[i].ok, results[i].error = False, str(e)
                    continue
                if same is None:
                    results[i].ok = None                    # skipped: written, not checked
                elif same:
                    results[i].ok, results[i].verified = True, True
                else:
                    results[i].ok = False
                    results[i].error = "Verification failed: what's on the drive isn't the image (a faulty drive?)."
        else:
            for i in live:
                results[i].ok = None if verify is False else True
    except Cancelled:
        for r in results:
            if r.ok is None and not r.error:
                r.ok, r.error = False, "Cancelled"
        raise
    except TargetError:
        pass                                               # every drive failed: each result says why
    finally:
        if stream is not None:
            stream.close()
        for t in live.values():
            try:
                t.close()
            except OSError:
                pass
        pool.shutdown(wait=True)
    return results
