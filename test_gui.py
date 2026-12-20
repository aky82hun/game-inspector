"""A GUI frissítésének tesztje láthatatlan ablakban (PySide6 nélkül kimarad)."""
import builtins
import io
import json
import os
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

import discovery
import game_inspector as gi
import indicator

try:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication
except ImportError:                                  # a parancssori mód PySide6 nélkül is megy
    QApplication = None


@unittest.skipIf(QApplication is None, "nincs PySide6")
class TickTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = root = Path(tmp.name)
        for name, value in (("HEROIC", root / "heroic"), ("STEAM", root / "steam"),
                            ("STATE_DIR", root / "state"),
                            ("launcher_running", lambda _launcher: True)):   # ne írjon be semmit
            patch = mock.patch.object(indicator, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        (root / "heroic/GamesConfig").mkdir(parents=True)
        (root / "heroic/config.json").write_text(json.dumps({"defaultSettings": {}}))
        (root / "heroic/GamesConfig/g.json").write_text(json.dumps({"g": {}}))
        self.target = {"launcher": "heroic", "id": "g"}
        indicator.request(self.target, "Teszt", True)       # függő kérés a listában

    def wait(self, app, condition, timeout=10):
        deadline = time.monotonic() + timeout
        while not condition() and time.monotonic() < deadline:
            app.processEvents()
            time.sleep(0.01)
        self.assertTrue(condition(), "időtúllépés")

    def test_tick_reads_nothing_on_gui_thread(self):
        """H3: a 3 másodperces frissítés GUI-szálon futó része nem olvas a /proc-ból és a
        launcher-configból; a lekérdezés háttérszálon fut, az eredmény signallal jön."""
        main, watched = threading.main_thread(), ("/proc", str(self.root))
        gui_reads, background = [], []

        def record(path):
            path = str(path)
            if path.startswith(watched):
                (gui_reads if threading.current_thread() is main else background).append(path)

        def wrap(function):
            def wrapper(path=".", *args, **kwargs):
                if recording:
                    record(path)
                return function(path, *args, **kwargs)
            return wrapper

        recording, result = False, {}
        real_find = discovery.find_games

        def body(window, app):
            nonlocal recording

            def idle():                               # a régi kódban nincs ilyen attribútum
                return not getattr(window, "polling", False) and not getattr(window, "poll_again", False)

            window.report = types.SimpleNamespace(game=types.SimpleNamespace(pid=os.getpid()))
            window.running_bar.set_target(self.target, "Teszt", {})
            self.wait(app, idle)
            recording = True
            window.tick()
            self.wait(app, idle)
            recording = False
            result["box"] = window.running_bar.boxes[indicator.VAR]
            result["live"] = window.live.text()
            result["flagged"] = window.flagged.count()

        def run(_app=None):
            app = QApplication.instance()
            window = next(w for w in app.topLevelWidgets() if hasattr(w, "running_bar"))
            try:
                body(window, app)
            finally:
                window.close()
            return 0

        with mock.patch.object(builtins, "open", wrap(builtins.open)), \
             mock.patch.object(io, "open", wrap(io.open)), \
             mock.patch.object(os, "scandir", wrap(os.scandir)), \
             mock.patch.object(os, "listdir", wrap(os.listdir)), \
             mock.patch.object(discovery, "find_games", lambda: (real_find(), [])[1]), \
             mock.patch.object(QApplication, "exec", run):
            gi.run_gui()

        self.assertEqual(gui_reads, [])
        self.assertTrue(any(p.startswith("/proc") for p in background))
        self.assertTrue(result["box"].isEnabled() and result["box"].isChecked())
        self.assertIn("RAM", result["live"])
        self.assertEqual(result["flagged"], 1)


if __name__ == "__main__":
    unittest.main()
