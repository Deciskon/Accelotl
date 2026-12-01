"""Mates (accelotl/mates.py) and the edit operations of the GUI's Edit mode (add, remove, duplicate parts; add an
import; a new CAD file for an import).

The mate math is checked on random placements (residuals, and that the part moves only as far as the mate
requires), then end to end on exact geometry: features picked with accelotl.measure on two parts, the mate applied
to the moving part, and the result measured again with OCCT.
"""
import math
import os
import random
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from accelotl import cad, compiler, edits, geom, mates  # noqa: E402

rng = random.Random(20261201)


def rvec(s=50.0):
    return [rng.uniform(-s, s) for _ in range(3)]


def runit():
    v = rvec(1)
    n = math.sqrt(sum(x * x for x in v))
    return [x / n for x in v]


def dot(a, b):
    return sum(x * y for x, y in zip(a, b))


class MateMath(unittest.TestCase):
    def test_rotation_between(self):
        for _ in range(200):
            a, b = runit(), runit()
            R = mates.rotation_between(a, b)
            self.assertLess(max(abs(x - y) for x, y in zip(mates._mv(R, a), b)), 1e-14)
            Rt = [R[3 * j + i] for i in range(3) for j in range(3)]           # orthonormal, det +1
            I = [sum(R[3 * i + k] * Rt[3 * k + j] for k in range(3)) for i in range(3) for j in range(3)]
            self.assertLess(max(abs(x - (1.0 if k in (0, 4, 8) else 0.0)) for k, x in enumerate(I)), 1e-14)
            det = R[0] * (R[4] * R[8] - R[5] * R[7]) - R[1] * (R[3] * R[8] - R[5] * R[6]) + R[2] * (R[3] * R[7] - R[4] * R[6])
            self.assertAlmostEqual(det, 1.0, places=13)
        a = runit()                                                            # opposite vectors: half a turn
        R = mates.rotation_between(a, [-x for x in a])
        self.assertLess(max(abs(x + y) for x, y in zip(mates._mv(R, a), a)), 1e-14)

    def test_every_mate_is_satisfied_and_minimal(self):
        for _ in range(100):
            for kind in ("flush", "aligned", "concentric", "insert", "coincident", "point on plane", "plane through point", "point on axis", "axis through point"):
                gap = rng.choice([0.0, 0.25, -1.5]) if kind in ("flush", "aligned", "insert", "point on plane") else 0.0
                if kind in ("flush", "aligned"):
                    m, t = {"kind": "plane", "point": rvec(), "normal": runit()}, {"kind": "plane", "point": rvec(), "normal": runit()}
                elif kind in ("concentric", "insert"):
                    c = kind == "insert"
                    m, t = {"kind": "axis", "point": rvec(), "dir": runit(), "centre": c}, {"kind": "axis", "point": rvec(), "dir": runit(), "centre": c}
                elif kind == "coincident":
                    m, t = {"kind": "point", "point": rvec()}, {"kind": "point", "point": rvec()}
                elif kind == "point on plane":
                    m, t = {"kind": "point", "point": rvec()}, {"kind": "plane", "point": rvec(), "normal": runit()}
                elif kind == "plane through point":
                    m, t = {"kind": "plane", "point": rvec(), "normal": runit()}, {"kind": "point", "point": rvec()}
                elif kind == "point on axis":
                    m, t = {"kind": "point", "point": rvec()}, {"kind": "axis", "point": rvec(), "dir": runit()}
                else:
                    m, t = {"kind": "axis", "point": rvec(), "dir": runit()}, {"kind": "point", "point": rvec()}
                r = mates.solve(m, t, gap=gap, flip=kind == "aligned")
                self.assertLess(r["residual"], 1e-11, (kind, r))
                moved = mates.apply(r["rotation"], r["translation"], m["point"])
                d = [moved[i] - m["point"][i] for i in range(3)]
                # minimal: the moving point travels only along the constrained direction(s)
                if kind in ("flush", "aligned", "point on plane"):
                    n = t["normal"]
                    perp = [d[i] - dot(d, n) * n[i] for i in range(3)]
                    self.assertLess(math.sqrt(dot(perp, perp)), 1e-11, kind)
                if kind == "concentric":
                    self.assertLess(abs(dot(d, t["dir"])), 1e-11)
                if kind in ("plane through point",):
                    self.assertLess(math.sqrt(dot(d, d)) - abs(dot(d, m["normal"])), 1e-11)

    def test_flip_and_errors(self):
        m = {"kind": "plane", "point": [0, 0, 5], "normal": [0, 0, 1]}
        t = {"kind": "plane", "point": [0, 0, 0], "normal": [0, 0, 1]}
        r = mates.solve(m, t)                                   # flush: m's normal turned to -z, touching t at z=0
        self.assertLess(abs(mates._mv(r["rotation"], m["normal"])[2] + 1), 1e-14)
        self.assertLess(abs(mates.apply(r["rotation"], r["translation"], m["point"])[2]), 1e-14)
        r = mates.solve(m, t, flip=True, gap=2)                 # aligned, 2 mm above
        self.assertEqual(r["rotation"], [1.0, 0, 0, 0, 1.0, 0, 0, 0, 1.0])
        self.assertAlmostEqual(mates.apply(r["rotation"], r["translation"], m["point"])[2], 2.0, places=14)
        with self.assertRaises(ValueError):
            mates.solve(m, {"kind": "axis", "point": [0, 0, 0], "dir": [0, 0, 1]})


@unittest.skipUnless(cad.ocp_available(), "OpenCASCADE not installed")
class MateOnExactGeometry(unittest.TestCase):
    def test_flush_and_insert_on_the_brep(self):
        from accelotl import measure
        from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
        from OCP.BRepExtrema import BRepExtrema_DistShapeShape
        d = tempfile.mkdtemp()
        path = os.path.join(d, "t.acc")
        with open(path, "w") as f:
            f.write("world material=G4_Galactic\n"
                    "part plate box size=40,30,4 material=G4_Al position=3,-7,11 rotation=X(23),Y(-11),Z(40)\n"
                    "part block box size=10,12,8 material=G4_Al position=60,20,-30 rotation=Z(15),X(70)\n"
                    "part pipe tubs rIn=2 rOut=3 length=20 material=G4_Al position=-50,10,40 rotation=Y(33)\n"
                    "part hole tubs rIn=3 rOut=8 length=6 material=G4_Al position=20,60,0 rotation=X(-17)\n")
        m, _ = compiler.compile_file(path)
        P = {p.id: p for p in m.placements}

        def feat(pid, point, snap=False):
            p = P[pid]
            _, shape, T = measure.shape_and_transform(m, pid, p.transform.R, p.transform.t)
            return mates.feature_from_measure(measure.feature(shape, T, point, 1.0 if snap else 0), snap), shape, T

        def moved_shape(shape, T, r):
            D = geom.Transform(r["rotation"], r["translation"]) @ T
            return BRepBuilderAPI_Transform(shape, measure._gp(D), True).Shape()

        # the block's face onto the plate's top face, 0.5 mm above it: the block keeps its place along the face,
        # so every vertex of the moved block (exact B-rep) is >= 0.5 mm above the top plane, the mated face's at 0.5
        from OCP.BRep import BRep_Tool
        from OCP.TopAbs import TopAbs_VERTEX
        from OCP.TopExp import TopExp_Explorer
        from OCP.TopoDS import TopoDS
        top = P["plate"].transform.apply((0, 0, 2.0))
        fb, sb, Tb = feat("block", P["block"].transform.apply((0, 0, 4.0)))
        fp, sp, Tp = feat("plate", top)
        self.assertEqual((fb["kind"], fp["kind"]), ("plane", "plane"))
        r = mates.solve(fb, fp, gap=0.5)
        pts, ex = {}, TopExp_Explorer(moved_shape(sb, Tb, r), TopAbs_VERTEX)
        while ex.More():                                   # each vertex is met once per edge and face: keep distinct ones
            q = BRep_Tool.Pnt_s(TopoDS.Vertex(ex.Current())); ex.Next()
            pts[tuple(round(c, 9) for c in (q.X(), q.Y(), q.Z()))] = (q.X(), q.Y(), q.Z())
        heights = [sum((c - t) * n for c, t, n in zip(v, fp["point"], fp["normal"])) for v in pts.values()]
        self.assertEqual(len(heights), 8)
        self.assertAlmostEqual(min(heights), 0.5, places=11)
        self.assertEqual(sum(1 for h in heights if abs(h - 0.5) < 1e-9), 4)            # the four corners of that face
        self.assertAlmostEqual(max(heights), 0.5 + 8, places=11)                        # the block is 8 mm tall
        del BRepExtrema_DistShapeShape
        # the pipe's end circle into the ring's bore circle: concentric and sharing the centre
        fe, se, Te = feat("pipe", P["pipe"].transform.apply((3.0, 0, 10.0)), snap=True)
        fh, sh, Th = feat("hole", P["hole"].transform.apply((3.0, 0, 3.0)), snap=True)
        self.assertEqual((fe["kind"], fh["kind"], fe.get("centre"), fh.get("centre")), ("axis", "axis", True, True))
        r = mates.solve(fe, fh)
        self.assertLess(r["residual"], 1e-11)
        c = mates.apply(r["rotation"], r["translation"], fe["point"])
        self.assertLess(math.dist(c, fh["point"]), 1e-11)


class EditOps(unittest.TestCase):
    TEXT = ("param L=100\nworld material=G4_Galactic\nmaterial Scint density=1.032 elements=C:9,H:10\n"
            "part a box size=10,10,10 material=G4_Al position=0,0,$L   # the first\n"
            "part b tubs rOut=5 length=20 material=Scint\n"
            "beam particle=mu+ momentum=28 position=0,0,-100 direction=0,0,1\n")

    def ops(self, ops, text=None):
        return edits.apply_ops(text or self.TEXT, ops, {}, {"L": "100"})[0]

    def test_add_remove_duplicate(self):
        t = self.ops([{"op": "add_part", "name": "c", "line": "part c box size=1,2,3 material=G4_Cu position=5,0,0"}])
        lines = t.splitlines()
        self.assertEqual(lines[5], "part c box size=1,2,3 material=G4_Cu position=5,0,0")     # after the last part
        with self.assertRaises(edits.EditError):
            self.ops([{"op": "add_part", "name": "a", "line": "part a box size=1,1,1 material=G4_Al"}])
        t = self.ops([{"op": "remove_part", "target": "a"}])
        self.assertNotIn("part a ", t)
        self.assertIn("part b tubs", t)
        t = self.ops([{"op": "duplicate_part", "target": "a", "name": "a2", "position": [1.5, -2, 0.25]}])
        self.assertIn("part a2 box size=10,10,10 material=G4_Al position=1.5,-2,0.25   # the first", t)
        self.assertIn("part a box size=10,10,10 material=G4_Al position=0,0,$L", t)
        both = self.ops([{"op": "define_material", "name": "X1", "line": "material X1 density=1 elements=H:1"},
                         {"op": "define_material", "name": "X2", "line": "material X2 density=2 elements=H:1"}])
        self.assertIn("material X1", both)
        self.assertIn("material X2", both)                      # two definitions are two edits, not one replacing the other

    def test_add_part_from_fields(self):
        R = __import__("accelotl.geom", fromlist=["x"]).rotation_matrix([("X", 30), ("Z", -12.5)])
        op = {"op": "add_part", "name": "c", "command": "part", "shape": "tubs", "params": {"rIn": 2, "rOut": 5.5, "length": 20},
              "material": "G4_Cu", "position": [1.0000000004, -2, 30], "rotation": R}
        t = self.ops([op])
        line = next(l for l in t.splitlines() if l.startswith("part c "))
        self.assertEqual(line, "part c tubs rIn=2 rOut=5.5 length=20 material=G4_Cu position=1,-2,30 rotation=X(30),Z(-12.5)")
        vd = edits.part_line({"command": "virtualdetector", "name": "vd1", "shape": "box", "params": {"size": [40, 40, 0.01]}})
        self.assertEqual(vd, "virtualdetector vd1 box size=40,40,0.01")

    def test_imports(self):
        t = self.ops([{"op": "add_import", "name": "det", "line": "import imports/det.step name=det material=G4_Al"}])
        self.assertIn("import imports/det.step name=det material=G4_Al", t)
        t2 = t + "import other.step name=o material=G4_Al\n  override o/x* material=G4_Cu\n"
        t3 = self.ops([{"op": "add_import", "name": "n", "line": "import n.stl name=n material=G4_Al"}], t2)
        self.assertTrue(t3.index("import n.stl") > t3.index("override o/x*"))            # after the last import's overrides
        t4 = self.ops([{"op": "import_file", "target": "o", "value": "imports/other v2.step"}], t2)
        self.assertIn('import "imports/other v2.step" name=o material=G4_Al', t4)
        t5 = self.ops([{"op": "import_file", "target": "other", "value": "imports/other-2.step"}], t + "import cad/other.step material=G4_Al\n")
        self.assertIn("import imports/other-2.step material=G4_Al name=other", t5)        # keeps its name (and its parts')


if __name__ == "__main__":
    unittest.main()
