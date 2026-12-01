"""Step limits: `physics stepmax` in every volume, `stepmax=` of the world, a part, an import or an override in
those volumes only, and the finer limit always wins (a volume's own limit can only make steps shorter).

Checked in the compiler (precedence, warnings, errors, the package), in what Geant4 holds for every logical volume
(accrun --dump), and in tracking itself (the step points of a muon). The runner tests need ./acc build.
"""
import array
import base64
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from accelotl import cad, compiler, package, runner  # noqa: E402

ACCRUN = runner.accrun_path()


class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def compile(self, text):
        path = os.path.join(self.d, "t.acc")
        with open(path, "w") as f:
            f.write(text)
        m, _ = compiler.compile_file(path)
        return m, path

    def diags(self, m, severity):
        return [(d.line, d.message) for d in m.diagnostics if d.severity == severity]


class Compiler(Base):
    def test_precedence_and_the_finer_limit_wins(self):
        m, path = self.compile("param s=0.5\nworld material=G4_Galactic stepmax=0.2\nphysics FTFP_BERT stepmax=1\n"
                               "part fine box size=10,10,10 material=G4_Al stepmax=$s/5\n"
                               "part coarse box size=10,10,10 material=G4_Al position=0,0,50 stepmax=3\n"
                               "part plain box size=10,10,10 material=G4_Al position=0,0,100\n")
        self.assertEqual(self.diags(m, "error"), [])
        warn = self.diags(m, "warning")
        self.assertEqual([l for l, _ in warn], [5])                         # coarse: not finer than physics
        self.assertIn("the finer limit applies", warn[0][1])
        sc = compiler.scene(m, "t", path)
        eff = {p["id"]: (p["stepmax"], p["stepmax_effective"]) for p in sc["placements"]}
        self.assertEqual(eff, {"fine": (0.1, 0.1), "coarse": (3.0, 1.0), "plain": (None, 1.0)})
        self.assertIn("step limit 0.1 mm (its own)", next(p for p in sc["placements"] if p["id"] == "fine")["info"])
        self.assertIn("step limit 1 mm (physics stepmax)", next(p for p in sc["placements"] if p["id"] == "plain")["info"])
        json.dumps(sc)
        pkg, _ = package.write_package(m, path, "", need_beam=False)
        g = json.load(open(os.path.join(pkg, "geometry.json")))
        self.assertEqual(g["physics"]["stepmax"], 1.0)
        self.assertEqual(g["world"]["stepmax"], 0.2)
        self.assertEqual({v["id"]: v.get("stepmax") for v in g["volumes"]}, {"fine": 0.1, "coarse": None, "plain": None})

    def test_without_physics_stepmax_only_the_own_limits(self):
        m, path = self.compile("world material=G4_Galactic stepmax=0.7\npart gate box size=10,10,0.1 material=G4_Al stepmax=0.07\n"
                               "part acs box size=10,10,10 material=G4_Al position=0,0,50\n")
        pkg, _ = package.write_package(m, path, "", need_beam=False)
        g = json.load(open(os.path.join(pkg, "geometry.json")))
        self.assertNotIn("stepmax", g["physics"])
        self.assertEqual(g["world"]["stepmax"], 0.7)
        self.assertEqual({v["id"]: v.get("stepmax") for v in g["volumes"]}, {"gate": 0.07, "acs": None})

    def test_errors(self):
        for bad in ("0", "-1", "$nope", "abc"):
            m, _ = self.compile(f"world material=G4_Galactic\npart a box size=1,1,1 material=G4_Al stepmax={bad}\n")
            self.assertTrue(any(l == 2 for l, _ in self.diags(m, "error")), bad)
        m, _ = self.compile("world material=G4_Galactic stepmax=0\n")
        self.assertTrue(self.diags(m, "error"))

    @unittest.skipUnless(cad.ocp_available(), "OpenCASCADE not installed")
    def test_imports_and_overrides(self):
        from test_cad import make_step
        make_step(os.path.join(self.d, "asm.step"))
        m, path = self.compile(f'world material=G4_Galactic\nphysics FTFP_BERT stepmax=2\n'
                               f'import "{self.d}/asm.step" name=asm tol=0.01 material=G4_Al stepmax=0.5\n'
                               f'  override asm/block* stepmax=0.05\n')
        self.assertEqual(self.diags(m, "error"), [])
        own = {p.id: p.stepmax for p in m.placements}
        blocks = [k for k in own if k.split("/")[-1].startswith("block")]
        self.assertTrue(blocks and len(blocks) < len(own))
        self.assertTrue(all(own[k] == 0.05 for k in blocks))
        self.assertTrue(all(v == 0.5 for k, v in own.items() if k not in blocks))
        pkg, _ = package.write_package(m, path, "", need_beam=False)
        vols = json.load(open(os.path.join(pkg, "geometry.json")))["volumes"]
        self.assertEqual({v["id"]: v["stepmax"] for v in vols}, own)


@unittest.skipUnless(ACCRUN, "accrun not built (./acc build)")
class Runner(Base):
    TEXT = ("world material=G4_Galactic size=200,200,400 stepmax=50\n"
            "part fine box size=50,50,20 material=G4_Galactic position=0,0,-50 stepmax=0.5\n"
            "part free box size=50,50,20 material=G4_Galactic position=0,0,50\n"
            "beam particle=mu+ momentum=28 position=0,0,-150 direction=0,0,1\n"
            "physics FTFP_BERT\nrun events=1 threads=1 seed=3 tracks=1\noutput format=csv\n")

    def run_acc(self, text):
        m, path = self.compile(text)
        self.assertEqual(self.diags(m, "error"), [])
        pkg, out = package.write_package(m, path, text)
        dump = os.path.join(self.d, "dump.json")
        lines = []
        self.assertEqual(runner.run(runner.command(pkg, dump=dump), on_line=lines.append), 0, "\n".join(lines[-15:]))
        return out, runner.read_json(dump)

    def test_geant4_holds_the_limits_and_tracking_obeys_them(self):
        out, dump = self.run_acc(self.TEXT)
        self.assertEqual(dump["world_stepmax_mm"], 50)
        self.assertEqual({v["id"]: v["stepmax_mm"] for v in dump["volumes"]}, {"fine": 0.5, "free": 0})
        tr = next(t for t in runner.read_tracks(out) if t["track"] == 1)
        z = sorted(array.array("f", base64.b64decode(tr["xyz"]))[2::3])
        inside = lambda lo, hi: [v for v in z if lo - 1e-3 <= v <= hi + 1e-3]       # noqa: E731
        fine, free = inside(-60, -40), inside(40, 60)
        self.assertGreaterEqual(len(fine), 41)                         # 20 mm in steps of at most 0.5 mm
        self.assertLessEqual(max(b - a for a, b in zip(fine, fine[1:])), 0.5 + 1e-4)
        self.assertEqual(len(free), 2)                                  # entry and exit: one step
        world = [v for v in z if -150 <= v <= -60]
        self.assertGreaterEqual(len(world), 2 + 1)                      # 90 mm of world in steps of at most 50 mm

    def test_physics_stepmax_everywhere_and_a_finer_own(self):
        text = self.TEXT.replace("physics FTFP_BERT", "physics FTFP_BERT stepmax=2")
        _, dump = self.run_acc(text)
        self.assertEqual(dump["world_stepmax_mm"], 2)                    # the world's 50 is coarser: physics applies
        self.assertEqual({v["id"]: v["stepmax_mm"] for v in dump["volumes"]}, {"fine": 0.5, "free": 2})


if __name__ == "__main__":
    unittest.main()
