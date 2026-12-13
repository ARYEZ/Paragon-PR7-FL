"""A flash as a job for PR7-FL's helper (no Qt).

Writing a whole drive needs administrator rights on Windows (root on Linux), and the window shouldn't run with them,
so the window writes a job file and starts PR7-FL again as `--helper JOB` with those rights (Windows: one UAC prompt,
ShellExecuteEx "runas"; Linux: pkexec), as Etcher does with its own helper. The helper writes one JSON line per
update to the job's progress file ({"progress": ...}, then {"result": [...]} or {"error": ...}); the window reads the
new lines a few times a second (`Watcher`). Cancel / skip verification: the window creates the job's "cancel" /
"skip" file, which the helper looks for between chunks.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile

from . import flash
from .source import Source


def write_job(src: Source, targets, verify: bool, folder: str | None = None) -> dict:
    """The job file and its companions in a new folder; returns the job (paths included)."""
    folder = folder or tempfile.mkdtemp(prefix="pr7fl-")
    os.makedirs(folder, exist_ok=True)
    job = {"source": src.__dict__, "targets": [list(t[:2]) + [list(t[2])] for t in targets], "verify": verify,
           "progress": os.path.join(folder, "progress.jsonl"), "cancel": os.path.join(folder, "cancel"),
           "skip": os.path.join(folder, "skip"), "path": os.path.join(folder, "job.json")}
    open(job["progress"], "w").close()
    with open(job["path"], "w", encoding="utf-8") as f:
        json.dump(job, f)
    return job


def run_job(path: str, opener=flash.open_target, reader=None) -> int:
    """The helper's work: the flash, reported line by line. 0 = every drive done."""
    with open(path, encoding="utf-8") as f:
        job = json.load(f)
    out = open(job["progress"], "a", encoding="utf-8")

    def line(obj):
        out.write(json.dumps(obj) + "\n")
        out.flush()

    try:
        src = Source(**job["source"])
        targets = [(d, n, tuple(m)) for d, n, m in job["targets"]]
        results = flash.flash(src, targets, job["verify"], progress=lambda p: line({"progress": p.to_dict()}),
                              cancelled=lambda: os.path.exists(job["cancel"]), skip=lambda: os.path.exists(job["skip"]),
                              opener=opener, reader=reader)
        line({"result": [r.to_dict() for r in results]})
        return 0 if all(r.ok is not False for r in results) else 1
    except flash.Cancelled:
        line({"cancelled": True})
        return 2
    except Exception as e:  # noqa: BLE001 - the window shows it
        line({"error": f"{e}" or type(e).__name__})
        return 1
    finally:
        out.close()


class Watcher:
    """New lines of a progress file since the last look."""

    def __init__(self, path: str):
        self.path, self.offset, self.partial = path, 0, ""

    def poll(self) -> list[dict]:
        try:
            with open(self.path, encoding="utf-8") as f:
                f.seek(self.offset)
                text = f.read()
                self.offset = f.tell()
        except OSError:
            return []
        text = self.partial + text
        lines = text.split("\n")
        self.partial = lines.pop()                # a line still being written
        out = []
        for ln in lines:
            try:
                out.append(json.loads(ln))
            except ValueError:
                pass
        return out


def helper_command(job_path: str) -> list[str]:
    """This program again, as the helper (the installed .exe, or python -m pr7fl from source)."""
    if getattr(sys, "frozen", False):
        return [sys.executable, "--helper", job_path]
    return [sys.executable, "-m", "pr7fl", "--helper", job_path]


def is_admin() -> bool:
    if sys.platform == "win32":
        try:
            import ctypes
            return bool(ctypes.windll.shell32.IsUserAnAdmin())
        except OSError:
            return False
    return hasattr(os, "geteuid") and os.geteuid() == 0


class HelperRefused(OSError):
    """The administrator prompt was declined."""


def start_helper(job_path: str, needs_rights: bool = True, force: bool = False):
    """Start the helper; with `needs_rights` and not already allowed, through Windows' UAC prompt (or pkexec).
    `force` (Windows): through "run as administrator" even when allowed already (CI tests the window's route).
    Returns something with poll() -> exit code or None while running."""
    cmd = helper_command(job_path)
    if force and needs_rights and sys.platform == "win32":
        return _runas(cmd)
    if not needs_rights or is_admin():
        return subprocess.Popen(cmd, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if sys.platform == "win32":
        return _runas(cmd)
    return subprocess.Popen(["pkexec", *cmd])


class _Elevated:
    """The UAC-started helper's process handle, with Popen's poll()."""

    def __init__(self, handle):
        import ctypes
        self.k32 = ctypes.windll.kernel32
        self.handle = handle
        self.code = None

    def poll(self):
        import ctypes
        if self.code is None:
            if self.k32.WaitForSingleObject(self.handle, 0) == 0:
                c = ctypes.c_ulong()
                self.k32.GetExitCodeProcess(self.handle, ctypes.byref(c))
                self.code = c.value
                self.k32.CloseHandle(self.handle)
        return self.code


def _runas(cmd: list[str]):
    import ctypes
    from ctypes import wintypes

    class SHELLEXECUTEINFO(ctypes.Structure):
        _fields_ = [("cbSize", wintypes.DWORD), ("fMask", ctypes.c_ulong), ("hwnd", wintypes.HWND),
                    ("lpVerb", wintypes.LPCWSTR), ("lpFile", wintypes.LPCWSTR), ("lpParameters", wintypes.LPCWSTR),
                    ("lpDirectory", wintypes.LPCWSTR), ("nShow", ctypes.c_int), ("hInstApp", wintypes.HINSTANCE),
                    ("lpIDList", ctypes.c_void_p), ("lpClass", wintypes.LPCWSTR), ("hkeyClass", wintypes.HKEY),
                    ("dwHotKey", wintypes.DWORD), ("hIcon", wintypes.HANDLE), ("hProcess", wintypes.HANDLE)]
    info = SHELLEXECUTEINFO()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = 0x00000040 | 0x00000400        # SEE_MASK_NOCLOSEPROCESS | SEE_MASK_FLAG_NO_UI
    info.lpVerb = "runas"
    info.lpFile = cmd[0]
    info.lpParameters = subprocess.list2cmdline(cmd[1:])
    info.nShow = 0                              # SW_HIDE: the helper has no window
    if not ctypes.windll.shell32.ShellExecuteExW(ctypes.byref(info)):
        code = ctypes.GetLastError()
        if code == 1223:                        # ERROR_CANCELLED: No on the UAC prompt
            raise HelperRefused("PR7-FL needs administrator permission to write to a drive.")
        raise OSError(f"The helper couldn't be started ({ctypes.FormatError(code).strip()}).")
    return _Elevated(info.hProcess)
