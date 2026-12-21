"""Futó játékok keresése a /proc alapján (csak olvas)."""

import os
import re
from dataclasses import dataclass
from pathlib import Path

import indicator
from catalog import GRAPHICS_DLL, IGNORED_EXE, WIN_EXE
from proc import environ, iter_processes, mapped_files, read_text
from system import process_vram

# Launcher nélkül indított natív játék: ennyi VRAM felett játéknak számít (a böngésző, a
# Discord vagy a terminál jóval kevesebbet foglal).
NATIVE_VRAM = 512 << 20
# Verziómappa, pl. versions/bd66bedcb0c3-e2a33b7c: nem a játék neve.
HASH_DIR = re.compile(r"[0-9a-f]{8,}([-_.][0-9a-f]{6,})*", re.I)


@dataclass
class Game:
    pid: int
    name: str
    exe: str        # ahogy a folyamat látja
    kind: str       # "Proton/Wine" vagy "Natív"


def steam_name(env: dict[str, str]) -> str:
    appid = env.get("SteamAppId") or env.get("SteamGameId") or ""
    install = env.get("STEAM_COMPAT_INSTALL_PATH", "")
    if appid.isdigit() and appid != "0" and "/steamapps/common/" in install:
        acf = Path(install.split("/common/")[0]) / f"appmanifest_{appid}.acf"
        match = re.search(r'"name"\s+"([^"]+)"', read_text(acf))
        if match:
            return match.group(1)
    return ""


def name_from_path(exe: str) -> str:
    parts = [p for p in re.split(r"[\\/]", exe) if p]
    lower = [p.lower() for p in parts]
    if "common" in lower[:-2]:
        return parts[lower.index("common") + 1]
    if "binaries" in lower:                      # Unreal: <gyökér>/<projekt>/Binaries/Win64
        i = lower.index("binaries")
        if i >= 2:
            return parts[i - 2]
    generic = {"bin", "x64", "win64", "game", "binaries", "retail", "bin64", "versions", "current",
               "release", "target", "build"}
    for part in reversed(parts[:-1]):
        if part.lower() not in generic and not part.endswith(":") and not HASH_DIR.fullmatch(part):
            return part
    return parts[-1] if parts else exe


def drop_launcher_stubs(candidates: list[tuple[Game, str, bool]]) -> list[Game]:
    """Ha egy prefixben több Windows-folyamat fut (pl. Unreal indító + a valódi játék),
    csak a grafikát betöltőket tartja meg. candidates: [(Game, prefix, betölt-e grafikát)]"""
    by_prefix: dict[str, list[tuple[Game, bool]]] = {}
    for game, prefix, graphics in candidates:
        by_prefix.setdefault(prefix, []).append((game, graphics))
    kept = []
    for prefix, items in by_prefix.items():
        drawing = [game for game, graphics in items if graphics]
        kept += drawing if prefix and drawing else [game for game, _ in items]
    return kept


def find_games() -> list[Game]:
    games, windows = [], []
    for pid, _comm, raw in iter_processes():
        args = [a.decode("utf-8", "replace") for a in raw if a]
        if not args:
            continue
        if WIN_EXE.match(args[0]):
            base = re.split(r"[\\/]", args[0])[-1]
            if IGNORED_EXE.search(base) or re.match(r"^c:[\\/]windows[\\/]", args[0], re.I):
                continue
            # Az umu/proton indítók parancssora Linux-útvonallal kezdődik, ide nem jutnak.
            env = environ(pid)
            name = steam_name(env) or name_from_path(args[0])
            prefix = os.path.realpath(env.get("STEAM_COMPAT_DATA_PATH") or env.get("WINEPREFIX") or "/")
            graphics = any(GRAPHICS_DLL.search(p) for p in mapped_files(pid))
            windows.append((Game(pid, name, args[0], "Proton/Wine"), prefix if prefix != "/" else "",
                            graphics))
            continue
        env = environ(pid)
        appid = env.get("SteamAppId", "0")
        launched = appid not in ("", "0") or "HEROIC_APP_NAME" in env
        # Launcher nélkül: csak a rendszeren kívül telepített, sok VRAM-ot foglaló program
        # (az Electron/Chromium segédfolyamatai --type= kapcsolót kapnak).
        if not launched and any(a.startswith("--type=") for a in args):
            continue
        try:
            exe = os.readlink(f"/proc/{pid}/exe")
        except OSError:
            continue
        if re.match(r"^(/run/host)?/(usr|bin|lib)", exe) or re.search(
                r"pressure-vessel|compatibilitytools|/Proton|ubuntu12_|steamrt|/heroic", exe):
            continue
        if not launched and re.match(r"^/(opt|app|snap|nix)/", exe):
            continue
        if any(re.search(r"/lib(vulkan|GL|GLX|EGL)\.so", p) for p in mapped_files(pid)) and (
                launched or process_vram(pid) >= NATIVE_VRAM):
            games.append(Game(pid, steam_name(env) or name_from_path(exe), exe, "Natív"))
    games += drop_launcher_stubs(windows)
    return sorted(games, key=lambda g: (g.name.lower(), g.pid))


def running_targets() -> list[tuple[Game, indicator.Target | None, str]]:
    """A futó játékok a launcher-bejegyzésükkel: [(Game, target vagy None, prefix)]"""
    out = []
    for game in find_games():
        env = environ(game.pid)
        base = re.split(r"[\\/]", game.exe)[-1].lower()
        exe_path = next((p for p in mapped_files(game.pid)
                         if os.path.basename(p).lower() == base), "")
        prefix = env.get("STEAM_COMPAT_DATA_PATH") or env.get("WINEPREFIX") or ""
        out.append((game, indicator.find_target(env, exe_path), prefix))
    return out
