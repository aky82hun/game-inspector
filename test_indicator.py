"""Tesztek ideiglenes mappában; a valódi Heroic/Steam fájlokat nem írják."""
import builtins
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import indicator as ind
import restart

VDF = ('"UserLocalConfigStore"\n{\n\t"Software"\n\t{\n\t\t"Valve"\n\t\t{\n\t\t\t"Steam"\n\t\t\t{\n'
       '\t\t\t\t"apps"\n\t\t\t\t{\n'
       '\t\t\t\t\t"10"\n\t\t\t\t\t{\n\t\t\t\t\t\t"cloud"\n\t\t\t\t\t\t{\n\t\t\t\t\t\t\t"x"\t\t"1"\n\t\t\t\t\t\t}\n'
       '\t\t\t\t\t\t"LaunchOptions"\t\t"A=\\"b,c\\" run %command%"\n\t\t\t\t\t}\n'
       '\t\t\t\t\t"20"\n\t\t\t\t\t{\n\t\t\t\t\t\t"Playtime"\t\t"5"\n\t\t\t\t\t}\n'
       '\t\t\t\t\t"30"\n\t\t\t\t\t{\n\t\t\t\t\t\t"LaunchOptions"\t\t"run %commad%"\n\t\t\t\t\t}\n'
       '\t\t\t\t\t"40"\n\t\t\t\t\t{\n\t\t\t\t\t\t"LaunchOptions"\t\t"-dx12"\n\t\t\t\t\t}\n'
       '\t\t\t\t}\n\t\t\t}\n\t\t}\n\t}\n}\n')


class Tests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.running = False
        for name, value in (("HEROIC", root / "heroic"), ("STEAM", root / "steam"),
                            ("STATE_DIR", root / "state"),
                            ("launcher_running", lambda _: self.running)):
            patch = mock.patch.object(ind, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        (root / "heroic/GamesConfig").mkdir(parents=True)
        (root / "heroic/config.json").write_text(json.dumps(
            {"defaultSettings": {"enviromentOptions": [{"key": "MANGOHUD", "value": "1"}]}}))
        self.game = root / "heroic/GamesConfig/g.json"
        self.game.write_text(json.dumps({"g": {"winePrefix": "/ű"}, "version": "v0"}))
        self.vdf = root / "steam/userdata/1/config/localconfig.vdf"
        self.vdf.parent.mkdir(parents=True)
        self.vdf.write_text(VDF)

    def switch(self, launcher, app, on):
        target = {"launcher": launcher, "id": app}
        ind.request(target, "Játék", on)
        self.assertEqual(ind.apply_pending(), {})
        return target

    def env(self):
        return json.loads(self.game.read_text())["g"].get("enviromentOptions")

    def test_heroic_inherits_globals_and_restores(self):
        before = json.loads(self.game.read_text())
        self.switch("heroic", "g", True)
        self.assertEqual(self.env(), [{"key": "MANGOHUD", "value": "1"},
                                      {"key": ind.VAR, "value": "1"}])
        self.switch("heroic", "g", False)
        self.assertEqual(json.loads(self.game.read_text()), before)
        self.assertEqual(ind.load_state(), {})

    def test_heroic_keeps_later_user_edits(self):
        self.switch("heroic", "g", True)
        data = json.loads(self.game.read_text())
        data["g"]["enviromentOptions"].append({"key": "NEW", "value": "x"})
        self.game.write_text(json.dumps(data))
        self.switch("heroic", "g", False)
        self.assertEqual([e["key"] for e in self.env()], ["MANGOHUD", "NEW"])

    def test_waits_for_launcher(self):
        self.running = True
        target = self.switch("heroic", "g", True)
        self.assertIsNone(self.env())
        self.assertTrue(ind.wanted(target))
        self.assertFalse(ind.is_enabled(target))
        self.running = False
        ind.apply_pending()
        self.assertTrue(ind.is_enabled(target))

    def test_cancel_before_apply_changes_nothing(self):
        self.running = True
        before = self.game.read_text()
        self.switch("heroic", "g", True)
        self.switch("heroic", "g", False)
        self.assertEqual((self.game.read_text(), ind.load_state()), (before, {}))

    def test_steam_round_trip(self):
        self.switch("steam", "10", True)
        self.assertEqual(ind._steam_get("10"), f'{ind.VAR}=1 A="b,c" run %command%')
        self.switch("steam", "10", False)
        self.assertEqual(self.vdf.read_text(), VDF)

    def test_steam_missing_and_plain_options(self):
        self.switch("steam", "20", True)
        self.assertEqual(ind._steam_get("20"), f"{ind.VAR}=1 %command%")
        self.switch("steam", "20", False)
        self.assertFalse(ind._steam_get("20"))
        self.switch("steam", "40", True)
        self.assertEqual(ind._steam_get("40"), f"{ind.VAR}=1 %command% -dx12")
        self.switch("steam", "40", False)
        self.assertEqual(ind._steam_get("40"), "-dx12")

    def test_two_switches_on_one_game(self):
        self.switch("heroic", "g", True)
        target = {"launcher": "heroic", "id": "g"}
        ind.request(target, "Játék", True, ind.OPTISCALER)
        ind.apply_pending()
        self.assertEqual([e["key"] for e in self.env()], ["MANGOHUD", ind.VAR, ind.OPTISCALER])
        self.assertTrue(ind.wanted(target, ind.OPTISCALER))
        self.switch("heroic", "g", False)                    # a jelző ki, az OptiScaler marad
        self.assertEqual([e["key"] for e in self.env()], ["MANGOHUD", ind.OPTISCALER])
        ind.request(target, "Játék", False, ind.OPTISCALER)
        ind.apply_pending()
        self.assertIsNone(self.env())                        # újra a globálist örökli
        self.assertEqual(ind.load_state(), {})

        self.switch("steam", "10", True)
        ind.request({"launcher": "steam", "id": "10"}, "x", True, ind.OPTISCALER)
        ind.apply_pending()
        self.assertEqual(ind._steam_get("10"),
                         f'{ind.OPTISCALER}=1 {ind.VAR}=1 A="b,c" run %command%')

    def test_request_during_apply_keeps_both(self):
        """H4: egy kérés az apply_pending futása közben sem veszhet el, és az apply_pending
        eredménye (original/written) sem."""
        ind.request({"launcher": "heroic", "id": "g"}, "Játék", True)    # függő kérés
        inside = threading.Event()

        def slow_check(_launcher):
            inside.set()
            time.sleep(0.3)                    # ennyi ideig tart az ellenőrzés a beírás előtt
            return False

        def second_request():
            inside.wait(5)
            ind.request({"launcher": "steam", "id": "20"}, "Másik", True)

        with mock.patch.object(ind, "launcher_running", slow_check):
            other = threading.Thread(target=second_request)
            other.start()
            self.assertEqual(ind.apply_pending(), {})
            other.join(5)
        state = ind.load_state()
        self.assertIn("written", state["heroic:g"])
        self.assertTrue(state["steam:20"]["wanted"])

    def test_apply_pending_reads_vdf_once(self):
        """H3: egy apply_pending több Steam-kérésnél is legfeljebb egyszer olvassa a
        localconfig.vdf-et, és az utána következő állapotlekérdezés már nem olvassa."""
        for appid in ("10", "20", "40"):
            ind.request({"launcher": "steam", "id": appid}, appid, True)
        old = self.vdf.stat().st_mtime - 3600            # régóta nem módosult fájl
        os.utime(self.vdf, (old, old))
        real_open, reads = builtins.open, []

        def counting_open(file, mode="r", *args, **kwargs):
            if "b" not in mode and "w" not in mode and os.path.realpath(file) == str(self.vdf):
                reads.append(mode)                       # a mentés (copy2) bináris, nem számít
            return real_open(file, mode, *args, **kwargs)

        with mock.patch.object(builtins, "open", counting_open):
            self.assertEqual(ind.apply_pending(), {})
            self.assertLessEqual(len(reads), 1)
            for appid in ("10", "20", "40"):
                self.assertTrue(ind.is_enabled({"launcher": "steam", "id": appid}))
            self.assertLessEqual(len(reads), 1)

    def test_cache_sees_outside_change(self):
        """A launcher saját módosítását a gyorsítótár ellenére is észre kell venni."""
        target = {"launcher": "steam", "id": "40"}
        old = self.vdf.stat().st_mtime - 3600
        os.utime(self.vdf, (old, old))
        self.assertFalse(ind.is_enabled(target))
        text = self.vdf.read_text().replace('"-dx12"', '"PROTON_FSR4_INDICATOR=1 %command%"')
        self.vdf.write_text(text)
        os.utime(self.vdf, (old + 1, old + 1))          # más időbélyeg, régi fájl
        self.assertTrue(ind.is_enabled(target))
        text = text.replace("PROTON_FSR4_INDICATOR=1", "PROTON_FSR4_INDICATOR=0")
        self.vdf.write_text(text)                        # azonos méret, friss fájl
        self.assertFalse(ind.is_enabled(target))

    def test_old_state_file(self):
        ind.STATE_DIR.mkdir(parents=True)
        ind._state_path().write_text(json.dumps(
            {"heroic:g": {"launcher": "heroic", "id": "g", "name": "x", "wanted": True}}))
        self.assertEqual(ind.apply_pending(), {})
        self.assertTrue(ind.is_enabled({"launcher": "heroic", "id": "g"}))

    def test_steam_typo_refused(self):
        with self.assertRaises(ind.IndicatorError):
            ind.request({"launcher": "steam", "id": "30"}, "x", True)
        self.assertEqual((self.vdf.read_text(), ind.load_state()), (VDF, {}))


class LauncherDetectionTests(unittest.TestCase):
    CASES = (  # (comm, argumentumok, launcher, fő folyamat-e)
        ("electron43", [b"electron43", b"/usr/lib/heroic-games-launcher/app.asar"], "heroic", True),
        ("electron43", [b"/usr/lib/electron43/electron", b"--type=renderer",
                        b"--user-data-dir=/home/x/.config/heroic"], "heroic", False),
        ("electron43", [b"/usr/lib/electron43/electron", b"--type=gpu-process",
                        b"--user-data-dir=/home/x/.config/heroic/"], "heroic", False),
        ("heroic", [b"/tmp/.mount_HeroicA1b2/heroic"], "heroic", True),               # AppImage
        ("heroic", [b"/tmp/.mount_HeroicA1b2/heroic", b"--type=renderer"], "heroic", False),
        ("electron", [b"/tmp/.mount_HeroicA1b2/heroic",
                      b"/tmp/.mount_HeroicA1b2/resources/app.asar"], "heroic", True),
        ("heroic", [b"/app/bin/heroic/heroic", b"--no-sandbox"], "heroic", True),     # Flatpak
        ("steam", [b"/home/x/.local/share/Steam/ubuntu12_32/steam"], "steam", True),
        ("steam.sh", [b"/bin/bash", b"steam.sh"], "steam", True),
        ("steamwebhelper", [b"./steamwebhelper", b"-nocrashdialog"], "steam", False),
        ("vim", [b"vim", b"heroic/app.asar.txt"], None, False),
        ("python3", [b"python3", b"x.py", b"--user-data-dir=/tmp/heroic-test"], None, False),
    )

    def test_table(self):
        for comm, args, launcher, main in self.CASES:
            with self.subTest(comm=comm, args=args):
                self.assertEqual(ind.launcher_of(comm, args), (launcher, main))

    def test_callers_agree(self):
        processes = [(100 + i, comm, args) for i, (comm, args, _l, _m) in enumerate(self.CASES)]
        for running in (processes, processes[6:7], processes[9:], []):
            with mock.patch.object(ind, "_processes", lambda running=running: iter(running)):
                for launcher in ("heroic", "steam"):
                    expected = sorted(pid for pid, comm, args in running
                                      if ind.launcher_of(comm, args)[0] == launcher)
                    self.assertEqual(sorted(restart.launcher_pids(launcher)), expected)
                    self.assertEqual(ind.launcher_running(launcher), bool(expected))
                    mains = [pid for pid, comm, args in running
                             if ind.launcher_of(comm, args) == (launcher, True)]
                    self.assertEqual(sorted(restart.launcher_pids(launcher, main_only=True)), mains)


if __name__ == "__main__":
    unittest.main()
