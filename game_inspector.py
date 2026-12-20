#!/usr/bin/env python3
"""Game Inspector - mit tölt be és mit használ egy éppen futó játék?

GUI:          game_inspector.py
Lista:        game_inspector.py --list
Jelentés:     game_inspector.py --pid 1234   (vagy --first)
JSON:         game_inspector.py --pid 1234 --json
Telepítettek: game_inspector.py --installed

A futó játékhoz nem nyúl hozzá, csak olvas. Egyedül az FSR 4 jelző kapcsolója ír:
a Heroic vagy a Steam játékonkénti beállításába (lásd indicator.py).

A program részei: discovery (futó játékok), analysis (elemzés), installed (telepített
játékok), gui (felület), indicator és restart (kapcsolók), perf (teljesítmény).
"""

import argparse
import json
import sys
from dataclasses import asdict

from analysis import (
    FRAMEGEN, OVERLAY, SYSTEM, UPSCALER, Module, Report, analyze, build_verdict, embedded_upscalers,
    find_upscalers, module_origin, report_text, switch_info,
)
from discovery import Game, drop_launcher_stubs, find_games, name_from_path
from installed import INSTALLED_COLUMNS, InstalledReport, scan_installed
from proc import cmdline

# A korábban itt definiált nevek továbbra is innen is elérhetők.
__all__ = [
    "FRAMEGEN", "OVERLAY", "SYSTEM", "UPSCALER", "Game", "InstalledReport", "Module", "Report",
    "analyze", "build_verdict", "drop_launcher_stubs", "embedded_upscalers", "find_games",
    "find_upscalers", "main", "module_origin", "report_text", "run_gui", "scan_installed",
    "switch_info",
]


def run_gui(screenshot: str | None = None) -> int:
    import gui                                    # a PySide6 csak a felülethez kell
    return gui.run_gui(screenshot)


def print_installed(as_json: bool) -> None:
    reports = scan_installed()
    if as_json:
        print(json.dumps([asdict(r) for r in reports], ensure_ascii=False, indent=2))
        return
    for r in reports:
        print(f"{r.game.name}  [{r.game.launcher}; {r.game.proton}]  FSR 4 csere: {r.fsr4}"
              f"  OptiScaler: {r.switches['opti']}")
        for title, pattern in INSTALLED_COLUMNS:
            if r.versions(pattern):
                print(f"    {title}: {r.versions(pattern)}")
        if r.embedded:
            print(f"    Beépített: {', '.join(r.embedded)}")


def pick_game(games: list[Game], pid: int | None, first: bool) -> Game | None:
    """A kért játék; --pid esetén fel nem ismert folyamat is (kézzel megadva)."""
    game = next((g for g in games if first or g.pid == pid), None)
    if not game and pid:
        line = cmdline(pid)
        if line:
            game = Game(pid, name_from_path(line[0]), line[0], "Ismeretlen")
    return game


def main() -> int:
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
        print_installed(args.json)
        return 0
    if not (args.list or args.pid or args.first):
        return run_gui(args.screenshot)
    games = find_games()
    if args.list:
        for listed in games:
            print(f"{listed.pid}\t{listed.kind}\t{listed.name}\t{listed.exe}")
        return 0 if games else 1
    game = pick_game(games, args.pid, args.first)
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
