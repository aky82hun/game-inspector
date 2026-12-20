"""Proton-kapcsolók játékonként: FSR 4 jelző (PROTON_FSR4_INDICATOR=1) és
OptiScaler (PROTON_USE_OPTISCALER=1; a Proton tölti le és teszi a prefixbe).

A Heroic és a Steam is memóriában tartja a beállításait, és kilépéskor vagy
módosításkor felülírja a fájlt. Ezért a kérés előbb egy saját állapotfájlba kerül,
a launcher konfigjába pedig csak akkor, amikor a launcher nem fut.
"""

import copy
import functools
import json
import os
import re
import shutil
import tempfile
import threading
import time
from pathlib import Path
from typing import TypedDict, cast

from paths import HEROIC, STATE_DIR, STEAM
from proc import iter_processes as _processes      # a tesztek ezt cserélik ál-folyamatlistára

VAR = "PROTON_FSR4_INDICATOR"
OPTISCALER = "PROTON_USE_OPTISCALER"
LABELS = {VAR: "FSR 4 jelző", OPTISCALER: "OptiScaler"}


class IndicatorError(Exception):
    pass


class Target(TypedDict):
    """Egy játék launcher-bejegyzése, pl. {"launcher": "steam", "id": "1808500"}."""
    launcher: str       # "steam" vagy "heroic"
    id: str             # Steam AppID vagy Heroic appName


class StateEntry(Target, total=False):
    """Egy kérés az állapotfájlban."""
    name: str
    var: str            # a kapcsoló változója (VAR vagy OPTISCALER)
    wanted: bool
    original: object    # a launcher eredeti beállítása a beírás előtt
    written: object     # amit a program beírt


# Beolvasott fájlok: {(valódi útvonal, fajta): (bélyeg, érték)}. A GUI 3 másodpercenként
# lekérdezi a kapcsolók állapotát; a több MB-os localconfig.vdf-et ne olvassa újra feleslegesen.
_CACHE: dict[tuple[str, str], tuple[tuple[int, int, int, int], object]] = {}
_CACHE_LOCK = threading.Lock()
_RACY_NS = 2_000_000_000


def _stamp(path):
    st = os.stat(path)
    return st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def _cached(path, kind, parse):
    """A fájl feldolgozott tartalma; csak akkor olvassa újra, ha a fájl megváltozott.
    A friss (2 mp-en belül módosított) fájlt nem jegyzi meg: az időbélyeg felbontása
    miatt egy gyors, azonos méretű újraírás különben észrevétlen maradna."""
    path = os.path.realpath(path)
    stamp = _stamp(path)
    with _CACHE_LOCK:
        hit = _CACHE.get((path, kind))
    if hit and hit[0] == stamp:
        return hit[1]
    with open(path, encoding="utf-8", newline="") as f:
        value = parse(f.read())
    with _CACHE_LOCK:
        if time.time_ns() - stamp[2] > _RACY_NS:
            _CACHE[path, kind] = (stamp, value)
        else:
            _CACHE.pop((path, kind), None)
    return value


def _remember(path, kind, value):
    """A saját írásunk eredménye: ismerjük a tartalmat, nem kell visszaolvasni."""
    path = os.path.realpath(path)
    with _CACHE_LOCK:
        _CACHE[path, kind] = (_stamp(path), value)


def _forget(path):
    path = os.path.realpath(path)
    with _CACHE_LOCK:
        for key in [k for k in _CACHE if k[0] == path]:
            del _CACHE[key]


def _load_json(path, default=None):
    try:
        return copy.deepcopy(_cached(path, "json", json.loads))   # a hívó módosíthatja
    except (OSError, ValueError):
        return default


def _write(path, text, backup=True):
    """Atomi írás; előtte mentés az állapotmappába (fájlonként az utolsó 10 marad)."""
    path = Path(os.path.realpath(path))
    path.parent.mkdir(parents=True, exist_ok=True)
    if backup and path.exists():
        folder = STATE_DIR / "backups"
        folder.mkdir(parents=True, exist_ok=True)
        os.chmod(folder, 0o700)
        shutil.copy2(path, folder / f"{path.name}.{time.time_ns()}")
        for old in sorted(folder.glob(path.name + ".*"))[:-10]:
            old.unlink()
    _forget(path)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        if path.exists():
            shutil.copymode(path, tmp)
        os.replace(tmp, path)
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


# --------------------------------------------------------------------------
# Launcherek
# --------------------------------------------------------------------------
HEROIC_ASAR = re.compile(rb"heroic[^/]*/(resources/)?app\.asar\Z", re.IGNORECASE)
HEROIC_DATA = re.compile(rb"--user-data-dir=.*/heroic/?\Z", re.IGNORECASE)


def launcher_of(comm: str, args: list[bytes]) -> tuple[str | None, bool]:
    """(launcher vagy None, fő folyamat-e) egy folyamatra.
    Heroic: natív csomag, AppImage és Flatpak; az Electron-alfolyamatok (--type=) nem fő folyamatok."""
    if comm in ("steam", "steam.sh"):
        return "steam", True
    if comm == "steamwebhelper":
        return "steam", False
    if (comm == "heroic" or any(HEROIC_ASAR.search(a) for a in args[:3])
            or any(HEROIC_DATA.match(a) for a in args)):
        return "heroic", not any(a.startswith(b"--type=") for a in args)
    return None, False


def launcher_pids(launcher: str, main_only: bool = False) -> list[int]:
    """A launcher folyamatai (main_only: csak a fő folyamat, amit le kell állítani)."""
    me, pids = os.getpid(), []
    for pid, comm, args in _processes():
        found, main = launcher_of(comm, args)
        if found == launcher and pid != me and (main or not main_only):
            pids.append(pid)
    return pids


def launcher_running(launcher: str) -> bool:
    return bool(launcher_pids(launcher))


def _same_file(a, b):
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def find_target(env: dict[str, str], exe_path: str) -> Target | None:
    """{'launcher', 'id'} a futó játékhoz, vagy None, ha nem azonosítható egyértelműen."""
    appid, install = env.get("SteamAppId", ""), env.get("STEAM_COMPAT_INSTALL_PATH", "")
    if appid.isdigit() and appid != "0" and "/steamapps/" in install:
        return {"launcher": "steam", "id": appid}

    sideload = _load_json(HEROIC / "sideload_apps/library.json", {}) or {}
    for game in sideload.get("games", []):
        if exe_path and _same_file((game.get("install") or {}).get("executable") or "", exe_path):
            return {"launcher": "heroic", "id": game["app_name"]}
    installed = [(g.get("appName"), g.get("install_path")) for g in
                 (_load_json(HEROIC / "gog_store/installed.json", {}) or {}).get("installed", [])]
    epic = _load_json(HEROIC / "legendaryConfig/legendary/installed.json", {}) or {}
    installed += [(app, g.get("install_path")) for app, g in epic.items() if isinstance(g, dict)]
    for app, folder in installed:
        if app and folder and exe_path and any(
                _same_file(folder, parent) for parent in Path(exe_path).parents):
            return {"launcher": "heroic", "id": app}

    # Végső esetben a prefix alapján, de csak ha pontosan egy játéké.
    prefix = env.get("STEAM_COMPAT_DATA_PATH", "")
    matches = []
    for path in (HEROIC / "GamesConfig").glob("*.json") if prefix else ():
        data = _load_json(path, {})
        config = data.get(path.stem) if isinstance(data, dict) else None
        if isinstance(config, dict) and _same_file(config.get("winePrefix") or "", prefix):
            matches.append(path.stem)
    return {"launcher": "heroic", "id": matches[0]} if len(matches) == 1 else None


# --- Heroic ---------------------------------------------------------------
def _heroic_path(app):
    return HEROIC / "GamesConfig" / f"{app}.json"


def _heroic_read(app):
    data = _load_json(_heroic_path(app))
    if not isinstance(data, dict) or not isinstance(data.get(app), dict):
        raise IndicatorError(f"A játék Heroic-beállítása nem olvasható: {_heroic_path(app)}")
    return data


def _heroic_get(app):
    """A játék saját környezeti listája; None = a globálist örökli."""
    return _heroic_read(app)[app].get("enviromentOptions")      # a Heroic írja így


def _heroic_set(app, value):
    data = _heroic_read(app)
    if value is None:
        data[app].pop("enviromentOptions", None)
    else:
        data[app]["enviromentOptions"] = value
    _write(_heroic_path(app), json.dumps(data, ensure_ascii=False, indent=2))


def _heroic_global_env():
    config = _load_json(HEROIC / "config.json")
    if not isinstance(config, dict):
        raise IndicatorError("A Heroic globális beállítása nem olvasható.")
    return config.get("defaultSettings", {}).get("enviromentOptions") or []


def _heroic_with(value, enabled, var):
    if value is None:
        if not enabled:
            return None
        # A saját lista lecseréli a globálist, ezért az örökölt változókat át kell venni.
        value = _heroic_global_env()
    value = [e for e in value if e.get("key") != var]
    if enabled:
        return value + [{"key": var, "value": "1"}]
    # Ha csak az örökölt lista maradt, a játék újra örökölje (pl. több kapcsoló után).
    return None if value == _heroic_global_env() else value


def _heroic_on(value, var):
    return any(e.get("key") == var and e.get("value") not in ("", "0") for e in value or [])


# --- Steam ----------------------------------------------------------------
_TOKEN = re.compile(r'"((?:\\.|[^"\\])*)"|([{}])')
_APPS = ["userlocalconfigstore", "software", "valve", "steam", "apps"]


def _steam_path():
    files = [p for p in (STEAM / "userdata").glob("*/config/localconfig.vdf")
             if p.parts[-3] != "0"]
    if not files:
        raise IndicatorError("Nem található a Steam localconfig.vdf fájlja.")
    return max(files, key=lambda p: p.stat().st_mtime)     # az utoljára használt fiók


def _steam_locate(text, appid):
    """(a LaunchOptions értékének tartománya vagy None, az app blokk '{' utáni pozíciója)"""
    stack, key, want, start, span = [], None, _APPS + [appid], None, None
    for m in _TOKEN.finditer(text):
        if m.group(2) == "{":
            stack.append((key or "").lower())
            key = None
            if stack == want:
                start = m.end()
        elif m.group(2) == "}":
            if not stack:
                raise IndicatorError("Hibás localconfig.vdf.")
            stack.pop()
            key = None
        elif key is None:
            key = m.group(1)
        else:
            if stack == want and key.lower() == "launchoptions":
                span = m.span(1)
            key = None
    if stack:
        raise IndicatorError("Hibás localconfig.vdf.")
    if start is None:
        raise IndicatorError("A játék nem szerepel a Steam helyi beállításaiban.")
    return span, start


class _Vdf:
    """A localconfig.vdf szövege és a már megkeresett játékok helye (egy tokenizálás játékonként)."""

    def __init__(self, text):
        self.text, self.found = text, {}

    def locate(self, appid: str) -> tuple[tuple[int, int] | None, int]:
        if appid not in self.found:
            try:
                self.found[appid] = _steam_locate(self.text, appid)
            except IndicatorError as exc:
                self.found[appid] = str(exc)
        result = self.found[appid]
        if isinstance(result, str):
            raise IndicatorError(result)
        return result


def _steam_vdf():
    path = _steam_path()
    return path, _cached(path, "vdf", _Vdf)


def _steam_get(appid):
    _, vdf = _steam_vdf()
    span, _ = vdf.locate(appid)
    return re.sub(r"\\(.)", r"\1", vdf.text[slice(*span)]) if span else None


def _steam_set(appid, value):
    path, vdf = _steam_vdf()
    text = vdf.text
    span, start = vdf.locate(appid)
    escaped = (value or "").replace("\\", "\\\\").replace('"', '\\"')
    if span:
        text = text[:span[0]] + escaped + text[span[1]:]
    elif value:
        text = text[:start] + '\n' + '\t' * 6 + f'"LaunchOptions"\t\t"{escaped}"' + text[start:]
    _steam_locate(text, appid)                             # írás előtt: még mindig ép?
    _write(path, text)
    _remember(path, "vdf", _Vdf(text))


def _steam_with(value, enabled, var):
    rest = re.sub(rf"(?<!\S){var}=\S*\s*", "", value or "")
    if not enabled:
        return rest
    if "%command%" not in rest.lower():
        if "%" in rest:
            raise IndicatorError(f"Elgépelt indítási opció a Steamben, előbb javítsd: {rest}")
        rest = f"%command% {rest}".rstrip()
    return f"{var}=1 {rest}"


def _steam_on(value, var):
    return bool(re.search(rf"(?<!\S){var}=[^0\s]", value or ""))


BACKENDS = {"heroic": (_heroic_get, _heroic_set, _heroic_with, _heroic_on),
            "steam": (_steam_get, _steam_set, _steam_with, _steam_on)}


# --------------------------------------------------------------------------
# Kérések és alkalmazásuk
# --------------------------------------------------------------------------
def _state_path():
    return STATE_DIR / "indicator.json"


def load_state() -> dict[str, StateEntry]:
    """{kulcs: {launcher, id, name, var, wanted, [original, written]}}"""
    path = _state_path()
    if not path.exists():
        return {}
    state = _load_json(path)
    if not isinstance(state, dict):
        raise IndicatorError(f"Sérült állapotfájl: {path}")
    for entry in state.values():
        entry.setdefault("var", VAR)                       # régebbi állapotfájl
    return state


# Az állapotfájl olvasás-módosítás-írása ne fusson egyszerre a GUI szálon (request) és az
# újraindítás háttérszálán (apply_pending). RLock, mert az apply_pending a _save_state-et is hívja.
_LOCK = threading.RLock()


def _locked(function):
    @functools.wraps(function)
    def wrapper(*args, **kwargs):
        with _LOCK:
            return function(*args, **kwargs)
    return wrapper


@_locked
def _save_state(state):
    _write(_state_path(), json.dumps(state, ensure_ascii=False, indent=2), backup=False)


def key_of(target: Target, var: str = VAR) -> str:
    base = f"{target['launcher']}:{target['id']}"
    return base if var == VAR else f"{base}:{var}"


def is_enabled(target: Target, var: str = VAR) -> bool:
    get, _, _, on = BACKENDS[target["launcher"]]
    return on(get(target["id"]), var)


def wanted(target: Target, var: str = VAR) -> bool:
    """A kért állapot; ha nincs kérés, a ténylegesen beállított."""
    entry = load_state().get(key_of(target, var))
    return entry["wanted"] if entry else is_enabled(target, var)


@_locked
def request(target: Target, name: str, enabled: bool, var: str = VAR) -> None:
    get, _, change, _ = BACKENDS[target["launcher"]]
    change(get(target["id"]), enabled, var)                # a hiba most derüljön ki
    state = load_state()
    entry = state.setdefault(key_of(target, var), cast(StateEntry, {}))
    entry["launcher"], entry["id"], entry["name"] = target["launcher"], target["id"], name
    entry["var"], entry["wanted"] = var, enabled
    _save_state(state)


@_locked
def apply_pending() -> dict[str, str]:
    """Beírja a függő kéréseket, ahol a launcher nem fut. -> {kulcs: hibaüzenet}"""
    state, errors, running = load_state(), {}, {}
    for key, entry in list(state.items()):
        get, put, change, on = BACKENDS[entry["launcher"]]
        var = entry["var"]
        try:
            current = get(entry["id"])
            if on(current, var) != entry["wanted"]:
                launcher = entry["launcher"]
                if launcher not in running:
                    running[launcher] = launcher_running(launcher)
                if running[launcher]:
                    continue
                if entry["wanted"]:
                    new = change(current, True, var)
                    # Előbb az eredeti érték mentése, hogy megszakadás után is visszaállítható legyen.
                    entry["original"], entry["written"] = current, new
                    _save_state(state)
                elif "written" in entry and current == entry["written"]:
                    new = entry["original"]                # közben nem nyúltak hozzá
                else:
                    new = change(current, False, var)
                put(entry["id"], new)
            if not entry["wanted"]:
                del state[key]
                _save_state(state)
        except (IndicatorError, OSError, UnicodeError) as exc:
            errors[key] = str(exc)
    return errors
