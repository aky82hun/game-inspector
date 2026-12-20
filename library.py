"""A Steamben és a Heroicban telepített játékok felsorolása (csak olvas)."""

import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

HOME = Path.home()
HEROIC = HOME / ".config/heroic"
STEAM = HOME / ".local/share/Steam"
NOT_GAMES = re.compile(r"^(Steam Linux Runtime|Steamworks Common|Proton[ -])", re.I)


@dataclass
class Installed:
    name: str
    launcher: str
    folder: str         # telepítési mappa; saját hozzáadású játéknál üres
    executable: str     # ha ismert
    proton: str
    app_id: str = ""    # a launcher azonosítója
    proton_dir: str = ""  # a Proton mappája, ha megtalálható


def _text(path):
    try:
        return Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _json(path):
    try:
        data = json.loads(_text(path))
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def steam_tool_dirs():
    """Steam-kompatibilitási eszköz belső neve -> mappája (a Valve saját Protonjai nélkül)."""
    tools = {}
    for base in (STEAM / "compatibilitytools.d", Path("/usr/share/steam/compatibilitytools.d"),
                 Path("/usr/local/share/steam/compatibilitytools.d")):
        for vdf in sorted(base.glob("*/compatibilitytool.vdf")):
            match = re.search(r'"compat_tools"\s*\{\s*"([^"]+)"', _text(vdf))
            for name in (vdf.parent.name, match and match.group(1)):
                if name:
                    tools.setdefault(name, str(vdf.parent))
    return tools


def steam_games():
    config = _text(STEAM / "config/config.vdf")
    start = config.find('"CompatToolMapping"')
    tools = dict(re.findall(r'"(\d+)"\s*\{\s*"name"\s+"([^"]*)"', config[start:])) if start >= 0 else {}
    tool_dirs = steam_tool_dirs()
    libraries = re.findall(r'"path"\s+"([^"]+)"', _text(STEAM / "steamapps/libraryfolders.vdf"))
    folders = {os.path.realpath(p) for p in [str(STEAM), *libraries]}
    games = {}
    for folder in sorted(folders):
        for acf in Path(folder, "steamapps").glob("appmanifest_*.acf"):
            values = dict(re.findall(r'"(appid|name|installdir)"\s+"([^"]*)"', _text(acf)))
            path = Path(folder, "steamapps/common", values.get("installdir", ""))
            name = values.get("name", "")
            if not name or not values.get("installdir") or NOT_GAMES.match(name) or not path.is_dir():
                continue
            appid = values.get("appid", "")
            tool = tools.get(appid) or tools.get("0") or ""
            proton = tools.get(appid) or (f"{tool} (alapértelmezett)" if tool else "Steam alapértelmezett")
            games[str(path)] = Installed(name, "Steam", str(path), "", proton, appid,
                                         tool_dirs.get(tool, ""))
    return list(games.values())


def heroic_games():
    default = _json(HEROIC / "config.json").get("defaultSettings", {}).get("wineVersion") or {}

    def proton(app):
        """(megjelenített név, a Proton mappája vagy "")"""
        config = _json(HEROIC / "GamesConfig" / f"{app}.json").get(app)
        wine = (config.get("wineVersion") if isinstance(config, dict) else None) or default
        name = re.sub(r"^(Proton|Wine) - ", "", wine.get("name", "?"))
        binary = wine.get("bin", "")
        if not os.path.exists(binary):
            return f"HIÁNYZIK: {name}", ""
        return name, os.path.dirname(binary) if wine.get("type") == "proton" else ""

    games = []
    for game in _json(HEROIC / "sideload_apps/library.json").get("games", []):
        exe = (game.get("install") or {}).get("executable") or ""
        if os.path.isfile(exe):
            app = game.get("app_name", "")
            shown, proton_dir = proton(app)
            games.append(Installed(game.get("title") or app, "Heroic", "", exe, shown, app, proton_dir))
    titles = {g.get("app_name"): g.get("title")
              for g in _json(HEROIC / "store_cache/gog_library.json").get("games", [])}
    stores = [(g.get("appName"), g) for g in
              _json(HEROIC / "gog_store/installed.json").get("installed", [])]
    stores += [(app, g) for app, g in
               _json(HEROIC / "legendaryConfig/legendary/installed.json").items()
               if isinstance(g, dict)]
    for app, game in stores:
        folder = game.get("install_path") or ""
        if app and os.path.isdir(folder):
            name = game.get("title") or titles.get(app) or os.path.basename(folder.rstrip("/"))
            shown, proton_dir = proton(app)
            games.append(Installed(name, "Heroic", folder, "", shown, app, proton_dir))
    return games


def installed_games():
    return sorted(steam_games() + heroic_games(), key=lambda g: g.name.lower())
