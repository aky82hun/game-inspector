"""Tesztek ideiglenes mappában; a valódi Heroic/Steam fájlokat nem írják."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import indicator as ind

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


if __name__ == "__main__":
    unittest.main()
