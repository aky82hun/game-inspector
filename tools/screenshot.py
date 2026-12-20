#!/usr/bin/env python3
"""Képernyőképek a README-hez (fejlesztői eszköz, nem része a programnak).

    tools/screenshot.py docs/kep --samples 60 --filter Steam --row "Witchfire"

Elkészíti a futó játék négy lapját (<előtag>_0.png … _3.png) és a telepített játékok
listáját (<előtag>_lib.png). Ha nem fut játék, a teljesítménygrafikon saját magát méri.
Képernyő nélkül is fut: QT_QPA_PLATFORM=offscreen.
"""

import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PySide6.QtCore import QTimer  # noqa: E402  (a programmappa az útvonalon legyen előbb)
from PySide6.QtWidgets import QApplication  # noqa: E402

import discovery  # noqa: E402
from gui import Window  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("prefix", help="a képfájlok előtagja, pl. docs/kep")
    parser.add_argument("--samples", type=int, default=8,
                        help="ennyi teljesítménymintát vár meg (60 felett az 1 perces nézet)")
    parser.add_argument("--filter", default="", help="szűrő a telepített játékok listájára")
    parser.add_argument("--row", default="", help="ezt a játékot jelöli ki a listában")
    args = parser.parse_args()

    app = QApplication(sys.argv[:1])
    app.setApplicationName("Game Inspector")
    window = Window()
    window.show()
    window.scan()
    if not discovery.find_games():
        window.perf.follow(os.getpid(), "önteszt")

    def shoot():
        if window.installed is None or len(window.perf.plot.samples) < args.samples:
            return
        timer.stop()
        if args.samples >= 60:                     # egy percnyi adat: 1 perces nézet
            window.perf.choice.setCurrentIndex(0)
        for index in range(window.tabs.count()):
            window.tabs.setCurrentIndex(index)
            app.processEvents()
            window.grab().save(f"{args.prefix}_{index}.png")
        window.pages.setCurrentIndex(1)
        window.lib_search.setText(args.filter)
        rows = [r for r in range(window.lib_proxy.rowCount())
                if window.lib_proxy.index(r, 0).data() == args.row]
        window.lib_table.selectRow(rows[0] if rows else 0)
        app.processEvents()
        window.grab().save(f"{args.prefix}_lib.png")
        window.close()

    timer = QTimer(interval=200)
    timer.timeout.connect(shoot)
    timer.start()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
