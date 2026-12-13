"""PR7-FL's window: balenaEtcher's three steps (SOURCE, TARGET, FLASH) in the family look.

SOURCE: an image file (plain or .zip / .gz / .xz / .bz2), a URL, or a drive to clone. TARGET: one drive or several
(the chooser hides system drives unless "Show System Drives" is on, and says what's wrong with the others). FLASH:
the job goes to PR7-FL's helper with administrator rights (job.py); its progress file is read every POLL_MS and shown
(flashing, then verifying; speed, time left), then each drive's result.

The drive list is read on a thread (`lister`, injectable) and again when Windows says a device came or went
(WM_DEVICECHANGE) or every LINUX_POLL_MS on Linux. Every question goes through `_ask(kind)` (tests: `answers`),
every message through `_say`. `in_process=True` runs the job in a thread here instead of the helper (tests, selftest).
"""

from __future__ import annotations

import os
import shutil
import sys
import threading

from PySide6.QtCore import QObject, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QActionGroup, QColor, QFont, QKeySequence, QPainter, QPen
from PySide6.QtWidgets import (QApplication, QCheckBox, QDialog, QDialogButtonBox, QFileDialog, QFrame, QHBoxLayout,
                               QHeaderView, QInputDialog, QLabel, QMainWindow, QMessageBox, QPushButton,
                               QStackedWidget, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget)

from . import __version__, drives, finish, job, settings, source, theme, widgets

POLL_MS = 150
LINUX_POLL_MS = 3000
IMAGE_FILTER = ("Disk images (*.img *.iso *.raw *.bin *.dd *.wic *.hddimg *.sdcard *.dsk *.zip *.gz *.xz *.bz2);;"
                "All files (*)")
DEVICE_ROLE = Qt.ItemDataRole.UserRole + 1


def _label(text: str = "", content: bool = False, dim: bool = False, size: int = 12) -> QLabel:
    lab = QLabel(text)
    lab.setWordWrap(True)
    lab.setAlignment(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignTop)
    f = QFont("Inter", 1)
    f.setPixelSize(size)
    if not content:
        f.setWeight(QFont.Weight.DemiBold)
    lab.setFont(f)
    if dim:
        lab.setProperty("dim", True)
    return lab


def duration(seconds: float | None) -> str:
    if seconds is None:
        return ""
    s = int(seconds)
    if s >= 3600:
        return f"{s // 3600}h {s % 3600 // 60:02d}m"
    if s >= 60:
        return f"{s // 60}m {s % 60:02d}s"
    return f"{s}s"


class _Bridge(QObject):
    drives = Signal(object)


class Bar(QWidget):
    """The progress bar: the family gradient while flashing, LED orange while verifying (Etcher's two colours)."""

    def __init__(self):
        super().__init__()
        self.value: float | None = 0.0
        self.verifying = False
        self.setFixedHeight(14)

    def set(self, value: float | None, verifying: bool):
        self.value, self.verifying = value, verifying
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        r = QRectF(self.rect()).adjusted(1, 1, -1, -1)
        p.setPen(QPen(QColor(theme.PANEL_EDGE), 1))
        p.setBrush(QColor(theme.WIDGET))
        p.drawRoundedRect(r, 7, 7)
        if self.value is None:                         # size unknown: a moving band would lie; a dim full track
            return
        w = max(0.0, min(1.0, self.value)) * r.width()
        if w <= 1:
            return
        fill = QRectF(r.left(), r.top(), w, r.height())
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.LED_ORANGE) if self.verifying else
                   theme.family_gradient(r.left(), 0, r.right(), 0))
        p.drawRoundedRect(fill, 7, 7)


class Step(QFrame):
    """One of the three steps: a big icon, what's chosen, its buttons."""

    def __init__(self, number: int, title: str, icon: str):
        super().__init__()
        self.setObjectName("step")
        self.icon_name = icon
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 20, 22, 20)
        lay.setSpacing(8)
        self.title = _label(f"{number}  ·  {title}", size=13)
        lay.addWidget(self.title)
        self.icon = QLabel()
        self.icon.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        self.icon.setFixedHeight(76)
        lay.addWidget(self.icon)
        self.name = _label("", content=True, size=14)
        self.detail = _label("", content=True, dim=True, size=12)
        self.warning = _label("", content=True, size=11)
        self.warning.setProperty("warn", True)
        for w in (self.name, self.detail, self.warning):
            lay.addWidget(w)
        self.body = QVBoxLayout()
        self.body.setSpacing(8)
        lay.addLayout(self.body)
        lay.addStretch(1)
        self.set_icon(False)

    def set_icon(self, lit: bool):
        self.icon.setPixmap(widgets.line_icon(self.icon_name, theme.LED_ORANGE if lit else theme.TEXT_DIM, 60)
                            .pixmap(QSize(60, 60)))


class TargetDialog(QDialog):
    """Etcher's drive selector: the drives with their size and where they're mounted; ticked ones are written. A drive
    that can't take the image is greyed with the reason; warnings (large, system) are shown but allowed."""

    def __init__(self, parent, all_drives: list[drives.Drive], need: int | None, chosen: list[str], source_device: str):
        super().__init__(parent)
        self.setWindowTitle("Select Target")
        self.resize(760, 420)
        self.all, self.need, self.source_device = all_drives, need, source_device
        lay = QVBoxLayout(self)
        head = QLabel("SELECT TARGET")
        head.setFont(QFont("Inter", 13, QFont.Weight.DemiBold))
        lay.addWidget(head)
        self.tree = QTreeWidget()
        self.tree.setRootIsDecorated(False)
        self.tree.setHeaderLabels(["NAME", "SIZE", "LOCATION", ""])
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        lay.addWidget(self.tree, 1)
        self.system = QCheckBox("SHOW SYSTEM DRIVES (the drive Windows runs from is never safe to write)")
        self.system.setChecked(settings.get_bool("show_system", False))
        self.system.toggled.connect(lambda on: (settings.set("show_system", on), self.fill(self.ticked())))
        lay.addWidget(self.system)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.ok = buttons.button(QDialogButtonBox.StandardButton.Ok)
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("CANCEL")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay.addWidget(buttons)
        self.tree.itemChanged.connect(lambda *_: self._count())
        self.fill(chosen)

    def fill(self, chosen):
        self.tree.blockSignals(True)
        self.tree.clear()
        show = self.system.isChecked()
        for d in drives.shown(self.all, show):
            probs = drives.problems(d, self.need, self.source_device, show)
            it = QTreeWidgetItem([d.name, drives.size_text(d.size), d.where,
                                  "  ·  ".join(p.text.split(":")[0] for p in probs)])
            it.setData(0, DEVICE_ROLE, d.device)
            it.setToolTip(3, "\n".join(p.text for p in probs))
            if drives.usable(d, self.need, self.source_device, show):
                it.setFlags(it.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                it.setCheckState(0, Qt.CheckState.Checked if d.device in chosen else Qt.CheckState.Unchecked)
            else:
                it.setFlags(it.flags() & ~Qt.ItemFlag.ItemIsEnabled)
            if probs:
                it.setForeground(3, QColor(theme.METER_RED if any(p.level == "error" for p in probs)
                                           else theme.LED_ORANGE))
            self.tree.addTopLevelItem(it)
        for c in (1, 2, 3):
            self.tree.resizeColumnToContents(c)
        self.tree.blockSignals(False)
        self._count()

    def ticked(self) -> list[str]:
        out = []
        for i in range(self.tree.topLevelItemCount()):
            it = self.tree.topLevelItem(i)
            if it.checkState(0) == Qt.CheckState.Checked:
                out.append(it.data(0, DEVICE_ROLE))
        return out

    def _count(self):
        n = len(self.ticked())
        self.ok.setText(f"SELECT {n}" if n else "SELECT")
        self.ok.setEnabled(bool(n))


class MainWindow(QMainWindow):
    def __init__(self, lister=None, in_process: bool = False, sync: bool = False):
        super().__init__()
        self.answers: dict = {}
        self.said: list = []
        self.lister = lister or drives.list_drives
        self.in_process = in_process
        self.sync = sync
        self.drives: list[drives.Drive] = []
        self.src: source.Source | None = None
        self.targets: list[str] = []
        self.results: list[dict] = []
        self.state = "choose"                 # choose | flashing | done
        self.busy = False
        self.job: dict | None = None
        self.proc = None
        self.watcher: job.Watcher | None = None
        self.progress: dict = {}
        self._listing = False
        self.bridge = _Bridge()
        self.bridge.drives.connect(self._have_drives)
        self.setWindowTitle("Paragon PR7-FL")
        self.setAcceptDrops(True)
        self.resize(1080, 680)
        self._build()
        self._menus()
        self.restyle()
        self.poll_timer = QTimer(self, interval=POLL_MS)
        self.poll_timer.timeout.connect(self._poll)
        self.device_timer = QTimer(self, singleShot=True, interval=800)   # Windows: soon after a device came / went
        self.device_timer.timeout.connect(self.refresh_drives)
        self.list_timer = QTimer(self, interval=LINUX_POLL_MS)
        self.list_timer.timeout.connect(lambda: self.refresh_drives() if not self.busy else None)
        if sys.platform != "win32" and lister is None:
            self.list_timer.start()
        self._sync()

    # ================================================================ building
    def _build(self):
        central = QWidget()
        central.setObjectName("central")
        self.setCentralWidget(central)
        lay = QVBoxLayout(central)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        self.header = widgets.Header("IMAGE FLASHER")
        lay.addWidget(self.header)
        row = QHBoxLayout()
        row.setContentsMargins(22, 22, 22, 18)
        row.setSpacing(18)
        self.step_source = Step(1, "SOURCE", "file")
        self.step_target = Step(2, "TARGET", "usb")
        self.step_flash = Step(3, "FLASH", "play")
        # 1: where the image comes from
        self.b_file = self._button("FLASH FROM FILE", self.choose_file, primary=True)
        self.b_url = self._button("FLASH FROM URL", self.choose_url)
        self.b_clone = self._button("CLONE DRIVE", self.choose_clone)
        self.b_source_change = self._button("CHANGE", self.clear_source)
        for b in (self.b_file, self.b_url, self.b_clone, self.b_source_change):
            self.step_source.body.addWidget(b)
        # 2: the drives
        self.b_target = self._button("SELECT TARGET", self.choose_targets, primary=True)
        self.b_target_change = self._button("CHANGE", self.choose_targets)
        self.step_target.body.addWidget(self.b_target)
        self.step_target.body.addWidget(self.b_target_change)
        # 3: flash, its progress and the results
        self.flash_stack = QStackedWidget()
        ready = QWidget()
        rl = QVBoxLayout(ready)
        rl.setContentsMargins(0, 0, 0, 0)
        self.b_flash = self._button("FLASH!", self.start_flash, primary=True)
        rl.addWidget(self.b_flash)
        self.verify_note = _label("", dim=True, size=11)
        rl.addWidget(self.verify_note)
        rl.addStretch(1)
        running = QWidget()
        pl = QVBoxLayout(running)
        pl.setContentsMargins(0, 0, 0, 0)
        pl.setSpacing(8)
        self.phase = _label("", size=15)
        self.bar = Bar()
        self.rate = _label("", content=True, dim=True, size=12)
        pl.addWidget(self.phase)
        pl.addWidget(self.bar)
        pl.addWidget(self.rate)
        keys = QHBoxLayout()
        self.b_cancel = self._button("CANCEL", self.cancel)
        self.b_skip = self._button("SKIP VERIFYING", self.skip)
        keys.addWidget(self.b_cancel)
        keys.addWidget(self.b_skip)
        pl.addLayout(keys)
        pl.addStretch(1)
        done = QWidget()
        dl = QVBoxLayout(done)
        dl.setContentsMargins(0, 0, 0, 0)
        dl.setSpacing(8)
        self.outcome = _label("", size=15)
        self.result_list = _label("", content=True, size=12)
        self.result_list.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        self.result_list.setTextFormat(Qt.TextFormat.RichText)
        dl.addWidget(self.outcome)
        dl.addWidget(self.result_list)
        self.b_again = self._button("FLASH ANOTHER", self.flash_another, primary=True)
        self.b_same = self._button("USE SAME IMAGE", self.use_same)
        dl.addWidget(self.b_again)
        dl.addWidget(self.b_same)
        dl.addStretch(1)
        for w in (ready, running, done):
            self.flash_stack.addWidget(w)
        self.step_flash.body.addWidget(self.flash_stack)
        for s in (self.step_source, self.step_target, self.step_flash):
            row.addWidget(s, 1)
        lay.addLayout(row, 1)
        foot = QFrame()
        foot.setObjectName("foot")
        fl = QHBoxLayout(foot)
        fl.setContentsMargins(16, 6, 16, 6)
        self.status = QLabel("")
        self.status.setProperty("dim", True)
        fl.addWidget(self.status, 1)
        self.note = QLabel("ADMINISTRATOR PERMISSION IS ASKED FOR WHEN FLASHING" if sys.platform == "win32" else "")
        self.note.setProperty("dim", True)
        fl.addWidget(self.note)
        lay.addWidget(foot)

    def _button(self, text: str, slot, primary: bool = False) -> QPushButton:
        b = QPushButton(text)
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.setMinimumHeight(38)
        if primary:
            b.setObjectName("primary")
        b.clicked.connect(lambda *_: slot())
        return b

    def _act(self, menu, text, slot, keys=None, key=None, checkable=False):
        a = QAction(text, self)
        if keys:
            a.setShortcuts([QKeySequence(k) for k in (keys if isinstance(keys, (list, tuple)) else [keys])])
        a.setCheckable(checkable)
        a.triggered.connect(lambda *_: slot())
        menu.addAction(a)
        if key:
            self.acts[key] = a
        return a

    def _menus(self):
        self.acts: dict[str, QAction] = {}
        mb = self.menuBar()
        m = mb.addMenu("&File")
        self._act(m, "Flash from File…", self.choose_file, "Ctrl+O", "file")
        self._act(m, "Flash from URL…", self.choose_url, "Ctrl+U", "url")
        self._act(m, "Clone Drive…", self.choose_clone, "Ctrl+D", "clone")
        m.addSeparator()
        self._act(m, "Exit", self.close, "Alt+F4")
        m = mb.addMenu("&Drive")
        self._act(m, "Select Target…", self.choose_targets, "Ctrl+T", "target")
        self._act(m, "Refresh Drives", self.refresh_drives, "F5", "refresh")
        m.addSeparator()
        self._act(m, "Flash!", self.start_flash, ["Ctrl+Return", "Ctrl+Enter"], "flash")
        m = mb.addMenu("&Settings")
        self._act(m, "Verify After Writing", lambda: settings.set("verify", self.acts["verify"].isChecked()) or
                  self._sync(), None, "verify", True)
        self._act(m, "Show System Drives", self.toggle_system, None, "system", True)
        fm = m.addMenu("Finish")
        self.finish_acts = {}
        fg = QActionGroup(self)
        for name in ("obsidian", "aurora"):
            a = self._act(fm, name.upper(), lambda n=name: self.set_finish(n), checkable=True)
            fg.addAction(a)
            self.finish_acts[name] = a
        m = mb.addMenu("&Help")
        self._act(m, "Check for Updates…", self.check_updates, None, "updates")
        self._act(m, "About PR7-FL", lambda: self._say("info", f"Paragon PR7-FL {__version__}\nWrites disk images to "
                                                               "USB drives and SD cards, the way balenaEtcher does."))
        self.acts["verify"].setChecked(settings.get_bool("verify", True))
        self.acts["system"].setChecked(settings.get_bool("show_system", False))

    # ================================================================ look
    def restyle(self):
        app = QApplication.instance()
        if app is not None:
            app.setPalette(theme.palette())
            # the drive list's tick boxes: the family check box's look, so an unticked drive shows an empty box too
            app.setStyleSheet(theme.stylesheet() +
                              f"QTreeView::indicator {{ width: 12px; height: 12px; border-radius: 6px; "
                              f"border: 1px solid #000000; background: {theme.qss_gradient(theme.DIM * 0.5)}; }} "
                              f"QTreeView::indicator:checked {{ background: {theme.qss_gradient(theme.LIT)}; }} "
                              f"QTreeView::indicator:hover {{ border: 1px solid {theme.TEXT}; }} "
                              f"QTreeView::indicator:disabled {{ background: {theme.WIDGET}; "
                              f"border: 1px solid {theme.PANEL_EDGE}; }}")
        self.centralWidget().setStyleSheet(
            f"QWidget#central {{ background: {theme.BACKGROUND}; }} "
            f"QFrame#step {{ background: {theme.DOCK_TOP}; border: 1px solid {theme.PANEL_EDGE}; border-radius: 10px; }} "
            f"QFrame#foot {{ background: {theme.TAB_FRAME}; border-top: 1px solid {theme.PANEL_EDGE}; }} "
            f"QLabel[dim=\"true\"] {{ color: {theme.TEXT_DIM}; }} "
            f"QLabel[warn=\"true\"] {{ color: {theme.LED_ORANGE}; }} "
            f"QPushButton#primary {{ background: {theme.qss_gradient()}; color: #FFFFFF; border: none; "
            f"border-radius: 19px; font-weight: 600; padding: 0 18px; }} "
            f"QPushButton#primary:hover {{ background: {theme.qss_gradient(theme.LIT * 1.08)}; }} "
            f"QPushButton#primary:disabled {{ background: {theme.BUTTON}; color: {theme.TEXT_DIM}; }}")
        self.header.update()
        for name, a in getattr(self, "finish_acts", {}).items():
            a.setChecked(name == theme.FINISH)
        for s, lit in ((self.step_source, self.src is not None), (self.step_target, bool(self.targets)),
                       (self.step_flash, self.state != "choose")):
            s.set_icon(lit)
        self.bar.update()

    def set_finish(self, name: str):
        theme.set_finish(name)
        finish.set(theme.FINISH)
        settings.set("finish", theme.FINISH)
        self.restyle()

    # ================================================================ drives
    def refresh_drives(self):
        """Read the drives again (a PowerShell run on Windows: on a thread)."""
        if self._listing:
            return
        self._listing = True
        if self.sync:
            self._have_drives(self.lister())
            return

        def work():
            try:
                found = self.lister()
            except Exception:  # noqa: BLE001
                found = []
            self.bridge.drives.emit(found)
        threading.Thread(target=work, daemon=True).start()

    def _have_drives(self, found):
        self._listing = False
        self.drives = list(found)
        devices = {d.device for d in self.drives}
        gone = [t for t in self.targets if t not in devices]
        if gone and not self.busy:                    # unplugged: not a target any more
            self.targets = [t for t in self.targets if t in devices]
        if hasattr(self, "_dialog") and self._dialog is not None:
            self._dialog.all = self.drives
            self._dialog.fill(self._dialog.ticked())
        self._sync()

    def drive(self, device: str) -> drives.Drive | None:
        return next((d for d in self.drives if d.device == device), None)

    def nativeEvent(self, event_type, message):
        """WM_DEVICECHANGE (a drive plugged in or out): read the drives again shortly after."""
        if sys.platform == "win32" and event_type == b"windows_generic_MSG":
            try:
                from ctypes import wintypes
                msg = wintypes.MSG.from_address(int(message))
                if msg.message == 0x0219 and not self.busy:
                    self.device_timer.start()
            except (ValueError, OSError):
                pass
        return super().nativeEvent(event_type, message)

    def toggle_system(self):
        on = self.acts["system"].isChecked()
        if on and not self._ask("confirm_system", "Show system drives too?\n\nThey hold Windows (or the running "
                                                  "system): writing one destroys it. Only for when you know exactly "
                                                  "which drive you're writing."):
            self.acts["system"].setChecked(False)
            return
        settings.set("show_system", on)
        if not on:
            self.targets = [t for t in self.targets if not (self.drive(t) and self.drive(t).system)]
        self._sync()

    # ================================================================ step 1: the source
    def choose_file(self, path: str | None = None) -> bool:
        if self.busy:
            return False
        path = path or self._ask("image_file", settings.get("last_folder", os.path.expanduser("~")))
        if not path:
            return False
        try:
            src = source.inspect(path)
        except source.SourceError as e:
            self._say("warning", str(e))
            return False
        settings.set("last_folder", os.path.dirname(path))
        return self._set_source(src)

    def choose_url(self, url: str | None = None) -> bool:
        if self.busy:
            return False
        url = url or self._ask("url")
        if not url:
            return False
        try:
            src = source.probe_url(url.strip())
        except source.SourceError as e:
            self._say("warning", str(e))
            return False
        return self._set_source(src)

    def choose_clone(self, device: str | None = None) -> bool:
        if self.busy:
            return False
        if device is None:
            if not self.drives:
                self.refresh_drives()
            options = drives.shown(self.drives, settings.get_bool("show_system", False))
            device = self._ask("clone_source", options)
        d = self.drive(device) if device else None
        if d is None:
            return False
        self.targets = [t for t in self.targets if t != d.device]
        return self._set_source(source.from_drive(d))

    def _set_source(self, src: source.Source) -> bool:
        self.src = src
        self.state = "choose"
        self.targets = [t for t in self.targets if self.drive(t) is None or
                        drives.usable(self.drive(t), src.size, src.path if src.kind == "drive" else "",
                                      settings.get_bool("show_system", False))]
        self._sync()
        return True

    def clear_source(self):
        if not self.busy:
            self.src = None
            self.state = "choose"
            self._sync()

    # ================================================================ step 2: the drives
    def choose_targets(self, devices: list[str] | None = None) -> bool:
        if self.busy or self.src is None:
            return False
        if devices is None:
            self.refresh_drives()
            devices = self._ask("targets", self)
            if devices is None:
                return False
        show = settings.get_bool("show_system", False)
        src_dev = self.src.path if self.src.kind == "drive" else ""
        ok = []
        for dev in devices:
            d = self.drive(dev)
            if d is not None and drives.usable(d, self.src.size, src_dev, show):
                ok.append(dev)
        self.targets = ok
        self.state = "choose"
        self._sync()
        return bool(ok)

    # ================================================================ step 3: flashing
    def start_flash(self) -> bool:
        if self.busy or self.src is None or not self.targets:
            return False
        chosen = [self.drive(t) for t in self.targets]
        chosen = [d for d in chosen if d is not None]
        if not chosen:
            return False
        lines = "\n".join(f"  {d.name}  ({drives.size_text(d.size)}, {d.where})" for d in chosen)
        extra = []
        if any(d.large for d in chosen):
            extra.append("A drive is bigger than 128 GB: make sure it's the one you mean.")
        if any(d.system for d in chosen):
            extra.append("A SYSTEM DRIVE is chosen: writing it destroys the system on it.")
        if self.src.kind == "file" and self.src.partition_table is False:
            extra.append("The image has no partition table: the drive may not be recognised or start from it.")
        text = (f"Everything on {'these drives' if len(chosen) > 1 else 'this drive'} will be erased:\n\n{lines}\n\n"
                + ("\n".join(extra) + "\n\n" if extra else "") + f"Write {self.src.name} now?")
        if not self._ask("confirm_flash", text):
            return False
        verify = settings.get_bool("verify", True)
        targets = [(d.device, d.name, d.mounts) for d in chosen]
        self.job = job.write_job(self.src, targets, verify)
        self.watcher = job.Watcher(self.job["progress"])
        self.results = []
        self.progress = {}
        try:
            if self.in_process:
                t = threading.Thread(target=job.run_job, args=(self.job["path"],), daemon=True)
                t.start()
                self.proc = _ThreadProc(t)
            else:
                real = any(not os.path.isfile(d.device) for d in chosen) or self.src.kind == "drive"
                self.proc = job.start_helper(self.job["path"], needs_rights=real)
        except OSError as e:
            self._say("warning", str(e))
            self.job = None
            return False
        self.busy = True
        self.state = "flashing"
        self.poll_timer.start()
        self._sync()
        return True

    def _poll(self):
        finished = False
        for line in self.watcher.poll() if self.watcher else []:
            if "progress" in line:
                self.progress = line["progress"]
            elif "result" in line:
                self.results = line["result"]
                finished = True
            elif "cancelled" in line:
                self.results = [{"device": d, "name": n, "ok": False, "error": "Cancelled"}
                                for d, n, _m in self.job["targets"]]
                finished = True
            elif "error" in line:
                self.results = [{"device": d, "name": n, "ok": False, "error": line["error"]}
                                for d, n, _m in self.job["targets"]]
                finished = True
        if not finished and self.proc is not None and self.proc.poll() is not None:
            for line in self.watcher.poll():          # its last words may have landed after the first look
                if "result" in line:
                    self.results = line["result"]
                    finished = True
            if not finished:
                code = self.proc.poll()
                self.results = [{"device": d, "name": n, "ok": False,
                                 "error": f"The flash stopped without finishing (exit code {code})."}
                                for d, n, _m in self.job["targets"]]
                finished = True
        if finished:
            self._finish()
        else:
            self._show_progress()

    def _finish(self):
        self.poll_timer.stop()
        self.busy = False
        self.state = "done"
        if self.job:
            shutil.rmtree(os.path.dirname(self.job["path"]), ignore_errors=True)
        self.job = None
        self.proc = None
        self.refresh_drives()
        self._sync()

    def _show_progress(self):
        p = self.progress
        phase = p.get("phase", "starting")
        done, total = p.get("done", 0), p.get("total")
        frac = min(1.0, done / total) if total else None
        verifying = phase == "verifying"
        self.bar.set(frac, verifying)
        words = {"starting": "STARTING…", "flashing": "FLASHING…", "finishing": "FINISHING…",
                 "verifying": "VERIFYING…"}[phase] if phase in ("starting", "flashing", "finishing", "verifying") else ""
        self.phase.setText(words + (f"  {int(100 * frac)}%" if frac is not None and phase != "starting" else ""))
        bits = []
        if p.get("speed"):
            bits.append(f"{drives.size_text(int(p['speed']))}/s")
        if p.get("eta") is not None:
            bits.append(f"{duration(p['eta'])} left")
        if total is None and done:
            bits.append(f"{drives.size_text(done)} written")
        if p.get("failed"):
            bits.append(f"{len(p['failed'])} drive{'s' if len(p['failed']) > 1 else ''} failed")
        self.rate.setText("  ·  ".join(bits))
        self.b_skip.setVisible(verifying)

    def cancel(self):
        if self.busy and self.job and self._ask("confirm_cancel", "Stop flashing? The drive won't be usable as it is."):
            open(self.job["cancel"], "w").close()

    def skip(self):
        if self.busy and self.job:
            open(self.job["skip"], "w").close()

    def flash_another(self):
        self.src = None
        self.targets = []
        self.state = "choose"
        self._sync()

    def use_same(self):
        self.state = "choose"
        self._sync()

    # ================================================================ the view
    def _sync(self):
        src, show = self.src, settings.get_bool("show_system", False)
        s1, s2, s3 = self.step_source, self.step_target, self.step_flash
        if src is None:
            s1.name.setText("")
            s1.detail.setText("An image file (.img .iso, also inside .zip .gz .xz .bz2), a URL, or a drive to copy")
            s1.warning.setText("")
        else:
            s1.name.setText(src.name)
            kind = {"file": "", "url": "from the web", "drive": "a whole drive"}[src.kind]
            packed = f"packed {src.compression}" if src.compression else ""
            size = (f"{drives.size_text(src.size)}" if src.size is not None else
                    f"{drives.size_text(src.compressed_size)} packed, size known when written")
            s1.detail.setText("  ·  ".join(x for x in (size, packed if src.size is not None else "", kind) if x))
            s1.warning.setText("NO PARTITION TABLE: the drive may not be recognised or start from it"
                               if src.partition_table is False else "")
        for b in (self.b_file, self.b_url, self.b_clone):
            b.setVisible(src is None)
        self.b_source_change.setVisible(src is not None and not self.busy)
        chosen = [self.drive(t) for t in self.targets if self.drive(t) is not None]
        if chosen:
            s2.name.setText(chosen[0].name if len(chosen) == 1 else f"{len(chosen)} DRIVES")
            s2.detail.setText("\n".join(f"{d.name}  ·  {drives.size_text(d.size)}  ·  {d.where}" for d in chosen)
                              if len(chosen) > 1 else f"{drives.size_text(chosen[0].size)}  ·  {chosen[0].where}")
            warns = {p.text.split(":")[0] for d in chosen for p in drives.problems(d, None, "", show)
                     if p.level == "warning"}
            s2.warning.setText("  ·  ".join(sorted(warns)))
        else:
            s2.name.setText("")
            usable = [d for d in drives.shown(self.drives, show)
                      if drives.usable(d, src.size if src else None, src.path if src and src.kind == "drive" else "",
                                       show)]
            s2.detail.setText(f"{len(usable)} drive{'s' if len(usable) != 1 else ''} can take it" if src else
                              "Choose the image first")
            s2.warning.setText("")
        self.b_target.setVisible(not chosen)
        self.b_target.setEnabled(src is not None and not self.busy)
        self.b_target_change.setVisible(bool(chosen) and not self.busy)
        verify = settings.get_bool("verify", True)
        self.verify_note.setText("THEN VERIFIED: every drive read back and compared" if verify else
                                 "VERIFYING IS OFF (Settings)")
        self.b_flash.setEnabled(src is not None and bool(chosen) and not self.busy)
        page = {"choose": 0, "flashing": 1, "done": 2}[self.state]
        self.flash_stack.setCurrentIndex(page)
        if self.state == "flashing":
            self._show_progress()
        if self.state == "done":
            good = [r for r in self.results if r.get("ok") is not False]
            bad = [r for r in self.results if r.get("ok") is False]
            self.outcome.setText("FLASH COMPLETE!" if not bad else "FLASH FAILED" if not good else
                                 f"{len(good)} OF {len(self.results)} DONE")
            rows = []
            for r in self.results:
                if r.get("ok") is False:
                    colour, what = theme.METER_RED, f"FAILED: {r.get('error', '')}"
                elif r.get("verified"):
                    colour, what = theme.LED_ORANGE, "DONE, VERIFIED"
                else:
                    colour, what = theme.LED_ORANGE, "DONE, NOT VERIFIED"
                rows.append(f"<b>{_esc(r.get('name') or r.get('device'))}</b><br>"
                            f"<span style='color:{colour}'>{_esc(what)}</span>")
            self.result_list.setText("<br><br>".join(rows))
        for s, lit in ((s1, src is not None), (s2, bool(chosen)), (s3, self.state != "choose")):
            s.set_icon(lit)
        removable = sum(1 for d in self.drives if d.removable)
        self.status.setText(f"{len(self.drives)} DRIVE{'S' if len(self.drives) != 1 else ''} FOUND  ·  "
                            f"{removable} REMOVABLE" + ("  ·  SYSTEM DRIVES SHOWN" if show else ""))
        for k in ("file", "url", "clone", "target"):
            self.acts[k].setEnabled(not self.busy)
        self.acts["flash"].setEnabled(self.b_flash.isEnabled())

    # ================================================================ drops, updates, questions
    def dragEnterEvent(self, e):
        if e.mimeData().hasUrls() and not self.busy:
            e.acceptProposedAction()

    def dropEvent(self, e):
        for url in e.mimeData().urls():
            if url.isLocalFile():
                self.choose_file(url.toLocalFile())
                return

    def check_updates(self):
        from . import update_ui
        update_ui.check(self, manual=True)

    def _ask(self, kind: str, payload=None):
        if kind in self.answers:
            a = self.answers[kind]
            return a(payload) if callable(a) else a
        if kind == "image_file":
            return QFileDialog.getOpenFileName(self, "Flash from File", payload, IMAGE_FILTER)[0]
        if kind == "url":
            text, ok = QInputDialog.getText(self, "Flash from URL", "The image's address (https://…):")
            return text if ok else None
        if kind == "clone_source":
            if not payload:
                self._say("info", "No drive to copy was found.")
                return None
            names = [f"{d.name}  ({drives.size_text(d.size)}, {d.where})" for d in payload]
            name, ok = QInputDialog.getItem(self, "Clone Drive", "The drive to copy:", names, 0, False)
            return payload[names.index(name)].device if ok else None
        if kind == "targets":
            need = self.src.size if self.src else None
            src_dev = self.src.path if self.src and self.src.kind == "drive" else ""
            self._dialog = TargetDialog(self, self.drives, need, self.targets, src_dev)
            try:
                return self._dialog.ticked() if self._dialog.exec() else None
            finally:
                self.acts["system"].setChecked(settings.get_bool("show_system", False))
                self._dialog = None
        if kind in ("confirm_flash", "confirm_system", "confirm_cancel"):
            box = QMessageBox(QMessageBox.Icon.Warning, "PR7-FL", payload, parent=self)
            yes = box.addButton({"confirm_flash": "FLASH", "confirm_system": "SHOW THEM",
                                 "confirm_cancel": "STOP"}[kind], QMessageBox.ButtonRole.AcceptRole)
            box.addButton(QMessageBox.StandardButton.Cancel).setText("CANCEL")
            box.exec()
            return box.clickedButton() is yes
        return None

    def _say(self, kind: str, text: str):
        self.said.append((kind, text))
        if "say" in self.answers:
            self.answers["say"](kind, text)
            return
        icon = QMessageBox.Icon.Warning if kind in ("error", "warning") else QMessageBox.Icon.Information
        QMessageBox(icon, "PR7-FL", text, parent=self).exec()

    def closeEvent(self, e):
        if self.busy and not self._ask("confirm_cancel", "A flash is running. Stop it and close? The drive won't be "
                                                         "usable as it is."):
            e.ignore()
            return
        if self.busy and self.job:
            open(self.job["cancel"], "w").close()
        self.poll_timer.stop()
        self.list_timer.stop()
        super().closeEvent(e)


class _ThreadProc:
    def __init__(self, thread):
        self.thread = thread

    def poll(self):
        return None if self.thread.is_alive() else 0


def _esc(text: str) -> str:
    return (text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
