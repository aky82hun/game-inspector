"""Kapcsoló azonnali érvényesítése: a játék leállítása, a launcher bezárása,
a beállítás beírása, majd a launcher és a játék újraindítása."""

import contextlib
import json
import os
import signal
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import TypedDict
from urllib.parse import quote

import indicator
from proc import iter_processes

NAMES = {"heroic": "Heroic", "steam": "Steam"}


class RestartError(Exception):
    pass


class _Game(TypedDict):
    pid: int
    exe: str            # ahogy a folyamat látja (a PID-újrahasznosítás ellen)
    prefix: str


class RunningGame(_Game, total=False):
    """A leállítandó játék."""
    name: str


def alive(pid: int) -> bool:
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except (OSError, IndexError):
        return False
    return state not in ("Z", "X")


def _wait(check, timeout):
    """Vár, amíg check() igaz nem lesz; igazzal tér vissza, ha sikerült."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.25)
    return check()


def launcher_pids(launcher: str, main_only: bool = False) -> list[int]:
    # Ugyanaz a felismerés, mint a beírás előtti ellenőrzésnél (indicator.launcher_running).
    return indicator.launcher_pids(launcher, main_only)


def _prefix_root(path):
    """A prefix gyökere: a Proton STEAM_COMPAT_DATA_PATH=X mellett WINEPREFIX=X/pfx-et állít be,
    ezért a /pfx végződést levágjuk, hogy a kettő ugyanannak számítson."""
    path = os.path.realpath(path)
    return os.path.dirname(path) if os.path.basename(path) == "pfx" else path


def prefix_pids(prefix: str) -> list[int]:
    """A prefixben futó folyamatok (játék, wineserver, Proton-indító).
    Csak a prefix maga vagy alkönyvtára egyezik; a szülőkönyvtár nem."""
    prefix, out = _prefix_root(prefix), []
    for pid, _comm, _args in iter_processes():
        try:
            data = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
        except OSError:
            continue
        for item in data:
            key, _, value = item.partition(b"=")
            if key in (b"STEAM_COMPAT_DATA_PATH", b"WINEPREFIX") and value:
                path = _prefix_root(value.decode("utf-8", "replace"))
                if path == prefix or path.startswith(prefix + "/"):
                    out.append(pid)
                    break
    return [pid for pid in out if pid != os.getpid() and alive(pid)]


def _signal(pids, sig):
    for pid in pids:
        with contextlib.suppress(ProcessLookupError):
            os.kill(pid, sig)


def stop_game(game: RunningGame, grace: float = 10, settle: float = 20) -> None:
    """A játék leállítása, majd a prefix kiürülésének kivárása (szükség esetén kényszerítve)."""
    pid = game["pid"]
    try:
        first = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")[0].decode("utf-8", "replace")
    except OSError:
        first = ""
    if alive(pid) and first == game["exe"]:            # a PID nem lett-e azóta másé
        _signal([pid], signal.SIGTERM)
        if not _wait(lambda: not alive(pid), grace):
            _signal([pid], signal.SIGKILL)
    if game.get("prefix"):
        if not _wait(lambda: not prefix_pids(game["prefix"]), settle):
            _signal(prefix_pids(game["prefix"]), signal.SIGTERM)
            if not _wait(lambda: not prefix_pids(game["prefix"]), 5):
                _signal(prefix_pids(game["prefix"]), signal.SIGKILL)
        if not _wait(lambda: not prefix_pids(game["prefix"]), 5):
            raise RestartError("A játék folyamatai nem álltak le.")
    elif not _wait(lambda: not alive(pid), 5):
        raise RestartError("A játék nem állt le.")


def close_launcher(launcher: str, timeout: float = 60) -> None:
    if launcher == "steam":
        subprocess.run(["steam", "-shutdown"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=30, check=False)
    else:
        _signal(launcher_pids("heroic", main_only=True), signal.SIGTERM)
    if not _wait(lambda: not launcher_pids(launcher), timeout):
        raise RestartError(f"A {NAMES[launcher]} nem zárult be {timeout} másodperc alatt.")


def heroic_runner(app: str) -> str:
    home = indicator.HEROIC
    sources = [("sideload", home / "sideload_apps/library.json", "games", "app_name"),
               ("gog", home / "gog_store/installed.json", "installed", "appName")]
    for runner, path, key, field in sources:
        try:
            items = json.loads(path.read_text(encoding="utf-8")).get(key, [])
        except (OSError, ValueError, AttributeError):
            continue
        if any(isinstance(i, dict) and i.get(field) == app for i in items):
            return runner
    try:
        epic = json.loads((home / "legendaryConfig/legendary/installed.json").read_text(encoding="utf-8"))
        if app in epic:
            return "legendary"
    except (OSError, ValueError, TypeError):
        pass
    return ""


def start(launcher: str, game_id: str | None = None) -> None:
    """A launcher indítása, és ha meg van adva, a játéké is."""
    if launcher == "steam":
        command = ["steam"] + ([f"steam://rungameid/{game_id}"] if game_id else [])
    else:
        command = ["heroic"]
        if game_id:
            runner = heroic_runner(game_id)
            url = f"heroic://launch?appName={quote(game_id, safe='')}"
            command.append(url + (f"&runner={runner}" if runner else ""))
    subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.DEVNULL, start_new_session=True, cwd=Path.home())


def run(target: indicator.Target, game: RunningGame | None, progress: Callable[[str], None]) -> None:
    """game: {"pid", "exe", "prefix", "name"} ha a játék fut, különben None."""
    launcher = target["launcher"]
    wanted = {e["var"]: e["wanted"] for e in indicator.load_state().values()
              if (e["launcher"], e["id"]) == (launcher, target["id"])}
    if game:
        progress(f"{game['name']} leállítása…")
        stop_game(game)
    was_running = bool(launcher_pids(launcher))
    if was_running:
        progress(f"A {NAMES[launcher]} bezárása…")
        close_launcher(launcher)
    try:
        progress("A beállítás beírása…")
        errors = indicator.apply_pending()
        if errors:
            raise RestartError("; ".join(errors.values()))
        for var, on in wanted.items():
            if indicator.is_enabled(target, var) != on:
                raise RestartError(f"A(z) {indicator.LABELS[var]} beírása nem sikerült.")
    finally:
        # A launcher hiba esetén is induljon újra, ha be volt kapcsolva.
        if game or was_running:
            progress(f"A {NAMES[launcher]}" + (" és a játék" if game else "") + " indítása…")
            start(launcher, target["id"] if game else None)
