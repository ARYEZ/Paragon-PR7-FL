"""What gets written (no Qt): an image file, a compressed one, one at a URL, or a whole drive (clone).

Compressed images are read through Python's own gzip / lzma / bz2 / zipfile while they're written, as Etcher does,
so a .img.xz never needs unpacking first. `inspect` says how many bytes will be written when that can be known
before reading it all (gzip's trailer, the .xz index, a zip's directory); .bz2 and some URLs can't say, and their
progress follows the compressed bytes read instead.

URLs go through module-level `open_url`, which tests replace (they never go online).
"""

from __future__ import annotations

import bz2
import gzip
import io
import lzma
import os
import shutil
import struct
import tempfile
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass

IMAGE_EXTENSIONS = (".img", ".iso", ".raw", ".bin", ".dd", ".wic", ".hddimg", ".sdcard", ".rpi-sdimg", ".dsk", ".vhd")
COMPRESSIONS = {".gz": "gz", ".gzip": "gz", ".xz": "xz", ".bz2": "bz2", ".zip": "zip"}
MAGIC = ((b"\x1f\x8b", "gz"), (b"\xfd7zXZ\x00", "xz"), (b"BZh", "bz2"), (b"PK\x03\x04", "zip"))


class SourceError(OSError):
    """A source that can't be read: the message is a sentence to show."""


@dataclass
class Source:
    kind: str                       # "file" | "url" | "drive"
    path: str                       # the file, the URL, or the drive's device
    name: str                       # what to show
    size: int | None                # bytes that will be written (None: not known until the end)
    compressed_size: int | None = None
    compression: str = ""           # "" | gz | xz | bz2 | zip
    inner: str = ""                 # the image's name inside a zip
    partition_table: bool | None = None   # MBR / GPT at its start (None: not looked at)

    @property
    def estimated(self) -> bool:
        return self.size is None


def compression_of(path: str, head: bytes = b"") -> str:
    for magic, kind in MAGIC:
        if head.startswith(magic):
            return kind
    return COMPRESSIONS.get(os.path.splitext(path.lower().split("?")[0])[1], "")


def has_partition_table(head: bytes) -> bool:
    """An MBR's 55 AA at 510, or a GPT header ("EFI PART") at 512 or 4096: what makes a drive bootable as written.
    An image without either (a plain Windows ISO, a file system image) may not be recognised or start."""
    return (len(head) >= 512 and head[510:512] == b"\x55\xaa") or head[512:520] == b"EFI PART" or \
        head[4096:4104] == b"EFI PART"


def _varint(data: bytes, i: int) -> tuple[int, int]:
    n = shift = 0
    while True:
        b = data[i]
        i += 1
        n |= (b & 0x7F) << shift
        if not b & 0x80:
            return n, i
        shift += 7


def xz_size(f) -> int | None:
    """The uncompressed size from an .xz file's indexes, walking its streams from the end (a file can hold several,
    e.g. parts packed apart and joined, with zero padding between and after them); None if it can't be read."""
    try:
        end = f.seek(0, os.SEEK_END)
        total = 0
        while end > 0:
            f.seek(end - 4)
            if f.read(4) == b"\0\0\0\0":                  # stream padding (whole 4-byte words of zeros)
                end -= 4
                continue
            if end < 24:
                return None
            f.seek(end - 12)
            footer = f.read(12)
            if footer[10:12] != b"YZ":
                return None
            index_size = (struct.unpack("<I", footer[4:8])[0] + 1) * 4
            f.seek(end - 12 - index_size)
            index = f.read(index_size)
            if index[:1] != b"\x00":
                return None
            count, i = _varint(index, 1)
            blocks = 0
            for _ in range(count):
                unpadded, i = _varint(index, i)
                size, i = _varint(index, i)
                total += size
                blocks += (unpadded + 3) // 4 * 4             # each block is padded to a multiple of 4
            end -= 12 + index_size + blocks + 12              # footer, index, blocks, header: the stream before
            if end < 0:
                return None
        return total
    except (OSError, IndexError, struct.error):
        return None


class XzReader(io.RawIOBase):
    """An .xz file read as it's written, every stream in turn, skipping the zero padding the format allows between
    and after streams (Python's lzma.LZMAFile stops at padding with "Compressed file ended before the end-of-stream
    marker")."""

    def __init__(self, raw):
        self.raw, self.dec, self.pending, self.ended = raw, lzma.LZMADecompressor(lzma.FORMAT_XZ), b"", False

    def readable(self) -> bool:
        return True

    def readinto(self, b) -> int:
        while True:
            if self.ended:
                return 0
            if self.dec.eof:                                  # a stream ended: padding, then maybe another
                rest = self.dec.unused_data.lstrip(b"\0")
                while not rest:
                    chunk = self.raw.read(65536)
                    if not chunk:
                        self.ended = True
                        return 0
                    rest = chunk.lstrip(b"\0")
                self.dec, self.pending = lzma.LZMADecompressor(lzma.FORMAT_XZ), rest
            if self.dec.needs_input and not self.pending:
                self.pending = self.raw.read(65536)
                if not self.pending:
                    raise SourceError("The .xz file ends too early: it's incomplete or damaged.")
            out = self.dec.decompress(self.pending, len(b))
            self.pending = b""
            if out:
                b[:len(out)] = out
                return len(out)


def gz_size(f, compressed: int) -> int | None:
    """gzip's trailer holds the size modulo 4 GiB: right for anything that was under 4 GiB packed and plausibly
    larger than its packed size; else unknown."""
    try:
        f.seek(-4, os.SEEK_END)
        size = struct.unpack("<I", f.read(4))[0]
    except (OSError, struct.error):
        return None
    return size if compressed < 2 ** 32 and size >= compressed // 2 else None


def zip_image(z: zipfile.ZipFile) -> zipfile.ZipInfo:
    """The image in a zip: the largest file with an image's extension, else the largest file."""
    files = [i for i in z.infolist() if not i.is_dir()]
    if not files:
        raise SourceError("The zip file is empty.")
    images = [i for i in files if i.filename.lower().endswith(IMAGE_EXTENSIONS)]
    return max(images or files, key=lambda i: i.file_size)


def inspect(path: str) -> Source:
    """A file chosen as the source: what it is and how much it writes."""
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as f:
            head = f.read(8192)
            kind = compression_of(path, head)
            src = Source("file", path, os.path.basename(path), size, size, kind)
            if kind == "gz":
                src.size = gz_size(f, size)
            elif kind == "xz":
                src.size = xz_size(f)
            elif kind == "bz2":
                src.size = None
    except OSError as e:
        raise SourceError(f"{os.path.basename(path)} can't be read ({e.strerror or e}).") from e
    if kind == "zip":
        try:
            with zipfile.ZipFile(path) as z:
                info = zip_image(z)
                src.inner, src.size = info.filename, info.file_size
        except zipfile.BadZipFile as e:
            raise SourceError(f"{os.path.basename(path)} isn't a zip file that can be read.") from e
    if not size:
        raise SourceError(f"{os.path.basename(path)} is empty.")
    with open_stream(src) as r:
        src.partition_table = has_partition_table(read_exactly(r, 8192))
    return src


def from_drive(drive) -> Source:
    return Source("drive", drive.device, drive.name, drive.size, drive.size)


def from_url(url: str, size: int | None = None, name: str = "") -> Source:
    parts = urllib.parse.urlparse(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise SourceError("That isn't a web address (it should start with https://).")
    base = os.path.basename(urllib.parse.unquote(parts.path)) or parts.netloc
    kind = compression_of(base)
    return Source("url", url, name or base, None if kind else size, size, kind)


def open_url(url: str):
    """A response to read from (urllib's, through the system's proxy settings)."""
    req = urllib.request.Request(url, headers={"User-Agent": "Paragon-PR7-FL"})
    return urllib.request.urlopen(req, timeout=60)  # noqa: S310 - the user's own address, http(s) only


def probe_url(url: str) -> Source:
    """Ask the server how big the file is (HEAD, else the first GET's Content-Length), so progress is real."""
    src = from_url(url)
    try:
        with open_url(url) as r:
            length = r.headers.get("Content-Length")
            src.compressed_size = int(length) if length and length.isdigit() else None
            if not src.compression:
                src.size = src.compressed_size
    except OSError as e:
        raise SourceError(f"{src.name} can't be downloaded ({getattr(e, 'reason', e)}).") from e
    return src


class Counting:
    """A raw stream that counts the bytes read from it (compressed progress)."""

    def __init__(self, raw):
        self.raw = raw
        self.count = 0

    def read(self, n=-1):
        b = self.raw.read(n)
        self.count += len(b)
        return b

    def readinto(self, buf):
        data = self.read(len(buf))
        buf[:len(data)] = data
        return len(data)

    def readable(self):
        return True

    def close(self):
        self.raw.close()


class Stream:
    """The bytes to write, decompressed; `consumed` = raw bytes read so far (for sources of unknown size)."""

    def __init__(self, reader, raw: Counting, closers=()):
        self.reader, self.raw, self.closers = reader, raw, list(closers)

    @property
    def consumed(self) -> int:
        return self.raw.count

    def read(self, n: int) -> bytes:
        return self.reader.read(n)

    def close(self):
        for c in [self.reader, self.raw, *self.closers]:
            try:
                c.close()
            except Exception:  # noqa: BLE001
                pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def _decompress(raw, kind: str):
    if kind == "gz":
        return gzip.GzipFile(fileobj=raw)
    if kind == "xz":
        return io.BufferedReader(XzReader(raw), 1024 * 1024)
    if kind == "bz2":
        return bz2.BZ2File(raw)
    return raw


def open_stream(src: Source, opener=None, temp_dir: str | None = None) -> Stream:
    """Open the source for reading from its first byte. A zip at a URL is downloaded first (a zip's directory is at
    its end); everything else streams. `opener(device)` opens a drive for reading (clone)."""
    if src.kind == "drive":
        f = (opener or (lambda d: open(d, "rb", buffering=0)))(src.path)
        raw = Counting(f)
        return Stream(raw, raw)
    if src.kind == "url":
        resp = open_url(src.path)
        if src.compression == "zip":
            fd, tmp = tempfile.mkstemp(suffix=".zip", dir=temp_dir)
            with os.fdopen(fd, "wb") as out, resp:
                shutil.copyfileobj(resp, out, 1024 * 1024)
            local = Source("file", tmp, src.name, None, os.path.getsize(tmp), "zip")
            s = open_stream(local)
            s.closers.append(_Remove(tmp))
            return s
        raw = Counting(resp)
        return Stream(_decompress(raw, src.compression), raw)
    f = open(src.path, "rb")
    if src.compression == "zip":
        raw = Counting(f)
        z = zipfile.ZipFile(f)
        inner = z.open(src.inner or zip_image(z).filename)
        return Stream(inner, raw, [z])
    raw = Counting(f)
    return Stream(_decompress(raw, src.compression), raw)


class _Remove:
    def __init__(self, path):
        self.path = path

    def close(self):
        try:
            os.remove(self.path)
        except OSError:
            pass


def read_exactly(stream, n: int) -> bytes:
    """Up to n bytes (fewer only at the end): decompressors may return short reads."""
    parts, got = [], 0
    while got < n:
        b = stream.read(n - got)
        if not b:
            break
        parts.append(b)
        got += len(b)
    return b"".join(parts)
