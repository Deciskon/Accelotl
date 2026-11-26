"""Tests of the Geant4 runner (accrun). Skipped when runner/build/accrun is not built (./acc build).

They check that Geant4 builds EXACTLY the model (rotations, positions, solid volumes, materials),
that overlaps are found where they are planted, and that beam files are read as specified.
"""
import json
import math
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from accelotl import cad, compiler, geom, materials, package, runner  # noqa: E402

ACCRUN = runner.accrun_path()


def run_acc(test, text, files=None, **kw):
    d = tempfile.mkdtemp()
    test.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
    for name, content in (files or {}).items():
        with open(os.path.join(d, name), "w") as f:
            f.write(content)
    path = os.path.join(d, "t.acc")
    with open(path, "w") as f:
        f.write(text)
    m, _ = compiler.compile_file(path)
    pkg, out = package.write_package(m, path, text, need_beam=not kw.get("no_run"))
    dump = os.path.join(d, "dump.json")
    lines = []
    rc = runner.run(runner.command(pkg, dump=dump, **kw), on_line=lines.append)
    test.assertEqual(rc, 0, "\n".join(lines[-20:]))
    return m, out, runner.read_json(dump), lines


GEOMETRY = """
world material=G4_Galactic
material Scint density=1.032 elements=C:9,H:10
material Mix density=4.5 fractions=G4_Al:0.5,Fe:0.25,G4_WATER:0.25
part a box size=10,20,30 material=G4_Al position=40,-20,5 rotation=X(31),Y(-17.5),Z(250)
part b tubs rIn=3 rOut=7 length=25 dphi=270 material=Scint position=-30,12,-40 rotation=Z(12),X(90)
part c sphere rIn=2 rOut=9 material=Mix position=0,60,0 rotation=Y(45)
part d polycone z=-10,0,15 rIn=0,1,2 rOut=5,8,4 material=G4_Cu position=0,-60,30 rotation=X(-30),Z(60)
part e cons rOut1=6 rOut2=3 length=12 material=G4_W position=70,70,-70 rotation=Y(90),X(13.7)
"""


@unittest.skipUnless(ACCRUN, "accrun not built (./acc build)")
class Runner(unittest.TestCase):
    def assertGeometryMatches(self, m, dump):
        P = {p.id: p for p in m.placements if p.enabled}
        self.assertEqual(len(dump["volumes"]), len(P))
        for v in dump["volumes"]:
            p = P[v["id"]]
            for a, b in zip(v["rotation"], p.transform.R):
                self.assertAlmostEqual(a, b, delta=1e-12, msg=f"{p.id} rotation")
            for a, b in zip(v["position"], p.transform.t):
                self.assertAlmostEqual(a, b, delta=1e-12, msg=f"{p.id} position")
            s = m.solids[p.solid]
            ref = s["_mesh"].volume() if "_mesh" in s else p.rep["volume"]
            self.assertAlmostEqual(v["volume_mm3"] / ref, 1.0, delta=1e-9, msg=f"{p.id} volume {v['volume_mm3']} vs {ref}")
            self.assertEqual(v["material"], p.material)
            rho = materials.nist()[p.material]["density"] if p.material in materials.nist() else m.materials[p.material]["density"]
            self.assertAlmostEqual(v["density"], rho, delta=1e-12 * rho)
        self.assertEqual(sum(x["rejected"] for x in dump["meshes"]), 0)

    def test_primitives_are_built_exactly(self):
        m, out, dump, _ = run_acc(self, GEOMETRY, no_run=True)
        self.assertGeometryMatches(m, dump)
        kinds = sorted(v["solid"] for v in dump["volumes"])
        self.assertEqual(kinds, ["G4Box", "G4Polycone", "G4Polycone", "G4Sphere", "G4Tubs"])

    @unittest.skipUnless(cad.ocp_available(), "OpenCASCADE not installed")
    def test_cad_assembly_is_built_exactly(self):
        from test_cad import make_step
        d = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
        make_step(os.path.join(d, "asm.step"))
        text = f'world material=G4_Galactic\nimport "{d}/asm.step" name=asm tol=0.01 material=G4_Al\n  override asm/block* offset=0.5,-1,2 rotate=Z(7)\n'
        m, out, dump, _ = run_acc(self, text, no_run=True)
        self.assertGeometryMatches(m, dump)

    def test_planted_overlap_is_found(self):
        text = ("world material=G4_Galactic\npart a box size=20,20,20 material=G4_Al\n"
                "part b box size=20,20,20 material=G4_Al position=0,0,19\n"          # 1 mm overlap
                "part c box size=20,20,20 material=G4_Al position=0,0,-20\n")        # touches a: no overlap
        m, out, dump, _ = run_acc(self, text, no_run=True, overlaps=2000)
        ov = runner.read_json(os.path.join(out, "overlaps.json"))
        deep = [o for o in ov["overlaps"] if o["above_tolerance"]]
        self.assertEqual(len(deep), 1)
        self.assertEqual({deep[0]["a"], deep[0]["b"]}, {"a", "b"})
        self.assertAlmostEqual(deep[0]["depth_mm"], 1.0, delta=1e-6)

    def test_beam_file_with_and_without_spin(self):
        rows = ["#cm cm cm MeV/c MeV/c MeV/c ns - - - - -",
                "0 0 -5 0 0 28 0 -13 101 0 0 1",               # 12 columns, positions in cm
                "0.1 0 -5 0 0 28 1.5 -13 102 0 0 1 0 0 -1",    # 15 columns: spin
                "# a comment line",
                "0 0.1 -5 0 0 28 0 -13 103 0 0 1"]
        text = ("world material=G4_Galactic\nvirtualdetector vd tubs rOut=50 length=0.01\n"
                "beam file=beam.txt first=102\nrun events=10 threads=1 seed=3 tracks=5\n")
        m, out, dump, lines = run_acc(self, text, files={"beam.txt": "\n".join(rows) + "\n"})
        md = runner.read_json(os.path.join(out, "metadata.json"))
        self.assertEqual(md["events"], 2)                       # EventIDs 102 and 103 (first=102); 10 requested
        self.assertTrue(any("2 particles in the beam file" in l for l in lines))
        tracks = runner.read_tracks(out)
        self.assertEqual(sorted({t["input_event"] for t in tracks}), [102, 103])
        mu = [t for t in tracks if t["track"] == 1]
        import array, base64
        z0 = array.array("f", base64.b64decode(mu[0]["xyz"]))[2]
        self.assertAlmostEqual(z0, -50.0, places=4)             # -5 cm

    def test_primary_outside_the_world_is_a_compile_error(self):
        m = compiler.compile_text("world material=G4_Galactic size=100,100,100\npart a box size=10,10,10 material=G4_Al\n"
                                  "beam particle=mu+ momentum=28 position=0,0,-80\n", "/tmp/x.acc")
        self.assertTrue(any("does not contain" in d.message for d in m.diagnostics if d.severity == "error"))


if __name__ == "__main__":
    unittest.main()
