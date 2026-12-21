"""Egy futó játék elemzése: betöltött modulok, felskálázók, motor, API, kapcsolók."""

import contextlib
import json
import os
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import TypedDict

import indicator
from catalog import (
    ANTICHEAT, EMBEDDED_MARKERS, ENV_PREFIXES, FRAMEGEN, KNOWN, MODULE_RE, OVERLAY, SECRET, SKIP_EXE,
    SYSTEM, UPSCALER, is_dll,
)
from discovery import Game
from indicator import Target
from paths import OPTISCALER_MANIFEST
from pe import embedded_fsr, pe_info, scan_file
from proc import cmdline, environ, local_path, mapped_files, read_bytes, read_text
from system import gpu_names, live_stats, mesa_version


class SwitchInfo(TypedDict):
    """A kapcsolók állapota egy játékhoz (lásd switch_info)."""
    blocked: dict[str, str | None]   # változó: miért nem kapcsolható, vagy None
    opti: str                        # rövid értékelés az OptiScalerről
    warning: str                     # megerősítést kérő figyelmeztetés
    hint: str                        # tájékoztatás


@dataclass
class Module:
    name: str
    path: str
    version: str = ""
    category: str = ""
    label: str = ""
    origin: str = ""
    description: str = ""


@dataclass
class Report:
    game: Game
    verdict: list[tuple[str, str]] = field(default_factory=list)    # (szint, szöveg): ok/warn/info
    sections: list[tuple[str, list[tuple[str, str]]]] = field(default_factory=list)   # (cím, sorok)
    modules: list[Module] = field(default_factory=list)
    env: list[tuple[str, str]] = field(default_factory=list)
    target: Target | None = None    # launcher-bejegyzés a kapcsolókhoz
    switches: SwitchInfo | dict[str, object] = field(default_factory=dict)   # elemzés előtt üres


def mask_args(args: list[str]) -> str:
    out, hide_next = [], False
    for arg in args:
        key, sep, _ = arg.partition("=")
        if hide_next and not arg.startswith("-"):
            out.append("***")
            hide_next = False
        elif SECRET.search(key) and arg.startswith(("-", "/")):
            out.append(key + "=***" if sep else arg)
            hide_next = not sep
        else:
            out.append(arg)
            hide_next = False
    return " ".join(out)


def module_origin(path: str, prefix: str, proton: str, root: str) -> str:
    path_l = path.lower()
    if proton and path.startswith(proton):
        return "Proton"
    if prefix and path.startswith(prefix):
        # Ide a Proton tölti le az OptiScalert és a hozzá tartozó felskálázókat.
        return "Proton-letöltés" if "/system32/umu/" in path_l else "Prefix"
    if root and path.startswith(root):
        return "Játék"
    if path_l.startswith(("/usr/", "/run/host", "/lib")):
        return "Rendszer"
    return "Egyéb"


def game_root(exe_path: str, env: dict[str, str]) -> str:
    """A játék telepítési gyökere a futtatható fájl valódi útvonalából."""
    if not exe_path:
        return ""
    parts = exe_path.split("/")
    lower = [p.lower() for p in parts]
    if "common" in lower and "steamapps" in lower:
        return "/".join(parts[:lower.index("common") + 2])
    if "binaries" in lower and lower.index("binaries") >= 4:
        return "/".join(parts[:lower.index("binaries") - 1])
    directory = os.path.dirname(exe_path)
    if os.path.basename(directory).lower() in {"bin", "x64", "win64", "bin64", "retail"}:
        directory = os.path.dirname(directory)
    return directory


def classify(module: Module, info: dict[str, str]) -> None:
    for regex, category, label in KNOWN:
        if regex.match(module.name):
            module.category, module.label = category, label
            break
    # Átnevezett proxy DLL-ek (pl. dxgi.dll = OptiScaler) a verzióadatból látszanak.
    text = " ".join(info.get(k, "") for k in
                    ("FileDescription", "ProductName", "OriginalFilename")).lower()
    for marker, label in (("optiscaler", "OptiScaler"), ("reshade", "ReShade"),
                          ("special k", "Special K")):
        if marker in text:
            module.category, module.label = OVERLAY, label
    if not module.category:
        module.category = "Játék" if module.origin == "Játék" else SYSTEM


def load_modules(pid: int, prefix: str, proton: str, root: str) -> list[Module]:
    modules = []
    for path in mapped_files(pid):
        name = os.path.basename(path)
        if not MODULE_RE.search(name) or name == "ld.so.cache":
            continue
        module = Module(name, path, origin=module_origin(path, prefix, proton, root))
        info = {}
        if ".so" in name.lower():
            match = re.search(r"\.so\.([\d.]+)$", name) or re.search(r"-(\d+\.\d+[\d.]*)", name)
            module.version = match.group(1).rstrip(".") if match else ""
        else:
            info = pe_info(local_path(pid, path))
            module.version = info.get("version", "")
            module.description = info.get("FileDescription", "")
        classify(module, info)
        modules.append(module)
    return modules


def fsr_version(pid: int, module: Module) -> tuple[str, bool]:
    """(verzió, becsült-e) egy AMD FSR DLL-hez."""
    return fsr_file_version(module.name, local_path(pid, module.path), module.version)


def fsr_file_version(name: str, path: str, version: str) -> tuple[str, bool]:
    name = name.lower()
    if name == "amdxcffx64.dll":
        return embedded_fsr(path, 4), True
    if re.match(r"amd_fidelityfx_(dx12|vk)\.dll", name):
        return embedded_fsr(path, 3), True
    return ".".join(version.split(".")[:3]), False


def find_upscalers(root: str, max_dirs: int = 20000) -> tuple[list[Module], bool, list[str]]:
    """(a mappában lévő felskálázó DLL-ek, végigért-e a keresés, talált anti-cheat rendszerek)"""
    found: list[Module] = []
    anticheat: set[str] = set()
    if not root or root.count("/") < 2:
        return found, True, []
    complete = True
    for visited, (directory, dirs, files) in enumerate(os.walk(root)):
        if visited >= max_dirs:
            complete = False
            break
        for name in dirs + files:
            for regex, label in ANTICHEAT:
                if regex.match(name):
                    anticheat.add(label)
        for name in files:
            if not name.lower().endswith(".dll"):
                continue
            for regex, category, label in KNOWN:
                if regex.match(name):
                    if category in (UPSCALER, FRAMEGEN):
                        path = os.path.join(directory, name)
                        found.append(Module(name, path, pe_info(path).get("version", ""),
                                            category, label, "Játék"))
                    break
    found.sort(key=lambda m: (m.category, m.name.lower(), m.path))
    return found, complete, sorted(anticheat)


def embedded_upscalers(root: str, min_exe: int = 30 * 2**20, max_depth: int = 5) -> list[str]:
    """A játékba fordított FSR 2/3 (DLL nélkül): ["FSR 3 (Unity-port)", ...].
    Csak a valószínű fájlokat olvassa: Unity metaadat és felügyelt DLL-ek, nagy exe-k."""
    if not root or root.count("/") < 2:
        return []
    found = set()
    base = root.rstrip("/").count("/")
    for directory, dirs, files in os.walk(root):
        if directory.count("/") - base >= max_depth:
            dirs[:] = []
        unity = directory.endswith(("il2cpp_data/Metadata", "_Data/Managed"))
        for name in files:
            path = os.path.join(directory, name)
            lower = name.lower()
            if unity and (lower in ("global-metadata.dat", "assembly-csharp.dll")
                          or re.search(r"fsr|fidelity|upscal", lower)):
                kind = "Unity-port"
            elif lower.endswith(".exe") and not SKIP_EXE.search(lower):
                try:
                    if os.path.getsize(path) < min_exe:
                        continue
                except OSError:
                    continue
                kind = "a játék exe-jében"
            else:
                continue
            for hit in scan_file(path, EMBEDDED_MARKERS):
                version = "3" if b"3" in hit else "2"
                found.add(f"FSR {version} ({kind})")
    return sorted(found)


@lru_cache(maxsize=32)
def proton_features(proton_dir: str) -> frozenset[str]:
    """Mely kapcsolókat ismeri ez a Proton (a szkriptjéből)."""
    script = read_bytes(os.path.join(proton_dir, "proton")) if proton_dir else b""
    return frozenset(var for var in indicator.LABELS if var.encode() in script)


@lru_cache(maxsize=1)
def optiscaler_version() -> str:
    """A Proton által legutóbb letöltött OptiScaler-lista legújabb verziója."""
    try:
        items = json.loads(OPTISCALER_MANIFEST.read_text(encoding="utf-8")).get("optiscaler", [])
        return [i["version"] for i in items if not i.get("is_dev_file")][-1]
    except (OSError, ValueError, KeyError, IndexError, AttributeError):
        return ""


def _blocked(proton_dir, target):
    """{változó: miért nem kapcsolható, vagy None}"""
    supported = proton_features(proton_dir)
    blocked = {}
    for var in indicator.LABELS:
        if not target:
            blocked[var] = "nem azonosítható a játék Steam- vagy Heroic-bejegyzése."
        elif var not in supported:
            blocked[var] = "a beállított Proton nem ismeri (Proton-CachyOS vagy GE-Proton kell)."
        else:
            blocked[var] = None
    return blocked


def _switch_hint(inputs, embedded):
    if not inputs and embedded:
        return (f"Csak a játékba fordított {', '.join(embedded)} van; ezt az OptiScaler "
                "valószínűleg nem tudja lecserélni.")
    if not inputs:
        return ("Nem látszik DLSS, XeSS vagy FSR DLL. Az OptiScaler csak akkor ér valamit, ha a "
                "játék menüjében van ilyen felskálázó (pl. beépített FSR 2/3).")
    if embedded and not any(i.startswith("FSR") for i in inputs):
        return (f"A menüben látható FSR a játékba fordított {', '.join(embedded)}; az OptiScalert "
                f"a(z) {' vagy '.join(inputs)} opcióval használd, az FSR-t ez váltja ki.")
    return ""


def _opti_summary(blocked, target, anticheat, inputs, embedded):
    if blocked[indicator.OPTISCALER] and target:
        return "Proton nem támogatja"
    if anticheat:
        return "Anti-cheat!"
    if inputs:
        return f"Kipróbálható ({', '.join(inputs)})"
    if embedded:
        return "Valószínűleg nem (beépített FSR)"
    return "Nincs látható bemenet"


def switch_info(proton_dir: str, target: Target | None, modules: list[Module], anticheat: list[str],
                embedded: Sequence[str] = ()) -> SwitchInfo:
    """A kapcsolók állapota egy játékhoz:
    blocked: {változó: miért nem kapcsolható vagy None}, opti: rövid értékelés,
    warning: megerősítést kérő figyelmeztetés, hint: tájékoztatás."""
    blocked = _blocked(proton_dir, target)
    names = {m.name.lower() for m in modules}
    inputs = [kind for kind in ("DLSS", "XeSS", "FSR 3.1+", "FSR 2/3")
              if any(is_dll(kind, n) for n in names)]
    warning = (f"A játékban anti-cheat van ({', '.join(anticheat)}). Az OptiScaler a játékba "
               "töltődik, ezért online módban kitiltást okozhat. Csak offline használd."
               if anticheat else "")
    return {"blocked": blocked, "opti": _opti_summary(blocked, target, anticheat, inputs, embedded),
            "warning": warning, "hint": _switch_hint(inputs, embedded)}


def graphics_api(names: set[str], proton_dir: str) -> str:
    def layer(folder, title):
        for base in ("files/lib/wine", "files/lib64/wine", "dist/lib64/wine"):
            text = read_text(Path(proton_dir) / base / folder / "version") if proton_dir else ""
            if text:
                match = re.search(r"\(([^)]+)\)", text)
                return f"{title} {match.group(1) if match else text.split()[-1]}"
        return title
    if "d3d12core.dll" in names or "d3d12.dll" in names:
        return f"Direct3D 12 → Vulkan ({layer('vkd3d-proton', 'VKD3D-Proton')})"
    for dll, title in (("d3d11.dll", "Direct3D 11"), ("d3d10core.dll", "Direct3D 10"),
                       ("d3d9.dll", "Direct3D 9"), ("d3d8.dll", "Direct3D 8")):
        if dll in names:
            return f"{title} → Vulkan ({layer('dxvk', 'DXVK')}, ha nincs WineD3D kényszerítve)"
    if any(n.startswith("libvulkan_") for n in names):
        return "Vulkan (közvetlenül)"
    if "opengl32.dll" in names or any(n.startswith("libgl") for n in names):
        return "OpenGL"
    return "Nem állapítható meg"


def detect_engine(names: set[str], exe_local: str, exe_path: str) -> str:
    if "unityplayer.dll" in names or "unityplayer.so" in names:
        return "Unity"
    if re.search(r"/Binaries/(Win64|WinGDK|Linux)/", exe_path, re.I):
        pattern = rb"\+(?:\0)?\+(?:\0)?U(?:\0)?E(?:\0)?[45](?:\0)?\+[\x20-\x7e\0]{8,60}"
        for hit in scan_file(exe_local, pattern):
            match = re.search(r"Release-([\d.]+)", hit.replace(b"\0", b"").decode("ascii", "ignore"))
            if match:
                return f"Unreal Engine {match.group(1)}"
        return "Unreal Engine (a mappaszerkezet alapján)"
    for dll, title in (("engine2.dll", "Source 2"), ("libengine2.so", "Source 2"),
                       ("engine.dll", "Source (valószínűleg)"), ("cryrendernative.dll", "CryEngine")):
        if dll in names:
            return title
    return "Ismeretlen"


SCREEN_MODES = {"0": "Teljes képernyő", "1": "Keret nélküli ablak", "2": "Ablakos"}
SETTING_LABELS = (("FullscreenMode", "Képernyőmód"), ("bUseVSync", "VSync"),
                  ("FrameRateLimit", "FPS limit"), ("bUseHDRDisplayOutput", "HDR"),
                  ("bUseDynamicResolution", "Dinamikus felbontás"))


def _newest_settings_file(prefix):
    """A prefix legfrissebben módosított GameUserSettings.ini fájlja, vagy None."""
    base = Path(prefix) / "drive_c/users" if prefix else None
    if not base or not base.is_dir():
        return None
    files = []
    for path in base.glob("*/AppData/Local/**/GameUserSettings.ini"):
        with contextlib.suppress(OSError):
            files.append((path.stat().st_mtime, path))
    return max(files)[1] if files else None


def _read_ini(path):
    values = {}
    for line in read_text(path).splitlines():
        key, sep, value = line.partition("=")
        if sep:
            values[key.strip()] = value.strip()
    return values


def _setting_value(key, value):
    if key == "FullscreenMode":
        return SCREEN_MODES.get(value, value)
    if key == "FrameRateLimit":
        number = float_or(value, 0)
        return f"{number:g}" if number else "nincs"
    return {"true": "Be", "false": "Ki"}.get(value.lower(), value)


def game_settings(prefix: str) -> list[tuple[str, str]]:
    """Unreal GameUserSettings.ini: a legfrissebben módosított a prefixben."""
    path = _newest_settings_file(prefix)
    if not path:
        return []
    values = _read_ini(path)
    rows = []
    if "ResolutionSizeX" in values:
        rows.append(("Felbontás", f"{values['ResolutionSizeX']}×{values.get('ResolutionSizeY', '?')}"))
    scale = values.get("sg.ResolutionQuality")
    if scale:
        rows.append(("Render skála", "0 (automatikus / a felskálázó dönti el)"
                     if float_or(scale, -1) == 0 else f"{scale}%"))
    rows += [(label, _setting_value(key, values[key])) for key, label in SETTING_LABELS if key in values]
    rows += [(key, value) for key, value in values.items()
             if re.search(r"fsr|dlss|xess|upscal|superres|framegen", key, re.I)]
    rows.append(("Forrás", str(path)))
    return rows


def float_or(text: str, default: float) -> float:
    try:
        return float(text)
    except ValueError:
        return default


def _best_upscaler(pid, fsr):
    """A legmagasabb verziójú FSR-felskálázó DLL (pl. amit a Proton az OptiScaler mellé tett)."""
    versions = [fsr_version(pid, m)[0] for m in fsr if m.name.lower().startswith(
        "amd_fidelityfx_upscaler") and fsr_version(pid, m)[0]]
    return max(versions, key=lambda v: tuple(map(int, v.split("."))), default="")


def _verdict_optiscaler(out, pid, fsr, driver, optiscaler):
    best = _best_upscaler(pid, fsr)
    text = f"OptiScaler aktív ({optiscaler.version or '?'})."
    if best:
        text += (f" Elérhető felskálázó: FSR {best}, amit a Proton tett mellé. "
                 "A modellt az OptiScaler menüjében (Insert) választhatod ki.")
    out.append(("ok", text))
    if driver:
        out.append(("info", f"Az FSR {fsr_version(pid, driver)[0] or '4.x'} driver DLL is be van "
                            "töltve (a Proton FSR 4 upgrade-je)."))


def _verdict_driver(out, pid, driver, own_text, fsr4_gpu):
    version = fsr_version(pid, driver)[0] or "ismeretlen 4.x"
    if own_text:
        out.append(("ok", f"FSR upgrade betöltve: a játék saját FSR-je {own_text}, "
                          f"mellé be van töltve az FSR {version} driver DLL."))
    else:
        out.append(("info", f"Az FSR {version} driver DLL be van töltve, "
                            "de a játék saját FSR DLL-je nem látszik."))
    if not fsr4_gpu:
        out.append(("warn", "A GPU nem látszik RDNA 4-esnek, az FSR 4 nem biztos, hogy fut rajta."))


def _verdict_fsr(out, pid, mods, env, fsr4_gpu):
    """Az FSR-ről szóló sorok; visszaadja a betöltött OptiScaler modult (vagy None)."""
    upscalers = [m for m in mods if m.category == UPSCALER]
    driver = next((m for m in upscalers if m.name.lower() == "amdxcffx64.dll"), None)
    fsr = [m for m in upscalers if is_dll("FSR", m.name)]
    own_text = ", ".join(sorted({fsr_version(pid, m)[0] or "?" for m in fsr if m.origin == "Játék"}))
    optiscaler = next((m for m in mods if m.label == "OptiScaler"), None)
    requested = (env.get("PROTON_FSR4_UPGRADE", "0") not in ("", "0")
                 or "fsr4" in env.get("WINE_UPSCALER_REPLACE", ""))
    if optiscaler:
        _verdict_optiscaler(out, pid, fsr, driver, optiscaler)
    elif driver:
        _verdict_driver(out, pid, driver, own_text, fsr4_gpu)
    elif own_text:
        out.append(("info", f"A játék saját FSR-je van betöltve ({own_text}), FSR 4 driver-csere nincs."))
        if requested:
            out.append(("warn", "Az FSR 4 upgrade kérve van a Protontól, de a DLL nincs betöltve. "
                                "Lehet, hogy az FSR nincs kiválasztva a játékban, vagy 3.1-nél régebbi."))
    elif requested:
        out.append(("warn", "Az FSR 4 upgrade be van állítva, de FSR DLL nincs betöltve."))
    return optiscaler


def _verdict_others(out, mods, upscalers, optiscaler):
    for title in ("DLSS", "XeSS"):
        module = next((m for m in upscalers if is_dll(title, m.name)), None)
        if module:
            out.append(("info", f"{title} {module.version or '?'} is be van töltve."))
    for module in mods:
        if module.label in ("ReShade", "Special K") or (module.label == "OptiScaler"
                                                         and module is not optiscaler):
            out.append(("info", f"{module.label} aktív ({module.name} {module.version})."))
    if any(m.category == FRAMEGEN for m in mods):
        out.append(("info", "Frame generation DLL be van töltve; hogy be is van-e kapcsolva, "
                            "az innen nem látszik."))
    if upscalers:
        out.append(("info", "A betöltött DLL azt mutatja, mi érhető el. Hogy épp melyik felskálázó "
                            "aktív, azt a játék menüje vagy FSR 4-nél a PROTON_FSR4_INDICATOR=1 "
                            "vízjele mutatja meg."))
    else:
        out.append(("info", "Nincs ismert felskálázó DLL betöltve. A játékba fordított FSR 1/2, TSR "
                            "vagy TAAU DLL-ből nem látszik."))


def build_verdict(report: Report, pid: int, env: dict[str, str], fsr4_gpu: bool) -> None:
    if report.game.kind == "Natív" and not any(m.name.lower().endswith(".dll") for m in report.modules):
        # Natív Linux-játék: nincs DLL, a Proton FSR 4-cseréje és az OptiScaler nem értelmezhető.
        report.verdict.append(("info", "Natív Linux-játék (nem Proton/Wine alatt fut). A Proton "
                                       "FSR 4-cseréje és az OptiScaler itt nem használható; a "
                                       "felskálázó, ha van, a játékba van fordítva."))
        return
    upscalers = [m for m in report.modules if m.category == UPSCALER]
    optiscaler = _verdict_fsr(report.verdict, pid, report.modules, env, fsr4_gpu)
    _verdict_others(report.verdict, report.modules, upscalers, optiscaler)


COMPONENT_CATEGORIES = (OVERLAY, "Anti-cheat", "Platform", "Hang", "Fizika", "Videó", "Diagnosztika",
                        "Késleltetés")


def _prefix_and_proton(env):
    """(a Wine-prefix valódi útvonala, a Proton mappája) a folyamat környezetéből."""
    prefix = env.get("STEAM_COMPAT_DATA_PATH", "")
    if prefix and os.path.isdir(os.path.join(prefix, "pfx")):
        prefix = os.path.join(prefix, "pfx")
    prefix = prefix or env.get("WINEPREFIX", "")
    # A pfx lehet szimbolikus link (umu), a memóriatérkép viszont valódi útvonalat mutat.
    prefix = os.path.realpath(prefix) if prefix else ""
    tools = env.get("PROTONPATH") or env.get("STEAM_COMPAT_TOOL_PATHS", "").split(":")[0]
    proton = tools.rstrip("/") if tools and os.path.isfile(os.path.join(tools, "proton")) else ""
    return prefix, proton


def _launcher_name(env, prefix):
    if any(k.startswith("HEROIC") for k in env) or "/Heroic/" in prefix:
        return "Heroic"
    if any(k.startswith("LUTRIS") for k in env):
        return "Lutris"
    if env.get("SteamAppId", "").isdigit() and env["SteamAppId"] != "0":
        return "Steam"
    return ""


def _display_server(names):
    if "winewayland.drv" in names or "winewayland.so" in names:
        return "Wayland"
    if "winex11.drv" in names or "winex11.so" in names:
        return "X11 / XWayland"
    return ""


def _game_rows(game, env, paths, names):
    """A „Játék” szakasz. paths: (prefix, Proton mappája, a futtatható fájl valódi útvonala)"""
    prefix, proton, exe_path = paths
    rows = [("Típus", game.kind), ("PID", str(game.pid)),
            ("Motor", detect_engine(names, local_path(game.pid, exe_path), exe_path)),
            ("Grafikai API", graphics_api(names, proton))]
    if proton:
        version = read_text(os.path.join(proton, "version")).split()
        rows.append(("Proton", f"{os.path.basename(proton)} ({version[-1] if version else '?'})"))
    launcher = _launcher_name(env, prefix)
    if launcher:
        rows.append(("Indító", launcher))
    display = _display_server(names)
    if display:
        rows.append(("Megjelenítés", display))
    return rows + [("Futtatható fájl", exe_path or game.exe), ("Prefix", prefix or "-"),
                   ("Parancssor", mask_args(cmdline(game.pid)))]


def _upscaler_rows(pid, modules):
    rows = []
    for module in modules:
        if module.category in (UPSCALER, FRAMEGEN):
            text = f"{module.label}, fájlverzió {module.version or '?'}"
            if re.match(r"amd|ffx", module.name, re.I) and "loader" not in module.name.lower():
                version, guess = fsr_version(pid, module)
                if version:
                    text += f" → FSR {version}" + (" (a DLL-ből kiolvasva)" if guess else "")
            rows.append((module.name, f"{text} [{module.origin}]"))
    return rows or [("-", "nincs")]


def _component_rows(modules):
    unique = {}
    for m in modules:
        if m.category in COMPONENT_CATEGORIES:
            unique.setdefault(m.label, []).append(f"{m.name} {m.version}".strip())
    return [(label, items[0] + (f"  (+{len(items) - 1} további)" if len(items) > 1 else ""))
            for label, items in unique.items()]


def _system_rows(gpus):
    rows = [("GPU", g) for g in gpus]
    if mesa_version():
        rows.append(("Mesa", mesa_version()))
    rows.append(("Kernel", os.uname().release))
    return rows


def _note_embedded(report, embedded, modules, folder_dlls=()):
    """A játékba fordított FSR a lista elejére; az ennek ellentmondó sorok kikerülnek.
    folder_dlls: a játék mappájában talált felskálázó DLL-ek (betöltve vagy sem)."""
    # Egy játékban lehet beépített FSR és a hivatalos DLL is (pl. Unity-port mellett
    # amd_fidelityfx_dx12.dll); a DLL-es utat a Proton FSR 4-re cserélheti.
    has_dll = any(is_dll("FSR", m.name) for m in [*modules, *folder_dlls])
    if any(m.label == "OptiScaler" for m in modules):
        note = ("Az OptiScaler ezt nem cseréli; a játék menüjében a DLSS vagy XeSS opciót "
                "választva viszont azt az OptiScaler FSR-re cseréli.")
    elif has_dll:
        note = ("Mellette FSR DLL is van: ha a játék azt használja, a Proton FSR 4-re cseréli. "
                "Hogy melyik fut, azt az FSR 4 jelző (PROTON_FSR4_INDICATOR=1) vízjele mutatja meg.")
    else:
        note = "Ez nem külön DLL, ezért a Proton nem tudja FSR 4-re cserélni."
    report.verdict.insert(0, ("info", f"A játékba fordított felskálázó: {', '.join(embedded)}. " + note))
    # Ha van FSR DLL, a „be van állítva, de nincs betöltve” figyelmeztetés továbbra is igaz.
    obsolete = (("Nincs ismert felskálázó DLL",) if has_dll
                else ("Az FSR 4 upgrade be van állítva, de FSR DLL", "Nincs ismert felskálázó DLL"))
    report.verdict[:] = [v for v in report.verdict if not v[1].startswith(obsolete)]


def analyze(game: Game) -> Report:
    pid = game.pid
    env = environ(pid)
    if not mapped_files(pid):
        raise RuntimeError("A folyamat már nem fut, vagy nem olvasható.")
    prefix, proton = _prefix_and_proton(env)
    # A futtatható fájl valódi (Linuxos) helye a memóriatérképből.
    base = re.split(r"[\\/]", game.exe)[-1].lower()
    exe_path = next((p for p in mapped_files(pid) if os.path.basename(p).lower() == base), "")
    root = game_root(exe_path, env)
    modules = load_modules(pid, prefix, proton, root)
    names = {m.name.lower() for m in modules}
    report = Report(game, modules=modules)

    gpus = gpu_names()
    build_verdict(report, pid, env, any(re.search(r"Navi 4\d", g) for g in gpus))
    report.sections.append(("Játék", _game_rows(game, env, (prefix, proton, exe_path), names)))
    report.sections.append(("Betöltött felskálázók", _upscaler_rows(pid, modules)))
    found, _complete, anticheat = find_upscalers(root)
    unused = sorted({(m.name, f"{m.label}, {m.version or '?'}") for m in found
                     if m.name.lower() not in names})
    if unused:
        report.sections.append(("A játék mappájában van, de nincs betöltve", unused))
    components = _component_rows(modules)
    if components:
        report.sections.append(("Egyéb komponensek", components))
    settings = game_settings(prefix)
    if settings:
        report.sections.append(("Mentett beállítások (kilépésig elavult lehet)", settings))
    report.sections.append(("Rendszer", _system_rows(gpus)))

    embedded = embedded_upscalers(root)
    if embedded:
        _note_embedded(report, embedded, modules, found)
    if anticheat:
        report.verdict.append(("warn", f"Anti-cheat a játék mappájában: {', '.join(anticheat)}."))
    report.target = indicator.find_target(env, exe_path) if proton else None
    report.switches = switch_info(proton, report.target,
                                  [m for m in modules if m.category in (UPSCALER, FRAMEGEN)] + found,
                                  anticheat, embedded)
    report.env = sorted((k, "***" if SECRET.search(k) else v) for k, v in env.items()
                        if k.startswith(ENV_PREFIXES))
    return report


def report_text(report: Report, all_modules: bool = False) -> str:
    lines = [report.game.name, "=" * len(report.game.name), ""]
    marks = {"ok": "[OK]", "warn": "[!]", "info": "[i]"}
    lines += [f"{marks[level]} {text}" for level, text in report.verdict]
    live = live_stats(report.game.pid)
    for title, rows in report.sections + ([("Pillanatnyi állapot", live)] if live else []):
        lines += ["", title, "-" * len(title)]
        lines += [f"{key}: {value}" for key, value in rows]
    modules = [m for m in report.modules if all_modules or m.category != SYSTEM]
    title = f"Modulok ({len(modules)} / {len(report.modules)})"
    lines += ["", title, "-" * len(title)]
    lines += [f"{m.name}  {m.version or '-'}  [{m.category}; {m.origin}]" for m in modules]
    lines += ["", "Környezeti változók", "-------------------"]
    lines += [f"{k}={v}" for k, v in report.env]
    return "\n".join(lines) + "\n"
