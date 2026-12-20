"""Teljesítményadatok mintavétele (/proc, /sys) és grafikonja."""

import csv
import os
import re
import threading
import time
from collections import deque, namedtuple
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:                                   # a PySide6 csak a GUI-hoz kell
    from PySide6.QtWidgets import QWidget

DRM = Path("/sys/class/drm")
HWMON = Path("/sys/class/hwmon")
KEEP = 7200                      # legfeljebb 2 óra, másodpercenként

# (kulcs, felirat) csoportonként: (cím, mértékegység, rögzített maximum, sorok)
CHARTS = [
    ("Terhelés", "%", 100, [("gpu", "GPU"), ("cpu", "CPU (a játéké)")]),
    ("Videomemória", "GiB", None, [("vram_total", "Összes használt"), ("vram", "A játéké")]),
    ("Hőmérséklet", "°C", None, [("t_edge", "GPU"), ("t_junction", "GPU hotspot"),
                                 ("t_mem", "GPU memória"), ("t_cpu", "CPU")]),
    ("GPU fogyasztás", "W", None, [("power", "Fogyasztás")]),
    ("Memória", "GiB", None, [("ram", "A játéké")]),
]
COLORS = ["#3b82c4", "#e07b1a", "#2e9e6b", "#b05cc4"]


def number(path: str | Path) -> int | None:
    try:
        return int(Path(path).read_text())
    except (OSError, ValueError):
        return None


def card_devices(drm: Path = DRM) -> list[Path]:
    """A kártyák eszközmappái (card0, card1, … card10), a csatlakozók (card1-DP-1) nélkül."""
    cards = [p for p in drm.glob("card*") if re.fullmatch(r"card\d+", p.name)]
    return [p / "device" for p in sorted(cards, key=lambda p: int(p.name[4:]))]


def gpu_device() -> Path | None:
    """A legtöbb VRAM-mal rendelkező AMD kártya (az integráltat így kihagyja)."""
    cards = [(number(p / "mem_info_vram_total") or 0, p) for p in card_devices()
             if (p / "gpu_busy_percent").exists()]
    return max(cards)[1] if cards else None


def temperatures(folder: Path) -> dict[str, float]:
    out = {}
    for path in folder.glob("temp*_input"):
        value = number(path)
        if value is not None:
            try:
                label = path.with_name(path.name.replace("_input", "_label")).read_text().strip()
            except OSError:
                label = path.name
            out[label.lower()] = value / 1000
    return out


def cpu_temperature() -> float | None:
    for folder in HWMON.glob("hwmon*"):
        try:
            name = (folder / "name").read_text().strip()
        except OSError:
            continue
        if name in ("k10temp", "zenpower", "coretemp"):
            temps = temperatures(folder)
            for label in ("tctl", "tdie", "package id 0"):
                if label in temps:
                    return temps[label]
            return max(temps.values(), default=None)
    return None


class Sampler:
    """Egy folyamat mintavételezője; a CPU-hoz az előző mintát is megjegyzi."""

    def __init__(self, pid, vram):
        self.pid, self.vram = pid, vram
        self.device, self.last = gpu_device(), None

    def sample(self) -> dict[str, float] | None:
        """Egy minta, vagy None, ha a folyamat már nem fut."""
        try:
            stat = Path(f"/proc/{self.pid}/stat").read_text().rsplit(")", 1)[1].split()
            status = Path(f"/proc/{self.pid}/status").read_text()
        except (OSError, IndexError):
            return None
        if stat[0] in "ZX":
            return None
        now, ticks = time.monotonic(), int(stat[11]) + int(stat[12])
        out: dict[str, float | None] = {"time": time.time()}
        if self.last and now > self.last[0]:
            seconds = (ticks - self.last[1]) / os.sysconf("SC_CLK_TCK")
            out["cpu"] = 100 * seconds / (now - self.last[0]) / (os.cpu_count() or 1)
        self.last = now, ticks
        rss = re.search(r"VmRSS:\s*(\d+)", status)
        if rss:
            out["ram"] = int(rss.group(1)) / 2**20
        out["vram"] = (self.vram(self.pid) or 0) / 2**30 or None
        out["t_cpu"] = cpu_temperature()
        if self.device:
            out["gpu"] = number(self.device / "gpu_busy_percent")
            used = number(self.device / "mem_info_vram_used")
            out["vram_total"] = used / 2**30 if used is not None else None
            for folder in self.device.glob("hwmon/hwmon*"):
                temps = temperatures(folder)
                for label in ("edge", "junction", "mem"):
                    out["t_" + label] = temps.get(label)
                power = number(folder / "power1_average")
                power = number(folder / "power1_input") if power is None else power
                out["power"] = power / 1e6 if power is not None else None
        return {k: v for k, v in out.items() if v is not None}


def write_csv(path: str, samples: Iterable[dict[str, float]]) -> None:
    keys = [key for chart in CHARTS for key, _ in chart[3]]
    with open(path, "w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["ido"] + keys)
        for s in samples:
            writer.writerow([time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(s["time"]))]
                            + [f"{s[k]:.2f}" if k in s else "" for k in keys])


def nice_max(value: float) -> float:
    """Kerek tengelymaximum: 1, 2, 4, 5, 8, 10 × tízhatvány."""
    if value <= 0:
        return 1
    power: float = 1
    while power * 10 < value:
        power *= 10
    while power > value:
        power /= 10
    return next(step * power for step in (1, 2, 4, 5, 8, 10) if step * power >= value)


# Egy rajzolás közös adatai: látható minták, az utolsó időpont, az egérrel kijelölt minta,
# a szöveg színe és a sormagasság.
View = namedtuple("View", "visible end picked text line")


def make_widget(vram: Callable[[int], int], interval: float = 1.0) -> "QWidget":
    """A Teljesítmény fül (a PySide6 csak a GUI-hoz kell, ezért itt töltődik be)."""
    from PySide6.QtCore import QPointF, QRectF, Qt, Signal
    from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF
    from PySide6.QtWidgets import (QComboBox, QFileDialog, QHBoxLayout, QLabel, QMessageBox,
                                   QPushButton, QVBoxLayout, QWidget)

    class Plot(QWidget):
        LEFT, RIGHT = 48, 10

        def __init__(self):
            super().__init__()
            self.samples, self.window, self.hover = deque(maxlen=KEEP), 300, None
            self.setMouseTracking(True)
            self.setMinimumSize(420, 480)

        def mouseMoveEvent(self, event):
            self.hover = event.position().x()
            self.update()

        def leaveEvent(self, _event):
            self.hover = None
            self.update()

        def paintEvent(self, _event):
            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            text = self.palette().text().color()
            if not self.samples:
                painter.setPen(text)
                painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter,
                                 "Még nincs adat. Válassz egy futó játékot.")
                return
            end = self.samples[-1]["time"]
            visible = [s for s in self.samples if s["time"] >= end - self.window]
            charts = [c for c in CHARTS if any(k in s for s in visible for k, _ in c[3])]
            line = painter.fontMetrics().height()
            height = (self.height() - line - 4) / max(1, len(charts))
            width = self.width() - self.LEFT - self.RIGHT
            picked = None
            if self.hover is not None and self.LEFT <= self.hover <= self.LEFT + width:
                moment = end - self.window * (1 - (self.hover - self.LEFT) / width)
                if moment >= visible[0]["time"] - 1:
                    picked = min(visible, key=lambda s: abs(s["time"] - moment))
            for index, chart in enumerate(charts):
                area = QRectF(self.LEFT, index * height + line + 8, width, height - line - 18)
                self.draw(painter, area, chart, View(visible, end, picked, text, line))
            painter.setPen(text)
            y = self.height() - line
            left = f"-{self.window // 60} perc"
            painter.drawText(QRectF(self.LEFT, y, width, line), Qt.AlignmentFlag.AlignLeft, left)
            label = time.strftime("%H:%M:%S", time.localtime((picked or visible[-1])["time"]))
            painter.drawText(QRectF(self.LEFT, y, width, line), Qt.AlignmentFlag.AlignRight, label)

        def draw(self, painter, area, chart, view):
            visible, end, picked, text, line = view
            title, unit, top, series = chart
            values = [s[k] for s in visible for k, _ in series if k in s]
            top = top or nice_max(max(values))
            grid = QColor(text)
            grid.setAlpha(45)
            for part in (0, 0.5, 1):
                y = area.bottom() - part * area.height()
                painter.setPen(QPen(grid, 1))
                painter.drawLine(QPointF(area.left(), y), QPointF(area.right(), y))
                painter.setPen(text)
                painter.drawText(QRectF(0, y - line / 2, self.LEFT - 6, line),
                                 Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                                 f"{top * part:g}")
            x, y = area.left(), area.top() - 8
            painter.drawText(QPointF(x, y), f"{title} ({unit})")
            x += painter.fontMetrics().horizontalAdvance(f"{title} ({unit})") + 18

            def point(sample, key):
                return QPointF(area.right() - (end - sample["time"]) / self.window * area.width(),
                               area.bottom() - min(sample[key], top) / top * area.height())

            for number_, (key, label) in enumerate(series):
                data = [s for s in visible if key in s]
                if not data:
                    continue
                color = QColor(COLORS[number_])
                painter.setPen(QPen(color, 1.6))
                painter.drawPolyline(QPolygonF([point(s, key) for s in data]))
                numbers = [s[key] for s in data]
                current = (picked or data[-1]).get(key)
                digits = 1 if unit == "GiB" else 0
                shown = "-" if current is None else f"{current:.{digits}f}"
                legend = (f"{label}: {shown}  (átl. {sum(numbers) / len(numbers):.{digits}f}, "
                          f"max. {max(numbers):.{digits}f})")
                painter.fillRect(QRectF(x, y - line / 2 + 1, 8, 8), color)
                painter.setPen(text)
                painter.drawText(QPointF(x + 12, y), legend)
                x += painter.fontMetrics().horizontalAdvance(legend) + 30
            if picked:
                px = area.right() - (end - picked["time"]) / self.window * area.width()
                painter.setPen(QPen(grid, 1))
                painter.drawLine(QPointF(px, area.top()), QPointF(px, area.bottom()))

    class Performance(QWidget):
        sampled = Signal(int, object)            # mérés sorszáma, minta vagy None

        def __init__(self):
            super().__init__()
            self.pid, self.number, self.stop_event, self.thread = None, 0, None, None
            self.sampled.connect(self.on_sample)
            self.plot, self.note = Plot(), QLabel()
            self.choice = QComboBox()
            for minutes in (1, 5, 15, 60, 120):
                self.choice.addItem(f"Utolsó {minutes} perc", minutes * 60)
            self.choice.setCurrentIndex(1)
            self.choice.currentIndexChanged.connect(self.on_window)
            save = QPushButton("CSV mentése…")
            save.clicked.connect(self.save)
            bar = QHBoxLayout()
            bar.addWidget(self.choice)
            bar.addWidget(self.note, 1)
            bar.addWidget(save)
            box = QVBoxLayout(self)
            box.addLayout(bar)
            box.addWidget(self.plot, 1)

        def on_window(self):
            self.plot.window = self.choice.currentData()
            self.plot.update()

        def follow(self, pid, name):
            """Átáll erre a folyamatra; ha már ezt méri, folytatja."""
            if pid == self.pid:
                return
            self.stop()
            self.pid, self.number = pid, self.number + 1
            self.plot.samples.clear()
            self.plot.update()
            self.note.setText(f"Mérés: {name}")
            self.stop_event = threading.Event()
            self.thread = threading.Thread(
                target=self.work, args=(self.number, Sampler(pid, vram), self.stop_event), daemon=True)
            self.thread.start()

        def work(self, number_, sampler, stop):
            while not stop.is_set():
                try:
                    sample = sampler.sample()
                except (OSError, ValueError):
                    sample = None
                self.sampled.emit(number_, sample)
                if sample is None:
                    return
                stop.wait(interval)

        def on_sample(self, number_, sample):
            if number_ != self.number:
                return
            if sample is None:
                self.note.setText("A játék kilépett, a mérés leállt. A grafikon megmaradt.")
                return
            self.plot.samples.append(sample)
            if self.isVisible():
                self.plot.update()

        def stop(self):
            if self.stop_event:
                self.stop_event.set()
                self.thread.join(timeout=2)

        def save(self):
            if not self.plot.samples:
                return
            path, _ = QFileDialog.getSaveFileName(
                self, "Mérés mentése", str(Path.home() / "teljesitmeny.csv"), "CSV (*.csv)")
            if path:
                try:
                    write_csv(path, list(self.plot.samples))
                except OSError as exc:
                    QMessageBox.warning(self, "Mentési hiba", str(exc))

    return Performance()
