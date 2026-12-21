"""A grafikus felület (PySide6). Csak a GUI indításakor töltődik be."""

import html
import os
import re
import sys
import threading
from pathlib import Path

from PySide6.QtCore import QSettings, QSortFilterProxyModel, Qt, QTimer, Signal
from PySide6.QtGui import QIcon, QStandardItem, QStandardItemModel
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QFileDialog, QGroupBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMainWindow, QMessageBox, QPushButton, QSplitter,
    QTableView, QTabWidget, QTextBrowser, QVBoxLayout, QWidget)


import indicator
import perf
import restart
from analysis import SYSTEM, analyze, optiscaler_version, report_text
import discovery
from installed import INSTALLED_COLUMNS, scan_installed
from paths import CONFIG_DIR
from system import live_stats, process_vram


LAUNCHER_NAMES = {"heroic": "Heroic", "steam": "Steam"}
SWITCH_VARS = (indicator.OPTISCALER, indicator.VAR)


def switch_status(entry: indicator.StateEntry, error: str | None = None) -> str:
    """Egy kapcsoló állapota szövegesen (a launcher beállítását olvassa)."""
    if error:
        return error
    try:
        done = indicator.is_enabled(entry, entry["var"]) == entry["wanted"]
    except (indicator.IndicatorError, OSError, UnicodeError) as exc:
        return str(exc)
    name = LAUNCHER_NAMES[entry["launcher"]]
    if done:
        return f"beállítva ({name}), a következő indítástól érvényes."
    return (f"függőben: lépj ki teljesen a {name} programból (a tálcáról is), "
            "és hagyd nyitva ezt az ablakot, akkor íródik be.")


def settings() -> QSettings:
    """Az ablak méretének helye: ~/.config/game-inspector/gui.ini."""
    return QSettings(str(CONFIG_DIR / "gui.ini"), QSettings.Format.IniFormat)


def fit_columns(table: QTableView, cap: int = 420, last: bool = False) -> int:
    """Az oszlopokat a tartalmukhoz igazítja (legfeljebb cap pixelre); a teljes kívánt
    szélességet adja vissza. Az utolsó oszlop kitölti a maradékot; last=True esetén az is
    beleszámít a kívánt szélességbe."""
    header = table.horizontalHeader()
    table.resizeColumnsToContents()
    need = 0
    for column in range(header.count()):
        width = min(header.sectionSize(column), cap)
        if column < header.count() - 1:
            header.resizeSection(column, width)
            need += width
        elif last:
            need += max(table.sizeHintForColumn(column), header.sectionSizeHint(column))
    return need + 2 * table.frameWidth() + table.verticalScrollBar().sizeHint().width()


def poll(restarting: bool, targets: list[indicator.Target], pid: int | None) -> dict[str, object]:
    """A GUI rendszeres frissítéséhez szükséges összes fájl- és /proc-olvasás egy helyen,
    hogy háttérszálon fusson. targets: a kapcsolósávok játékai, pid: az elemzett játék."""
    error, state, status = "", {}, {}
    wanted: dict[str, bool | str] = {}
    try:
        # Újraindítás közben a háttérszál írja be; a kettő a zár miatt nem futna egyszerre,
        # de így a beírás az újraindítás menetében marad.
        errors = {} if restarting else indicator.apply_pending()
        state = indicator.load_state()
    except (indicator.IndicatorError, OSError) as exc:
        error = str(exc)
    else:
        status = {key: switch_status(entry, errors.get(key)) for key, entry in state.items()}
        for target in targets:
            for var in SWITCH_VARS:
                try:
                    value: bool | str = indicator.wanted(target, var)
                except (indicator.IndicatorError, OSError, UnicodeError) as exc:
                    value = str(exc)
                wanted[indicator.key_of(target, var)] = value
    return {"error": error, "state": state, "status": status, "wanted": wanted,
            "optiscaler": optiscaler_version(), "games": discovery.find_games(),
            "pid": pid, "live": live_stats(pid) if pid else []}


class ModuleFilter(QSortFilterProxyModel):
    text, hide_system = "", True

    def update(self, text=None, hide_system=None):
        self.beginResetModel()
        if text is not None:
            self.text = text.lower()
        if hide_system is not None:
            self.hide_system = hide_system
        self.endResetModel()

    def filterAcceptsRow(self, row, parent):
        model = self.sourceModel()
        cells = [model.index(row, c, parent).data() or "" for c in range(model.columnCount())]
        if self.hide_system and cells[2] == SYSTEM:
            return False
        return not self.text or self.text in " ".join(cells).lower()

class ToggleBar(QWidget):
    """OptiScaler és FSR 4 jelző egy játékhoz (a következő indítástól)."""

    def __init__(self, window, vertical=False):
        super().__init__()
        self.window, self.target, self.name, self.info = window, None, "", {}
        row = QVBoxLayout(self) if vertical else QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        self.title = QLabel("A következő indítástól:")
        row.addWidget(self.title)
        self.boxes = {}
        for var in (indicator.OPTISCALER, indicator.VAR):
            box = QCheckBox(indicator.LABELS[var], enabled=False)
            box.clicked.connect(lambda on, v=var: self.clicked(v, on))
            self.boxes[var] = box
            row.addWidget(box)
        self.note = QLabel()
        self.note.setWordWrap(True)
        if vertical:
            self.note.setStyleSheet("color: palette(placeholder-text)")
        row.addWidget(self.note, 0 if vertical else 1)

    def set_target(self, target, name, info):
        self.target, self.name, self.info = target, name, info
        self.title.setText(f"<b>{html.escape(name)}</b> – a következő indítástól:"
                           if name else "A következő indítástól:")
        self.refresh()

    def clicked(self, var, on):
        if on and var == indicator.OPTISCALER and self.info.get("warning"):
            answer = QMessageBox.question(self.window, "OptiScaler",
                                          self.info["warning"] + "\n\nBiztosan bekapcsolod?")
            if answer != QMessageBox.StandardButton.Yes:
                self.boxes[var].setChecked(False)
                return
        if self.window.set_indicator(self.target, self.name, on, var):
            self.window.offer_restart(self.target, self.name)

    def show_box(self, var, box, reason, error, notes):
        """Egy jelölőnégyzet beállítása; True, ha a launcher beállítása még nincs kiolvasva."""
        label = indicator.LABELS[var]
        if not self.target or reason or error:
            box.setEnabled(False)
            box.setChecked(False)
            if reason and self.target:
                notes.append(f"{label}: {reason}")
            return False
        # A launcher beállítását a háttérben futó lekérdezés olvassa ki (Window.poll).
        key = indicator.key_of(self.target, var)
        value = self.window.wanted.get(key)
        if value is None:
            box.setEnabled(False)
            return True
        if isinstance(value, str):
            box.setEnabled(False)
            notes.append(f"{label}: {value}")
            return False
        box.setChecked(value)
        box.setEnabled(not self.window.restarting)
        status = self.window.toggle_status.get(key)
        if status:
            notes.append(f"{label}: {status}")
        return False

    def refresh(self, error=""):
        notes = [error] if error else []
        blocked = self.info.get("blocked", {})
        missing = False
        for var, box in self.boxes.items():
            missing |= self.show_box(var, box, blocked.get(var), error, notes)
        if missing:
            notes.append("Beállítás olvasása…")
            self.window.poll()
        if self.target and not error and not blocked.get(indicator.OPTISCALER):
            version = self.window.optiscaler
            if self.boxes[indicator.OPTISCALER].isChecked():
                notes.append(f"OptiScaler{' ' + version if version else ''}: a Proton tölti le "
                             "induláskor; játék közben az Insert billentyűvel nyílik a menüje.")
            for key in ("warning", "hint"):
                if self.info.get(key):
                    notes.append(self.info[key])
        if not self.target and self.info:
            notes.append(next(iter(blocked.values()), "") or "")
        self.note.setText("\n".join(n for n in notes if n))

class Window(QMainWindow):
    analyzed = Signal(int, object, str)      # kérés sorszáma, Report, hiba
    restart_progress = Signal(str)
    restart_done = Signal(str)               # hibaüzenet, vagy üres
    scanned = Signal(object, str)            # InstalledReport lista, hiba
    polled = Signal(object)                  # a poll() eredménye

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Game Inspector")
        geometry = settings().value("geometry")
        if geometry is None or not self.restoreGeometry(geometry):
            self.resize(1250, 800)
        self.widened = False                     # a telepített lista egyszer szélesítheti az ablakot
        self.report, self.request, self.busy = None, 0, False
        self.installed, self.scanning = None, False
        self.toggle_status, self.restarting, self.wanted, self.optiscaler = {}, False, {}, ""
        self.polling = self.poll_again = False         # háttérben fut / újra kell futtatni
        for signal, slot in ((self.analyzed, self.on_analyzed), (self.scanned, self.on_scanned),
                             (self.polled, self.on_polled), (self.restart_done, self.on_restart_done),
                             (self.restart_progress, lambda text: self.statusBar().showMessage(text))):
            signal.connect(slot)

        splitter = QSplitter()
        splitter.addWidget(self.make_game_list())
        splitter.addWidget(self.make_report_view())
        splitter.setSizes([310, 940])
        self.pages = QTabWidget()
        self.pages.addTab(splitter, "Futó játékok")
        self.pages.addTab(self.make_installed_page(), "Telepített játékok")
        self.pages.currentChanged.connect(
            lambda index: index == 1 and self.installed is None and self.scan())
        self.setCentralWidget(self.pages)

        self.timer = QTimer(self, interval=3000)
        self.timer.timeout.connect(self.tick)
        self.timer.start()
        self.tick()

    def make_game_list(self):
        """Bal oldal: a futó játékok és a kapcsolók."""
        self.games = QListWidget()
        self.games.currentItemChanged.connect(lambda *_: self.start_analysis())
        refresh = QPushButton("Újraelemzés")
        refresh.clicked.connect(self.start_analysis)
        left = QWidget()
        box = QVBoxLayout(left)
        box.addWidget(QLabel("Futó játékok"))
        box.addWidget(self.games)
        box.addWidget(refresh)
        switches = QGroupBox("Kapcsolók")
        group = QVBoxLayout(switches)
        self.running_bar = ToggleBar(self, vertical=True)
        self.running_bar.title.setWordWrap(True)
        group.addWidget(self.running_bar)
        self.flagged_label = QLabel("<b>Bekapcsolt kapcsolók</b> (összes játék)")
        self.flagged = QListWidget()
        self.flagged.setMaximumHeight(130)
        self.flagged.setToolTip("A pipa kivételével a játék következő indításától kikapcsol.")
        self.flagged.itemChanged.connect(self.on_flagged_changed)
        group.addWidget(self.flagged_label)
        group.addWidget(self.flagged)
        box.addWidget(switches)
        box.setStretch(1, 1)                       # a játéklista nyúljon, ne a kapcsolók
        return left

    def make_report_view(self):
        """Jobb oldal: az elemzés lapjai és az élő adatok."""
        self.summary = QTextBrowser()
        self.model = QStandardItemModel(0, 6)
        self.proxy = ModuleFilter()
        self.proxy.setSourceModel(self.model)
        self.table = self.make_table(self.proxy)
        search = QLineEdit(placeholderText="Szűrés névre, verzióra, útvonalra…")
        search.setClearButtonEnabled(True)
        search.textChanged.connect(lambda t: (self.proxy.update(text=t), self.count()))
        hide = QCheckBox("Rendszer-DLL-ek elrejtése", checked=True)
        hide.toggled.connect(lambda on: (self.proxy.update(hide_system=on), self.count()))
        self.counter = QLabel()
        bar = QHBoxLayout()
        for widget in (search, hide, self.counter):
            bar.addWidget(widget)
        modules = QWidget()
        box = QVBoxLayout(modules)
        box.addLayout(bar)
        box.addWidget(self.table)

        self.env_model = QStandardItemModel(0, 2)
        self.tabs = QTabWidget()
        self.tabs.addTab(self.summary, "Összegzés")
        self.tabs.addTab(modules, "Betöltött modulok")
        self.tabs.addTab(self.make_table(self.env_model), "Környezeti változók")
        self.perf = perf.make_widget(process_vram)
        self.tabs.addTab(self.perf, "Teljesítmény")

        self.live = QLabel()
        copy, save = QPushButton("Jelentés másolása"), QPushButton("Mentés…")
        copy.clicked.connect(self.copy_report)
        save.clicked.connect(self.save_report)
        bottom = QHBoxLayout()
        bottom.addWidget(self.live, 1)
        bottom.addWidget(copy)
        bottom.addWidget(save)
        right = QWidget()
        box = QVBoxLayout(right)
        box.addWidget(self.tabs)
        box.addLayout(bottom)
        return right

    def make_installed_page(self):
        self.lib_model = QStandardItemModel(0, 0)
        self.lib_proxy = QSortFilterProxyModel()
        self.lib_proxy.setSourceModel(self.lib_model)
        self.lib_proxy.setFilterKeyColumn(-1)
        self.lib_proxy.setFilterCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.lib_table = self.make_table(self.lib_proxy)
        self.lib_table.selectionModel().currentRowChanged.connect(self.show_installed)
        search = self.lib_search = QLineEdit(placeholderText="Szűrés névre, Protonra, verzióra…")
        search.setClearButtonEnabled(True)
        search.textChanged.connect(self.lib_proxy.setFilterFixedString)
        self.rescan = QPushButton("Újrakeresés")
        self.rescan.clicked.connect(self.scan)
        bar = QHBoxLayout()
        bar.addWidget(search)
        bar.addWidget(self.rescan)
        note = QLabel("A játékmappákban talált DLL-ek. Az „FSR 4 csere” azt jelzi, hogy a játék "
                      "DLL-je alapján a Proton elvileg FSR 4-re cserélheti. Ahol nem, ott az "
                      "OptiScaler segíthet, ha a játék DLSS-t vagy XeSS-t kínál. A játékba "
                      "fordított felskálázó nem látszik.")
        note.setWordWrap(True)
        self.lib_detail = QTextBrowser()
        halves = QSplitter(Qt.Orientation.Vertical)
        halves.addWidget(self.lib_table)
        halves.addWidget(self.lib_detail)
        halves.setSizes([450, 250])
        page = QWidget()
        box = QVBoxLayout(page)
        box.addLayout(bar)
        box.addWidget(note)
        box.addWidget(halves, 1)
        self.installed_bar = ToggleBar(self)
        box.addWidget(self.installed_bar)
        return page

    def scan(self):
        if self.scanning:
            return
        self.scanning = True
        self.rescan.setEnabled(False)
        self.lib_detail.setPlainText("Játékmappák átnézése…")

        def work():
            try:
                result, error = scan_installed(), ""
            except Exception as exc:          # a hiba a GUI-ban jelenjen meg
                result, error = None, f"{type(exc).__name__}: {exc}"
            self.scanned.emit(result, error)
        threading.Thread(target=work, daemon=True).start()

    def on_scanned(self, reports, error):
        self.scanning = False
        self.rescan.setEnabled(True)
        if error:
            self.lib_detail.setPlainText(f"Nem sikerült: {error}")
            return
        self.installed = reports
        headers = (["Játék", "Indító", "Proton", "FSR 4 csere", "OptiScaler"]
                   + [title for title, _ in INSTALLED_COLUMNS] + ["Mappa"])
        self.fill(self.lib_model, headers, [
            [r.game.name, r.game.launcher, r.game.proton, r.fsr4, r.switches["opti"]]
            + [r.versions(pattern) or ("beépített " + ", ".join(e.split(" (")[0] for e in r.embedded)
                                       if title == "FSR" and r.embedded else "-")
               for title, pattern in INSTALLED_COLUMNS] + [r.root]
            for r in reports])
        for row, report in enumerate(reports):
            self.lib_model.item(row, 0).setData(report, Qt.ItemDataRole.UserRole)
        self.widen(fit_columns(self.lib_table, last=True) - self.lib_table.width())
        self.lib_table.sortByColumn(0, Qt.SortOrder.AscendingOrder)
        self.lib_detail.setPlainText(f"{len(reports)} játék. Válassz egyet a részletekhez.")

    def widen(self, extra):
        """Annyival szélesebb ablak, hogy minden oszlop kiférjen (a képernyő határáig).
        Munkamenetenként egyszer, hogy a kézzel kisebbre húzott ablakot ne nyújtsa újra."""
        if extra <= 0 or self.widened or self.isMaximized() or self.isFullScreen():
            return
        self.widened = True
        screen = self.screen().availableGeometry().width() if self.screen() else self.width() + extra
        self.resize(min(self.width() + extra, screen), self.height())

    def show_installed(self, index, _previous=None):
        report = index.siblingAtColumn(0).data(Qt.ItemDataRole.UserRole)
        if not report:
            return
        esc = html.escape
        rows = "".join(
            f"<tr><td><b>{esc(m.name)}</b>&nbsp;&nbsp;</td><td>{esc(m.version or '?')}&nbsp;&nbsp;"
            f"</td><td>{esc(m.label)}&nbsp;&nbsp;</td>"
            f"<td>{esc(os.path.relpath(os.path.dirname(m.path), report.root))}</td></tr>"
            for m in report.modules) or "<tr><td>Nincs ismert felskálázó DLL.</td></tr>"
        partial = "" if report.complete else "<p>⚠ Túl nagy mappa, a keresés részleges.</p>"
        anticheat = (f"<p>⚠ Anti-cheat: {esc(', '.join(report.anticheat))}</p>"
                     if report.anticheat else "")
        if report.embedded:
            anticheat += (f"<p>Játékba fordított felskálázó (nem DLL): "
                          f"{esc(', '.join(report.embedded))}</p>")
        self.lib_detail.setHtml(f"<h3>{esc(report.game.name)}</h3>{partial}{anticheat}"
                                f"<table cellpadding='3'>{rows}</table>")
        self.installed_bar.set_target(report.target, report.game.name, report.switches)

    def closeEvent(self, event):
        try:
            CONFIG_DIR.mkdir(parents=True, exist_ok=True)
            settings().setValue("geometry", self.saveGeometry())
        except OSError:
            pass
        self.timer.stop()
        self.perf.stop()
        super().closeEvent(event)

    @staticmethod
    def make_table(model):
        table = QTableView()
        table.setModel(model)
        table.setSortingEnabled(True)
        table.setAlternatingRowColors(True)
        table.setEditTriggers(QTableView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QTableView.SelectionBehavior.SelectRows)
        table.verticalHeader().hide()
        table.horizontalHeader().setStretchLastSection(True)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        return table

    def set_indicator(self, target, name, enabled, var=indicator.VAR):
        try:
            indicator.request(target, name, enabled, var)
            ok = True
        except (indicator.IndicatorError, OSError, UnicodeError) as exc:
            QMessageBox.warning(self, indicator.LABELS[var], str(exc))
            ok = False
        self.update_indicator()
        return ok

    def offer_restart(self, target, name):
        """Ha a játék vagy a launcher fut, felajánlja az azonnali érvényesítést."""
        if self.restarting:
            return
        launcher = restart.NAMES[target["launcher"]]
        running = discovery.running_targets()
        game = next(((g, prefix) for g, t, prefix in running if t == target), None)
        others = [g.name for g, t, _ in running
                  if t and t != target and t["launcher"] == target["launcher"]]
        if not game and not restart.launcher_pids(target["launcher"]):
            return                            # semmi sem fut, a beírás azonnal megtörténik
        if others:
            QMessageBox.information(
                self, "Újraindítás", f"A {launcher} másik játékot is futtat: "
                f"{', '.join(others)}. A beállítás akkor íródik be, amikor bezárod a {launcher}-t.")
            return
        steps = ([f"leállítja: {game[0].name} (a nem mentett állás elvész!)"] if game else [])
        steps += [f"bezárja a {launcher} programot", "beírja a beállítást",
                  f"újraindítja a {launcher}" + (" programot és a játékot" if game else " programot")]
        box = QMessageBox(QMessageBox.Icon.Question, "Érvényesítés most?",
                          "A beállítás csak a következő indítástól él. A Game Inspector most:\n\n"
                          + "\n".join(f"{i}. {step}" for i, step in enumerate(steps, 1)),
                          parent=self)
        now = box.addButton("Újraindítás most", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("Később", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(now)
        box.exec()
        if box.clickedButton() != now:
            return
        info = ({"pid": game[0].pid, "exe": game[0].exe, "prefix": game[1], "name": game[0].name}
                if game else None)
        self.restarting = True
        for widget in (self.running_bar, self.installed_bar, self.flagged):
            widget.setEnabled(False)

        def work():
            try:
                restart.run(target, info, self.restart_progress.emit)
                error = ""
            except Exception as exc:          # a hiba a GUI-ban jelenjen meg
                error = str(exc) or type(exc).__name__
            self.restart_done.emit(error)
        threading.Thread(target=work, daemon=True).start()

    def on_restart_done(self, error):
        self.restarting = False
        for widget in (self.running_bar, self.installed_bar, self.flagged):
            widget.setEnabled(True)
        self.update_indicator()
        if error:
            self.statusBar().showMessage(f"Az újraindítás nem sikerült: {error}")
            QMessageBox.warning(self, "Újraindítás", error)
        else:
            self.statusBar().showMessage("Kész, a beállítás érvényes.", 8000)

    def on_flagged_changed(self, item):
        entry = item.data(Qt.ItemDataRole.UserRole)
        enabled = item.checkState() == Qt.CheckState.Checked
        # A lista újraépül, ezt a jelzés lefutása után kell megtenni.
        QTimer.singleShot(0, lambda: self.set_indicator(entry, entry["name"], enabled,
                                                        entry["var"]))

    def update_indicator(self):
        """Függő kérések beírása, ha lehet, majd a kapcsolók frissítése (háttérszálon)."""
        self.poll()

    def tick(self):
        self.poll()

    def poll(self):
        """A fájlok és a /proc olvasása háttérszálon; az eredményt az on_polled rajzolja ki."""
        if self.polling:
            self.poll_again = True
            return
        self.polling, self.poll_again = True, False
        restarting = self.restarting
        targets = [bar.target for bar in (self.running_bar, self.installed_bar) if bar.target]
        pid = self.report.game.pid if self.report else None

        def work():
            try:
                result = poll(restarting, targets, pid)
            # Bármilyen hiba: a polling jelző ne ragadjon be, különben leáll a frissítés.
            except Exception as exc:  # noqa: BLE001
                result = {"fatal": f"{type(exc).__name__}: {exc}"}
            self.polled.emit(result)
        threading.Thread(target=work, daemon=True).start()

    def on_polled(self, result):
        self.polling = False
        if "fatal" in result:
            self.statusBar().showMessage(f"Frissítési hiba: {result['fatal']}", 8000)
        else:
            self.show_switches(result)
            self.show_games(result["games"])
            if self.report and self.report.game.pid == result["pid"]:
                rows = result["live"]
                self.live.setText("   ·   ".join(f"{k}: {v}" for k, v in rows) if rows
                                  else "A játék már nem fut (az utolsó elemzés látszik).")
        if self.poll_again:
            self.poll()

    def show_switches(self, result):
        self.wanted, self.optiscaler = result["wanted"], result["optiscaler"]
        if result["error"]:
            for bar in (self.running_bar, self.installed_bar):
                bar.refresh(result["error"])
            return
        state, self.toggle_status = result["state"], result["status"]
        rows = [(key, entry, self.toggle_status[key]) for key, entry in state.items()]
        if rows != getattr(self, "flagged_rows", None):
            self.flagged_rows = rows
            self.flagged.blockSignals(True)
            self.flagged.clear()
            for _key, entry, note in rows:
                suffix = "" if note.startswith("beállítva") else "  (függőben)"
                label = indicator.LABELS.get(entry["var"], entry["var"])
                item = QListWidgetItem(f"{entry['name']}: {label}{suffix}")
                item.setData(Qt.ItemDataRole.UserRole, entry)
                item.setToolTip(note)
                item.setCheckState(Qt.CheckState.Checked if entry["wanted"]
                                   else Qt.CheckState.Unchecked)
                self.flagged.addItem(item)
            self.flagged.blockSignals(False)
        self.flagged.setVisible(bool(rows))
        self.flagged_label.setVisible(bool(rows))
        self.running_bar.refresh()
        self.installed_bar.refresh()

    def show_games(self, games):
        old = [self.games.item(i).data(Qt.ItemDataRole.UserRole).pid
               for i in range(self.games.count())]
        if [g.pid for g in games] != old:
            current = self.games.currentItem()
            selected = current.data(Qt.ItemDataRole.UserRole).pid if current else None
            self.games.blockSignals(True)
            self.games.clear()
            for game in games:
                exe = re.split(r"[\\/]", game.exe)[-1]
                item = QListWidgetItem(f"{game.name}\n{exe}  ·  {game.kind}  ·  {game.pid}")
                item.setData(Qt.ItemDataRole.UserRole, game)
                item.setToolTip(game.exe)
                self.games.addItem(item)
            pids = [g.pid for g in games]
            if pids:
                self.games.setCurrentRow(pids.index(selected) if selected in pids else 0)
            self.games.blockSignals(False)
            if selected not in pids and pids:
                self.start_analysis()
        if not games and not self.report:
            self.summary.setHtml("<h2>Nem fut játék</h2><p>Indíts el egyet, "
                                 "pár másodpercen belül megjelenik a listában.</p>")

    def start_analysis(self):
        item = self.games.currentItem()
        if not item:
            return
        game = item.data(Qt.ItemDataRole.UserRole)
        self.request += 1
        number = self.request
        self.statusBar().showMessage(f"Elemzés: {game.name}…")

        def work():
            try:
                result, error = analyze(game), ""
            except Exception as exc:          # a hiba a GUI-ban jelenjen meg
                result, error = None, f"{type(exc).__name__}: {exc}"
            self.analyzed.emit(number, result, error)
        threading.Thread(target=work, daemon=True).start()

    def on_analyzed(self, number, report, error):
        if number != self.request:            # közben másik játékot választottak
            return
        self.statusBar().clearMessage()
        if error:
            self.statusBar().showMessage(f"Nem sikerült: {error}")
            return
        self.report = report
        self.perf.follow(report.game.pid, report.game.name)
        self.running_bar.set_target(report.target, report.game.name, report.switches)
        self.summary.setHtml(self.to_html(report))
        self.fill(self.model, ["Név", "Verzió", "Kategória", "Forrás", "Leírás", "Útvonal"],
                  [(m.name, m.version, m.category, m.origin, m.label or m.description, m.path)
                   for m in report.modules])
        fit_columns(self.table)
        self.table.sortByColumn(2, Qt.SortOrder.AscendingOrder)
        self.fill(self.env_model, ["Változó", "Érték"], report.env)
        self.tabs.widget(2).setColumnWidth(0, 300)
        self.count()
        self.tick()

    def count(self):
        self.counter.setText(f"{self.proxy.rowCount()} / {self.model.rowCount()}")

    @staticmethod
    def fill(model, headers, rows):
        model.clear()
        model.setHorizontalHeaderLabels(headers)
        for row in rows:
            items = [QStandardItem(str(value)) for value in row]
            for item in items:
                item.setToolTip(item.text())
            model.appendRow(items)

    @staticmethod
    def to_html(report):
        esc = html.escape
        marks = {"ok": ("✔", "#2e9e4f"), "warn": ("⚠", "#d08700"), "info": ("ℹ", "#3b82c4")}
        out = [f"<h2>{esc(report.game.name)}</h2><table cellpadding='3'>"]
        for level, text in report.verdict:
            mark, color = marks[level]
            out.append(f"<tr><td style='color:{color}'><b>{mark}</b></td><td>{esc(text)}</td></tr>")
        out.append("</table>")
        for title, rows in report.sections:
            out.append(f"<h3>{esc(title)}</h3><table cellpadding='3'>")
            out += [f"<tr><td><b>{esc(k)}</b>&nbsp;&nbsp;</td><td>{esc(v)}</td></tr>"
                    for k, v in rows]
            out.append("</table>")
        return "".join(out)

    def copy_report(self):
        if self.report:
            QApplication.clipboard().setText(report_text(self.report))
            self.statusBar().showMessage("A jelentés a vágólapon van.", 3000)

    def save_report(self):
        if not self.report:
            return
        name = re.sub(r"[^\w.-]+", "_", self.report.game.name) + ".txt"
        path, _ = QFileDialog.getSaveFileName(self, "Jelentés mentése",
                                              str(Path.home() / name), "Szöveg (*.txt)")
        if path:
            try:
                Path(path).write_text(report_text(self.report, True), encoding="utf-8")
            except OSError as exc:
                QMessageBox.warning(self, "Mentési hiba", str(exc))


def run_gui() -> int:
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName("Game Inspector")
    # Waylanden a dokk/tálca ezzel a névvel találja meg a .desktop fájlt és annak ikonját.
    app.setDesktopFileName("game-inspector")
    bundled = Path(__file__).resolve().parent / "icons" / "game-inspector.svg"
    app.setWindowIcon(QIcon.fromTheme("game-inspector", QIcon(str(bundled))))
    window = Window()
    window.show()
    return app.exec()
