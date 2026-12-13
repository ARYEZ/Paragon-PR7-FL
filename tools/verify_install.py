"""Check a real install of PR7-FL-Setup.exe (CI, Windows): verify_install.py installed|uninstalled

`installed`: the files, the Start menu entry, the uninstall entry, the installed exe's --selftest (the window, an image
written to two files and verified), --list-drives (the runner's real disks through PowerShell, the system disk marked),
and a real flash: a 64 MB virtual disk (a fixed VHD, attached by diskpart, so Windows sees a real disk) written by
`PR7-FL.exe --flash image.img.gz --to N`, then detached and compared byte for byte (a fixed VHD is the disk's bytes
followed by a 512-byte footer). GitHub's runners run as administrator, so the exe writes in-process here.
`uninstalled`: all of it gone."""
import gzip
import json
import lzma
import os
import subprocess
import sys
import tempfile
import time
import winreg
from pathlib import Path

HKCU = winreg.HKEY_CURRENT_USER
APP = Path(os.environ["LOCALAPPDATA"]) / "Programs" / "PR7-FL"
EXE = APP / "PR7-FL.exe"
SHORTCUT = Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Paragon PR7-FL.lnk"
UNINSTALL = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\{27ED6BE8-0F83-4438-99E5-9C1307D1112E}_is1"


def value(root, path, name=""):
    try:
        with winreg.OpenKey(root, path) as k:
            return winreg.QueryValueEx(k, name)[0]
    except OSError:
        return None


def check(ok, what, p):
    print(("ok    " if ok else "FAIL  ") + what)
    if not ok:
        p.append(what)


def diskpart(script: str, folder: Path) -> str:
    f = folder / "diskpart.txt"
    f.write_text(script, encoding="ascii")
    r = subprocess.run(["diskpart", "/s", str(f)], capture_output=True, text=True, timeout=300)
    print(r.stdout.strip())
    return r.stdout


def image_bytes() -> bytes:
    """20 MB and a bit: random data with one Linux partition in the MBR (a partition table, so PR7-FL writes the first
    4 MiB last, and a type Windows won't mount)."""
    data = bytearray(os.urandom(20 * 1024 * 1024 + 12345))
    data[446:510] = bytes(64)
    data[446 + 4] = 0x83                                   # partition 1: type Linux
    data[446 + 8:446 + 12] = (2048).to_bytes(4, "little")  # first sector
    data[446 + 12:446 + 16] = (20000).to_bytes(4, "little")
    data[510:512] = b"\x55\xaa"
    return bytes(data)


def attached(vhd: Path, d: Path) -> str:
    diskpart(f'select vdisk file="{vhd}"\nattach vdisk\n', d)
    return subprocess.run(
        ["powershell", "-NoProfile", "-Command", f"(Get-DiskImage -ImagePath '{vhd}' | Get-Disk).Number"],
        capture_output=True, text=True, timeout=120).stdout.strip()


def flash_vhd(vhd: Path, d: Path, image: Path, data: bytes, how: str, extra: list, p: list, first=False):
    """Attach the virtual disk, flash `image` to it with PR7-FL.exe --flash, detach it, compare its bytes."""
    number = attached(vhd, d)
    check(number.isdigit(), f"the virtual disk is attached (disk {number})", p)
    if not number.isdigit():
        return
    try:
        if first:
            out = d / "drives.json"
            subprocess.run([str(EXE), "--list-drives", str(out)], timeout=300, check=False)
            rows = json.loads(out.read_text(encoding="utf-8")) if out.exists() else []
            mine = [r for r in rows if r.get("number") == int(number)]
            check(bool(mine) and not mine[0].get("system") and mine[0].get("size") == 64 * 1024 * 1024,
                  f"--list-drives lists it, 64 MB, not a system disk ({mine[:1]})", p)
            check(any(r.get("system") for r in rows), "--list-drives marks the runner's system disk", p)
        r = subprocess.run([str(EXE), "--flash", str(image), "--to", number, *extra],
                           capture_output=True, text=True, timeout=600)
        print(r.stdout.strip(), r.stderr.strip())
        check(r.returncode == 0 and "done, verified" in r.stdout,
              f"{how}: --flash writes and verifies disk {number} (exit {r.returncode})", p)
    finally:
        diskpart(f'select vdisk file="{vhd}"\ndetach vdisk\n', d)
    with open(vhd, "rb") as f:
        written = f.read(len(data))
    check(written == data, f"{how}: the virtual disk holds the image, byte for byte", p)


def real_flash(d: Path, p: list):
    vhd = d / "pr7fl-test.vhd"
    diskpart(f'create vdisk file="{vhd}" maximum=64 type=fixed\n', d)
    data = image_bytes()
    img = d / "image.img.gz"
    with gzip.open(img, "wb") as f:
        f.write(data)
    flash_vhd(vhd, d, img, data, "in-process, .img.gz", [], p, first=True)
    # The window's route: the job file, the helper started through "run as administrator" (no prompt on GitHub's
    # runners), its progress file read back; from an .img.xz of three streams with zero padding, as joined parts are
    data = image_bytes()
    third = len(data) // 3
    img = d / "image.img.xz"
    img.write_bytes(lzma.compress(data[:third]) + bytes(8) + lzma.compress(data[third:2 * third])
                    + lzma.compress(data[2 * third:]) + bytes(4))
    flash_vhd(vhd, d, img, data, "through the helper, .img.xz", ["--through-helper"], p)
    r = subprocess.run([str(EXE), "--flash", str(img), "--to", "0"], capture_output=True, text=True, timeout=120)
    check(r.returncode == 2 and "running system" in r.stdout, "--flash refuses the system disk", p)


def installed():
    p = []
    for f in (EXE, APP / "unins000.exe", APP / "_internal" / "pr7fl" / "fonts" / "Inter-Regular.ttf"):
        check(f.is_file(), f"file {f}", p)
    check(SHORTCUT.is_file(), "Start menu shortcut", p)
    check(value(HKCU, UNINSTALL, "DisplayName") == "Paragon PR7-FL", "Installed apps entry", p)
    # Windows can hold the detached VHD a moment longer: leaving it in the runner's temp folder is harmless
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as d:
        d = Path(d)
        out = d / "out.json"
        try:
            subprocess.run([str(EXE), "--selftest", str(out)], timeout=600, check=False)
        except subprocess.TimeoutExpired:
            pass
        got = json.loads(out.read_text(encoding="utf-8")) if out.exists() else {}
        check(got.get("results") == [True, True] and got.get("written_back") is True and got.get("fonts"),
              f"the installed exe's window flashes and verifies two drives ({got})", p)
        check(got.get("drives_seen", 0) >= 1, "it sees the runner's disks", p)
        real_flash(d, p)
    return p


def uninstalled():
    deadline = time.time() + 60
    while True:
        p = []
        check(not EXE.exists(), "program files removed", p)
        check(not SHORTCUT.exists(), "Start menu shortcut removed", p)
        check(value(HKCU, UNINSTALL, "DisplayName") is None, "Installed apps entry removed", p)
        if not p or time.time() > deadline:
            return p
        print("... waiting for the uninstaller to finish")
        time.sleep(3)


if __name__ == "__main__":
    problems = {"installed": installed, "uninstalled": uninstalled}[sys.argv[1]]()
    print("\nALL OK" if not problems else f"\n{len(problems)} problem(s)")
    sys.exit(1 if problems else 0)
