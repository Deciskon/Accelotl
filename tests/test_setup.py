"""Setting up without configuration: Geant4 found wherever it is installed (newest first, $ACCELOTL_GEANT4_CONFIG
first, the result cached), one runner build per Geant4 installation, Accelotl's home folder (inside a container next
to the repository), the browser the GUI opens (only the user's own default browser), and the launcher ignoring
acc.local settings that do not exist on this machine."""
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from accelotl import projects, runner, server  # noqa: E402


def fake_geant4(prefix, version):
    """a geant4-config that answers --version"""
    b = os.path.join(prefix, "bin")
    os.makedirs(b, exist_ok=True)
    p = os.path.join(b, "geant4-config")
    with open(p, "w") as f:
        f.write(f"#!/bin/sh\n[ \"$1\" = --version ] && echo {version}\n")
    os.chmod(p, os.stat(p).st_mode | stat.S_IXUSR)
    return p


class Geant4(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.env = mock.patch.dict(os.environ, {"HOME": os.path.join(self.d, "home"), "ACCELOTL_HOME": os.path.join(self.d, "acchome"),
                                                "PATH": "/usr/bin:/bin"})
        self.env.start()
        for k in ("ACCELOTL_GEANT4_CONFIG", "G4INSTALL", "Geant4_DIR"):
            os.environ.pop(k, None)
        self.globs = mock.patch.object(runner, "GEANT4_GLOBS", [os.path.join(self.d, "opt", "*", "bin"), "~/*/*/bin"])
        self.globs.start()

    def tearDown(self):
        self.globs.stop()
        self.env.stop()
        shutil.rmtree(self.d, ignore_errors=True)

    def test_found_newest_first_and_cached(self):
        old = fake_geant4(os.path.join(self.d, "opt", "geant4-10.7"), "10.7.4")
        new = fake_geant4(os.path.join(self.d, "home", "geant4", "geant4-v11.4.2-install"), "11.4.2")
        self.assertEqual([c for _, c in runner.find_geant4()], [new, old])
        self.assertEqual(runner.geant4_config(), new)
        with open(os.path.join(self.d, "acchome", "geant4-config")) as f:
            self.assertEqual(f.read().strip(), new)          # remembered: no search next time
        with mock.patch.object(runner, "find_geant4", side_effect=AssertionError("searched again")):
            self.assertEqual(runner.geant4_config(), new)
        os.environ["ACCELOTL_GEANT4_CONFIG"] = old          # acc.local wins
        self.assertEqual(runner.geant4_config(), old)
        self.assertEqual(runner.find_geant4()[0][1], old)

    def test_one_build_per_installation(self):
        a = fake_geant4(os.path.join(self.d, "opt", "g4a"), "11.2.0")
        b = fake_geant4(os.path.join(self.d, "opt", "g4b"), "11.4.2")
        da, db = runner.build_dir(a), runner.build_dir(b)
        self.assertNotEqual(da, db)
        self.assertEqual(os.path.dirname(da), runner.RUNNER_BUILD)

    def test_nothing_found(self):
        self.assertEqual(runner.find_geant4(), [])
        self.assertIsNone(runner.geant4_config())


class Home(unittest.TestCase):
    def test_home_folder(self):
        with mock.patch.dict(os.environ, {"ACCELOTL_HOME": "/x/y"}):
            self.assertEqual(projects.home(), "/x/y")
        env = {k: v for k, v in os.environ.items() if k != "ACCELOTL_HOME"}
        with mock.patch.dict(os.environ, env, clear=True):
            with mock.patch.object(projects, "in_container", return_value=True):
                self.assertEqual(projects.home(), os.path.join(ROOT, ".accelotl", "home"))
            with mock.patch.object(projects, "in_container", return_value=False):
                self.assertEqual(projects.home(), os.path.join(os.path.expanduser("~"), ".config", "accelotl"))


class Browser(unittest.TestCase):
    """only the user's own default browser: never Python's pick of whatever is installed"""

    def opened(self, env, wsl=False, container=False, platform="linux", which=()):
        calls = []
        with mock.patch.dict(os.environ, env, clear=True), \
             mock.patch.object(server, "_wsl", return_value=wsl), \
             mock.patch.object(projects, "in_container", return_value=container), \
             mock.patch.object(server.sys, "platform", platform), \
             mock.patch("shutil.which", side_effect=lambda n: f"/usr/bin/{n}" if n in which else None), \
             mock.patch("os.path.exists", side_effect=lambda p: False), \
             mock.patch.object(server.subprocess, "Popen", side_effect=lambda args, **kw: calls.append(args)):
            how = server.open_browser("http://127.0.0.1:8765/")
        return how, calls

    def test_choices(self):
        vs = "/vscode/vscode-server/bin/x/bin/helpers/browser.sh"
        how, calls = self.opened({"BROWSER": vs}, container=True)
        self.assertEqual(calls, [[vs, "http://127.0.0.1:8765/"]])
        self.assertIn("VS Code", how)
        how, calls = self.opened({}, wsl=True, which=("cmd.exe", "firefox-esr", "xdg-open"))   # WSL: Windows' browser
        self.assertEqual(calls, [["/usr/bin/cmd.exe", "/c", "start", "", "http://127.0.0.1:8765/"]])
        how, calls = self.opened({}, wsl=True, which=("wslview", "cmd.exe"))
        self.assertEqual(calls[0][0], "wslview")
        how, calls = self.opened({"DISPLAY": ":0"}, wsl=True, which=("xdg-open",))           # never a Linux browser in WSL
        self.assertEqual((how, calls), (None, []))
        how, calls = self.opened({"DISPLAY": ":0"}, container=True, which=("xdg-open",))     # nor one in a container
        self.assertEqual((how, calls), (None, []))
        how, calls = self.opened({"DISPLAY": ":0"}, which=("xdg-open",))                     # a Linux desktop
        self.assertEqual(calls, [["xdg-open", "http://127.0.0.1:8765/"]])
        how, calls = self.opened({}, platform="darwin")
        self.assertEqual(calls, [["open", "http://127.0.0.1:8765/"]])
        how, calls = self.opened({}, which=())                                               # nothing: the address is printed
        self.assertEqual((how, calls), (None, []))


class Launcher(unittest.TestCase):
    def test_settings_of_another_machine_are_ignored(self):
        d = tempfile.mkdtemp()
        try:
            shutil.copy(os.path.join(ROOT, "acc"), d)
            shutil.copytree(os.path.join(ROOT, "accelotl"), os.path.join(d, "accelotl"), ignore=shutil.ignore_patterns("__pycache__"))
            with open(os.path.join(d, "acc.local"), "w") as f:
                f.write("ACCELOTL_PYTHON=/no/such/python\nACCELOTL_GEANT4_CONFIG=/no/such/geant4-config\n")
            env = {k: v for k, v in os.environ.items() if not k.startswith("ACCELOTL_")}
            p = subprocess.run([os.path.join(d, "acc"), "-h"], capture_output=True, text=True, env=env, timeout=60)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn("build", p.stdout)
        finally:
            shutil.rmtree(d, ignore_errors=True)


class Messages(unittest.TestCase):
    """mistakes a newcomer makes get a message, not a traceback or a core dump"""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.env = mock.patch.dict(os.environ, {"ACCELOTL_HOME": os.path.join(self.d, "home")})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.d, ignore_errors=True)

    def test_busy_port(self):
        import socket
        acc = os.path.join(self.d, "m.acc")
        with open(acc, "w") as f:
            f.write("world material=G4_Galactic\npart b box size=1,1,1 material=G4_Al\n")
        with socket.socket() as so:
            so.bind(("127.0.0.1", 0))
            so.listen(1)
            port = so.getsockname()[1]
            with self.assertRaises(SystemExit) as cm:
                server.serve(acc, port=port, open_browser_=False)
        self.assertIn(f"port {port} is in use", str(cm.exception.code))
        self.assertIn("--port", str(cm.exception.code))

    @unittest.skipUnless(runner.accrun_path(), "the runner is not built (./acc build)")
    def test_unknown_physics_list(self):
        acc = os.path.join(self.d, "p.acc")
        with open(acc, "w") as f:
            f.write("world material=G4_Galactic\npart b box size=10,10,10 material=G4_Al\n"
                    "beam particle=mu+ momentum=28\nphysics FTFP_BERTT\nrun events=1\n")
        p = subprocess.run([os.path.join(ROOT, "acc"), "run", acc], capture_output=True, text=True, timeout=300)
        out = p.stdout + p.stderr
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("unknown physics list FTFP_BERTT", out)
        self.assertIn("QGSP_BIC", out)                  # the valid names are listed
        self.assertIn("_EMZ", out)
        self.assertNotIn("core dump", out)


if __name__ == "__main__":
    unittest.main()
