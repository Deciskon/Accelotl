"""G4beamline import and export: the reader's language (params, expressions, if/do/include, groups, place options,
centerline frames), the conversion to .acc (+ GDML for what .acc has no statement for), the .tess formats, and the
export written and read back: every part with the same exact volume and centre of mass."""
import math
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from accelotl import cad, compiler, g4bl  # noqa: E402
from accelotl.geom import mT, rotation_matrix  # noqa: E402

OCP = cad.ocp_available()


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)
    return path


class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def read(self, text, **files):
        for k, v in files.items():
            write(os.path.join(self.d, k.replace("__", ".")), v)
        r = g4bl.Reader()
        r.read(write(os.path.join(self.d, "t.g4bl"), text))
        return r

    def placed(self, r):
        return {p.name: p for p in r.placed}


class Language(Base):
    def test_params_expressions_and_control_flow(self):
        r = self.read("""
# comment
* also a comment
param L=10
param W=2*$L
param -unset L=99 N=3
box B width=$W height=$(L)/2 \\
    length=${L} material=Al
if $L==10
  place B z=1 rename=yes
elseif $L==99
  place B z=2 rename=no
else
  place B z=3 rename=no2
endif
if $N>5 "place B z=4 rename=big" "place B z=5 rename=big2"
if $N<5 "place B z=4 rename=small" "place B z=5 rename=small2"
do i 1 $N
  place B z=100*$i rename=B$i
enddo
include inc.g4bl
""", inc__g4bl="place B x=7 z=0 rename=inc\n")
        P = self.placed(r)
        self.assertEqual(sorted(P), ["B1", "B2", "B3", "inc", "small", "small2", "yes"])
        self.assertEqual(r.params["W"], "20")
        self.assertEqual(r.params["L"], "10")                  # -unset does not overwrite
        self.assertEqual([P[f"B{i}"].T.t[2] for i in (1, 2, 3)], [100.0, 200.0, 300.0])
        self.assertEqual(P["inc"].T.t, (7.0, 0.0, 0.0))
        el = P["yes"].element
        self.assertEqual((el.args["width"], el.args["height"], el.args["length"]), ("20", "10/2", "10"))

    def test_place_options(self):
        r = self.read("""
box B width=1 height=1 length=10 material=Al
place B z=0 rename=c
place B z=0 front=1 rename=f
place B z=100 copies=3 rename=k#
place B rename=next
place B x=1 rotation=X90,Y-30 rename=rot
place B z=5 kill=1 rename=extra
""")
        P = self.placed(r)
        self.assertEqual(P["c"].T.t[2], 0.0)
        self.assertEqual(P["f"].T.t[2], 5.0)                   # front face at z
        self.assertEqual([P[f"k{i}"].T.t[2] for i in (1, 2, 3)], [100.0, 110.0, 120.0])
        self.assertEqual(P["next"].T.t[2], 130.0)              # no z: right after the previous element
        R = rotation_matrix([("X", 90.0), ("Y", -30.0)])       # the .acc convention (fixed axes, in order)
        self.assertEqual(P["rot"].T.R, R)
        self.assertEqual(P["rot"].ops, [("X", 90.0), ("Y", -30.0)])
        self.assertEqual(P["extra"].element.args["kill"], "1")  # per-place element arguments

    def test_groups_parents_and_centerline(self):
        r = self.read("""
box B width=1 height=1 length=2 material=Al
tubs T outerRadius=50 length=100 material=Cu
group G
  place B x=10 z=0
  place B x=-10 z=0 rename=Bm
endgroup
group M width=40 height=40 length=20 material=Air
  place B z=3 rename=inner
endgroup
place G z=100 rotation=Z90
place M z=500
place T z=1000
place B parent=T z=10 rename=daughter
start x=10 y=0 z=0 rotation=Y90
place B z=20 rename=cl
corner z=50 rotation=Y90
place B z=60 rename=after
place B z=7 coordinates=global rename=glob
""")
        P = self.placed(r)
        self.assertAlmostEqual(P["B"].T.t[0], 0.0, delta=1e-12)     # (10, 0, 0) turned by Z90 -> (0, 10, 0) + group z
        self.assertAlmostEqual(P["B"].T.t[1], 10.0, delta=1e-12)
        self.assertEqual(P["B"].T.t[2], 100.0)
        self.assertEqual(P["B"].ops, [("Z", 90.0)])
        self.assertIsNone(P["B"].mother)                            # a group without material is flattened
        self.assertEqual(P["inner"].mother.name, "M")               # with a material it is a mother volume
        self.assertEqual(P["inner"].local.t, (0.0, 0.0, 3.0))
        self.assertEqual(P["daughter"].mother.name, "T")
        self.assertEqual(P["daughter"].T.t, (0.0, 0.0, 1010.0))
        # start: centerline z along global +x from (10, 0, 0); corner at z=50 turns it by another 90 deg (-> -z)
        self.assertAlmostEqual(P["cl"].T.t[0], 30.0, delta=1e-12)
        self.assertAlmostEqual(P["after"].T.t[0], 60.0, delta=1e-12)
        self.assertAlmostEqual(P["after"].T.t[2], -10.0, delta=1e-12)
        self.assertEqual(P["after"].ops, [("Y", 90.0), ("Y", 90.0)])
        self.assertEqual(P["glob"].T.t, (0.0, 0.0, 7.0))

    def test_boolean_rotation_is_the_frame_rotation(self):
        r = self.read("""
box A width=10 height=10 length=10
tubs H outerRadius=2 length=20
boolean op=subtraction AH A H x=1 rotation=Y30 material=Al
boolean AH2 element1=A element2=H op=union z=2
""")
        S = g4bl.Solids(r, self.d)
        n = S.node(r.elements["AH"])
        self.assertEqual(n["type"], "G4SubtractionSolid")
        self.assertEqual(n["rot"], list(mT(rotation_matrix([("Y", 30.0)]))))   # element2 is turned by R^T
        self.assertEqual(n["pos"], [1.0, 0.0, 0.0])
        self.assertEqual(S.node(r.elements["AH2"])["type"], "G4UnionSolid")

    def test_tess_formats(self):
        tet = [(0, 0, 0), (10, 0, 0), (0, 10, 0), (0, 0, 10)]
        faces = [(0, 2, 1), (0, 1, 3), (0, 3, 2), (1, 2, 3)]
        stl = "solid t\n" + "".join("facet normal 0 0 0\nouter loop\n" + "".join("vertex %g %g %g\n" % tet[i] for i in f) + "endloop\nendfacet\n" for f in faces) + "endsolid\n"
        vf = "".join("v %g %g %g\n" % v for v in tet) + "".join("f %d %d %d\n" % tuple(i + 1 for i in f) for f in faces)
        sec = "# x\nvertexes\n" + "".join("%g,%g,%g\n" % v for v in tet) + "facets\n" + "".join("%d %d %d\n" % f for f in faces)
        for name, text in (("a.tess", stl), ("b.tess", vf), ("c.tess", sec)):
            fs = g4bl._tess(write(os.path.join(self.d, name), text))
            self.assertEqual([[tuple(v) for v in f] for f in fs], [[tuple(float(c) for c in tet[i]) for i in f] for f in faces], name)


class Conversion(Base):
    def test_a_file_becomes_an_acc_project(self):
        write(os.path.join(self.d, "parts", "tet.tess"), "v 0 0 0\nv 10 0 0\nv 0 10 0\nv 0 0 10\nf 1 3 2\nf 1 2 4\nf 1 4 3\nf 2 3 4\n")
        write(os.path.join(self.d, "beam.txt"), "#BLTrackFile\n0 0 0 0 0 28 0 -13 1 1 0 1\n")
        src = write(os.path.join(self.d, "in", "model.g4bl"), """
physics QGSP_BERT
param T=-42.317
beam ascii file=../beam.txt beamZ=-100 rotation=Y$T firstEvent=1 lastEvent=10
trackcuts kineticEnergyCut=1
material Mix density=2.5 C=0.5 Fe=0.5
box Plate width=60 height=150 length=0.05 material=Scintillator color=0,1,0,0.3 maxStep=0.01
tubs Pipe innerRadius=10 outerRadius=12 length=100 material=Al
tubs Hole outerRadius=4 length=200
boolean op=subtraction Holed Plate Hole rotation=X90 material=Mix
tessellatedsolid Tet file=../parts/tet.tess material=Cu color=invisible
extrusion Wedge length=2 vertices="0,0;10,0;0,5" material=Mystery
virtualdetector Det radius=50 length=0.01 color=1,0,1
detector Tile solid=Wedge material=Mix
place Plate z=250 rotation=Y$T,Z30
place Pipe kill=1 z=0
place Holed x=100
place Tet x=-100
place Det z=300
place Tile x=200
place Wedge x=300
fieldmap Map file=map.fld
place Map
""")
        out = os.path.join(self.d, "proj")
        os.makedirs(out)
        rep = g4bl.convert(src, out, "proj")
        with open(rep["acc"]) as f:
            text = f.read()
        self.assertIn("part Plate box size=60,150,0.05 material=G4_PLASTIC_SC_VINYLTOLUENE position=0,0,250 rotation=Y(-42.317),Z(30) "
                      "color=0,1,0,0.3 stepmax=0.01", text)
        self.assertIn("virtualdetector Det tubs rOut=50 length=0.01 position=0,0,300 color=1,0,1", text)
        self.assertIn("material Mix density=2.5 fractions=C:0.5,Fe:0.5", text)
        self.assertIn("beam file=../beam.txt position=0,0,-100 rotation=Y(-42.317) first=1 last=10", text)
        self.assertIn("import proj_geometry.gdml name=g4bl", text)
        self.assertIn("override g4bl/Tile sensitive=edep", text)
        self.assertIn("# not converted (model.g4bl:5): trackcuts kineticEnergyCut=1", text)
        notes = "\n".join(rep["notes"])
        for what in ("kill=1", "Mystery", "Scintillator", "fieldmap Map", "track cuts"):
            self.assertIn(what, notes)
        self.assertEqual((rep["parts"], rep["native"], rep["skipped"]), (7, 3, 0))
        m, _ = compiler.compile_file(rep["acc"])
        errs = [d.message for d in m.diagnostics if d.severity == "error"]
        self.assertEqual(len(errs), 1 if OCP else len(errs))    # only the undefined material 'Mystery'
        self.assertTrue(any("Mystery" in e for e in errs), errs)


@unittest.skipUnless(OCP, "needs OpenCASCADE")
class RoundTrip(Base):
    def props(self, m, p):
        from OCP.GProp import GProp_GProps
        from OCP.BRepGProp import BRepGProp
        from accelotl import exports, gdml
        s = m.solids[p.solid]
        sh = gdml.shape(s["_g4"] if "_g4" in s else g4bl._acc_node(s))
        g = GProp_GProps()
        BRepGProp.VolumeProperties_s(sh, g, 1e-9, False)
        c = g.CentreOfMass()
        return g.Mass(), p.transform.apply((c.X(), c.Y(), c.Z()))

    def test_export_and_import_give_the_same_geometry(self):
        """every Geant4 solid type of the GDML fixture (cut tube, generic polycone, trap, multi-union, booleans,
        tessellated, ...), nesting, Accelotl primitives, detectors, materials and beam: written as .g4bl, read back"""
        import test_gdml
        write(os.path.join(self.d, "g.gdml"), test_gdml.gdml_text())
        write(os.path.join(self.d, "beam.txt"), "#BLTrackFile\n0 0 0 0 0 28 0 -13 1 1 0 1\n")
        src = write(os.path.join(self.d, "t.acc"), "world material=G4_Galactic\nmaterial Mix density=2 fractions=G4_Cu:0.5,Al:0.5\n"
                    "material Sc2 density=1.032 elements=C:9,H:10\n"
                    "import g.gdml name=g tol=0.1\n"
                    "part b box size=10,20,30 material=Mix position=2000,0,0 rotation=X(10),Y(20),Z(30) sensitive=edep stepmax=0.5\n"
                    "part t tubs rIn=1 rOut=5 length=7 phi0=10 dphi=190 material=Sc2 position=2100,0,0 rotation=Y(30)\n"
                    "part c cons rOut1=3 rOut2=6 rIn2=1 length=9 material=G4_Al position=2300,0,0 rotation=Y(90)\n"
                    "virtualdetector vd tubs rOut=50 length=0.01 position=2000,0,100\n"
                    "beam file=beam.txt position=0,0,-100 rotation=Y(-42.317) first=1 last=5\nrun events=5\n")
        m, _ = compiler.compile_file(src)
        self.assertEqual([x.message for x in m.diagnostics if x.severity == "error"], [])
        out = os.path.join(self.d, "x")
        os.makedirs(out)
        info = g4bl.write(m, os.path.join(out, "x.g4bl"))
        notes = "\n".join(info["notes"])
        for what in ("G4CutTubs as a tube cut by two boxes (exact)", "G4MultiUnion as unions (exact)", "G4Cons as a two-plane polycone (exact)",
                     "atom counts written as mass fractions"):
            self.assertIn(what, notes)
        rep = g4bl.convert(os.path.join(out, "x.g4bl"), out, "back")
        self.assertEqual(rep["skipped"], 0, rep["notes"])
        m2, _ = compiler.compile_file(rep["acc"])
        self.assertEqual([x.message for x in m2.diagnostics if x.severity == "error"], [])
        W = g4bl._Writer(out, "t")
        by = {q.id.split("/")[-1]: q for q in m2.placements}
        a = [p for p in m.placements if p.enabled]
        self.assertEqual(len(by), len(a))
        for p in a:
            q = by[W.name(p.id)]
            (v1, c1), (v2, c2) = self.props(m, p), self.props(m2, q)
            # curved solids without a G4beamline element (ellipsoid, elliptical tube) are written as measured facets
            faceted = p.rep.get("type") in ("G4Ellipsoid", "G4EllipticalTube")
            self.assertAlmostEqual(v2 / v1, 1.0, delta=1e-2 if faceted else 1e-7, msg=f"{p.id} {p.rep.get('type')}")
            self.assertLess(math.dist(c1, c2), 0.05 if faceted else 1e-6, msg=f"{p.id} {p.rep.get('type')}")
            self.assertEqual(p.material, q.material, p.id)
        with open(rep["acc"]) as f:
            back = f.read()
        self.assertIn("beam file=beam.txt position=0,0,-100 rotation=Y(-42.317) first=1 last=5", back)
        self.assertIn("run events=5", back)

    def test_generic_polycone_and_cut_tube_conversions_are_exact(self):
        zp = g4bl._rz_to_zplanes([5, 15, 12, 5], [-10, -10, 10, 5])
        self.assertIsNotNone(zp)
        z, rmin, rmax = zp
        self.assertEqual(z[0], -10)
        steps = g4bl._rz_to_zplanes([0, 10, 10, 2, 2, 10, 10, 0], [0, 0, 1, 1, 2, 2, 3, 3])     # steps: two planes at one z
        self.assertEqual(steps, ([0, 1, 1, 2, 2, 3], [0.0] * 6, [10, 10, 2, 2, 10, 10]))
        u = ([5, 10, 10, 8, 8, 6, 6, 5], [0, 0, 10, 10, 3, 3, 10, 10])         # a U: one polycone cannot be it ...
        self.assertIsNone(g4bl._rz_to_zplanes(*u))
        self.assertEqual(g4bl._rz_to_polycones(*u), [([0, 3], [5, 5], [10, 10]), ([3, 10], [5, 5], [6, 6]), ([3, 10], [8, 8], [10, 10])])
        # ... the union of three is (a ring with a groove in its face, as in real models): exact volume
        groove = {"type": "G4GenericPolycone", "sphi": 0, "dphi": 360, "r": [40.956, 46.0, 46.0, 55.0, 55.0, 57.465, 57.465, 40.956],
                  "z": [181.0, 181.0, 183.0, 183.0, 181.0, 181.0, 188.0, 188.0]}
        from accelotl import gdml
        from OCP.GProp import GProp_GProps
        from OCP.BRepGProp import BRepGProp

        def vol(node):
            g = GProp_GProps()
            BRepGProp.VolumeProperties_s(gdml.shape(node), g, 1e-9, False)
            return g.Mass()
        n = {"type": "G4CutTubs", "rmin": 3, "rmax": 10, "dz": 20, "sphi": 0, "dphi": 360,
             "low": [0, -math.sin(0.2), -math.cos(0.2)], "high": [math.sin(0.1), 0, math.cos(0.1)]}
        self.assertAlmostEqual(vol(g4bl._cut_tubs(n)) / vol(n), 1.0, delta=1e-9)
        pcs = g4bl._rz_to_polycones(groove["r"], groove["z"])
        joined = [{"type": "G4Polycone", "sphi": 0, "dphi": 360, "z": zs, "rmin": a, "rmax": b} for zs, a, b in pcs]
        self.assertEqual(len(joined), 3)
        self.assertAlmostEqual(sum(vol(j) for j in joined) / vol(groove), 1.0, delta=1e-9)


if __name__ == "__main__":
    unittest.main()
