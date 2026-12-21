import csv
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import analysis
import discovery
import game_inspector as gi
import library
import perf


class LibraryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        for name in ("HEROIC", "STEAM"):
            patch = mock.patch.object(library, name, self.root / name.lower())
            patch.start()
            self.addCleanup(patch.stop)

    def put(self, path, text=""):
        path = self.root / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return str(path)

    def test_steam(self):
        self.put("steam/config/config.vdf", '"CompatToolMapping"\n{\n"5"\n{\n"name"\t"ge"\n}\n}')
        self.put("steam/steamapps/libraryfolders.vdf",
                 f'"path" "{self.root}/steam"\n"path" "/nincs/ilyen"')
        for appid, name, folder in ((5, "Jatek", "J"), (6, "Proton 10.0", "P"), (7, "Torolt", "T")):
            self.put(f"steam/steamapps/appmanifest_{appid}.acf",
                     f'"appid" "{appid}"\n"name" "{name}"\n"installdir" "{folder}"')
        self.put("steam/steamapps/common/J/bin/ffx_fsr2_x64.dll")
        self.put("steam/steamapps/common/P/x")
        reports = gi.scan_installed()
        self.assertEqual([(r.game.name, r.game.proton, r.fsr4) for r in reports],
                         [("Jatek", "ge", "Nem (régebbi FSR)")])
        self.assertEqual(reports[0].target, {"launcher": "steam", "id": "5"})
        # a "ge" Proton nem található, ezért nem kapcsolható
        self.assertEqual(reports[0].switches["opti"], "Proton nem támogatja")

    def test_heroic_roots_do_not_swallow_neighbours(self):
        a = self.put("games/A/Binaries/Win64/a.exe")        # a gyökér túl magasra becsülhető
        b = self.put("games/B/Proj/Binaries/Win64/b.exe")
        self.put("games/B/Plugins/amd_fidelityfx_dx12.dll")
        self.put("heroic/sideload_apps/library.json", json.dumps({"games": [
            {"app_name": x, "title": x, "install": {"executable": e}} for x, e in (("A", a), ("B", b))]}))
        self.put("heroic/config.json", json.dumps(
            {"defaultSettings": {"wineVersion": {"name": "régi", "bin": "/nincs"}}}))
        result = {r.game.name: r for r in gi.scan_installed()}
        self.assertEqual((result["A"].fsr4, result["B"].fsr4), ("Nincs FSR DLL", "Igen"))
        self.assertEqual(result["A"].game.proton, "HIÁNYZIK: régi")


class SwitchTests(unittest.TestCase):
    def test_anticheat_and_inputs(self):
        with tempfile.TemporaryDirectory() as folder:
            proton = Path(folder, "proton")
            proton.mkdir()
            (proton / "proton").write_text("PROTON_USE_OPTISCALER PROTON_FSR4_INDICATOR")
            game = Path(folder, "game")
            for name in ("EasyAntiCheat/x.txt", "eac4bf5fcd3e79bf.psocache", "bin/nvngx_dlss.dll"):
                Path(game, name).parent.mkdir(parents=True, exist_ok=True)
                Path(game, name).write_text("")
            modules, _complete, anticheat = gi.find_upscalers(str(game))
            self.assertEqual(anticheat, ["Easy Anti-Cheat"])
            target = {"launcher": "steam", "id": "1"}
            info = gi.switch_info(str(proton), target, modules, anticheat)
            self.assertEqual(info["opti"], "Anti-cheat!")
            self.assertTrue(info["warning"])
            self.assertEqual(set(info["blocked"].values()), {None})
            info = gi.switch_info(str(proton), target, modules, [])
            self.assertEqual((info["opti"], info["warning"], info["hint"]),
                             ("Kipróbálható (DLSS)", "", ""))
            self.assertIn("Nincs", gi.switch_info(str(proton), target, [], [])["opti"])
            self.assertTrue(all(gi.switch_info("", None, [], [])["blocked"].values()))


class EmbeddedTests(unittest.TestCase):
    def test_unity_and_exe(self):
        with tempfile.TemporaryDirectory() as folder:
            meta = Path(folder, "G_Data/il2cpp_data/Metadata")
            meta.mkdir(parents=True)
            (meta / "global-metadata.dat").write_bytes(b"x FidelityFX.FSR3.Fsr3Upscaler y")
            Path(folder, "Game.exe").write_bytes(b"\0" * 64 + b"ffxFsr2ContextCreate")
            Path(folder, "UnityCrashHandler64.exe").write_bytes(b"ffxFsr3")
            self.assertEqual(gi.embedded_upscalers(folder, min_exe=10),
                             ["FSR 2 (a játék exe-jében)", "FSR 3 (Unity-port)"])
            self.assertEqual(gi.embedded_upscalers(folder, min_exe=10**6), ["FSR 3 (Unity-port)"])
            info = gi.switch_info("", {"launcher": "steam", "id": "1"},
                                  [gi.Module("nvngx_dlss.dll", "")], [], ["FSR 3 (Unity-port)"])
            self.assertIn("DLSS", info["hint"])


class NativeGameTests(unittest.TestCase):
    def test_launcherless_native_game_is_found(self):
        """Launcher nélkül indított natív játék (pl. PengVIn): a sok VRAM-ot foglaló program
        látszik, a launchere, a böngésző és az Electron-segédfolyamat nem."""
        game_exe = "/home/u/.local/share/PengVIn/versions/bd66bedcb0c3-e2a33b7c/pengvin"
        procs = {  # pid: (args, exe, betöltött könyvtár, VRAM)
            10: ([game_exe, "title"], game_exe, "/usr/lib/libvulkan.so.1", 10 << 30),
            11: ([game_exe, "gui"], game_exe, "/usr/lib/libEGL.so.1", 80 << 20),
            12: (["/home/u/.config/discord/Discord", "--type=gpu-process"],
                 "/home/u/.config/discord/Discord", "/usr/lib/libEGL.so.1", 2 << 30),
            13: (["/opt/vivaldi/vivaldi-bin"], "/opt/vivaldi/vivaldi-bin", "/usr/lib/libEGL.so.1",
                 2 << 30),
            14: (["/usr/bin/plasmashell"], "/usr/bin/plasmashell", "/usr/lib/libGL.so.1", 1 << 30),
        }
        with mock.patch.object(discovery, "iter_processes",
                               lambda: [(pid, "x", [a.encode() for a in p[0]])
                                        for pid, p in procs.items()]), \
             mock.patch.object(discovery, "environ", lambda pid: {}), \
             mock.patch.object(discovery.os, "readlink", lambda path: procs[int(path.split("/")[2])][1]), \
             mock.patch.object(discovery, "mapped_files", lambda pid: [procs[pid][2]]), \
             mock.patch.object(discovery, "process_vram", lambda pid: procs[pid][3]):
            games = discovery.find_games()
        self.assertEqual([(g.pid, g.name, g.kind) for g in games], [(10, "PengVIn", "Natív")])

    def test_native_verdict_has_no_proton_warnings(self):
        report = gi.Report(gi.Game(1, "PengVIn", "/x/pengvin", "Natív"))
        gi.build_verdict(report, os.getpid(), {"PROTON_FSR4_UPGRADE": "1"}, True)
        self.assertEqual(len(report.verdict), 1)
        self.assertIn("Natív Linux-játék", report.verdict[0][1])
        self.assertEqual(discovery.name_from_path("/opt/Pengo/versions/0123abcd4567-89abcdef/pengo"),
                         "Pengo")


class VerdictTests(unittest.TestCase):
    def test_embedded_next_to_dll(self):
        """A beépített FSR mellett lévő FSR DLL-t a Proton cserélheti (pl. No Rest for the Wicked)."""
        def note(modules, folder=()):
            report = gi.Report(gi.Game(1, "x", "x.exe", "Proton/Wine"), verdict=[
                ("warn", "Az FSR 4 upgrade be van állítva, de FSR DLL nincs betöltve."),
                ("info", "Nincs ismert felskálázó DLL betöltve.")])
            analysis._note_embedded(report, ["FSR 3 (Unity-port)"], modules, folder)
            return [text for _level, text in report.verdict]

        alone = note([])
        self.assertIn("nem tudja FSR 4-re cserélni", alone[0])
        self.assertEqual(len(alone), 1)
        dll = gi.Module("amd_fidelityfx_dx12.dll", "", "2.1.0", gi.UPSCALER)
        for loaded, folder in (([dll], ()), ([], [dll])):
            both = note(loaded, folder)
            self.assertNotIn("nem tudja", both[0])
            self.assertIn("a Proton FSR 4-re cseréli", both[0])
            self.assertEqual(both[1], "Az FSR 4 upgrade be van állítva, de FSR DLL nincs betöltve.")
            self.assertEqual(len(both), 2)
        opti = note([gi.Module("dxgi.dll", "", "0.9", gi.OVERLAY, "OptiScaler"), dll])
        self.assertIn("OptiScaler ezt nem cseréli", opti[0])

    def test_optiscaler_and_origins(self):
        self.assertEqual(gi.module_origin("/p/drive_c/windows/system32/umu/x.dll", "/p", "", ""),
                         "Proton-letöltés")
        self.assertEqual(gi.module_origin("/p/drive_c/windows/system32/x.dll", "/p", "", ""), "Prefix")
        mods = [gi.Module("amd_fidelityfx_upscaler_dx12.dll", "", "4.1.2.4555", gi.UPSCALER,
                          origin="Proton-letöltés"),
                gi.Module("amd_fidelityfx_upscaler_dx12.dll", "", "4.0.3.1", gi.UPSCALER, origin="Játék"),
                gi.Module("OptiScaler.dll", "", "0.9.5.5", gi.OVERLAY, "OptiScaler", "Proton-letöltés")]
        report = gi.Report(gi.Game(1, "x", "x.exe", ""), modules=mods)
        gi.build_verdict(report, os.getpid(), {}, True)
        texts = [t for _, t in report.verdict]
        self.assertIn("FSR 4.1.2", texts[0])
        self.assertEqual(sum("OptiScaler aktív" in t for t in texts), 1)
        report = gi.Report(gi.Game(1, "x", "x.exe", ""), modules=mods[:2])
        gi.build_verdict(report, os.getpid(), {}, True)
        self.assertIn("saját FSR-je van betöltve (4.0.3)", report.verdict[0][1])


class StubTests(unittest.TestCase):
    def test_launcher_stub_hidden(self):
        stub, game, other, early = (gi.Game(i, "x", f"{i}.exe", "") for i in range(4))
        kept = gi.drop_launcher_stubs([(stub, "/p", False), (game, "/p", True),
                                       (other, "/q", False),       # egyedül: marad
                                       (early, "", False)])        # prefix nélkül: marad
        self.assertEqual(sorted(g.pid for g in kept), [1, 2, 3])
        # induláskor, amikor még egyik sem tölt be grafikát, mindkettő látszik
        self.assertEqual(len(gi.drop_launcher_stubs([(stub, "/p", False), (game, "/p", False)])), 2)


class PerfTests(unittest.TestCase):
    def test_card_devices(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("card1", "card10", "card2", "card1-DP-1", "card10-HDMI-A-1",
                         "renderD128", "version"):
                Path(tmp, name).mkdir()
            self.assertEqual([p.parent.name for p in perf.card_devices(Path(tmp))],
                             ["card1", "card2", "card10"])

    def test_sample(self):
        sampler = perf.Sampler(os.getpid(), lambda _pid: 2**30)
        sampler.sample()
        start = time.process_time()
        while time.process_time() - start < 0.05:      # a kernel 10 ms-os egységekben számol
            pass
        sample = sampler.sample()
        self.assertEqual(sample["vram"], 1)
        self.assertGreater(sample["ram"], 0)
        self.assertGreater(sample["cpu"], 0)
        self.assertIsNone(perf.Sampler(2**22 + 1, lambda _pid: 0).sample())

    def test_axis_and_csv(self):
        self.assertEqual([perf.nice_max(v) for v in (0, 0.3, 1, 9, 15.9, 81, 310)],
                         [1, 0.4, 1, 10, 20, 100, 400])
        with tempfile.TemporaryDirectory() as folder:
            perf.write_csv(f"{folder}/x.csv", [{"time": 0, "gpu": 50}, {"time": 1}])
            with open(f"{folder}/x.csv") as f:
                rows = list(csv.DictReader(f))
        self.assertEqual([r["gpu"] for r in rows], ["50.00", ""])


if __name__ == "__main__":
    unittest.main()
