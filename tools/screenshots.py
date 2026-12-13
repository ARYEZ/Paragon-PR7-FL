"""Screenshots of the real PR7-FL window with made-up drives and a made-up image, offscreen:
QT_SCALE_FACTOR=2 python tools/screenshots.py OUT_DIR

ready.png            an image and two USB drives chosen, FLASH! waiting (OBSIDIAN)
targets.png          the target list, a system drive shown and refused (OBSIDIAN)
flashing.png         writing, 46% (AURORA)
done.png             the outcome: one drive verified, one failed (OBSIDIAN)
"""
import os
import sys
import tempfile
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ["PARAGON_FAMILY_FILE"] = os.path.join(tempfile.mkdtemp(), "finish")

from PySide6.QtCore import QSettings, QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

QSettings.setDefaultFormat(QSettings.Format.IniFormat)
QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, tempfile.mkdtemp())

from pr7fl import drives, source, theme  # noqa: E402
from pr7fl.main_window import MainWindow, TargetDialog  # noqa: E402

GB = 1000 ** 3
DRIVES = [
    drives.Drive("/dev/sdb", "SanDisk Ultra USB 3.0", 32 * GB, "USB", True, number=2, mounts=("E:\\",)),
    drives.Drive(r"\\.\PhysicalDrive3", "Kingston DataTraveler Exodia", 64 * GB, "USB", True, number=3),
    drives.Drive("/dev/sdd", "Generic SD/MMC Reader", 16 * GB, "USB", True, number=4, mounts=("G:\\",)),
    drives.Drive("/dev/sda", "Samsung SSD 990 PRO 1TB", 1000 * GB, "NVMe", False, system=True, number=0,
                 mounts=("C:\\",)),
]
IMAGE = source.Source("file", "C:/Users/You/Downloads/raspios-bookworm-arm64.img.xz",
                      "raspios-bookworm-arm64.img.xz", 2_760_000_000, 520_000_000, "xz", "", True)


def shoot(w, path):
    QApplication.processEvents()
    w.grab().save(str(path))
    print("wrote", path)


def main():
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "shots")
    out.mkdir(parents=True, exist_ok=True)
    app = QApplication(sys.argv[:1])
    theme.load_fonts()
    w = MainWindow(lister=lambda: list(DRIVES), sync=True)
    w.resize(1000, 600)
    w.show()
    w.refresh_drives()
    w._set_source(IMAGE)
    w.choose_targets(["/dev/sdb", DRIVES[1].device])
    shoot(w, out / "ready.png")

    from pr7fl import settings
    settings.set("show_system", True)
    dlg = TargetDialog(w, w.drives, w.src.size, w.targets, "")
    dlg.resize(760, 420)
    dlg.show()
    shoot(dlg, out / "targets.png")
    dlg.close()
    settings.set("show_system", False)

    w.set_finish("aurora")
    w.state, w.busy = "flashing", True
    w.progress = {"phase": "flashing", "done": int(IMAGE.size * .46), "total": IMAGE.size,
                  "speed": 31_400_000, "eta": 47, "failed": []}
    w._sync()
    w._show_progress()
    shoot(w, out / "flashing.png")

    w.set_finish("obsidian")
    w.busy, w.state = False, "done"
    w.results = [{"device": "/dev/sdb", "name": "SanDisk Ultra USB 3.0", "ok": True, "error": "",
                  "written": IMAGE.size, "verified": True},
                 {"device": DRIVES[1].device, "name": "Kingston DataTraveler Exodia", "ok": False,
                  "error": "Verifying found different bytes at 1.2 GB: the drive may be faulty",
                  "written": IMAGE.size, "verified": False}]
    w._sync()
    shoot(w, out / "done.png")
    w.busy = False
    w.close()
    QTimer.singleShot(0, app.quit)


if __name__ == "__main__":
    main()
