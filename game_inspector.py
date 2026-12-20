#!/usr/bin/env python3
"""Game Inspector - mit tölt be és mit használ egy éppen futó játék?

GUI:          game_inspector.py
Lista:        game_inspector.py --list
Jelentés:     game_inspector.py --pid 1234   (vagy --first)
JSON:         game_inspector.py --pid 1234 --json
Telepítettek: game_inspector.py --installed

A futó játékhoz nem nyúl hozzá, csak olvas. Egyedül az FSR 4 jelző kapcsolója ír:
a Heroic vagy a Steam játékonkénti beállításába (lásd indicator.py).
"""

import argparse
import contextlib
import html
import json
import mmap
import os
import re
import struct
import subprocess
import sys
import threading
import time
from dataclasses import asdict, dataclass, field
from functools import lru_cache
from pathlib import Path

import indicator
import library
import perf
import restart

# --------------------------------------------------------------------------
# Ismert modulok: (regex a kisbetűs fájlnévre, kategória, megnevezés)
# --------------------------------------------------------------------------
UPSCALER, FRAMEGEN = "Felskálázó", "Frame generation"
GRAPHICS, OVERLAY, SYSTEM = "Grafikai API", "Overlay / mod", "Rendszer"
KNOWN = [
    (r"amdxcffx64\.dll", UPSCALER, "AMD FSR 4 driver DLL"),
    (r"amd_fidelityfx_upscaler_.*\.dll", UPSCALER, "AMD FSR felskálázó"),
    (r"amd_fidelityfx_framegeneration_.*\.dll", FRAMEGEN, "AMD FSR frame generation"),
    (r"amd_fidelityfx_loader_.*\.dll", UPSCALER, "AMD FidelityFX betöltő"),
    (r"amd_fidelityfx_(dx12|vk)\.dll", UPSCALER, "AMD FSR 3.1 (felskálázó + FG)"),
    (r"ffx_frameinterpolation.*\.dll", FRAMEGEN, "AMD FSR 3 frame interpolation"),
    (r"ffx_fsr.*\.dll", UPSCALER, "AMD FSR 2/3"),
    (r"nvngx_dlssg\.dll", FRAMEGEN, "NVIDIA DLSS Frame Generation"),
    (r"nvngx_dlssd\.dll", UPSCALER, "NVIDIA DLSS Ray Reconstruction"),
    (r"nvngx_dlss\.dll", UPSCALER, "NVIDIA DLSS Super Resolution"),
    (r"_?nvngx\.dll", UPSCALER, "NVIDIA NGX betöltő"),
    (r"sl\.dlss_g\.dll", FRAMEGEN, "Streamline DLSS-G"),
    (r"sl\..*\.dll", UPSCALER, "NVIDIA Streamline"),
    (r"libxess_fg\.dll", FRAMEGEN, "Intel XeSS Frame Generation"),
    (r"libxess.*\.dll", UPSCALER, "Intel XeSS"),
    (r"libxell\.dll", "Késleltetés", "Intel XeLL"),
    (r"d3d12(core)?\.dll", GRAPHICS, "Direct3D 12"),
    (r"d3d11\.dll", GRAPHICS, "Direct3D 11"),
    (r"d3d10(core|_1)?\.dll", GRAPHICS, "Direct3D 10"),
    (r"d3d9\.dll", GRAPHICS, "Direct3D 9"),
    (r"d3d8\.dll", GRAPHICS, "Direct3D 8"),
    (r"dxgi\.dll", GRAPHICS, "DXGI"),
    (r"amdxc64\.dll", GRAPHICS, "AMD D3D bővítmények (Proton)"),
    (r"nvapi64\.dll", GRAPHICS, "NVAPI"),
    (r"(opengl32|vulkan-1|winevulkan)\.dll", GRAPHICS, "OpenGL / Vulkan"),
    (r"libvulkan_.*\.so.*", GRAPHICS, "Vulkan driver"),
    (r"libgallium.*\.so.*", GRAPHICS, "Mesa Gallium"),
    (r"libmangohud.*\.so.*", OVERLAY, "MangoHud"),
    (r"libvkbasalt.*\.so.*", OVERLAY, "vkBasalt"),
    (r"liblsfg-vk.*\.so.*", OVERLAY, "Lossless Scaling FG (lsfg-vk)"),
    (r"gameoverlayrenderer.*", OVERLAY, "Steam overlay"),
    (r"libvklayer_.*gamescope.*\.so.*", OVERLAY, "gamescope WSI"),
    (r"optiscaler.*\.dll", OVERLAY, "OptiScaler"),
    (r"(easyanticheat|eac).*", "Anti-cheat", "Easy Anti-Cheat"),
    (r"beclient.*\.dll", "Anti-cheat", "BattlEye"),
    (r"steam_api(64)?\.dll|libsteam_api\.so", "Platform", "Steamworks"),
    (r"eossdk.*", "Platform", "Epic Online Services"),
    (r"galaxy(64)?\.dll", "Platform", "GOG Galaxy"),
    (r"gfsdk_aftermath.*\.dll", "Diagnosztika", "NVIDIA Aftermath"),
    (r"physx.*\.dll", "Fizika", "PhysX"),
    (r"(ak[A-Za-z]+|wwise.*)\.dll", "Hang", "Wwise"),
    (r"fmod.*", "Hang", "FMOD"),
    (r"bink2w64\.dll", "Videó", "Bink Video"),
    (r"unityplayer\.(dll|so)", "Motor", "Unity"),
]
KNOWN = [(re.compile(p + r"\Z", re.I), category, label) for p, category, label in KNOWN]

ENV_PREFIXES = (
    "PROTON", "WINE", "DXVK", "VKD3D", "MESA", "RADV", "AMD_", "ACO_", "VK_",
    "MANGOHUD", "ENABLE_", "DISABLE_", "GAMESCOPE", "STEAM_COMPAT", "SteamAppId",
    "SteamGameId", "UMU", "GAMEID", "STORE", "HEROIC", "LUTRIS", "LSFG",
    "OPTISCALER", "SDL_", "__GL", "LD_PRELOAD", "DRI_PRIME", "FSR_",
)
SECRET = re.compile(r"(auth|token|passw|secret|ticket|credential|api_?key|login)", re.I)
MODULE_RE = re.compile(r"\.(dll|exe|drv|sys|asi|ocx|cpl|ax|acm)$|\.so(\.[\w.]+)?$", re.I)
WIN_EXE = re.compile(r"^[A-Za-z]:[\\/].*\.exe$", re.I)
IGNORED_EXE = re.compile(
    r"(crash|redist|setup|unins|webhelper|launcherhelper|prereq)"
    r"|^(umu|steam|explorer|services|winedevice|plugplay|svchost|rpcss|tabtip|"
    r"conhost|start|wineboot|rundll32|xalia|iexplore|cmd|steamservice|"
    r"epicgameslauncher|eosoverlayrenderer.*)\.exe$", re.I)


@dataclass
class Game:
    pid: int
    name: str
    exe: str        # ahogy a folyamat látja
    kind: str       # "Proton/Wine" vagy "Natív"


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
    verdict: list = field(default_factory=list)    # (szint, szöveg): ok/warn/info
    sections: list = field(default_factory=list)   # (cím, [(kulcs, érték)])
    modules: list = field(default_factory=list)
    env: list = field(default_factory=list)
    target: dict | None = None      # launcher-bejegyzés a kapcsolókhoz
    switches: dict = field(default_factory=dict)   # lásd switch_info()


# --------------------------------------------------------------------------
# /proc segédek
# --------------------------------------------------------------------------
def read_bytes(path):
    try:
        with open(path, "rb") as f:
            return f.read()
    except OSError:
        return b""


def read_text(path):
    return read_bytes(path).decode("utf-8", "replace").strip()


def cmdline(pid):
    raw = read_bytes(f"/proc/{pid}/cmdline").decode("utf-8", "replace")
    return [a for a in raw.split("\0") if a]


def environ(pid):
    out = {}
    for item in read_bytes(f"/proc/{pid}/environ").decode("utf-8", "replace").split("\0"):
        key, sep, value = item.partition("=")
        if sep:
            out[key] = value
    return out


def mapped_files(pid):
    """A folyamatba leképezett fájlok, betöltési cím szerinti sorrendben."""
    seen = {}
    for line in read_bytes(f"/proc/{pid}/maps").decode("utf-8", "replace").splitlines():
        parts = line.split(None, 5)
        if len(parts) == 6 and parts[5].startswith("/"):
            seen.setdefault(parts[5].removesuffix(" (deleted)"))
    return list(seen)


def local_path(pid, path):
    """Konténerben futó folyamat fájlja -> innen is olvasható útvonal."""
    for candidate in (f"/proc/{pid}/root{path}", path, path.removeprefix("/run/host")):
        if os.path.isfile(candidate):
            return candidate
    return ""


def mask_args(args):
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


# --------------------------------------------------------------------------
# PE (Windows) fájlok verzióadatai
# --------------------------------------------------------------------------
def pe_info(path):
    try:
        st = os.stat(path)
    except OSError:
        return {}
    return _pe_info(path, st.st_ino, st.st_mtime_ns, st.st_size)


@lru_cache(maxsize=4096)
def _pe_info(path, _ino, _mtime, size):
    if size < 256:
        return {}
    try:
        with open(path, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
            if m[:2] != b"MZ":
                return {}
            pe = struct.unpack_from("<I", m, 0x3C)[0]
            if m[pe:pe + 4] != b"PE\0\0":
                return {}
            nsect, opt_size = struct.unpack_from("<H12xH", m, pe + 6)
            table = pe + 24 + opt_size
            # Az erőforrások helyét a fejléc adja meg (védett exe-nél nem a .rsrc szekció).
            dirs = pe + 24 + (112 if m[pe + 24:pe + 26] == b"\x0b\x02" else 96)
            res_rva, res_size = struct.unpack_from("<II", m, dirs + 2 * 8)
            rsrc = b""
            for i in range(nsect):
                rva, raw_size, raw_off = struct.unpack_from("<III", m, table + 40 * i + 12)
                if res_rva and rva <= res_rva < rva + raw_size:
                    start = raw_off + res_rva - rva
                    rsrc = m[start:start + min(res_size, raw_off + raw_size - start)]
                    break
            return version_resource(rsrc)
    except (OSError, ValueError, struct.error):
        return {}


def version_resource(rsrc):
    start = rsrc.find("VS_VERSION_INFO".encode("utf-16le"))
    if start < 0:
        return {}
    data = rsrc[start:start + 16384]
    info = {}
    fixed = data.find(b"\xbd\x04\xef\xfe")
    if 0 <= fixed <= len(data) - 16:
        hi, lo = struct.unpack_from("<II", data, fixed + 8)
        info["version"] = f"{hi >> 16}.{hi & 0xFFFF}.{lo >> 16}.{lo & 0xFFFF}"
    for key in ("FileDescription", "ProductName", "ProductVersion", "OriginalFilename"):
        # A megelőző kulcsvég miatt a teljes, nullával zárt kulcsot keressük.
        needle = (key + "\0").encode("utf-16le")
        pos = data.find(needle)
        if pos >= 0:
            text = data[pos + len(needle):pos + len(needle) + 512].decode("utf-16le", "ignore")
            # legfeljebb egy kitöltő null van a kulcs és az érték között
            info[key] = text.removeprefix("\0").split("\0")[0].strip()
    return info


def scan_file(path, pattern):
    """Egyedi regex-találatok egy fájlban (mmap-pel, gyorsítótárazva)."""
    try:
        st = os.stat(path)
    except OSError:
        return ()
    return _scan_file(path, pattern, st.st_ino, st.st_mtime_ns, st.st_size)


@lru_cache(maxsize=256)
def _scan_file(path, pattern, _ino, _mtime, size):
    if not size:
        return ()
    try:
        with open(path, "rb") as f, mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as m:
            return tuple(sorted({x.group(0) for x in re.finditer(pattern, m)}))
    except (OSError, ValueError):
        return ()


def embedded_fsr(path, major):
    """A DLL-be fordított legmagasabb FSR verzió, pl. '4.1.1' (becslés)."""
    pattern = rb"(?<![\d.])" + str(major).encode() + rb"\.\d\.\d{1,2}(?![\d.])"
    found = [tuple(map(int, x.split(b"."))) for x in scan_file(path, pattern)]
    return ".".join(map(str, max(found))) if found else ""


# --------------------------------------------------------------------------
# Futó játékok keresése
# --------------------------------------------------------------------------
def steam_name(env):
    appid = env.get("SteamAppId") or env.get("SteamGameId") or ""
    install = env.get("STEAM_COMPAT_INSTALL_PATH", "")
    if appid.isdigit() and appid != "0" and "/steamapps/common/" in install:
        acf = Path(install.split("/common/")[0]) / f"appmanifest_{appid}.acf"
        match = re.search(r'"name"\s+"([^"]+)"', read_text(acf))
        if match:
            return match.group(1)
    return ""


def name_from_path(exe):
    parts = [p for p in re.split(r"[\\/]", exe) if p]
    lower = [p.lower() for p in parts]
    if "common" in lower[:-2]:
        return parts[lower.index("common") + 1]
    if "binaries" in lower:                      # Unreal: <gyökér>/<projekt>/Binaries/Win64
        i = lower.index("binaries")
        if i >= 2:
            return parts[i - 2]
    generic = {"bin", "x64", "win64", "game", "binaries", "retail", "bin64"}
    for part in reversed(parts[:-1]):
        if part.lower() not in generic and not part.endswith(":"):
            return part
    return parts[-1] if parts else exe


GRAPHICS_DLL = re.compile(r"/(d3d(8|9|10core|11|12|12core)|dxgi|vulkan-1|opengl32)\.dll$", re.I)


def drop_launcher_stubs(candidates):
    """Ha egy prefixben több Windows-folyamat fut (pl. Unreal indító + a valódi játék),
    csak a grafikát betöltőket tartja meg. candidates: [(Game, prefix, betölt-e grafikát)]"""
    by_prefix = {}
    for game, prefix, graphics in candidates:
        by_prefix.setdefault(prefix, []).append((game, graphics))
    kept = []
    for prefix, items in by_prefix.items():
        drawing = [game for game, graphics in items if graphics]
        kept += drawing if prefix and drawing else [game for game, _ in items]
    return kept


def find_games():
    games, uid, windows = [], os.getuid(), []
    for entry in os.scandir("/proc"):
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        try:
            if entry.stat().st_uid != uid:
                continue
        except OSError:
            continue
        args = cmdline(pid)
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
        if appid in ("", "0") and "HEROIC_APP_NAME" not in env:
            continue
        try:
            exe = os.readlink(f"/proc/{pid}/exe")
        except OSError:
            continue
        if re.match(r"^(/run/host)?/(usr|bin|lib)", exe) or re.search(
                r"pressure-vessel|compatibilitytools|/Proton|ubuntu12_|steamrt|/heroic", exe):
            continue
        if any(re.search(r"/lib(vulkan|GL|GLX|EGL)\.so", p) for p in mapped_files(pid)):
            games.append(Game(pid, steam_name(env) or name_from_path(exe), exe, "Natív"))
    games += drop_launcher_stubs(windows)
    return sorted(games, key=lambda g: (g.name.lower(), g.pid))


# --------------------------------------------------------------------------
# Rendszer- és futási adatok
# --------------------------------------------------------------------------
@lru_cache(maxsize=1)
def gpu_names():
    try:
        out = subprocess.run(["lspci"], capture_output=True, text=True, timeout=5, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    return [line.split(": ", 1)[1] for line in out.splitlines()
            if re.search(r"VGA|3D controller|Display controller", line) and ": " in line]


@lru_cache(maxsize=1)
def mesa_version():
    try:
        out = subprocess.run(["pacman", "-Q", "mesa"], capture_output=True, text=True,
                             timeout=5, check=False).stdout.split()
        return out[1] if len(out) > 1 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def fmt_bytes(n):
    return f"{n / 2**30:.1f} GiB" if n >= 2**30 else f"{n / 2**20:.0f} MiB"


def process_vram(pid):
    clients = {}
    try:
        fds = os.listdir(f"/proc/{pid}/fdinfo")
    except OSError:
        return 0
    for fd in fds:
        try:                                      # csak a GPU-eszközök fdinfo-ja érdekes
            if not os.readlink(f"/proc/{pid}/fd/{fd}").startswith("/dev/dri/"):
                continue
        except OSError:
            continue
        text = read_text(f"/proc/{pid}/fdinfo/{fd}")
        client = re.search(r"^drm-client-id:\s*(\d+)", text, re.M)
        mem = (re.search(r"^drm-resident-vram\d*:\s*(\d+)\s*(\w*)", text, re.M)
               or re.search(r"^drm-memory-vram\d*:\s*(\d+)\s*(\w*)", text, re.M))
        if client and mem:
            unit = {"KiB": 2**10, "MiB": 2**20}.get(mem.group(2), 1)
            clients[client.group(1)] = int(mem.group(1)) * unit
    return sum(clients.values())


def live_stats(pid):
    """Gyorsan változó adatok; None, ha a folyamat már nem fut."""
    status = read_text(f"/proc/{pid}/status")
    stat = read_text(f"/proc/{pid}/stat")
    if not status or not stat:
        return None
    rows = []
    started = int(stat.rsplit(")", 1)[1].split()[19]) / os.sysconf("SC_CLK_TCK")
    seconds = max(0, int(time.clock_gettime(time.CLOCK_BOOTTIME) - started))
    rows.append(("Futási idő", f"{seconds // 3600}:{seconds // 60 % 60:02}:{seconds % 60:02}"))
    rss = re.search(r"VmRSS:\s*(\d+)", status)
    if rss:
        rows.append(("RAM", fmt_bytes(int(rss.group(1)) * 1024)))
    vram = process_vram(pid)
    if vram:
        rows.append(("VRAM (a játéké)", fmt_bytes(vram)))
    for dev in perf.card_devices():
        busy, total = read_text(dev / "gpu_busy_percent"), read_text(dev / "mem_info_vram_total")
        if busy and total:
            used = int(read_text(dev / "mem_info_vram_used") or 0)
            rows.append(("GPU terhelés", f"{busy}%  (VRAM összesen {fmt_bytes(used)}"
                                         f" / {fmt_bytes(int(total))})"))
    return rows


# --------------------------------------------------------------------------
# Elemzés
# --------------------------------------------------------------------------
def module_origin(path, prefix, proton, root):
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


def game_root(exe_path, env):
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


def classify(module, info):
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


def load_modules(pid, prefix, proton, root):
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


def fsr_version(pid, module):
    """(verzió, becsült-e) egy AMD FSR DLL-hez."""
    return fsr_file_version(module.name, local_path(pid, module.path), module.version)


def fsr_file_version(name, path, version):
    name = name.lower()
    if name == "amdxcffx64.dll":
        return embedded_fsr(path, 4), True
    if re.match(r"amd_fidelityfx_(dx12|vk)\.dll", name):
        return embedded_fsr(path, 3), True
    return ".".join(version.split(".")[:3]), False


ANTICHEAT = [
    (re.compile(r"(easyanticheat.*|start_protected_game)(\.(exe|dll|sys))?\Z", re.I), "Easy Anti-Cheat"),
    (re.compile(r"(beservice(_x64)?\.exe|beclient(_x64)?\.dll|battleye.*)\Z", re.I), "BattlEye"),
]


def find_upscalers(root, max_dirs=20000):
    """(a mappában lévő felskálázó DLL-ek, végigért-e a keresés, talált anti-cheat rendszerek)"""
    found, anticheat = [], set()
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


EMBEDDED_MARKERS = rb"Fsr3Upscaler|FSR3UPSCALER_|ffxFsr3|Fsr2Context|FFX_FSR2_|ffxFsr2"
SKIP_EXE = re.compile(r"(crash|redist|setup|unins|launcher|prereq|vc_?redist|dxsetup)", re.I)


def embedded_upscalers(root, min_exe=30 * 2**20, max_depth=5):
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
def proton_features(proton_dir):
    """Mely kapcsolókat ismeri ez a Proton (a szkriptjéből)."""
    script = read_bytes(os.path.join(proton_dir, "proton")) if proton_dir else b""
    return frozenset(var for var in indicator.LABELS if var.encode() in script)


@lru_cache(maxsize=1)
def optiscaler_version():
    """A Proton által legutóbb letöltött OptiScaler-lista legújabb verziója."""
    path = Path.home() / ".cache/protonfixes/upscalers/manifest.json"
    try:
        items = json.loads(path.read_text(encoding="utf-8")).get("optiscaler", [])
        return [i["version"] for i in items if not i.get("is_dev_file")][-1]
    except (OSError, ValueError, KeyError, IndexError, AttributeError):
        return ""


def switch_info(proton_dir, target, modules, anticheat, embedded=()):
    """A kapcsolók állapota egy játékhoz:
    blocked: {változó: miért nem kapcsolható vagy None}, opti: rövid értékelés,
    warning: megerősítést kérő figyelmeztetés, hint: tájékoztatás."""
    supported = proton_features(proton_dir)
    blocked = {}
    for var in indicator.LABELS:
        if not target:
            blocked[var] = "nem azonosítható a játék Steam- vagy Heroic-bejegyzése."
        elif var not in supported:
            blocked[var] = "a beállított Proton nem ismeri (Proton-CachyOS vagy GE-Proton kell)."
        else:
            blocked[var] = None
    names = {m.name.lower() for m in modules}
    inputs = [title for title, regex in (
        ("DLSS", r"nvngx_dlss\.dll"), ("XeSS", r"libxess(_dx11)?\.dll"),
        ("FSR 3.1+", r"amd_fidelityfx_(dx12|vk|upscaler_dx12)\.dll"), ("FSR 2/3", r"ffx_fsr.*"))
        if any(re.match(regex + r"\Z", n) for n in names)]
    warning = hint = ""
    if anticheat:
        warning = (f"A játékban anti-cheat van ({', '.join(anticheat)}). Az OptiScaler a játékba "
                   "töltődik, ezért online módban kitiltást okozhat. Csak offline használd.")
    if not inputs and embedded:
        hint = (f"Csak a játékba fordított {', '.join(embedded)} van; ezt az OptiScaler "
                "valószínűleg nem tudja lecserélni.")
    elif not inputs:
        hint = ("Nem látszik DLSS, XeSS vagy FSR DLL. Az OptiScaler csak akkor ér valamit, ha a "
                "játék menüjében van ilyen felskálázó (pl. beépített FSR 2/3).")
    elif embedded and not any(i.startswith("FSR") for i in inputs):
        hint = (f"A menüben látható FSR a játékba fordított {', '.join(embedded)}; az OptiScalert "
                f"a(z) {' vagy '.join(inputs)} opcióval használd, az FSR-t ez váltja ki.")
    if blocked[indicator.OPTISCALER] and target:
        opti = "Proton nem támogatja"
    elif anticheat:
        opti = "Anti-cheat!"
    elif inputs:
        opti = f"Kipróbálható ({', '.join(inputs)})"
    elif embedded:
        opti = "Valószínűleg nem (beépített FSR)"
    else:
        opti = "Nincs látható bemenet"
    return {"blocked": blocked, "opti": opti, "warning": warning, "hint": hint}


@dataclass
class InstalledReport:
    game: library.Installed
    root: str
    modules: list
    complete: bool
    fsr4: str           # cserélhető-e FSR 4-re
    anticheat: list = field(default_factory=list)
    target: dict | None = None
    switches: dict = field(default_factory=dict)
    embedded: list = field(default_factory=list)    # játékba fordított FSR

    def versions(self, pattern):
        found = set()
        for m in self.modules:
            if re.match(pattern, m.name, re.I):
                version = m.version
                if re.match(r"amd|ffx", m.name, re.I):
                    version = fsr_file_version(m.name, m.path, m.version)[0]
                found.add(version or "?")
        return ", ".join(sorted(found))


# A telepített játékok táblázatának DLL-oszlopai
INSTALLED_COLUMNS = [
    ("FSR", r"amd_fidelityfx_(upscaler_|dx12|vk)|ffx_fsr"), ("DLSS", r"nvngx_dlss\.dll"),
    ("XeSS", r"libxess(_dx11)?\.dll"),
    ("Frame gen", r"amd_fidelityfx_framegen|ffx_frameinterp|nvngx_dlssg|libxess_fg"),
]


def scan_installed():
    games, out = library.installed_games(), []
    executables = [g.executable for g in games if g.executable]
    for game in games:
        root = game.folder or game_root(game.executable, {})
        # Ha a becsült gyökérben más játék is van, túl magasra mentünk.
        if not game.folder and any(e != game.executable and e.startswith(root + "/")
                                   for e in executables):
            root = os.path.dirname(game.executable)
        modules, complete, anticheat = find_upscalers(root)
        names = " ".join(m.name.lower() for m in modules)
        if re.search(r"amd_fidelityfx_(upscaler_|loader_)?dx12\.dll", names):
            fsr4 = "Igen"
        elif "amd_fidelityfx_vk" in names:
            fsr4 = "Bizonytalan (Vulkan)"
        elif "ffx_fsr" in names:
            fsr4 = "Nem (régebbi FSR)"
        else:
            fsr4 = "Nincs FSR DLL"
        embedded = embedded_upscalers(root)
        if embedded and fsr4 == "Nincs FSR DLL":
            fsr4 = "Nem (beépített FSR)"
        target = ({"launcher": game.launcher.lower(), "id": game.app_id} if game.app_id else None)
        out.append(InstalledReport(game, root, modules, complete, fsr4, anticheat, target,
                                   switch_info(game.proton_dir, target, modules, anticheat, embedded),
                                   embedded))
    return out


def graphics_api(names, proton_dir):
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


def detect_engine(names, exe_local, exe_path):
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


def game_settings(prefix):
    """Unreal GameUserSettings.ini: a legfrissebben módosított a prefixben."""
    base = Path(prefix) / "drive_c/users" if prefix else None
    if not base or not base.is_dir():
        return []
    files = []
    for path in base.glob("*/AppData/Local/**/GameUserSettings.ini"):
        with contextlib.suppress(OSError):
            files.append((path.stat().st_mtime, path))
    if not files:
        return []
    path = max(files)[1]
    values = {}
    for line in read_text(path).splitlines():
        key, sep, value = line.partition("=")
        if sep:
            values[key.strip()] = value.strip()
    rows = []
    if "ResolutionSizeX" in values:
        rows.append(("Felbontás", f"{values['ResolutionSizeX']}×{values.get('ResolutionSizeY', '?')}"))
    scale = values.get("sg.ResolutionQuality")
    if scale:
        rows.append(("Render skála", "0 (automatikus / a felskálázó dönti el)"
                     if float_or(scale, -1) == 0 else f"{scale}%"))
    modes = {"0": "Teljes képernyő", "1": "Keret nélküli ablak", "2": "Ablakos"}
    for key, label in (("FullscreenMode", "Képernyőmód"), ("bUseVSync", "VSync"),
                       ("FrameRateLimit", "FPS limit"), ("bUseHDRDisplayOutput", "HDR"),
                       ("bUseDynamicResolution", "Dinamikus felbontás")):
        if key in values:
            value = values[key]
            if key == "FullscreenMode":
                value = modes.get(value, value)
            elif key == "FrameRateLimit":
                number = float_or(value, 0)
                value = f"{number:g}" if number else "nincs"
            else:
                value = {"true": "Be", "false": "Ki"}.get(value.lower(), value)
            rows.append((label, value))
    for key, value in values.items():
        if re.search(r"fsr|dlss|xess|upscal|superres|framegen", key, re.I):
            rows.append((key, value))
    rows.append(("Forrás", str(path)))
    return rows


def float_or(text, default):
    try:
        return float(text)
    except ValueError:
        return default


def build_verdict(report, pid, env, fsr4_gpu):
    out, mods = report.verdict, report.modules
    upscalers = [m for m in mods if m.category == UPSCALER]
    driver = next((m for m in upscalers if m.name.lower() == "amdxcffx64.dll"), None)
    fsr = [m for m in upscalers if re.match(r"amd_fidelityfx_(upscaler|dx12|vk)|ffx_fsr", m.name, re.I)]
    own = [m for m in fsr if m.origin == "Játék"]
    optiscaler = next((m for m in mods if m.label == "OptiScaler"), None)
    requested = (env.get("PROTON_FSR4_UPGRADE", "0") not in ("", "0")
                 or "fsr4" in env.get("WINE_UPSCALER_REPLACE", ""))

    own_text = ", ".join(sorted({fsr_version(pid, m)[0] or "?" for m in own}))
    if optiscaler:
        upscaler = [fsr_version(pid, m)[0] for m in fsr if m.name.lower().startswith(
            "amd_fidelityfx_upscaler") and fsr_version(pid, m)[0]]
        best = max(upscaler, key=lambda v: tuple(map(int, v.split("."))), default="")
        text = f"OptiScaler aktív ({optiscaler.version or '?'})."
        if best:
            text += (f" Elérhető felskálázó: FSR {best}, amit a Proton tett mellé. "
                     "A modellt az OptiScaler menüjében (Insert) választhatod ki.")
        out.append(("ok", text))
        if driver:
            out.append(("info", f"Az FSR {fsr_version(pid, driver)[0] or '4.x'} driver DLL is be van "
                                "töltve (a Proton FSR 4 upgrade-je)."))
    elif driver:
        version = fsr_version(pid, driver)[0] or "ismeretlen 4.x"
        if own:
            out.append(("ok", f"FSR upgrade betöltve: a játék saját FSR-je {own_text}, "
                              f"mellé be van töltve az FSR {version} driver DLL."))
        else:
            out.append(("info", f"Az FSR {version} driver DLL be van töltve, "
                                "de a játék saját FSR DLL-je nem látszik."))
        if not fsr4_gpu:
            out.append(("warn", "A GPU nem látszik RDNA 4-esnek, az FSR 4 nem biztos, hogy fut rajta."))
    elif own:
        out.append(("info", f"A játék saját FSR-je van betöltve ({own_text}), FSR 4 driver-csere nincs."))
        if requested:
            out.append(("warn", "Az FSR 4 upgrade kérve van a Protontól, de a DLL nincs betöltve. "
                                "Lehet, hogy az FSR nincs kiválasztva a játékban, vagy 3.1-nél régebbi."))
    elif requested:
        out.append(("warn", "Az FSR 4 upgrade be van állítva, de FSR DLL nincs betöltve."))

    for prefix_re, title in ((r"nvngx_dlss\.dll", "DLSS"), (r"libxess(_dx11)?\.dll", "XeSS")):
        module = next((m for m in upscalers if re.match(prefix_re, m.name, re.I)), None)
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


def analyze(game):
    pid = game.pid
    env = environ(pid)
    if not mapped_files(pid):
        raise RuntimeError("A folyamat már nem fut, vagy nem olvasható.")
    prefix = env.get("STEAM_COMPAT_DATA_PATH", "")
    if prefix and os.path.isdir(os.path.join(prefix, "pfx")):
        prefix = os.path.join(prefix, "pfx")
    prefix = prefix or env.get("WINEPREFIX", "")
    # A pfx lehet szimbolikus link (umu), a memóriatérkép viszont valódi útvonalat mutat.
    prefix = os.path.realpath(prefix) if prefix else ""
    tools = env.get("PROTONPATH") or env.get("STEAM_COMPAT_TOOL_PATHS", "").split(":")[0]
    proton = tools.rstrip("/") if tools and os.path.isfile(os.path.join(tools, "proton")) else ""

    # A futtatható fájl valódi (Linuxos) helye a memóriatérképből.
    base = re.split(r"[\\/]", game.exe)[-1].lower()
    exe_path = next((p for p in mapped_files(pid) if os.path.basename(p).lower() == base), "")
    root = game_root(exe_path, env)
    modules = load_modules(pid, prefix, proton, root)
    names = {m.name.lower() for m in modules}
    report = Report(game, modules=modules)

    gpus = gpu_names()
    build_verdict(report, pid, env, any(re.search(r"Navi 4\d", g) for g in gpus))

    rows = [("Típus", game.kind), ("PID", str(pid)),
            ("Motor", detect_engine(names, local_path(pid, exe_path), exe_path)),
            ("Grafikai API", graphics_api(names, proton))]
    if proton:
        version = read_text(os.path.join(proton, "version")).split()
        rows.append(("Proton", f"{os.path.basename(proton)} ({version[-1] if version else '?'})"))
    launcher = ("Heroic" if any(k.startswith("HEROIC") for k in env) or "/Heroic/" in prefix
                else "Lutris" if any(k.startswith("LUTRIS") for k in env)
                else "Steam" if env.get("SteamAppId", "").isdigit() and env["SteamAppId"] != "0"
                else "")
    if launcher:
        rows.append(("Indító", launcher))
    display = ("Wayland" if "winewayland.drv" in names or "winewayland.so" in names
               else "X11 / XWayland" if "winex11.drv" in names or "winex11.so" in names else "")
    if display:
        rows.append(("Megjelenítés", display))
    rows += [("Futtatható fájl", exe_path or game.exe), ("Prefix", prefix or "-"),
             ("Parancssor", mask_args(cmdline(pid)))]
    report.sections.append(("Játék", rows))

    rows = []
    for module in modules:
        if module.category in (UPSCALER, FRAMEGEN):
            text = f"{module.label}, fájlverzió {module.version or '?'}"
            if re.match(r"amd|ffx", module.name, re.I) and "loader" not in module.name.lower():
                version, guess = fsr_version(pid, module)
                if version:
                    text += f" → FSR {version}" + (" (a DLL-ből kiolvasva)" if guess else "")
            rows.append((module.name, f"{text} [{module.origin}]"))
    report.sections.append(("Betöltött felskálázók", rows or [("-", "nincs")]))
    found, _complete, anticheat = find_upscalers(root)
    unused = sorted({(m.name, f"{m.label}, {m.version or '?'}") for m in found
                     if m.name.lower() not in names})
    if unused:
        report.sections.append(("A játék mappájában van, de nincs betöltve", unused))

    rows = [(m.label, f"{m.name} {m.version}".strip()) for m in modules
            if m.category in (OVERLAY, "Anti-cheat", "Platform", "Hang", "Fizika",
                              "Videó", "Diagnosztika", "Késleltetés")]
    unique = {}
    for label, text in rows:
        unique.setdefault(label, []).append(text)
    if unique:
        report.sections.append(("Egyéb komponensek", [
            (label, items[0] + (f"  (+{len(items) - 1} további)" if len(items) > 1 else ""))
            for label, items in unique.items()]))

    settings = game_settings(prefix)
    if settings:
        report.sections.append(("Mentett beállítások (kilépésig elavult lehet)", settings))
    system = [("GPU", g) for g in gpus]
    if mesa_version():
        system.append(("Mesa", mesa_version()))
    system.append(("Kernel", os.uname().release))
    report.sections.append(("Rendszer", system))

    embedded = embedded_upscalers(root)
    if embedded:
        if any(m.label == "OptiScaler" for m in modules):
            note = ("Az OptiScaler ezt nem cseréli; a játék menüjében a DLSS vagy XeSS opciót "
                    "választva viszont azt az OptiScaler FSR-re cseréli.")
        else:
            note = "Ez nem külön DLL, ezért a Proton nem tudja FSR 4-re cserélni."
        report.verdict.insert(0, ("info", f"A játékba fordított felskálázó: {', '.join(embedded)}. "
                                          + note))
        report.verdict[:] = [v for v in report.verdict
                             if not v[1].startswith(("Az FSR 4 upgrade be van állítva, de FSR DLL",
                                                     "Nincs ismert felskálázó DLL"))]
    if anticheat:
        report.verdict.append(("warn", f"Anti-cheat a játék mappájában: {', '.join(anticheat)}."))
    report.target = indicator.find_target(env, exe_path) if proton else None
    report.switches = switch_info(proton, report.target,
                                  [m for m in modules if m.category in (UPSCALER, FRAMEGEN)] + found,
                                  anticheat, embedded)
    report.env = sorted((k, "***" if SECRET.search(k) else v) for k, v in env.items()
                        if k.startswith(ENV_PREFIXES))
    return report


def running_targets():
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


LAUNCHER_NAMES = {"heroic": "Heroic", "steam": "Steam"}
SWITCH_VARS = (indicator.OPTISCALER, indicator.VAR)


def switch_status(entry, error=None):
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


def poll(restarting, targets, pid):
    """A GUI rendszeres frissítéséhez szükséges összes fájl- és /proc-olvasás egy helyen,
    hogy háttérszálon fusson. targets: a kapcsolósávok játékai, pid: az elemzett játék."""
    result = {"error": "", "state": {}, "status": {}, "wanted": {}}
    try:
        # Újraindítás közben a háttérszál írja be; a kettő a zár miatt nem futna egyszerre,
        # de így a beírás az újraindítás menetében marad.
        errors = {} if restarting else indicator.apply_pending()
        state = indicator.load_state()
    except (indicator.IndicatorError, OSError) as exc:
        result["error"] = str(exc)
    else:
        result["state"] = state
        result["status"] = {key: switch_status(entry, errors.get(key)) for key, entry in state.items()}
        for target in targets:
            for var in SWITCH_VARS:
                try:
                    value = indicator.wanted(target, var)
                except (indicator.IndicatorError, OSError, UnicodeError) as exc:
                    value = str(exc)
                result["wanted"][indicator.key_of(target, var)] = value
    result["optiscaler"] = optiscaler_version()
    result["games"] = find_games()
    result["pid"], result["live"] = pid, live_stats(pid) if pid else []
    return result


def report_text(report, all_modules=False):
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


# --------------------------------------------------------------------------
# GUI
# --------------------------------------------------------------------------
def run_gui(screenshot=None):
    from PySide6.QtCore import QSortFilterProxyModel, Qt, QTimer, Signal
    from PySide6.QtGui import QStandardItem, QStandardItemModel
    from PySide6.QtWidgets import (
        QApplication, QCheckBox, QFileDialog, QGroupBox, QHBoxLayout, QHeaderView, QLabel, QLineEdit,
        QListWidget, QListWidgetItem, QMainWindow, QMessageBox, QPushButton, QSplitter,
        QTableView, QTabWidget, QTextBrowser, QVBoxLayout, QWidget)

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
            self.resize(1250, 800)
            self.report, self.request, self.busy = None, 0, False
            self.installed, self.scanning = None, False
            self.toggle_status, self.restarting, self.wanted, self.optiscaler = {}, False, {}, ""
            self.polling = self.poll_again = False         # háttérben fut / újra kell futtatni
            for signal, slot in ((self.analyzed, self.on_analyzed), (self.scanned, self.on_scanned),
                                 (self.polled, self.on_polled), (self.restart_done, self.on_restart_done),
                                 (self.restart_progress, lambda text: self.statusBar().showMessage(text))):
                signal.connect(slot)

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

            splitter = QSplitter()
            splitter.addWidget(left)
            splitter.addWidget(right)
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
            for column, width in enumerate((230, 70, 170, 120, 170, 80, 90, 90, 140)):
                self.lib_table.setColumnWidth(column, width)
            self.lib_table.sortByColumn(0, Qt.SortOrder.AscendingOrder)
            self.lib_detail.setPlainText(f"{len(reports)} játék. Válassz egyet a részletekhez.")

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
            running = running_targets()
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
            for column, width in enumerate((280, 120, 130, 80, 230)):
                self.table.setColumnWidth(column, width)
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

    app = QApplication(sys.argv[:1])
    app.setApplicationName("Game Inspector")
    window = Window()
    window.show()
    if screenshot:                                # fejlesztői ellenőrzés
        window.scan()
        if not find_games():                      # futó játék nélkül saját magát méri
            window.perf.follow(os.getpid(), "önteszt")

        samples = int(os.environ.get("GAME_INSPECTOR_SHOT_SAMPLES", "8"))

        def shoot():
            if window.installed is None or len(window.perf.plot.samples) < samples:
                return
            timer.stop()
            if samples >= 60:                     # egy percnyi adat: 1 perces nézet
                window.perf.choice.setCurrentIndex(0)
            for index in range(window.tabs.count()):
                window.tabs.setCurrentIndex(index)
                app.processEvents()
                window.grab().save(f"{screenshot}_{index}.png")
            window.pages.setCurrentIndex(1)
            window.lib_search.setText(os.environ.get("GAME_INSPECTOR_SHOT_FILTER", ""))
            wanted = os.environ.get("GAME_INSPECTOR_SHOT_ROW", "")
            rows = [r for r in range(window.lib_proxy.rowCount())
                    if window.lib_proxy.index(r, 0).data() == wanted]
            window.lib_table.selectRow(rows[0] if rows else 0)
            app.processEvents()
            window.grab().save(f"{screenshot}_lib.png")
            window.close()
        timer = QTimer(interval=200)
        timer.timeout.connect(shoot)
        timer.start()
    return app.exec()


def main():
    parser = argparse.ArgumentParser(description="Futó játékok betöltött DLL-jei és beállításai")
    parser.add_argument("--list", action="store_true", help="futó játékok listája")
    parser.add_argument("--pid", type=int, help="jelentés erről a folyamatról")
    parser.add_argument("--first", action="store_true", help="jelentés az első talált játékról")
    parser.add_argument("--all", action="store_true", help="a rendszer-DLL-ek is")
    parser.add_argument("--installed", action="store_true",
                        help="telepített játékok és felskálázó DLL-jeik")
    parser.add_argument("--json", action="store_true", help="JSON kimenet")
    parser.add_argument("--screenshot", help=argparse.SUPPRESS)
    args = parser.parse_args()

    if args.installed:
        reports = scan_installed()
        if args.json:
            print(json.dumps([asdict(r) for r in reports], ensure_ascii=False, indent=2))
            return 0
        for r in reports:
            print(f"{r.game.name}  [{r.game.launcher}; {r.game.proton}]  FSR 4 csere: {r.fsr4}"
                  f"  OptiScaler: {r.switches['opti']}")
            for title, pattern in INSTALLED_COLUMNS:
                if r.versions(pattern):
                    print(f"    {title}: {r.versions(pattern)}")
            if r.embedded:
                print(f"    Beépített: {', '.join(r.embedded)}")
        return 0
    if not (args.list or args.pid or args.first):
        return run_gui(args.screenshot)
    games = find_games()
    if args.list:
        for game in games:
            print(f"{game.pid}\t{game.kind}\t{game.name}\t{game.exe}")
        return 0 if games else 1
    game = next((g for g in games if args.first or g.pid == args.pid), None)
    if not game and args.pid:                     # kézzel megadott, fel nem ismert folyamat
        line = cmdline(args.pid)
        if line:
            game = Game(args.pid, name_from_path(line[0]), line[0], "Ismeretlen")
    if not game:
        print("Nincs ilyen futó játék.", file=sys.stderr)
        return 1
    try:
        report = analyze(game)
    except RuntimeError as exc:
        print(exc, file=sys.stderr)
        return 1
    print(json.dumps(asdict(report), ensure_ascii=False, indent=2) if args.json
          else report_text(report, args.all), end="\n" if args.json else "")
    return 0


if __name__ == "__main__":
    sys.exit(main())
