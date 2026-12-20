"""Az újraindítás tesztjei: ál-folyamatokkal, valódi launcher és játék nélkül."""
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

import restart


class StopGameTest(unittest.TestCase):
    def test_stops_game_and_prefix(self):
        with tempfile.TemporaryDirectory() as prefix:
            env = dict(os.environ, STEAM_COMPAT_DATA_PATH=prefix)
            game = subprocess.Popen(["sleep", "60"], env=env)
            # a SIGTERM-et figyelmen kívül hagyó „wineserver” a prefixben
            server = subprocess.Popen([sys.executable, "-c",
                                       "import signal,time;signal.signal(signal.SIGTERM,signal.SIG_IGN);"
                                       "print(1,flush=True);time.sleep(60)"],
                                      env=env, stdout=subprocess.PIPE)
            server.stdout.readline()
            self.addCleanup(server.stdout.close)
            self.addCleanup(lambda: [(p.kill(), p.wait()) for p in (game, server)])
            other = subprocess.Popen(["sleep", "60"])          # más prefix: érintetlen marad
            self.addCleanup(lambda: (other.kill(), other.wait()))
            self.assertEqual(sorted(restart.prefix_pids(prefix)), sorted([game.pid, server.pid]))
            started = time.monotonic()
            restart.stop_game({"pid": game.pid, "exe": "sleep", "prefix": prefix}, grace=2, settle=1)
            self.assertFalse(restart.alive(game.pid) or restart.alive(server.pid))
            self.assertTrue(restart.alive(other.pid))
            self.assertLess(time.monotonic() - started, 15)

    def test_reused_pid_is_not_killed(self):
        other = subprocess.Popen(["sleep", "60"])
        self.addCleanup(lambda: (other.kill(), other.wait()))
        with self.assertRaises(restart.RestartError):
            restart.stop_game({"pid": other.pid, "exe": "AceCombat8.exe", "prefix": ""})
        self.assertTrue(restart.alive(other.pid))


class PrefixMatchTest(unittest.TestCase):
    def spawn(self, **env):
        process = subprocess.Popen(["sleep", "60"], env=dict(os.environ, **env))
        self.addCleanup(lambda: (process.kill(), process.wait()))
        return process

    def test_parent_prefix_survives(self):
        with tempfile.TemporaryDirectory() as games:
            prefix = os.path.join(games, "Heroic", "Prefixes", "X")
            os.makedirs(prefix)
            game = self.spawn(STEAM_COMPAT_DATA_PATH=prefix)
            unrelated = self.spawn(WINEPREFIX=games)            # a játék prefixének szülője
            sibling = self.spawn(WINEPREFIX=prefix + "-masik")  # azonos eleje, más mappa
            self.assertEqual(restart.prefix_pids(prefix), [game.pid])
            restart.stop_game({"pid": game.pid, "exe": "sleep", "prefix": prefix}, grace=2, settle=1)
            self.assertFalse(restart.alive(game.pid))
            self.assertTrue(restart.alive(unrelated.pid))
            self.assertTrue(restart.alive(sibling.pid))

    def test_pfx_subfolder_matches_both_ways(self):
        with tempfile.TemporaryDirectory() as prefix:
            os.makedirs(os.path.join(prefix, "pfx"))
            wine = self.spawn(WINEPREFIX=os.path.join(prefix, "pfx"))
            proton = self.spawn(STEAM_COMPAT_DATA_PATH=prefix)
            both = sorted([wine.pid, proton.pid])
            self.assertEqual(sorted(restart.prefix_pids(prefix)), both)
            self.assertEqual(sorted(restart.prefix_pids(os.path.join(prefix, "pfx"))), both)


class FlowTest(unittest.TestCase):
    def setUp(self):
        self.calls = []
        fakes = {
            "stop_game": lambda game: self.calls.append("stop"),
            "launcher_pids": lambda launcher: [1] if self.launcher_up else [],
            "close_launcher": lambda launcher: self.calls.append("close"),
            "start": lambda launcher, game=None: self.calls.append(("start", game)),
        }
        for name, fake in fakes.items():
            patch = mock.patch.object(restart, name, fake)
            patch.start()
            self.addCleanup(patch.stop)
        state = {"steam:5:PROTON_USE_OPTISCALER": {
            "launcher": "steam", "id": "5", "var": "PROTON_USE_OPTISCALER", "wanted": True}}
        for name, fake in {"load_state": lambda: state,
                           "apply_pending": lambda: self.calls.append("apply") or self.errors,
                           "is_enabled": lambda target, var: True}.items():
            patch = mock.patch.object(restart.indicator, name, fake)
            patch.start()
            self.addCleanup(patch.stop)
        self.launcher_up, self.errors = True, {}
        self.target = {"launcher": "steam", "id": "5"}

    def test_full_cycle(self):
        restart.run(self.target, {"pid": 1, "exe": "x", "prefix": "", "name": "J"}, lambda _: None)
        self.assertEqual(self.calls, ["stop", "close", "apply", ("start", "5")])

    def test_launcher_only(self):
        restart.run(self.target, None, lambda _: None)
        self.assertEqual(self.calls, ["close", "apply", ("start", None)])

    def test_launcher_restarted_even_on_error(self):
        self.errors = {"steam:5": "hiba"}
        with self.assertRaises(restart.RestartError):
            restart.run(self.target, None, lambda _: None)
        self.assertEqual(self.calls[-1], ("start", None))


if __name__ == "__main__":
    unittest.main()
