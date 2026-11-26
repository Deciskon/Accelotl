"""Tests that need OpenCASCADE (cadquery-ocp-novtk); skipped without it.

A synthetic STEP assembly is built here, so the tests need no external file.
"""
import math
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from accelotl import cad, compiler, edits, geom  # noqa: E402

HAVE_OCP = cad.ocp_available()


def make_step(path):
    """An assembly: a box, a tube (both recognisable) and a filleted block (mesh), the tube placed twice."""
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.BRepFilletAPI import BRepFilletAPI_MakeFillet
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopoDS import TopoDS
    from OCP.gp import gp_Pnt
    box = cad.primitive_shape("box", {"size": [20, 10, 4]})
    tube = cad.primitive_shape("tubs", {"rIn": 5, "rOut": 6, "length": 30})
    blk = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), 10, 10, 10).Shape()
    f = BRepFilletAPI_MakeFillet(blk)
    e = TopExp_Explorer(blk, TopAbs_EDGE)
    f.Add(1.5, TopoDS.Edge(e.Current()))
    fil = f.Shape()
    R = geom.rotation_matrix([("X", 90)])
    cad.write_step(path, [
        {"name": "base", "shape": box, "transform": geom.Transform(t=(0, 0, -50)), "color": (0.5, 0.5, 0.5)},
        {"name": "tube", "shape": tube, "transform": geom.Transform(R, (0, 0, 0)), "color": (0.8, 0.4, 0.1)},
        {"name": "tube2", "shape": tube, "transform": geom.Transform(t=(40, 0, 0)), "color": (0.8, 0.4, 0.1)},
        {"name": "block", "shape": fil, "transform": geom.Transform(t=(-40, 0, 0)), "color": None},
    ])


@unittest.skipUnless(HAVE_OCP, "OpenCASCADE (OCP) not installed")
class StepImport(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.step = os.path.join(cls.tmp.name, "asm.step")
        make_step(cls.step)
        cls.acc = os.path.join(cls.tmp.name, "t.acc")
        with open(cls.acc, "w") as f:
            f.write("world material=G4_Galactic\nimport asm.step name=asm tol=0.01 material=G4_Al\n")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_read_assembly(self):
        solids, warns = cad.read_step(self.step)
        self.assertEqual(warns, [])
        self.assertEqual(len(solids), 4)
        self.assertEqual(len({s.shape_key for s in solids}), 3)     # the two tubes share one shape

    def test_recognition_and_measured_tessellation(self):
        m, _ = compiler.compile_file(self.acc)
        self.assertEqual([d.message for d in m.diagnostics if d.severity == "error"], [])
        kinds = sorted(p.rep["type"] for p in m.placements)
        self.assertEqual(kinds, ["box", "tessellated", "tubs", "tubs"])
        tube = next(p for p in m.placements if p.rep["type"] == "tubs" and abs(p.transform.t[0] - 40) < 1e-9)
        s = m.solids[tube.solid]
        self.assertAlmostEqual(s["innerRadius"], 5); self.assertAlmostEqual(s["outerRadius"], 6); self.assertAlmostEqual(s["length"], 30)
        blk = next(p for p in m.placements if p.rep["type"] == "tessellated")
        self.assertTrue(blk.rep["tol_met"]); self.assertLessEqual(blk.rep["deviation"], 0.01)
        self.assertTrue(blk.rep["watertight"])
        self.assertLess(abs(blk.rep["dvol_pct"]), 0.05)

    def test_cad_move_override_and_back(self):
        m, text = compiler.compile_file(self.acc)
        sc = compiler.scene(m, "t", self.acc)
        idx = {p["id"]: p for p in sc["placements"]}
        blk = next(p for p in sc["placements"] if p["rep"]["type"] == "tessellated")
        R = geom.rotation_matrix([("Z", 10)])
        R = geom.mmul(R, tuple(blk["rotation"]))
        piv = blk["cad"]["pivot_global"]
        # rotate 10 deg about the part centre and shift by (1, 2, 3)
        T0 = geom.Transform(tuple(blk["rotation"]), tuple(blk["position"]))
        Tc = geom.Transform.translation(piv)
        T1 = geom.Transform.translation((1, 2, 3)) @ Tc @ geom.Transform(geom.rotation_matrix([("Z", 10)])) @ Tc.inverse() @ T0
        new, labels = edits.apply_ops(text, [{"op": "move", "target": blk["id"], "rotation": list(T1.R), "position": list(T1.t)}], idx, m.params)
        self.assertIn("offset=1,2,3", new); self.assertIn("rotate=Z(10)", new)
        m2 = compiler.compile_text(new, self.acc)
        p2 = next(p for p in m2.placements if p.id == blk["id"])
        for a, b in zip(p2.transform.t, T1.t):
            self.assertAlmostEqual(a, b, places=9)
        self.assertTrue(p2.cad["deviates"])
        idx2 = {p["id"]: p for p in compiler.scene(m2, "t", self.acc)["placements"]}
        back, _ = edits.apply_ops(new, [{"op": "move", "target": blk["id"], "rotation": blk["rotation"], "position": blk["position"]}], idx2, m2.params)
        self.assertEqual(back, text)        # the override line disappears again

    def test_exact_measurement_queries(self):
        from accelotl import measure
        m, _ = compiler.compile_file(self.acc)
        tube = next(p for p in m.placements if p.rep["type"] == "tubs" and abs(p.transform.t[0] - 40) < 1e-9)
        _, shape, T = measure.shape_and_transform(m, tube.id, tube.transform.R, tube.transform.t)
        f = measure.feature(shape, T, tube.transform.apply((6.002, 0, 3.0)), 0.5)          # 2 um outside the outer wall
        s = f["surface"]
        self.assertEqual(s["type"], "Cylinder"); self.assertAlmostEqual(s["radius"], 6.0, places=9)
        self.assertAlmostEqual(s["dist"], 0.002, places=9)
        for a, b in zip(s["axis_point"], tube.transform.apply((0, 0, 3.0))):
            self.assertAlmostEqual(a, b, places=9)
        f = measure.feature(shape, T, tube.transform.apply((6.0, 0, 14.9)), 0.5)           # next to the rim
        self.assertEqual(f["edge"]["type"], "circle"); self.assertAlmostEqual(f["edge"]["radius"], 6.0, places=9)
        for a, b in zip(f["edge"]["centre"], tube.transform.apply((0, 0, 15.0))):
            self.assertAlmostEqual(a, b, places=9)
        wb = measure.dimensions(shape, T)
        self.assertAlmostEqual(wb[3] - wb[0], 12.0, places=6); self.assertAlmostEqual(wb[5] - wb[2], 30.0, places=6)
        self.assertAlmostEqual(tube.rep["volume"], math.pi * (36 - 25) * 30, places=6)

    def test_step_export_reimport_is_exact_for_clean_geometry(self):
        from accelotl.exports import export
        m, _ = compiler.compile_file(self.acc)
        out = export(m, self.tmp.name, "t", "step")
        a, _ = cad.read_step(self.step)
        b, _ = cad.read_step(out["path"])
        va = sorted(round(cad.brep_volume(s.shape), 6) for s in a)
        vb = sorted(round(cad.brep_volume(s.shape), 6) for s in b)
        self.assertEqual(va, vb)
        ta = sorted(tuple(round(x, 9) for x in s.transform.t) for s in a)
        tb = sorted(tuple(round(x, 9) for x in s.transform.t) for s in b)
        self.assertEqual(ta, tb)


if __name__ == "__main__":
    unittest.main()
