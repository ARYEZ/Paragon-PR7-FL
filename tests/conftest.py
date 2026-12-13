import os
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["PARAGON_FAMILY_FILE"] = os.path.join(tempfile.mkdtemp(prefix="family-"), "finish")  # never the real choice
os.environ["PR7FL_DATA"] = tempfile.mkdtemp(prefix="pr7fl-data-")      # never the real data folder


@pytest.fixture(scope="session")
def qapp(tmp_path_factory):
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication
    QSettings.setDefaultFormat(QSettings.Format.IniFormat)           # never the real settings
    QSettings.setPath(QSettings.Format.IniFormat, QSettings.Scope.UserScope, str(tmp_path_factory.mktemp("settings")))
    app = QApplication.instance() or QApplication([])
    from pr7fl import theme
    theme.load_fonts()
    yield app
    app.clipboard().clear()



@pytest.fixture
def window(qapp):
    """The real window with no drives (the shared finish test switches it)."""
    from pr7fl.main_window import MainWindow
    w = MainWindow(lister=lambda: [], in_process=True, sync=True)
    w.answers["say"] = lambda k, t: None
    yield w
    w.close()
