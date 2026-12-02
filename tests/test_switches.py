"""Fieldmaps and beam files switched on and off from the Projects tab (commented out with enabled=0 / enabled=1),
added where they are, written into the file directly; the compiler's enabled= and one-beam rule; several GUI
instances (a project open twice is noticed; new instances on free ports; idle instances stop)."""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from accelotl import compiler, projects, server, switches  # noqa: E402

GRID = ("Grid Output Min: [-50mm -50mm -50mm] Max: [50mm 50mm 50mm] Grid Size: [50mm 50mm 50mm]\n"
        'Vector data "Smooth(B_Vector)" # Field: tesla # Length: mm\n' +
        "".join(f"{x} {y} {z} 0 0 0.1\n" for x in (-50, 0, 50) for y in (-50, 0, 50) for z in (-50, 0, 50)))
TEXT = """world material=G4_Galactic
fieldmap psc file=maps/psc.fld scale=1   # the PSC
  field solenoid uniform B=0,0,1.5 size=100,100,300
# beam from the PSI line, see the logbook
beam file=beams/a.txt position=0,0,-100 \\
     rotation=Y(-42.317)
physics FTFP_BERT
"""


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)
    return path


class Text(unittest.TestCase):
    def test_scan_switch_add(self):
        found = [(s["kind"], s["name"], s["line"], s["end_line"], s["on"]) for s in switches.scan(TEXT)]
        self.assertEqual(found, [("fieldmap", "psc", 2, 2, True), ("field", "solenoid", 3, 3, True), ("beam", None, 5, 6, True)])
        t = switches.switch(TEXT, 2, False)
        self.assertIn("# fieldmap psc file=maps/psc.fld scale=1 enabled=0   # the PSC\n", t)       # comment kept
        self.assertIn("# beam from the PSI line, see the logbook\n", t)                           # ordinary comment untouched
        self.assertEqual(t.count("\n"), TEXT.count("\n"))                                         # line numbers stay
        t, line = switches.add(t, "beam", "/x/p.acc", "/x/beams/b.txt", position="0,0,-90")
        self.assertEqual(line, 7)
        self.assertIn("# beam file=beams/a.txt position=0,0,-100 \\\n#      rotation=Y(-42.317) enabled=0\nbeam file=beams/b.txt position=0,0,-90 enabled=1\n", t)
        t = switches.switch(t, 5, True)                                                         # radio: b goes off
        self.assertIn("beam file=beams/a.txt position=0,0,-100 \\\n     rotation=Y(-42.317) enabled=1\n# beam file=beams/b.txt position=0,0,-90 enabled=0\n", t)
        t = switches.switch(t, 2, True)
        self.assertIn("\nfieldmap psc file=maps/psc.fld scale=1 enabled=1   # the PSC\n", t)
        self.assertEqual([(s["kind"], s["line"], s["on"]) for s in switches.scan(t)],
                         [("fieldmap", 2, True), ("field", 3, True), ("beam", 5, True), ("beam", 7, False)])
        with self.assertRaises(switches.SwitchError):
            switches.switch(t, 2, False, seen_text="something else")                               # the view was stale
        t2, line = switches.add("world material=G4_Galactic\nphysics FTFP_BERT\n", "fieldmap", "/x/p.acc", "/maps/my map.fld", scale="2")
        self.assertEqual(t2.split("\n")[1], 'fieldmap my_map file="../maps/my map.fld" scale=2 enabled=1')

    def test_compiler(self):
        d = tempfile.mkdtemp()
        try:
            write(os.path.join(d, "maps", "a.fld"), GRID)
            write(os.path.join(d, "b1.txt"), "0 0 0 0 0 28 0 -13 1 1 0 1\n")
            acc = write(os.path.join(d, "t.acc"), "world material=G4_Galactic\nfieldmap a file=maps/a.fld enabled=1\nfieldmap off file=missing.fld enabled=0\n"
                        "beam file=b1.txt enabled=0\nbeam particle=mu+ momentum=28 position=0,0,-50 direction=0,0,1 enabled=1\n")
            m, _ = compiler.compile_file(acc)
            self.assertEqual([x.message for x in m.diagnostics if x.severity == "error"], [])
            self.assertEqual(([f["name"] for f in m.fields], m.beams[0]["type"]), (["a"], "gun"))
            write(acc, "world material=G4_Galactic\nbeam file=b1.txt\nbeam particle=mu+ momentum=28 position=0,0,-50 direction=0,0,1\n")
            m, _ = compiler.compile_file(acc)
            self.assertTrue(any("give each a percent=" in x.message for x in m.diagnostics if x.severity == "error"))   # two beams on, no shares
            write(acc, "world material=G4_Galactic\nbeam file=b1.txt enabled=2\n")
            m, _ = compiler.compile_file(acc)
            self.assertTrue(any("enabled: 1 (on) or 0 (off)" in x.message for x in m.diagnostics))
        finally:
            shutil.rmtree(d, ignore_errors=True)


class MultiBeam(unittest.TestCase):
    def test_shares_written_and_checked(self):
        t = "beam file=a.txt enabled=1\n# beam file=b.txt enabled=0\nbeam particle=mu+ momentum=28 position=0,0,-50 direction=0,0,1 enabled=0\n"
        t2 = switches.set_beams(t, {1: (True, 50), 2: (True, 33.333333), 3: (True, 16.666667)})
        self.assertEqual(t2, "beam file=a.txt enabled=1 percent=50\nbeam file=b.txt enabled=1 percent=33.3333\n"
                             "beam particle=mu+ momentum=28 position=0,0,-50 direction=0,0,1 enabled=1 percent=16.6667\n")
        t3 = switches.set_beams(t2, {2: (False, None), 1: (True, 75), 3: (True, 25)})
        self.assertIn("# beam file=b.txt enabled=0 percent=33.3333\n", t3)          # off keeps its last share
        with self.assertRaises(switches.SwitchError):
            switches.set_beams(t3, {1: (True, 0)})
        d = tempfile.mkdtemp()
        try:
            write(os.path.join(d, "a.txt"), "0 0 0 0 0 28 0 -13 1 1 0 1\n")
            acc = write(os.path.join(d, "t.acc"), "world material=G4_Galactic\n" + t3.replace("b.txt", "a.txt"))
            m, _ = compiler.compile_file(acc)
            self.assertEqual(([x.message for x in m.diagnostics if x.severity == "error"], [b["percent"] for b in m.beams]), ([], [75, 25]))
            write(acc, "world material=G4_Galactic\nbeam file=a.txt percent=60\nbeam file=a.txt percent=60\n")
            m, _ = compiler.compile_file(acc)
            self.assertTrue(any("add up to 120" in x.message for x in m.diagnostics if x.severity == "warning"))
            write(acc, "world material=G4_Galactic\nbeam file=a.txt percent=60\nbeam file=a.txt\n")
            m, _ = compiler.compile_file(acc)
            self.assertTrue(any("give each a percent=" in x.message for x in m.diagnostics if x.severity == "error"))
        finally:
            shutil.rmtree(d, ignore_errors=True)


class Actions(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        write(os.path.join(self.d, "maps", "a.fld"), GRID)
        write(os.path.join(self.d, "beams", "r7.txt"), "#BLTrackFile\n0 0 0 0 0 28 0 -13 1 1 0 1\n")
        write(os.path.join(self.d, "beams", "r8.txt"), "0 0 0 0 0 28 0 -13 1 1 0 1\n")
        self.acc = write(os.path.join(self.d, "p", "p.acc"), "world material=G4_Galactic\npart b box size=1,1,1 material=G4_Al\nphysics FTFP_BERT\n")
        self.app = server.App(self.acc, registry=projects.Registry(os.path.join(self.d, "reg.json")))

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def act(self, **req):
        return server.project_action(self.app, dict(req, path=self.acc))

    def test_add_and_switch_write_the_file(self):
        self.act(action="add", kind="fieldmap", file=os.path.join(self.d, "maps", "a.fld"), scale="2")
        self.act(action="add", kind="beam", file=os.path.join(self.d, "beams", "r7.txt"), position="0,0,-100")
        r = self.act(action="add", kind="beam", file=os.path.join(self.d, "beams", "r8.txt"))
        with open(self.acc) as f:
            self.assertEqual(f.read(), "world material=G4_Galactic\npart b box size=1,1,1 material=G4_Al\nfieldmap a file=../maps/a.fld scale=2 enabled=1\n"
                             "# beam file=../beams/r7.txt position=0,0,-100 enabled=0\nbeam file=../beams/r8.txt enabled=1\nphysics FTFP_BERT\n")
        f, b = r["details"]["switch_fields"], r["details"]["switch_beams"]
        self.assertEqual([(x["name"], x["on"], x["exists"]) for x in f], [("a", True, True)])
        self.assertEqual([(x["file"], x["on"]) for x in b], [("../beams/r7.txt", False), ("../beams/r8.txt", True)])
        r = self.act(action="switch", line=b[0]["line"], on=True, seen=b[0]["text"])
        r = self.act(action="switch", line=f[0]["line"], on=False, seen=f[0]["text"])
        m, _ = compiler.compile_file(self.acc)
        self.assertEqual([x.message for x in m.diagnostics if x.severity == "error"], [])
        self.assertEqual((m.fields, m.beams[0]["file"]), ([], "../beams/r7.txt"))

    def test_files_are_checked(self):
        with self.assertRaises(ValueError):
            self.act(action="add", kind="beam", file=self.acc)                                  # not a BLTrackFile
        with self.assertRaises(ValueError):
            self.act(action="add", kind="fieldmap", file=os.path.join(self.d, "beams", "r7.txt"))   # not a map
        with self.assertRaises(ValueError):
            self.act(action="add", kind="fieldmap", file=os.path.join(self.d, "nothing.fld"))
        with open(self.acc) as f:
            self.assertNotIn("enabled", f.read())


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Instances(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.home = os.path.join(self.d, "home")
        self.env = dict(os.environ, ACCELOTL_HOME=self.home, HOME=self.home, PYTHONPATH=ROOT)
        self.p = write(os.path.join(self.d, "p.acc"), "world material=G4_Galactic\npart b box size=1,1,1 material=G4_Al\n")
        self.q = write(os.path.join(self.d, "q.acc"), "world material=G4_Galactic\npart c box size=2,2,2 material=G4_Cu\n")
        self.procs = []

    def tearDown(self):
        for pr in self.procs:
            pr.terminate()
            pr.wait(10)
        for i in self.instances():          # instances started by the API (their own sessions)
            try:
                os.kill(i["pid"], 15)
            except OSError:
                pass
        shutil.rmtree(self.d, ignore_errors=True)

    def instances(self):
        out = []
        d = os.path.join(self.home, "open")
        for n in (os.listdir(d) if os.path.isdir(d) else []):
            if n.endswith(".json"):
                with open(os.path.join(d, n)) as f:
                    out.append(json.load(f))
        return out

    def start(self, path, *extra):
        port = free_port()
        pr = subprocess.Popen([sys.executable, "-m", "accelotl", "gui", path, "--no-browser", "--port", str(port), *extra],
                              env=self.env, cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.procs.append(pr)
        t = time.time()
        while time.time() - t < 30:
            try:
                html = urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=2).read().decode()
                return port, html.split('ACCELOTL_TOKEN = "')[1].split('"')[0], pr
            except OSError:
                time.sleep(0.2)
        raise AssertionError("the server did not start")

    def post(self, port, token, body):
        req = urllib.request.Request(f"http://127.0.0.1:{port}/api/projects", data=json.dumps(body).encode(),
                                     headers={"X-Accelotl-Token": token, "Content-Type": "application/json"})
        return json.loads(urllib.request.urlopen(req, timeout=60).read())

    def test_a_project_open_twice_is_noticed(self):
        port, token, _ = self.start(self.p)
        self.assertEqual([(i["port"], i["path"]) for i in self.instances()], [(port, self.p)])
        r = self.post(port, token, {"action": "open-new", "path": self.q})
        url = r["url"]
        state = json.loads(urllib.request.urlopen(url + "api/state", timeout=60).read())
        self.assertEqual(state["path"], self.q)                                          # a second instance, on q
        listing = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/api/projects", timeout=10).read())
        self.assertEqual([o["url"] for o in next(p for p in listing["projects"] if p["path"] == self.q)["open_in"]], [url])
        self.assertIn("already_open", self.post(port, token, {"action": "open", "path": self.q}))       # open elsewhere
        self.assertIn("already_open", self.post(port, token, {"action": "open-new", "path": self.p}))   # open here
        dup = self.post(port, token, {"action": "duplicate", "path": self.q})["path"]
        self.assertEqual(os.path.basename(dup), "q_1.acc")
        self.assertEqual(self.post(port, token, {"action": "open", "path": dup})["path"], dup)

    def test_idle_instances_stop(self):
        port, token, pr = self.start(self.q, "--idle-exit", "1")
        self.assertEqual(pr.wait(30), 0)
        self.assertEqual(self.instances(), [])                                           # deregistered


if __name__ == "__main__":
    unittest.main()
