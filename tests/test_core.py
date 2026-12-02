"""Unit tests that need only the standard library (no OpenCASCADE).

    python3 -m unittest discover -s tests -v
"""
import math
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from accelotl import cad, compiler, edits, expr, geom, syntax  # noqa: E402


class Syntax(unittest.TestCase):
    def test_spans_comments_continuation_quotes(self):
        text = 'part a box size=1,2,3 \\\n   rotation=Y(-42.3),Z(1)  # comment\nimport "dir with space/f.step" name=x\n'
        st, d = syntax.parse(text)
        self.assertEqual(d, [])
        self.assertEqual([s.command for s in st], ["part", "import"])
        a = st[0].get("rotation")
        self.assertEqual(text[a.vstart:a.vend], "Y(-42.3),Z(1)")
        self.assertEqual((st[0].line, st[0].end_line), (1, 2))
        self.assertEqual(st[1].positional[0].value, "dir with space/f.step")

    def test_unterminated_quote(self):
        _, d = syntax.parse('import "oops\n')
        self.assertEqual(d[0].severity, "error")


class Expressions(unittest.TestCase):
    def test_params_units_functions(self):
        p = {"L": "100", "phi": "30"}
        self.assertEqual(expr.evaluate("$L*2.5", p), 250.0)
        self.assertAlmostEqual(expr.evaluate("${L}*cosd($phi)", p), 100 * math.cos(math.radians(30)))
        self.assertEqual(expr.evaluate("1.5*m + 2*cm", p), 1520.0)
        self.assertEqual(expr.evaluate("2^3", p), 8.0)
        self.assertEqual(expr.vector("1, atan2d(1,1), $L", p), [1.0, 45.0, 100.0])

    def test_rejects_code_and_unknowns(self):
        for bad in ("__import__('os')", "$nope", "foo", "1/0", "open(1)"):
            with self.assertRaises(expr.ExprError):
                expr.evaluate(bad, {})

    def test_fmt_roundtrips(self):
        for x in (0.1 + 0.2, 42.871, 1e-7, -3.0):
            self.assertEqual(float(expr.fmt(x)), x)


class Geometry(unittest.TestCase):
    def test_rotation_convention_and_decomposition(self):
        ops = [("Y", -37.5), ("Z", 12.25), ("X", -3.75)]
        R = geom.rotation_matrix(ops)
        # Y first, then Z, then X, about the fixed axes: R = Rx(c) Rz(b) Ry(a), written out
        a, b, c = (math.radians(x) for x in (-37.5, 12.25, -3.75))
        Ry = [[math.cos(a), 0, math.sin(a)], [0, 1, 0], [-math.sin(a), 0, math.cos(a)]]
        Rz = [[math.cos(b), -math.sin(b), 0], [math.sin(b), math.cos(b), 0], [0, 0, 1]]
        Rx = [[1, 0, 0], [0, math.cos(c), -math.sin(c)], [0, math.sin(c), math.cos(c)]]
        mm = lambda A, B: [[sum(A[i][k] * B[k][j] for k in range(3)) for j in range(3)] for i in range(3)]
        ref = [x for row in mm(Rx, mm(Rz, Ry)) for x in row]
        for x, y in zip(R, ref):
            self.assertAlmostEqual(x, y, places=12)
        R2 = geom.rotation_matrix(expr.rotation_ops(geom.rotation_string(R), {}))
        for a, b in zip(R, R2):
            self.assertAlmostEqual(a, b, places=10)

    def test_transform_inverse(self):
        T = geom.Transform(geom.rotation_matrix([("X", 30), ("Z", 70)]), (1, 2, 3))
        p = (4.0, -5.0, 6.0)
        q = T.inverse().apply(T.apply(p))
        for a, b in zip(p, q):
            self.assertAlmostEqual(a, b, places=12)


class Stl(unittest.TestCase):
    def test_write_read_cube(self):
        pts = [(x, y, z) for x in (0, 1) for y in (0, 1) for z in (0, 1)]
        idx = {p: i for i, p in enumerate(pts)}
        q = lambda *c: [idx[p] for p in c]
        quads = [q((0, 0, 0), (0, 1, 0), (1, 1, 0), (1, 0, 0)), q((0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1)),
                 q((0, 0, 0), (1, 0, 0), (1, 0, 1), (0, 0, 1)), q((0, 1, 0), (0, 1, 1), (1, 1, 1), (1, 1, 0)),
                 q((0, 0, 0), (0, 0, 1), (0, 1, 1), (0, 1, 0)), q((1, 0, 0), (1, 1, 0), (1, 1, 1), (1, 0, 1))]
        tris = [t for a, b, c, d in quads for t in ((a, b, c), (a, c, d))]
        m = cad.weld(pts, tris)
        self.assertAlmostEqual(m.volume(), 1.0)
        self.assertTrue(m.watertight())
        with tempfile.TemporaryDirectory() as d:
            f = os.path.join(d, "c.stl")
            cad.write_stl(f, [(m, geom.Transform(t=(10, 0, 0)))])
            m2 = cad.read_stl(f, scale=10.0)          # e.g. a file in cm
            self.assertAlmostEqual(m2.volume(), 1000.0, places=3)
            self.assertTrue(m2.watertight())


SRC = """# test
param L=100
world material=G4_Galactic
material Scint density=1.032 elements=C:9,H:10
part plate box size=60,150,0.05 material=Scint position=0,0,$L*2.5 rotation=Y(-37.5)
part pipe tubs rIn=10 rOut=12 length=$L material=G4_Al
virtualdetector vd tubs rOut=42 length=0.01
"""


class CompileAndEdit(unittest.TestCase):
    def compile(self, text):
        return compiler.compile_text(text, "/tmp/x.acc")

    def test_compile(self):
        m = self.compile(SRC)
        self.assertEqual([d.message for d in m.diagnostics if d.severity == "error"], [])
        plate = next(p for p in m.placements if p.id == "plate")
        self.assertEqual(plate.transform.t, (0.0, 0.0, 250.0))
        self.assertEqual(m.materials["Scint"]["elements"], [("C", 9.0), ("H", 10.0)])

    def test_precision_rules(self):
        m = self.compile(SRC.replace(" material=G4_Al", ""))
        self.assertTrue(any("no material for pipe" in d.message for d in m.diagnostics if d.severity == "error"))
        m = self.compile(SRC.replace("G4_Al", "G4_Aluminium"))
        self.assertTrue(any("unknown material 'G4_Aluminium'" in d.message for d in m.diagnostics))
        m = self.compile(SRC + "frobnicate x=1\n")
        self.assertTrue(any("unknown command" in d.message for d in m.diagnostics))

    def test_solid_keys_are_content_addressed(self):
        a = next(p for p in self.compile(SRC).placements if p.id == "pipe").solid
        b = next(p for p in self.compile(SRC.replace("L=100", "L=120")).placements if p.id == "pipe").solid
        self.assertNotEqual(a, b)

    def test_edits_keep_formatting_and_select_subsets(self):
        m = self.compile(SRC)
        sc = compiler.scene(m, "x.acc", "/tmp/x.acc")
        idx = {p["id"]: p for p in sc["placements"]}
        plate = idx["plate"]
        ops = [{"op": "move", "target": "plate", "rotation": plate["rotation"], "position": [0, 5, 250]},
               {"op": "set", "target": "pipe", "key": "material", "value": "G4_Cu"},
               {"op": "set", "target": "pipe", "key": "enabled", "value": "0"}]
        pr = edits.propose(SRC, ops, idx, m.params)
        self.assertIn("replaces an expression", pr["changes"][0]["label"])
        self.assertTrue(pr["after"].startswith("# test\n"))          # untouched lines stay
        new = edits.accept(SRC, ops, [1, 2], idx, m.params)
        self.assertIn("position=0,0,$L*2.5", new)                    # the dropped move left the expression alone
        self.assertIn("length=$L material=G4_Cu enabled=0", new)
        m2 = self.compile(new)
        self.assertFalse(next(p for p in m2.placements if p.id == "pipe").enabled)

    def test_colours_default_to_the_material_and_are_kept_in_the_code(self):
        from accelotl import materials
        m = self.compile(SRC)
        sc = compiler.scene(m, "x.acc", "/tmp/x.acc")
        idx = {p["id"]: p for p in sc["placements"]}
        al = materials.display_color("G4_Al", 2.699)
        self.assertEqual((idx["pipe"]["color"], idx["pipe"]["default_color"], idx["pipe"]["color_set"]), (al, al, False))
        # a colour chosen in the GUI: color="#rrggbb" (quoted: # starts a comment), back to the default by removing it
        new = edits.accept(SRC, [{"op": "set", "target": "pipe", "key": "color", "value": "#ff8800"}], [0], idx, m.params)
        self.assertIn('material=G4_Al color="#ff8800"', new)
        p2 = next(p for p in self.compile(new).placements if p.id == "pipe")
        self.assertEqual([round(c * 255) for c in p2.color], [255, 136, 0, 255])
        self.assertTrue(p2.color_set)
        sc2 = compiler.scene(self.compile(new), "x.acc", "/tmp/x.acc")
        idx2 = {p["id"]: p for p in sc2["placements"]}
        back = edits.accept(new, [{"op": "unset", "target": "pipe", "key": "color"}], [0], idx2, m.params)
        self.assertNotIn("color=", back.split("part pipe")[1].split("\n")[0])

    def test_trajectory_colours(self):
        m = self.compile(SRC)
        idx = {p["id"]: p for p in compiler.scene(m, "x", "x")["placements"]}
        new = edits.accept(SRC, [{"op": "trajectories", "value": "mu+:#ff8800,e-:#00aaff"}], [0], idx, m.params)
        self.assertIn('trajectories colors="mu+:#ff8800,e-:#00aaff"', new)
        sc = compiler.scene(self.compile(new), "x", "x")
        self.assertEqual(sc["trajectories"]["colors"]["mu+"], [1.0, 136 / 255, 0.0])
        again = edits.accept(new, [{"op": "trajectories", "value": "e-:#00aaff"}], [0], idx, m.params)
        self.assertEqual(again.count("trajectories"), 1)
        self.assertIn('trajectories colors="e-:#00aaff"', again)
        gone = edits.accept(again, [{"op": "trajectories", "value": ""}], [0], idx, m.params)
        self.assertNotIn("trajectories", gone)
        m3 = self.compile(SRC + 'trajectories colors="mu+:#zz0000"\n')
        self.assertTrue(any("particle:#rrggbb" in d.message for d in m3.diagnostics if d.severity == "error"))

    def test_move_roundtrip_through_text(self):
        m = self.compile(SRC)
        idx = {p["id"]: p for p in compiler.scene(m, "x", "x")["placements"]}
        R = geom.rotation_matrix([("X", 12.5), ("Y", -3), ("Z", 77)])
        new, _ = edits.apply_ops(SRC, [{"op": "move", "target": "plate", "rotation": list(R), "position": [1.25, -2, 3]}], idx, m.params)
        p = next(p for p in self.compile(new).placements if p.id == "plate")
        for a, b in zip(p.transform.R, R):
            self.assertAlmostEqual(a, b, places=9)
        self.assertEqual(p.transform.t, (1.25, -2.0, 3.0))



class Parameters(unittest.TestCase):
    """$name works in every value: numbers, and names (materials, particles, modes, units, lists, ...)"""

    def test_names(self):
        d = tempfile.mkdtemp()
        with open(os.path.join(d, "t.obj"), "w") as f:              # a tetrahedron, 1/6 cm^3 with units=cm
            f.write("v 0 0 0\nv 1 0 0\nv 0 1 0\nv 0 0 1\nf 1 3 2\nf 1 2 4\nf 1 4 3\nf 2 3 4\n")
        text = """param wm=G4_AIR mat=G4_Cu sens=edep p=e- list=QGSP_BIC_EMZ fmt=csv st=gas el=He
param u=cm mo=mesh nm=tet stp=rk4 sp=mu- L=cm hex="#ff8800"
world material=$wm
material Gas density=0.0002 elements=${el}:1 state=$st
material Mix density=8.5 fractions=$mat:0.9,G4_Al:0.1
part a box size=$L,$L,$L material=$mat sensitive=$sens color=$hex
part b box size=10,10,10 material=Gas position=0,0,50
import t.obj name=$nm units=$u mode=$mo material=G4_Al position=0,0,100
  override $nm material=Mix sensitive=$sens
beam particle=$p energy=10 position=0,0,-100
spin edm=1e-19 particle=$sp
tracking stepper=$stp
physics $list
output format=$fmt
"""
        m = compiler.compile_text(text, os.path.join(d, "m.acc"))
        self.assertEqual([x.message for x in m.diagnostics if x.severity == "error"], [])
        pl = {p.id: p for p in m.placements}
        self.assertEqual((m.world["material"], pl["a"].material, pl["a"].sensitive), ("G4_AIR", "G4_Cu", "edep"))
        self.assertEqual(m.solids[pl["a"].solid]["width"], 10.0)            # L=cm stays "cm", 10 mm as a number
        self.assertAlmostEqual(pl["a"].color[0], 1.0)
        self.assertEqual((m.materials["Gas"]["state"], m.materials["Gas"]["elements"][0][0]), ("gas", "He"))
        self.assertEqual(m.materials["Mix"]["fractions"][0][0], "G4_Cu")
        self.assertEqual((pl["tet"].material, pl["tet"].sensitive, pl["tet"].rep["mode"]), ("Mix", "edep", "mesh"))
        self.assertAlmostEqual(pl["tet"].rep["mesh_volume"], 1000 / 6, delta=1e-9)
        self.assertEqual(m.beams[0]["particle"], "e-")
        self.assertEqual((m.spin["particle"], m.tracking["stepper"]), ("mu-", "rk4"))
        self.assertEqual((m.physics["list"], m.output["format"]), ("QGSP_BIC_EMZ", "csv"))

    def test_bare_names_stay_text(self):
        self.assertEqual(expr.evaluate_param("cm", {}), "cm")
        self.assertEqual(expr.evaluate_param("2*cm", {}), "20")
        self.assertEqual(expr.evaluate_param("$u", {"u": "m"}), "m")
        self.assertEqual(expr.evaluate("$L*2", {"L": "cm"}), 20.0)

if __name__ == "__main__":
    unittest.main()
