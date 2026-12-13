"""The window offscreen: choose an image, two "drives" (files), flash in-process, the results; clone, URL, refusals,
cancel, system drives, the hand-over of an image to the running window."""
import os
import time

import pytest

from pr7fl import drives, settings, source
from pr7fl.main_window import MainWindow, TargetDialog

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

MB = 1024 * 1024


def make_image(path, n=6 * MB + 777, mbr=True):
    data = bytearray(os.urandom(n))
    data[510:512] = b"\x55\xaa" if mbr else b"\0\0"
    path.write_bytes(bytes(data))
    return bytes(data)


def fake_drive(tmp_path, name, size=16 * MB, **kw):
    p = tmp_path / name
    p.write_bytes(b"\0" * size)
    return drives.Drive(str(p), name.upper(), size, kw.pop("bus", "USB"), kw.pop("removable", True), **kw)


@pytest.fixture
def setup(qapp, tmp_path):
    settings.set("verify", True)
    settings.set("show_system", False)
    found = [fake_drive(tmp_path, "stick"), fake_drive(tmp_path, "card", bus="SD"),
             fake_drive(tmp_path, "tiny", 2 * MB), fake_drive(tmp_path, "ssd", 64 * MB, bus="NVMe", removable=False,
                                                              system=True)]
    w = MainWindow(lister=lambda: list(found), in_process=True, sync=True)
    w.answers.update({"say": lambda k, t: None, "confirm_flash": True, "confirm_cancel": True})
    w.resize(1080, 680)
    w.show()
    w.refresh_drives()
    yield w, found, tmp_path
    w.busy = False
    w.close()


def wait(w, qapp, seconds=60):
    end = time.monotonic() + seconds
    while w.busy and time.monotonic() < end:
        qapp.processEvents()
        time.sleep(0.01)
    assert not w.busy


def test_flash_two_drives(setup, qapp):
    w, found, tmp = setup
    data = make_image(tmp / "os.img")
    assert not w.b_flash.isEnabled() and not w.b_target.isEnabled()
    assert w.choose_file(str(tmp / "os.img"))
    assert w.step_source.name.text() == "os.img" and "6.3 MB" in w.step_source.detail.text()
    assert w.b_target.isEnabled() and not w.b_flash.isEnabled()
    assert "2 drives can take it" in w.step_target.detail.text()      # not the tiny one, nor the system drive
    asked = []
    w.answers["confirm_flash"] = lambda text: asked.append(text) or True
    assert w.choose_targets([found[0].device, found[1].device, found[2].device, found[3].device])
    assert w.targets == [found[0].device, found[1].device]           # too small / system drive refused
    assert w.step_target.name.text() == "2 DRIVES" and w.b_flash.isEnabled()
    assert w.start_flash()
    assert "STICK" in asked[0] and "CARD" in asked[0] and "erased" in asked[0]
    assert w.flash_stack.currentIndex() == 1
    wait(w, qapp)
    assert w.state == "done" and w.flash_stack.currentIndex() == 2
    assert [(r["ok"], r["verified"]) for r in w.results] == [(True, True), (True, True)]
    assert w.outcome.text() == "FLASH COMPLETE!" and "DONE, VERIFIED" in w.result_list.text()
    for d in found[:2]:
        assert open(d.device, "rb").read(len(data)) == data
    w.use_same()
    assert w.src is not None and w.state == "choose" and w.targets
    w.flash_another()
    assert w.src is None and not w.targets


def test_progress_is_shown(setup, qapp):
    w, found, tmp = setup
    make_image(tmp / "os.img")
    w.choose_file(str(tmp / "os.img"))
    w.choose_targets([found[0].device])
    w.start_flash()
    w.progress = {"phase": "flashing", "done": 3 * MB, "total": 6 * MB, "speed": 12_000_000, "eta": 75, "failed": []}
    w._show_progress()
    assert w.phase.text() == "FLASHING…  50%" and w.bar.value == 0.5 and not w.bar.verifying
    assert w.rate.text() == "12.0 MB/s  ·  1m 15s left" and not w.b_skip.isVisibleTo(w)
    w.progress = {"phase": "verifying", "done": 6 * MB, "total": 6 * MB, "speed": 0, "eta": None, "failed": ["x"]}
    w._show_progress()
    assert w.phase.text() == "VERIFYING…  100%" and w.bar.verifying and w.b_skip.isVisibleTo(w)
    assert "1 drive failed" in w.rate.text()
    wait(w, qapp)


def test_no_verify_and_a_missing_partition_table(setup, qapp):
    w, found, tmp = setup
    settings.set("verify", False)
    w._sync()
    assert w.verify_note.text() == "VERIFYING IS OFF (Settings)"
    make_image(tmp / "data.iso", mbr=False)
    w.choose_file(str(tmp / "data.iso"))
    assert "NO PARTITION TABLE" in w.step_source.warning.text()
    asked = []
    w.answers["confirm_flash"] = lambda text: asked.append(text) or True
    w.choose_targets([found[0].device])
    w.start_flash()
    assert "no partition table" in asked[0]
    wait(w, qapp)
    assert w.results[0]["ok"] is None and "DONE, NOT VERIFIED" in w.result_list.text()


def test_declining_and_failing(setup, qapp):
    w, found, tmp = setup
    make_image(tmp / "os.img")
    w.choose_file(str(tmp / "os.img"))
    w.choose_targets([found[0].device])
    w.answers["confirm_flash"] = False
    assert not w.start_flash() and not w.busy
    w.answers["confirm_flash"] = True
    os.remove(found[0].device)                    # unplugged between choosing and flashing
    w.start_flash()
    wait(w, qapp)
    assert w.outcome.text() == "FLASH FAILED" and "can't be opened" in w.results[0]["error"]
    assert w.state == "done"


def test_cancel(setup, qapp, monkeypatch):
    w, found, tmp = setup
    make_image(tmp / "os.img", n=40 * MB)
    big = fake_drive(tmp, "big", 64 * MB)
    w.lister = lambda: found + [big]
    w.refresh_drives()
    from pr7fl import flash
    monkeypatch.setattr(flash, "CHUNK", 256 * 1024)
    w.choose_file(str(tmp / "os.img"))
    w.choose_targets([big.device])
    w.start_flash()
    w.cancel()
    wait(w, qapp)
    assert w.results[0]["ok"] is False and w.results[0]["error"] == "Cancelled"


def test_clone_a_drive(setup, qapp):
    w, found, tmp = setup
    data = make_image(tmp / "x.img", n=4 * MB)
    with open(found[1].device, "r+b") as f:       # the card holds something
        f.write(data)
    w.answers["clone_source"] = lambda options: found[1].device
    assert w.choose_clone()
    assert w.src.kind == "drive" and w.step_source.name.text() == "CARD"
    w.choose_targets([found[0].device, found[1].device])
    assert w.targets == [found[0].device]          # not onto itself
    w.start_flash()
    wait(w, qapp)
    assert w.results[0]["ok"] is True
    assert open(found[0].device, "rb").read() == open(found[1].device, "rb").read()


def test_url(setup, qapp, monkeypatch):
    import io
    w, found, tmp = setup
    data = make_image(tmp / "dl.img")

    class Resp(io.BytesIO):
        headers = {"Content-Length": str(len(data))}
    monkeypatch.setattr(source, "open_url", lambda url: Resp(data))
    w.answers["url"] = "https://example.com/dl.img"
    assert w.choose_url()
    assert w.src.kind == "url" and "from the web" in w.step_source.detail.text()
    w.choose_targets([found[0].device])
    w.start_flash()
    wait(w, qapp)
    assert w.results[0]["ok"] is True and open(found[0].device, "rb").read(len(data)) == data
    w.answers["url"] = "not a url"
    said = []
    w.answers["say"] = lambda k, t: said.append(t)
    assert not w.choose_url() and "web address" in said[0]


def test_system_drives(setup, qapp):
    w, found, tmp = setup
    make_image(tmp / "os.img")
    w.choose_file(str(tmp / "os.img"))
    w.answers["confirm_system"] = False
    w.acts["system"].setChecked(True)
    w.toggle_system()
    assert not settings.get_bool("show_system") and not w.acts["system"].isChecked()
    w.answers["confirm_system"] = True
    w.acts["system"].setChecked(True)
    w.toggle_system()
    assert settings.get_bool("show_system") and "SYSTEM DRIVES SHOWN" in w.status.text()
    asked = []
    w.answers["confirm_flash"] = lambda text: asked.append(text) or False
    assert w.choose_targets([found[3].device])
    assert "SYSTEM DRIVE" in w.step_target.warning.text()
    w.start_flash()
    assert "SYSTEM DRIVE is chosen" in asked[0]
    w.acts["system"].setChecked(False)
    w.toggle_system()
    assert not w.targets                           # hidden again: no longer a target


def test_the_target_dialog(setup, qapp):
    w, found, tmp = setup
    d = TargetDialog(w, found, 4 * MB, [found[1].device], "")
    names = [d.tree.topLevelItem(i).text(0) for i in range(d.tree.topLevelItemCount())]
    assert names == ["STICK", "CARD", "TINY"]                 # the system drive hidden
    tiny = d.tree.topLevelItem(2)
    assert "TOO SMALL" in tiny.text(3) and not tiny.flags() & tiny.flags().ItemIsEnabled
    assert d.ticked() == [found[1].device] and d.ok.text() == "SELECT 1"
    d.system.setChecked(True)
    assert d.tree.topLevelItemCount() == 4 and "SYSTEM DRIVE" in d.tree.topLevelItem(3).text(3)
    settings.set("show_system", False)


def test_drop_and_an_unplugged_target(setup, qapp):
    w, found, tmp = setup
    make_image(tmp / "os.img")
    w.choose_file(str(tmp / "os.img"))
    w.choose_targets([found[0].device])
    w.lister = lambda: found[1:]
    w.refresh_drives()
    assert w.targets == [] and w.b_target.isVisibleTo(w)
    said = []
    w.answers["say"] = lambda k, t: said.append(t)
    assert not w.choose_file(str(tmp / "missing.img")) and "can't be read" in said[0]


def test_hand_over_shows_the_image(setup, qapp):
    """A second start with an image file hands it to this window (Open with ... while PR7-FL is open)."""
    from pr7fl import app
    w, found, tmp = setup
    make_image(tmp / "os.img")
    import subprocess
    import sys
    server = app.listen(w)
    assert server is not None
    # The second start is its own process, as when Explorer starts PR7-FL again (PR7-R's lesson): in one thread the
    # window can't read while hand_over waits, and on Windows a named pipe needs both ends running.
    code = ("import sys; sys.path.insert(0, sys.argv[1]); from PySide6.QtCore import QCoreApplication; "
            "a = QCoreApplication([]); from pr7fl import app; sys.exit(0 if app.hand_over(sys.argv[2]) else 1)")
    proc = subprocess.Popen([sys.executable, "-c", code, ROOT, str(tmp / "os.img")])
    end = time.monotonic() + 20
    while (w.src is None or proc.poll() is None) and time.monotonic() < end:
        qapp.processEvents()
        time.sleep(0.01)
    assert proc.wait(5) == 0
    assert w.src is not None and w.src.name == "os.img"
    server.close()


def test_selftest_flashes_two_drives(tmp_path):
    """The --selftest CI runs on the installed exe: the window, an image, two file drives, written and verified."""
    import json
    import subprocess
    import sys
    out = tmp_path / "self.json"
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    r = subprocess.run([sys.executable, "-m", "pr7fl", "--selftest", str(out)], cwd=ROOT, env=env, timeout=240)
    got = json.loads(out.read_text(encoding="utf-8"))
    assert r.returncode == 0, got
    assert got["results"] == [True, True] and got["written_back"] and got["state"] == "done"
