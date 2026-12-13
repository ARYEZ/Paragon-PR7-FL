"""The engine without a window: the drive lists Windows and Linux give, sources (plain, gz, xz, bz2, zip, URL, a drive),
writing to several "drives" (files here) at once, verifying, failures, cancel / skip, the helper's job file."""
import bz2
import gzip
import io
import json
import lzma
import os
import random
import zipfile

import pytest

from pr7fl import drives, flash, job, source

MB = 1024 * 1024


def image_bytes(n=10 * MB + 12345, seed=1, mbr=True) -> bytes:
    data = bytearray(random.Random(seed).randbytes(n))
    if mbr:
        data[510:512] = b"\x55\xaa"
    else:
        data[510:512] = b"\0\0"
        data[512:520] = b"NOT GPT!"
    return bytes(data)


@pytest.fixture
def img(tmp_path):
    data = image_bytes()
    p = tmp_path / "os.img"
    p.write_bytes(data)
    return p, data


def blank(tmp_path, name, size=16 * MB):
    p = tmp_path / name
    p.write_bytes(b"\xee" * size)
    return str(p)


# ------------------------------------------------------------------------------------------------------ drives
WINDOWS = json.dumps({
    "disks": [{"Number": 0, "FriendlyName": "Samsung SSD 980 PRO 1TB", "Size": 1000204886016, "BusType": "NVMe",
               "IsSystem": True, "IsBoot": True, "IsReadOnly": False},
              {"Number": 1, "FriendlyName": "WDC WD40EFRX", "Size": 4000787030016, "BusType": 11, "IsSystem": False,
               "IsBoot": False, "IsReadOnly": False},
              {"Number": 2, "FriendlyName": "SanDisk Cruzer Blade ", "Size": 32015679488, "BusType": 7,
               "IsSystem": False, "IsBoot": False, "IsReadOnly": False},
              {"Number": 3, "FriendlyName": "Generic SD Card", "Size": 15931539456, "BusType": "SD",
               "IsSystem": False, "IsBoot": False, "IsReadOnly": True}],
    "letters": [{"DiskNumber": 0, "Letter": "C"}, {"DiskNumber": 1, "Letter": "D"}, {"DiskNumber": 2, "Letter": "F"},
                {"DiskNumber": 2, "Letter": "E"}]})

LSBLK = json.dumps({"blockdevices": [
    {"name": "loop0", "path": "/dev/loop0", "size": 4096, "type": "loop", "mountpoints": ["/snap/x"]},
    {"name": "nvme0n1", "path": "/dev/nvme0n1", "size": 512110190592, "model": "WD Blue SN570", "vendor": None,
     "tran": "nvme", "rm": False, "hotplug": False, "ro": False, "type": "disk", "mountpoints": [None],
     "children": [{"name": "nvme0n1p1", "mountpoints": ["/boot/efi"]}, {"name": "nvme0n1p2", "mountpoints": ["/"]},
                  {"name": "nvme0n1p3", "mountpoints": ["[SWAP]"]}]},
    {"name": "sda", "path": "/dev/sda", "size": 62914560000, "model": "Ultra Fit", "vendor": "SanDisk ",
     "tran": "usb", "rm": True, "hotplug": True, "ro": False, "type": "disk", "mountpoints": [None],
     "children": [{"name": "sda1", "mountpoints": ["/media/me/STICK"]}]},
    {"name": "mmcblk0", "path": "/dev/mmcblk0", "size": 31914983424, "model": None, "vendor": None, "tran": None,
     "rm": False, "hotplug": False, "ro": False, "type": "disk", "mountpoints": [None]},
    {"name": "zram0", "path": "/dev/zram0", "size": 8589934592, "type": "disk", "mountpoints": ["[SWAP]"]},
    {"name": "sr0", "path": "/dev/sr0", "size": 1073741312, "type": "rom", "mountpoints": [None]}]})


def test_windows_drive_list():
    ds = drives.list_drives(run=lambda script: "noise\r\n" + WINDOWS, platform="win32")
    assert [d.device for d in ds] == [rf"\\.\PhysicalDrive{n}" for n in range(4)]
    ssd, hdd, stick, sd = ds
    assert ssd.system and ssd.bus == "NVMe" and not ssd.removable and ssd.mounts == ("C:",)
    assert hdd.bus == "SATA" and hdd.large and not hdd.system
    assert stick.name == "SanDisk Cruzer Blade" and stick.bus == "USB" and stick.removable
    assert stick.mounts == ("E:", "F:") and stick.where == "E:, F:"
    assert sd.read_only and sd.bus == "SD"
    assert drives.shown(ds) == [hdd, stick, sd] and drives.shown(ds, show_system=True) == ds


def test_linux_drive_list():
    ds = drives.list_drives(run=lambda _s: LSBLK, platform="linux")
    assert [d.device for d in ds] == ["/dev/nvme0n1", "/dev/sda", "/dev/mmcblk0"]   # no loop, zram or CD
    nvme, usb, mmc = ds
    assert nvme.system and nvme.mounts == ("/boot/efi", "/")
    assert usb.name == "SanDisk Ultra Fit" and usb.removable and usb.bus == "USB" and usb.mounts == ("/media/me/STICK",)
    assert not mmc.system and mmc.name == "mmcblk0"


def test_list_drives_survives_a_broken_answer():
    assert drives.list_drives(run=lambda s: "PowerShell said no", platform="win32") == []
    assert drives.list_drives(run=lambda s: (_ for _ in ()).throw(OSError("no lsblk")), platform="linux") == []


def test_problems():
    stick = drives.Drive("/dev/sdb", "Stick", 8 * 10 ** 9, "USB", True)
    assert drives.problems(stick, 4 * 10 ** 9) == [] and drives.usable(stick, 4 * 10 ** 9)
    small = drives.problems(stick, 9 * 10 ** 9)
    assert [p.code for p in small] == ["small"] and "9.0 GB" in small[0].text
    assert [p.code for p in drives.problems(stick, 1, source_device="/dev/sdb")] == ["source"]
    system = drives.Drive("/dev/sda", "SSD", 500 * 10 ** 9, "NVMe", system=True)
    assert [(p.code, p.level) for p in drives.problems(system)] == [("system", "error"), ("large", "warning")]
    assert drives.usable(system, show_system=True) and not drives.usable(system)
    locked = drives.Drive("/dev/sdc", "SD", 16 * 10 ** 9, "SD", True, read_only=True)
    assert not drives.usable(locked)


def test_size_text():
    assert drives.size_text(32015679488) == "32.0 GB"
    assert drives.size_text(1000204886016) == "1.0 TB"
    assert drives.size_text(512110190592) == "512 GB"
    assert drives.size_text(None) == "?"


# ------------------------------------------------------------------------------------------------------ sources
def packed(tmp_path, data, kind):
    p = tmp_path / f"os.img.{kind}"
    if kind == "gz":
        p.write_bytes(gzip.compress(data, 1))
    elif kind == "xz":
        p.write_bytes(lzma.compress(data, preset=0))
    elif kind == "bz2":
        p.write_bytes(bz2.compress(data, 1))
    elif kind == "zip":
        with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as z:
            z.writestr("README.txt", "hello")
            z.writestr("folder/raspios.img", data)
    return p


@pytest.mark.parametrize("kind,known", [("gz", True), ("xz", True), ("bz2", False), ("zip", True)])
def test_compressed_sources(tmp_path, img, kind, known):
    _p, data = img
    p = packed(tmp_path, data, kind)
    src = source.inspect(str(p))
    assert src.compression == kind and src.compressed_size == p.stat().st_size
    assert src.size == (len(data) if known else None) and src.estimated is (not known)
    assert src.partition_table is True
    if kind == "zip":
        assert src.inner == "folder/raspios.img"          # the image, not the README
    with source.open_stream(src) as s:
        assert source.read_exactly(s, len(data) + 10) == data


def test_plain_source_and_a_missing_partition_table(tmp_path):
    p = tmp_path / "data.iso"
    p.write_bytes(image_bytes(2 * MB, mbr=False))
    src = source.inspect(str(p))
    assert (src.kind, src.size, src.compression, src.partition_table) == ("file", 2 * MB, "", False)
    gpt = bytearray(image_bytes(2 * MB, mbr=False))
    gpt[512:520] = b"EFI PART"
    assert source.has_partition_table(bytes(gpt))


def test_unreadable_sources(tmp_path):
    with pytest.raises(source.SourceError, match="can't be read"):
        source.inspect(str(tmp_path / "nothing.img"))
    (tmp_path / "empty.img").write_bytes(b"")
    with pytest.raises(source.SourceError, match="empty"):
        source.inspect(str(tmp_path / "empty.img"))
    (tmp_path / "bad.zip").write_bytes(b"PK\x03\x04 not really")
    with pytest.raises(source.SourceError, match="zip"):
        source.inspect(str(tmp_path / "bad.zip"))
    with pytest.raises(source.SourceError, match="web address"):
        source.from_url("ftp://example.com/x.img")


class FakeResponse(io.BytesIO):
    def __init__(self, data, length=True):
        super().__init__(data)
        self.headers = {"Content-Length": str(len(data))} if length else {}


@pytest.fixture
def web(monkeypatch):
    files = {}
    monkeypatch.setattr(source, "open_url", lambda url: FakeResponse(files[url]))
    return files


def test_url_sources(tmp_path, web, img):
    _p, data = img
    web["https://example.com/os.img"] = data
    web["https://example.com/os.img.xz"] = lzma.compress(data, preset=0)
    web["https://example.com/os.zip"] = packed(tmp_path, data, "zip").read_bytes()
    plain = source.probe_url("https://example.com/os.img")
    assert (plain.kind, plain.name, plain.size) == ("url", "os.img", len(data))
    xz = source.probe_url("https://example.com/os.img.xz")
    assert xz.size is None and xz.compressed_size == len(web["https://example.com/os.img.xz"])
    z = source.probe_url("https://example.com/os.zip")
    for src in (plain, xz, z):
        with source.open_stream(src, temp_dir=str(tmp_path)) as s:
            assert source.read_exactly(s, len(data) + 1) == data
    assert not [f for f in os.listdir(tmp_path) if f.endswith(".zip") and f != "os.img.zip"]   # the download is gone


# ------------------------------------------------------------------------------------------------------ flashing
def test_flash_two_drives_and_verify(tmp_path, img):
    p, data = img
    a, b = blank(tmp_path, "a"), blank(tmp_path, "b")
    seen = []
    results = flash.flash(source.inspect(str(p)), [(a, "A", ()), (b, "B", ())], progress=seen.append)
    assert [(r.ok, r.verified, r.written, r.error) for r in results] == [(True, True, len(data), "")] * 2
    for t in (a, b):
        written = open(t, "rb").read()
        assert written[:len(data)] == data and written[len(data):] == b"\xee" * (16 * MB - len(data))
    phases = [s.phase for s in seen]
    assert phases[0] == "starting" and "flashing" in phases and phases[-1] == "verifying"
    assert seen[-1].done == seen[-1].total == len(data)
    last_flash = [s for s in seen if s.phase == "flashing"][-1]
    assert last_flash.done == last_flash.total == len(data) and last_flash.fraction == 1.0


def test_the_partition_table_is_written_last(tmp_path, img):
    p, data = img
    order = []

    class Recording(flash.FileTarget):
        def write(self, offset, chunk):
            order.append(offset)
            super().write(offset, chunk)

    flash.flash(source.inspect(str(p)), [(blank(tmp_path, "a"), "A", ())], opener=Recording, chunk=3 * MB)
    assert order[-1] == 0 and 0 not in order[:-1]
    assert order[:-1] == sorted(order[:-1]) and order[0] == flash.FIRST


def test_compressed_unknown_size_progress_follows_the_packed_bytes(tmp_path, img):
    _p, data = img
    p = packed(tmp_path, data, "bz2")
    seen = []
    results = flash.flash(source.inspect(str(p)), [(blank(tmp_path, "a"), "A", ())], progress=seen.append)
    assert results[0].ok and results[0].written == len(data)
    f = [s for s in seen if s.phase == "flashing"]
    assert f[-1].total == p.stat().st_size and f[-1].done == p.stat().st_size


def test_one_drive_failing_leaves_the_others(tmp_path, img):
    p, data = img
    good = blank(tmp_path, "good")

    class Breaks(flash.FileTarget):
        def write(self, offset, chunk):
            if offset >= 8 * MB:
                raise OSError("the stick was pulled out")
            super().write(offset, chunk)

    def opener(device, mounts):
        return Breaks(device, mounts) if device.endswith("bad") else flash.FileTarget(device, mounts)

    missing = str(tmp_path / "not-there")
    results = flash.flash(source.inspect(str(p)), [(good, "G", ()), (blank(tmp_path, "bad"), "B", ()),
                                                   (missing, "M", ())], opener=opener)
    assert results[0].ok and results[0].verified
    assert results[1].ok is False and "pulled out" in results[1].error
    assert results[2].ok is False and "can't be opened" in results[2].error


def test_too_small_and_all_failing(tmp_path, img):
    p, _data = img
    results = flash.flash(source.inspect(str(p)), [(blank(tmp_path, "tiny", MB), "T", ())])
    assert results[0].ok is False and "smaller than the image" in results[0].error


def test_verification_catches_a_faulty_drive(tmp_path, img):
    p, _data = img

    class Lies(flash.FileTarget):
        def read(self, offset, n):
            b = bytearray(super().read(offset, n))
            if offset == 0 and b:
                b[1000] ^= 1                                 # one flipped bit
            return bytes(b)

    results = flash.flash(source.inspect(str(p)), [(blank(tmp_path, "a"), "A", ())], opener=Lies)
    assert results[0].ok is False and "Verification failed" in results[0].error


def test_without_verify_cancel_and_skip(tmp_path, img):
    p, data = img
    src = source.inspect(str(p))
    r = flash.flash(src, [(blank(tmp_path, "a"), "A", ())], verify=False)
    assert r[0].ok is None and not r[0].verified and r[0].written == len(data)
    with pytest.raises(flash.Cancelled):
        flash.flash(src, [(blank(tmp_path, "b"), "B", ())], cancelled=lambda: True)
    r = flash.flash(src, [(blank(tmp_path, "c"), "C", ())], skip=lambda: True)
    assert r[0].ok is None and r[0].error == ""


def test_clone_a_drive(tmp_path, img):
    _p, data = img
    disk = tmp_path / "source-disk"
    disk.write_bytes(data)
    src = source.from_drive(drives.Drive(str(disk), "Old stick", len(data)))
    target = blank(tmp_path, "copy")
    r = flash.flash(src, [(target, "New stick", ())])
    assert r[0].ok and open(target, "rb").read(len(data)) == data


def test_speed_and_eta():
    t = [0.0]
    s = flash.Speed(clock=lambda: t[0])
    s.add(0)
    t[0] = 2.0
    assert s.add(20 * MB) == 10 * MB
    assert flash._eta(20 * MB, 120 * MB, 10 * MB) == 10


# ------------------------------------------------------------------------------------------------------ the helper
def test_job_in_process_and_the_watcher(tmp_path, img):
    p, data = img
    a = blank(tmp_path, "a")
    j = job.write_job(source.inspect(str(p)), [(a, "A", ())], True, folder=str(tmp_path / "job"))
    w = job.Watcher(j["progress"])
    assert w.poll() == []
    assert job.run_job(j["path"]) == 0
    lines = w.poll()
    assert lines[0]["progress"]["phase"] == "starting"
    assert lines[-1]["result"][0]["ok"] is True and lines[-1]["result"][0]["written"] == len(data)
    assert w.poll() == []


def test_job_cancelled_and_failed(tmp_path, img):
    p, _data = img
    j = job.write_job(source.inspect(str(p)), [(blank(tmp_path, "a"), "A", ())], True, folder=str(tmp_path / "j1"))
    open(j["cancel"], "w").close()
    assert job.run_job(j["path"]) == 2
    assert job.Watcher(j["progress"]).poll()[-1] == {"cancelled": True}
    j = job.write_job(source.inspect(str(p)), [(str(tmp_path / "gone"), "G", ())], True, folder=str(tmp_path / "j2"))
    assert job.run_job(j["path"]) == 1
    assert job.Watcher(j["progress"]).poll()[-1]["result"][0]["ok"] is False


def test_the_watcher_waits_for_a_whole_line(tmp_path):
    f = tmp_path / "p.jsonl"
    f.write_text('{"a": 1}\n{"b":')
    w = job.Watcher(str(f))
    assert w.poll() == [{"a": 1}]
    with open(f, "a") as fh:
        fh.write(' 2}\n')
    assert w.poll() == [{"b": 2}]


def test_the_helper_as_its_own_process(tmp_path, img):
    """What the window starts: python -m pr7fl --helper JOB (PR7-FL.exe --helper JOB when installed)."""
    p, data = img
    a = blank(tmp_path, "a")
    j = job.write_job(source.inspect(str(p)), [(a, "A", ())], True, folder=str(tmp_path / "job"))
    cmd = job.helper_command(j["path"])
    assert cmd[1:] == ["-m", "pr7fl", "--helper", j["path"]]
    proc = job.start_helper(j["path"], needs_rights=False)
    proc.wait(timeout=120) if hasattr(proc, "wait") else None
    assert proc.poll() == 0
    assert job.Watcher(j["progress"]).poll()[-1]["result"][0]["ok"] is True
    assert open(a, "rb").read(len(data)) == data


def test_xz_with_several_streams_and_padding(tmp_path, img):
    """xz files can hold several streams (parts packed apart and joined) with zero padding between and after them:
    the size counts every stream, and writing goes through them all (Python's LZMAFile stops at padding)."""
    _p, data = img
    third = len(data) // 3
    packed_ = (lzma.compress(data[:third], preset=0) + bytes(8) + lzma.compress(data[third:2 * third], preset=0)
               + lzma.compress(data[2 * third:], preset=0, check=lzma.CHECK_SHA256) + bytes(4))
    p = tmp_path / "joined.img.xz"
    p.write_bytes(packed_)
    src = source.inspect(str(p))
    assert src.size == len(data)
    t = tmp_path / "drive"
    t.write_bytes(bytes(len(data) + MB))
    r = flash.flash(src, [(str(t), "stick", ())], True)
    assert r[0].ok and t.read_bytes()[:len(data)] == data
    p.write_bytes(packed_[:-200])                         # cut short: a clear error, not a hang
    t2 = tmp_path / "drive2"
    t2.write_bytes(bytes(len(data) + MB))
    with pytest.raises(source.SourceError, match="ends too early"):   # the helper reports it; the window shows it
        flash.flash(source.inspect(str(p)), [(str(t2), "stick", ())], True)


def test_headless_flash_through_the_helper(tmp_path, img, monkeypatch):
    """--flash --through-helper writes the way the window does: a job file, the helper as its own process, its
    progress file read back (CI runs this on Windows through "run as administrator" to a virtual disk)."""
    from pr7fl import app
    p, data = img
    t = tmp_path / "drive"
    t.write_bytes(bytes(len(data) + MB))
    monkeypatch.chdir(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    said = []
    code = app.flash_headless(["--flash", str(p), "--to", str(t), "--through-helper"], say=said.append)
    assert code == 0, said
    assert any(s.startswith("flashing") for s in said) and f"{t}: done, verified" in said
    assert t.read_bytes()[:len(data)] == data
