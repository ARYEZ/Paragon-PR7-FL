"""The drives an image can be written to (no Qt), as balenaEtcher lists them.

Windows: one hidden PowerShell run of Get-Disk (number, name, size, bus, system / boot, read-only) and Get-Partition
(the drive letters on each disk), printed as JSON. Linux: `lsblk --json`. `list_drives(run=)` takes the runner, so
tests feed recorded answers.

A system drive (Windows, the boot partition, a running Linux's / or swap) is never offered unless "show system
drives" is on (Etcher's unsafe mode); `problems` says why a drive can't be used or should be looked at twice.
"""

from __future__ import annotations

import base64
import json
import subprocess
import sys
from dataclasses import dataclass, field

LARGE = 128 * 1000 ** 3          # Etcher's "large drive" warning: bigger than 128 GB, probably not a USB stick
# MSFT_Disk's BusType numbers (Get-Disk may hand them over as numbers or as names)
BUS_NAMES = {0: "Unknown", 1: "SCSI", 2: "ATAPI", 3: "ATA", 4: "1394", 5: "SSA", 6: "Fibre Channel", 7: "USB",
             8: "RAID", 9: "iSCSI", 10: "SAS", 11: "SATA", 12: "SD", 13: "MMC", 14: "Virtual",
             15: "File Backed Virtual", 16: "Storage Spaces", 17: "NVMe"}
REMOVABLE_BUSES = {"USB", "SD", "MMC", "1394"}
SYSTEM_MOUNTS = {"/", "/boot", "/boot/efi", "/efi", "/usr", "/var", "/home", "[SWAP]"}

WINDOWS_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$out = [ordered]@{}
try { $out['disks'] = @(Get-Disk | Select-Object Number, FriendlyName, Size, BusType, IsSystem, IsBoot, IsReadOnly,
                                                  IsOffline, Location) } catch { $out['disks'] = $null }
try { $out['letters'] = @(Get-Partition | Where-Object { $_.DriveLetter } |
                          Select-Object DiskNumber, @{ n = 'Letter'; e = { [string]$_.DriveLetter } }) }
catch { $out['letters'] = $null }
$out | ConvertTo-Json -Depth 4 -Compress
"""


@dataclass
class Drive:
    device: str                   # \\.\PhysicalDrive2, /dev/sdb (a file in tests)
    name: str                     # "SanDisk Cruzer Blade"
    size: int                     # bytes
    bus: str = ""                 # USB, SD, SATA, NVMe ...
    removable: bool = False
    system: bool = False          # holds the running system: never written unless "show system drives" is on
    read_only: bool = False
    mounts: tuple = ()            # E: / /media/you/STICK
    number: int | None = None     # Windows' disk number
    extra: dict = field(default_factory=dict)

    @property
    def large(self) -> bool:
        return self.size > LARGE

    @property
    def where(self) -> str:
        """What the user knows it by: its letters / mount points, else Windows' disk number (as Disk Management shows
        it), else the device (/dev/sdc)."""
        if self.mounts:
            return ", ".join(self.mounts)
        return f"DISK {self.number}" if self.number is not None else self.device


@dataclass
class Problem:
    level: str                    # "error": can't be chosen; "warning": can, after a second look
    code: str
    text: str


def size_text(n: int | None) -> str:
    """Decimal units, as drives are sold (and as Etcher shows them)."""
    if n is None:
        return "?"
    for unit, k in (("TB", 1000 ** 4), ("GB", 1000 ** 3), ("MB", 1000 ** 2), ("kB", 1000)):
        if n >= k:
            v = n / k
            return f"{v:.0f} {unit}" if v >= 100 else f"{v:.1f} {unit}"
    return f"{n} B"


# ------------------------------------------------------------------------------------------------ Windows
def powershell(text: str, timeout: float = 60) -> str:
    """A PowerShell script, hidden (-EncodedCommand: no quoting trouble); its standard output."""
    enc = base64.b64encode(text.encode("utf-16-le")).decode()
    flags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
    r = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                        "-EncodedCommand", enc], capture_output=True, timeout=timeout, creationflags=flags)
    return r.stdout.decode("utf-8", "replace")


def _rows(v) -> list:
    if v is None:
        return []
    return v if isinstance(v, list) else [v]


def _bus(v) -> str:
    if isinstance(v, int):
        return BUS_NAMES.get(v, str(v))
    return str(v or "")


def parse_windows(text: str) -> list[Drive]:
    start = text.find("{")
    data = json.loads(text[start:]) if start >= 0 else {}
    letters: dict[int, list[str]] = {}
    for row in _rows(data.get("letters")):
        if row.get("Letter"):
            letters.setdefault(int(row["DiskNumber"]), []).append(row["Letter"] + ":")
    out = []
    for d in _rows(data.get("disks")):
        n = int(d["Number"])
        bus = _bus(d.get("BusType"))
        out.append(Drive(rf"\\.\PhysicalDrive{n}", (d.get("FriendlyName") or f"Disk {n}").strip(), int(d.get("Size") or 0),
                         bus, bus in REMOVABLE_BUSES, bool(d.get("IsSystem") or d.get("IsBoot")),
                         bool(d.get("IsReadOnly")), tuple(sorted(letters.get(n, []))), n,
                         {"offline": bool(d.get("IsOffline")), "location": d.get("Location") or ""}))
    return sorted(out, key=lambda x: x.number)


# ------------------------------------------------------------------------------------------------ Linux
def _mounts(dev: dict) -> list[str]:
    found = [m for m in (dev.get("mountpoints") or [dev.get("mountpoint")]) if m]
    for child in dev.get("children") or []:
        found += _mounts(child)
    return found


def parse_lsblk(text: str) -> list[Drive]:
    out = []
    for d in json.loads(text).get("blockdevices", []):
        if d.get("type") != "disk" or not int(d.get("size") or 0) or str(d.get("name", "")).startswith(("zram", "ram")):
            continue
        mounts = _mounts(d)
        tran = (d.get("tran") or "").upper()
        name = " ".join(x.strip() for x in (d.get("vendor"), d.get("model")) if x and not x.startswith("0x")).strip()
        out.append(Drive(d.get("path") or "/dev/" + d["name"], name or d["name"], int(d["size"]),
                         {"MMC": "SD"}.get(tran, tran), bool(d.get("rm") or d.get("hotplug") or tran in ("USB", "MMC")),
                         any(m in SYSTEM_MOUNTS for m in mounts), bool(d.get("ro")),
                         tuple(m for m in mounts if m != "[SWAP]")))
    return out


def lsblk() -> str:
    cols = "NAME,PATH,SIZE,MODEL,VENDOR,TRAN,RM,HOTPLUG,RO,TYPE,MOUNTPOINTS"
    r = subprocess.run(["lsblk", "--json", "--bytes", "-o", cols], capture_output=True, timeout=30)
    if r.returncode != 0:                         # util-linux before 2.37: MOUNTPOINT only
        r = subprocess.run(["lsblk", "--json", "--bytes", "-o", cols.replace("MOUNTPOINTS", "MOUNTPOINT")],
                           capture_output=True, timeout=30)
    return r.stdout.decode("utf-8", "replace")


def list_drives(run=None, platform: str | None = None) -> list[Drive]:
    """Every whole drive this computer has (system drives too: `shown` filters). [] when they can't be read."""
    platform = platform or sys.platform
    try:
        if platform == "win32":
            return parse_windows((run or powershell)(WINDOWS_SCRIPT))
        return parse_lsblk((run or (lambda _s: lsblk()))(""))
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return []


def shown(drives: list[Drive], show_system: bool = False) -> list[Drive]:
    return [d for d in drives if show_system or not d.system]


def problems(drive: Drive, need: int | None = None, source_device: str = "", show_system: bool = False) -> list[Problem]:
    """Why `drive` can't take an image of `need` bytes (errors), or deserves a second look (warnings)."""
    out = []
    if source_device and drive.device == source_device:
        out.append(Problem("error", "source", "SOURCE DRIVE: it's the drive being copied"))
    if drive.read_only:
        out.append(Problem("error", "locked", "LOCKED: the drive is write-protected"))
    if need is not None and drive.size < need:
        out.append(Problem("error", "small", f"TOO SMALL: the image needs {size_text(need)}"))
    if drive.system:
        out.append(Problem("warning" if show_system else "error", "system",
                           "SYSTEM DRIVE: it holds the running system"))
    if drive.large:
        out.append(Problem("warning", "large", "LARGE DRIVE: bigger than 128 GB, are you sure it's the right one?"))
    return out


def usable(drive: Drive, need: int | None = None, source_device: str = "", show_system: bool = False) -> bool:
    return not any(p.level == "error" for p in problems(drive, need, source_device, show_system))
