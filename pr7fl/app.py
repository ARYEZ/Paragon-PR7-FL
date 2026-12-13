"""Start PR7-FL.

    PR7-FL.exe                              the window (one per user: a second start brings the first to the front;
                                            a second start with an image file shows that image as the source)
    PR7-FL.exe IMAGE                        the window with IMAGE chosen (Open with ...)
    PR7-FL.exe --helper JOB                 the flash itself, as the window starts it with administrator rights
    PR7-FL.exe --flash IMAGE --to DRIVE [--to DRIVE ...] [--no-verify]
                                            write without a window, one line per step (exit 0 = every drive done)
    PR7-FL.exe --list-drives OUT.json       the drives PR7-FL sees, as JSON
    PR7-FL.exe --version
    PR7-FL.exe --selftest OUT.json          the window offscreen: an image written to two files and verified (CI)
"""

from __future__ import annotations

import getpass
import hashlib
import json
import os
import sys

TIMEOUT_MS = 1500


def server_name() -> str:
    try:
        user = getpass.getuser()
    except Exception:  # noqa: BLE001
        user = "user"
    return "Paragon-PR7-FL-" + hashlib.sha1(user.encode()).hexdigest()[:12]


def hand_over(image: str = "") -> bool:
    """PR7-FL is open already: bring it forward (with `image` as its source); True if it was there."""
    from PySide6.QtNetwork import QLocalSocket
    s = QLocalSocket()
    s.connectToServer(server_name())
    if not s.waitForConnected(TIMEOUT_MS):
        return False
    s.write(json.dumps({"show": True, "image": image}).encode() + b"\n")
    s.flush()
    s.waitForBytesWritten(TIMEOUT_MS)
    if not s.waitForDisconnected(TIMEOUT_MS):
        s.disconnectFromServer()
    return True


def listen(window):
    """Later starts hand over to this window (PR7-R's hand-off, with its Windows fix: data may already be waiting)."""
    from PySide6.QtNetwork import QLocalServer
    server = QLocalServer(window)
    QLocalServer.removeServer(server_name())
    if not server.listen(server_name()):
        return None

    def connection():
        sock = server.nextPendingConnection()
        if sock is None:
            return
        buf = bytearray()
        done = []

        def read():
            buf.extend(bytes(sock.readAll()))
            if buf.endswith(b"\n") and not done:
                done.append(True)
                try:
                    image = json.loads(buf.decode()).get("image")
                except ValueError:
                    image = None
                if image:
                    window.choose_file(image)
                window.showNormal()
                window.raise_()
                window.activateWindow()
                sock.disconnectFromServer()
        sock.readyRead.connect(read)
        sock.disconnected.connect(read)
        if sock.bytesAvailable():
            read()
    server.newConnection.connect(connection)
    window.instance_server = server
    return server


def _offscreen_settings():
    import tempfile
    from PySide6.QtCore import QSettings
    QSettings.setDefaultFormat(QSettings.Format.IniFormat)
    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, tempfile.mkdtemp())


def selftest(out: str) -> int:
    """The real window offscreen: a made-up image chosen, two files as drives, flashed and verified in-process."""
    import tempfile
    import time
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    result = {}
    try:
        from PySide6.QtGui import QFontDatabase
        from PySide6.QtWidgets import QApplication
        _offscreen_settings()
        from . import __version__, drives, theme
        from .main_window import MainWindow
        app = QApplication.instance() or QApplication(sys.argv[:1])
        theme.load_fonts()
        tmp = tempfile.mkdtemp()
        image = os.path.join(tmp, "selftest.img")
        data = bytearray(os.urandom(6 * 1024 * 1024 + 4321))
        data[510:512] = b"\x55\xaa"
        with open(image, "wb") as f:
            f.write(data)
        fakes = []
        for n in range(2):
            path = os.path.join(tmp, f"drive{n}")
            with open(path, "wb") as f:
                f.truncate(16 * 1024 * 1024)
            fakes.append(drives.Drive(path, f"Self-test drive {n + 1}", 16 * 1024 * 1024, "USB", True))
        w = MainWindow(lister=lambda: list(fakes), in_process=True, sync=True)
        w.answers.update({"say": lambda k, t: None, "confirm_flash": True})
        w.resize(1100, 720)
        w.show()
        w.refresh_drives()
        w.choose_file(image)
        w.choose_targets([d.device for d in fakes])
        w.start_flash()
        deadline = time.monotonic() + 120
        while w.busy and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.02)
        w.grab()
        ok = [r.get("ok") for r in w.results]
        same = all(open(d.device, "rb").read(len(data)) == bytes(data) for d in fakes)
        result = {"version": __version__, "results": ok, "written_back": same, "state": w.state,
                  "fonts": "Inter" in QFontDatabase.families(),
                  "drives_seen": len(drives.list_drives())}
        w.close()
    except Exception as e:  # noqa: BLE001 - reported in the output
        result = {"error": f"{type(e).__name__}: {e}"}
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(result, fh)
    return 0 if result.get("results") == [True, True] and result.get("written_back") else 1


def flash_headless(argv: list[str], say=print, needs_rights: bool = True) -> int:
    """--flash IMAGE --to DRIVE ...: a URL or a file; each drive by device or Windows disk number."""
    from . import drives, flash, job, source
    image, targets, verify = None, [], "--no-verify" not in argv
    i = 0
    while i < len(argv):
        if argv[i] == "--flash" and i + 1 < len(argv):
            image = argv[i + 1]
            i += 1
        elif argv[i] == "--to" and i + 1 < len(argv):
            t = argv[i + 1]
            targets.append(rf"\\.\PhysicalDrive{t}" if t.isdigit() else t)
            i += 1
        i += 1
    if not image or not targets:
        say("Usage: PR7-FL --flash IMAGE --to DRIVE [--to DRIVE ...] [--no-verify] [--through-helper]")
        return 2
    known = {d.device: d for d in drives.list_drives()}
    for t in targets:                             # the system drive is never written from here
        if t in known and known[t].system:
            say(f"{t} holds the running system: not written.")
            return 2
    src = source.probe_url(image) if image.startswith(("http://", "https://")) else source.inspect(image)
    say(f"Source: {src.name} ({drives.size_text(src.size)})")
    last = [None]

    def progress(p):
        pct = int(100 * p.fraction) if p.fraction is not None else None
        key = (p.phase, pct // 10 if pct is not None else None)
        if key != last[0]:
            last[0] = key
            say(f"{p.phase}" + (f" {pct}%" if pct is not None else "") +
                (f" ({drives.size_text(int(p.speed))}/s)" if p.speed else ""))
    targets_full = [(t, known[t].name if t in known else t, known[t].mounts if t in known else ()) for t in targets]
    real = any(not os.path.isfile(t) for t in targets)
    through = "--through-helper" in argv or (real and sys.platform == "win32" and not job.is_admin())
    if through:          # the window's way: a job file and the helper (with Windows' permission prompt when needed)
        results = _through_helper(src, targets_full, verify, progress, real, force="--through-helper" in argv)
        if results is None:
            say("The helper stopped without a result.")
            return 1
    else:
        results = flash.flash(src, targets_full, verify, progress=progress)
    for r in results:
        state = "done, verified" if r.verified else "done, not verified" if r.ok is None else "FAILED: " + r.error
        say(f"{r.device}: {state}")
    return 0 if all(r.ok is not False for r in results) else 1


def _through_helper(src, targets, verify, progress, needs_rights, force=False, wait=0.2):
    """Flash the way the window does: write the job, start the helper (`force`: through Windows' "run as
    administrator" even when this process has the rights already, so CI runs the window's real route), and follow its
    progress file. The results (flash.Result), or None when the helper ended without any."""
    import time
    from . import flash, job
    j = job.write_job(src, targets, verify)
    watcher = job.Watcher(j["progress"])
    proc = job.start_helper(j["path"], needs_rights=needs_rights, force=force)
    results, ended = None, False
    try:
        while results is None:
            for line in watcher.poll():
                if "progress" in line:
                    progress(flash.Progress(**line["progress"]))
                elif "result" in line:
                    results = [flash.Result(**r) for r in line["result"]]
                elif "cancelled" in line or "error" in line:
                    err = line.get("error", "Cancelled")
                    results = [flash.Result(d, n, False, err) for d, n, _m in targets]
            if results is None and ended:
                return None
            ended = proc.poll() is not None          # one more look at the file after it ends
            time.sleep(wait)
        return results
    finally:
        import shutil
        shutil.rmtree(os.path.dirname(j["path"]), ignore_errors=True)


def _stdout() -> None:
    """A windowed program (PR7-FL.exe has no console) starts with sys.stdout = None, so the command-line modes' lines
    would vanish; write them to the standard output Windows handed over (a pipe or a console) when there is one."""
    if sys.stdout is not None or sys.platform != "win32":
        return
    import ctypes
    import msvcrt
    get = ctypes.windll.kernel32.GetStdHandle
    get.restype = ctypes.c_void_p
    handle = get(-11)                                     # STD_OUTPUT_HANDLE
    if handle in (None, 0, ctypes.c_void_p(-1).value):
        return
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_WRONLY)
        sys.stdout = open(fd, "w", encoding="utf-8", buffering=1)  # noqa: SIM115 - lives as long as the process
    except OSError:
        pass


def list_drives_json(out: str) -> int:
    from . import drives
    rows = [dict(d.__dict__, mounts=list(d.mounts), large=d.large) for d in drives.list_drives()]
    with open(out, "w", encoding="utf-8") as f:
        json.dump(rows, f, indent=1)
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    try:
        if argv[:1] == ["--version"]:
            from . import __version__
            print(__version__)
            return 0
        if argv[:1] == ["--helper"] and len(argv) == 2:
            from . import job
            return job.run_job(argv[1])
        if argv[:1] == ["--selftest"] and len(argv) == 2:
            return selftest(argv[1])
        if argv[:1] == ["--flash"]:
            _stdout()
            return flash_headless(argv)
        if argv[:1] == ["--list-drives"] and len(argv) == 2:
            return list_drives_json(argv[1])
    except Exception:  # noqa: BLE001 - a command-line mode never waits on an error box (PR7-IS's lesson)
        return 1
    from PySide6.QtWidgets import QApplication

    from . import finish, settings, theme
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setOrganizationName("Paragon")
    app.setApplicationName("PR7-FL")
    image = next((a for a in argv if not a.startswith("--") and os.path.isfile(a)), "")
    if image:
        image = os.path.abspath(image)
    if hand_over(image):
        return 0
    theme.set_finish(finish.start(settings.get("finish", "obsidian")))
    theme.load_fonts()
    from PySide6.QtGui import QFont, QIcon
    app.setFont(QFont("Inter", 10))
    icon = os.path.join(os.path.dirname(__file__), "icons", "app.ico")
    if os.path.exists(icon):
        app.setWindowIcon(QIcon(icon))
    from .main_window import MainWindow
    w = MainWindow()
    w.show()
    w.refresh_drives()
    if image:
        w.choose_file(image)
    from PySide6.QtCore import QTimer
    follow = QTimer(w)                            # one finish for the family: follow another app's switch
    follow.timeout.connect(lambda: finish.follow(theme.FINISH, w.set_finish))
    follow.start(2000)
    listen(w)
    from . import update_ui
    update_ui.start(w)
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
