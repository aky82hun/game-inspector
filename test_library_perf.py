import csv
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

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


class PerfTests(unittest.TestCase):
    def test_sample(self):
        sampler = perf.Sampler(os.getpid(), lambda _pid: 2**30)
        sampler.sample()
        sum(range(10**6))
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
