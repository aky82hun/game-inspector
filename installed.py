"""A telepített játékok felskálázói, FSR 4-es cserélhetősége és kapcsolói."""

import os
import re
from dataclasses import dataclass, field

import library
from analysis import (
    Module, SwitchInfo, embedded_upscalers, find_upscalers, fsr_file_version, game_root, switch_info,
)
from catalog import UPSCALER_DLLS
from indicator import Target


@dataclass
class InstalledReport:
    game: library.Installed
    root: str
    modules: list[Module]
    complete: bool
    fsr4: str           # cserélhető-e FSR 4-re
    anticheat: list[str] = field(default_factory=list)
    target: Target | None = None
    switches: SwitchInfo | dict[str, object] = field(default_factory=dict)
    embedded: list[str] = field(default_factory=list)    # játékba fordított FSR

    def versions(self, pattern: str) -> str:
        found = set()
        for m in self.modules:
            if re.match(pattern, m.name, re.I):
                version = m.version
                if re.match(r"amd|ffx", m.name, re.I):
                    version = fsr_file_version(m.name, m.path, m.version)[0]
                found.add(version or "?")
        return ", ".join(sorted(found))


# A telepített játékok táblázatának DLL-oszlopai
INSTALLED_COLUMNS = [(kind, UPSCALER_DLLS[kind]) for kind in ("FSR", "DLSS", "XeSS", "Frame gen")]


def scan_installed() -> list[InstalledReport]:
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
        target: Target | None = ({"launcher": game.launcher.lower(), "id": game.app_id}
                                 if game.app_id else None)
        out.append(InstalledReport(game, root, modules, complete, fsr4, anticheat, target,
                                   switch_info(game.proton_dir, target, modules, anticheat, embedded),
                                   embedded))
    return out
