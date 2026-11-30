"""GDML import: a synthetic file in the style Geant4's own writer produces (address suffixes, units, define
positions, isotopes, nested volumes) with one solid of every supported type.

Checked: the reader (units, names, rotations, nesting, materials), the exact B-reps against analytic volumes,
the runner's Geant4 solids against the B-reps, placements through the hierarchy, materials in Geant4, the
hierarchy-aware overlap check, tracking into a nested sensitive volume, overrides and errors.
"""
import json
import math
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from accelotl import cad, compiler, gdml, package, runner  # noqa: E402
from accelotl.geom import mT, rotation_matrix  # noqa: E402

ACCRUN = runner.accrun_path()
OCP = cad.ocp_available()
D = math.radians

# name -> (GDML solid element, analytic volume in mm3 or None for booleans)
SOLIDS = {
    "Box": ('<box name="Box0x1a" x="40" y="60" z="80" lunit="mm"/>', 40 * 60 * 80),
    "Tube": ('<tube name="Tube0x1b" rmin="5" rmax="20" z="50" startphi="0" deltaphi="270" aunit="deg" lunit="mm"/>',
             D(270) / 2 * (20 ** 2 - 5 ** 2) * 50),
    "TubeCm": ('<tube name="TubeCm0x1c" rmin="0" rmax="2" z="3" startphi="0" deltaphi="2*pi" lunit="cm"/>', math.pi * 20 ** 2 * 30),
    "CutTube": ('<cutTube name="CutTube0x1d" rmin="3" rmax="10" z="40" startphi="0" deltaphi="360" aunit="deg" lunit="mm" '
                f'lowX="0" lowY="{-math.sin(D(10))!r}" lowZ="{-math.cos(D(10))!r}" highX="{math.sin(D(5))!r}" highY="0" highZ="{math.cos(D(5))!r}"/>',
                math.pi * (10 ** 2 - 3 ** 2) * 40),
    "Cone": ('<cone name="Cone0x1e" rmin1="2" rmax1="10" rmin2="4" rmax2="20" z="30" startphi="30" deltaphi="300" aunit="deg" lunit="mm"/>',
             D(300) / 2 * 30 / 3 * ((10 ** 2 + 10 * 20 + 20 ** 2) - (2 ** 2 + 2 * 4 + 4 ** 2))),
    "Polycone": ('<polycone name="Polycone0x1f" startphi="0" deltaphi="360" aunit="deg" lunit="mm">'
                 '<zplane z="-20" rmin="0" rmax="10"/><zplane z="0" rmin="5" rmax="15"/><zplane z="20" rmin="0" rmax="8"/></polycone>', None),
    "GenPolycone": ('<genericPolycone name="GenPolycone0x20" startphi="45" deltaphi="180" aunit="deg" lunit="mm">'
                    '<rzpoint r="5" z="-10"/><rzpoint r="15" z="-10"/><rzpoint r="12" z="10"/><rzpoint r="5" z="5"/></genericPolycone>', None),
    "Polyhedra": ('<polyhedra name="Polyhedra0x21" startphi="0" deltaphi="360" numsides="6" aunit="deg" lunit="mm">'
                  '<zplane z="-10" rmin="2" rmax="10"/><zplane z="10" rmin="4" rmax="14"/></polyhedra>', None),
    "Sphere": ('<sphere name="Sphere0x22" rmin="5" rmax="20" startphi="0" deltaphi="180" starttheta="30" deltatheta="100" aunit="deg" lunit="mm"/>',
               D(180) / 3 * (20 ** 3 - 5 ** 3) * (math.cos(D(30)) - math.cos(D(130)))),
    "SphereFull": ('<sphere name="SphereFull0x35" rmin="0" rmax="12" startphi="0" deltaphi="360" starttheta="0" deltatheta="180" aunit="deg" lunit="mm"/>',
                   4 / 3 * math.pi * 12 ** 3),
    "SphereCap": ('<sphere name="SphereCap0x36" rmin="0" rmax="10" startphi="0" deltaphi="360" starttheta="0" deltatheta="60" aunit="deg" lunit="mm"/>',
                  2 * math.pi / 3 * 10 ** 3 * (1 - math.cos(D(60)))),
    "Orb": ('<orb name="Orb0x23" r="15" lunit="mm"/>', 4 / 3 * math.pi * 15 ** 3),
    "Torus": ('<torus name="Torus0x24" rmin="2" rmax="5" rtor="20" startphi="0" deltaphi="270" aunit="deg" lunit="mm"/>',
              D(270) * 20 * math.pi * (5 ** 2 - 2 ** 2)),
    "Trd": ('<trd name="Trd0x25" x1="20" x2="10" y1="30" y2="15" z="40" lunit="mm"/>',
            40 / 6 * (20 * 30 + 10 * 15 + 4 * 15 * 22.5)),
    "Trap": ('<trap name="Trap0x26" z="40" theta="10" phi="30" y1="20" x1="16" x2="12" alpha1="5" y2="10" x3="8" x4="6" alpha2="5" aunit="deg" lunit="mm"/>',
             40 / 6 * (20 * (16 + 12) / 2 + 10 * (8 + 6) / 2 + 4 * 15 * (12 + 9) / 2)),
    "Para": ('<para name="Para0x27" x="20" y="30" z="40" alpha="10" theta="15" phi="20" aunit="deg" lunit="mm"/>', 20 * 30 * 40),
    "Eltube": ('<eltube name="Eltube0x28" dx="10" dy="6" dz="15" lunit="mm"/>', math.pi * 10 * 6 * 30),
    "Ellipsoid": ('<ellipsoid name="Ellipsoid0x29" ax="10" by="15" cz="20" zcut1="-10" zcut2="15" lunit="mm"/>',
                  math.pi * 10 * 15 * ((15 - -10) - (15 ** 3 - (-10) ** 3) / (3 * 20 ** 2))),
    "Xtru": ('<xtru name="Xtru0x2a" lunit="mm"><twoDimVertex x="-10" y="-10"/><twoDimVertex x="-10" y="10"/><twoDimVertex x="0" y="5"/>'
             '<twoDimVertex x="10" y="10"/><twoDimVertex x="10" y="-10"/>'
             '<section zOrder="0" zPosition="-15" xOffset="0" yOffset="0" scalingFactor="1"/>'
             '<section zOrder="1" zPosition="15" xOffset="2" yOffset="1" scalingFactor="0.8"/></xtru>',
             30 / 6 * 350 * (1 + 0.64 + 4 * 0.81)),
    "Tetra": ('<tessellated name="Tetra0x2b" aunit="deg" lunit="mm"><triangular vertex1="v0" vertex2="v2" vertex3="v1"/>'
              '<triangular vertex1="v0" vertex2="v1" vertex3="v3"/><triangular vertex1="v0" vertex2="v3" vertex3="v2"/>'
              '<triangular vertex1="v1" vertex2="v2" vertex3="v3"/></tessellated>', 1000 / 6),
    "Hollow": ('<subtraction name="Hollow0x2c"><first ref="Cube300x30"/><second ref="Cube100x31"/></subtraction>', 30 ** 3 - 10 ** 3),
    "Plus": ('<union name="Plus0x2d"><first ref="Cube300x30"/><second ref="Rod0x32"/>'
             '<position name="Plus_pos" unit="mm" x="0" y="0" z="5"/><rotation name="Plus_rot" unit="deg" x="90" y="0" z="0"/></union>', None),
    # the rotation convention of boolean parts (Geant4: G4Transform3D(F, pos)): a bar along x at (20, 0, 0), turned
    # by +30 deg about z, cut to x > 25 and y > 0; turned by -30 deg (the other convention) almost nothing would remain
    "BarCut": ('<intersection name="BarCut0x2e"><first ref="Corner0x33"/><second ref="Bar0x34"/>'
               '<position name="BarCut_pos" unit="mm" x="-17.5" y="-25" z="0"/><rotation name="BarCut_rot" unit="deg" x="0" y="0" z="30"/></intersection>', None),
    "Multi": ('<multiUnion name="Multi0x2f"><multiUnionNode name="n1"><solid ref="Cube100x31"/></multiUnionNode>'
              '<multiUnionNode name="n2"><solid ref="Rod0x32"/><position name="n2p" unit="mm" x="10" y="0" z="0"/>'
              '<rotation name="n2r" unit="deg" x="0" y="90" z="0"/></multiUnionNode></multiUnion>', None),
}
HELPERS = ('<box name="Cube300x30" x="30" y="30" z="30" lunit="mm"/><box name="Cube100x31" x="10" y="10" z="10" lunit="mm"/>'
           '<tube name="Rod0x32" rmin="0" rmax="3" z="40" deltaphi="360" aunit="deg" lunit="mm"/>'
           '<box name="Corner0x33" x="25" y="50" z="10" lunit="mm"/><box name="Bar0x34" x="40" y="2" z="2" lunit="mm"/>'
           '<box name="Mother0x40" x="300" y="300" z="300" lunit="mm"/><box name="Inner0x41" x="100" y="100" z="100" lunit="mm"/>'
           '<tube name="Core0x42" rmin="0" rmax="20" z="40" deltaphi="360" aunit="deg" lunit="mm"/>'
           '<box name="World0x99" x="4000" y="4000" z="4000" lunit="mm"/>')


def polycone_volume(z, rmin, rmax, frac=1.0):
    v = 0.0
    for i in range(len(z) - 1):
        h = z[i + 1] - z[i]
        v += math.pi * h / 3 * ((rmax[i] ** 2 + rmax[i] * rmax[i + 1] + rmax[i + 1] ** 2) - (rmin[i] ** 2 + rmin[i] * rmin[i + 1] + rmin[i + 1] ** 2))
    return v * frac


def revolved_volume(rz, dphi_deg):
    s = sum((rz[i][1] - rz[i - 1][1]) * (rz[i - 1][0] ** 2 + rz[i - 1][0] * rz[i][0] + rz[i][0] ** 2) / 6 for i in range(len(rz)))
    return abs(s) * D(dphi_deg)


def hexagon_frustum(a1, a2, h, n=6):
    A = lambda a: n * a * a * math.tan(math.pi / n)
    return h / 3 * (A(a1) + A(a2) + math.sqrt(A(a1) * A(a2)))


SOLIDS["Polycone"] = (SOLIDS["Polycone"][0], polycone_volume([-20, 0, 20], [0, 5, 0], [10, 15, 8]))
SOLIDS["GenPolycone"] = (SOLIDS["GenPolycone"][0], revolved_volume([(5, -10), (15, -10), (12, 10), (5, 5)], 180))
SOLIDS["Polyhedra"] = (SOLIDS["Polyhedra"][0], hexagon_frustum(10, 14, 20) - hexagon_frustum(2, 4, 20))

# placements: every test solid on a grid with a rotation, and a mother (placed twice) holding a daughter holding a core
ROT = (25.0, -40.0, 60.0)       # physvol rotation angles (deg)


def gdml_text(extra_world="", world_solid="World0x99"):
    names = list(SOLIDS)
    vols = "".join(f'<volume name="{n}_LV0x5{i:02d}"><materialref ref="G4_Cu0x77"/><solidref ref="{SOLIDS_REF[n]}"/></volume>'
                   for i, n in enumerate(names))
    pv = ""
    for i, n in enumerate(names):
        x, y = -1500 + 200 * (i % 10), -1500 + 300 * (i // 10)
        pv += (f'<physvol name="{n}_PV0x6{i:02d}"><volumeref ref="{n}_LV0x5{i:02d}"/><position name="p{i}" unit="mm" x="{x}" y="{y}" z="100"/>'
               f'<rotation name="r{i}" unit="deg" x="{ROT[0]}" y="{ROT[1]}" z="{ROT[2]}"/></physvol>')
    return f"""<?xml version="1.0" encoding="UTF-8" standalone="no" ?>
<gdml xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xsi:noNamespaceSchemaLocation="http://service-spi.web.cern.ch/service-spi/app/releases/GDML/schema/gdml.xsd">
  <define>
    <constant name="HALF" value="0.5"/>
    <position name="v0" unit="mm" x="0" y="0" z="0"/><position name="v1" unit="cm" x="1" y="0" z="0"/>
    <position name="v2" unit="mm" x="0" y="10" z="0"/><position name="v3" unit="mm" x="0" y="0" z="10"/>
    <rotation name="innerRot" unit="deg" x="0" y="0" z="30"/>
  </define>
  <materials>
    <isotope N="1" Z="1" name="H10x70"><atom unit="g/mole" value="1.00782503081372"/></isotope>
    <isotope N="2" Z="1" name="H20x71"><atom unit="g/mole" value="2.01410199966617"/></isotope>
    <element name="H0x72"><fraction n="0.999885" ref="H10x70"/><fraction n="0.000115" ref="H20x71"/></element>
    <element name="C0x73" formula="C" Z="6"><atom value="12.011"/></element>
    <material name="Scint0x74" state="solid"><T unit="K" value="293.15"/><MEE unit="eV" value="64.7"/><D unit="g/cm3" value="1.032"/>
      <fraction n="0.085" ref="H0x72"/><fraction n="0.915" ref="C0x73"/></material>
    <material name="CH0x75" state="solid"><D value="1.05"/><composite n="1" ref="C0x73"/><composite n="1" ref="H0x72"/></material>
    <material name="Gas0x76" state="gas"><T unit="K" value="300"/><P unit="pascal" value="1000"/><D unit="g/cm3" value="1e-05"/>
      <fraction n="1" ref="C0x73"/></material>
    <material name="G4_Cu0x77" Z="29"><D unit="g/cm3" value="8.96"/><atom unit="g/mole" value="63.5456"/></material>
  </materials>
  <solids>{"".join(s for s, _ in SOLIDS.values())}{HELPERS}</solids>
  <structure>
    {vols}
    <volume name="Core_LV0x80"><materialref ref="Scint0x74"/><solidref ref="Core0x42"/></volume>
    <volume name="Inner_LV0x81"><materialref ref="CH0x75"/><solidref ref="Inner0x41"/>
      <physvol name="Core_PV0x90"><volumeref ref="Core_LV0x80"/><position name="cp" unit="mm" x="10" y="0" z="0"/>
        <rotation name="cr" unit="deg" x="90" y="0" z="0"/></physvol></volume>
    <volume name="Mother_LV0x82"><materialref ref="Gas0x76"/><solidref ref="Mother0x40"/>
      <physvol name="Inner_PV0x91" copynumber="3"><volumeref ref="Inner_LV0x81"/><position name="ip" unit="mm" x="50" y="0" z="0"/>
        <rotationref ref="innerRot"/></physvol></volume>
    <volume name="{world_solid}"><materialref ref="Gas0x76"/><solidref ref="{world_solid}"/>
      {pv}
      <physvol name="Mother_PV0x92"><volumeref ref="Mother_LV0x82"/><position name="m1" unit="mm" x="1000" y="1000" z="1000"/>
        <rotation name="m1r" unit="deg" x="0" y="20" z="0"/></physvol>
      <physvol name="Mother_PV0x93"><volumeref ref="Mother_LV0x82"/><position name="m2" unit="mm" x="1000" y="-1000" z="1000"/></physvol>
      {extra_world}
    </volume>
  </structure>
  <setup name="Default" version="1.0"><world ref="{world_solid}"/></setup>
</gdml>
"""


SOLIDS_REF = {n: s.split('name="', 1)[1].split('"', 1)[0] for n, (s, _) in SOLIDS.items()}


class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def write(self, name, text):
        p = os.path.join(self.d, name)
        with open(p, "w") as f:
            f.write(text)
        return p

    def model(self, acc, gdml_body=None):
        self.write("g.gdml", gdml_body or gdml_text())
        path = self.write("t.acc", acc)
        m, _ = compiler.compile_file(path)
        return m, path, [d.message for d in m.diagnostics if d.severity == "error"]


class Reader(Base):
    def test_units_names_nesting_and_rotations(self):
        g = gdml.read(self.write("g.gdml", gdml_text()))
        paths = ["/".join(p["path"]) for p in g.placed]
        self.assertIn("Mother_PV", paths)
        self.assertIn("Mother_PV:2", paths)                      # the same physvol name twice: made unique
        self.assertIn("Mother_PV:2/Inner_PV/Core_PV", paths)     # nested twice under each mother
        self.assertEqual(len(g.placed), len(SOLIDS) + 2 * 3)
        n = g.solids["TubeCm0x1c"]                               # cm and the default unit rad, an expression
        self.assertEqual((n["rmax"], n["dz"], n["dphi"]), (20.0, 15.0, 360.0))
        self.assertEqual(g.solids["Box0x1a"]["type"], "G4Box")
        self.assertEqual((g.solids["Box0x1a"]["dx"], g.solids["Box0x1a"]["name"]), (20.0, "Box"))
        # a physvol is placed with the OBJECT rotation F^-1, F = Rz Ry Rx (Geant4's GDML reader)
        p = next(p for p in g.placed if p["name"] == "Box_PV")
        F = rotation_matrix([("X", ROT[0]), ("Y", ROT[1]), ("Z", ROT[2])])
        for a, b in zip(p["local"].R, mT(F)):
            self.assertAlmostEqual(a, b, delta=1e-15)
        # a boolean's second solid takes F itself (G4Transform3D(F, pos))
        bc = g.solids["BarCut0x2e"]
        for a, b in zip(bc["rot"], rotation_matrix([("Z", 30.0)])):
            self.assertAlmostEqual(a, b, delta=1e-15)
        self.assertEqual(g.solids["Tetra0x2b"]["facets"][0]["v"][2], [10.0, 0.0, 0.0])     # v1 in cm
        # elements by their isotopes' Z
        self.assertEqual(sorted(g.elements.values()), [1, 6])

    def test_unsupported_things_are_errors(self):
        for bad, expect in [('<hype name="H" rmin="1" rmax="2" inst="0" outst="0" z="3"/>', "not supported"),]:
            body = gdml_text().replace("<solids>", "<solids>" + bad)
            with self.assertRaises(gdml.GdmlError) as e:
                gdml.read(self.write("bad.gdml", body))
            self.assertIn(expect, str(e.exception))
        body = gdml_text().replace('<position name="m2" unit="mm" x="1000" y="-1000" z="1000"/>',
                                   '<position name="m2" unit="mm" x="1000" y="-1000" z="1000"/><scale name="s" x="1" y="1" z="-1"/>')
        with self.assertRaises(gdml.GdmlError) as e:
            gdml.read(self.write("refl.gdml", body))
        self.assertIn("reflections", str(e.exception))


@unittest.skipUnless(OCP, "OpenCASCADE not installed")
class Shapes(Base):
    def test_exact_breps_have_the_analytic_volumes(self):
        g = gdml.read(self.write("g.gdml", gdml_text()))
        for name, (_, vol) in SOLIDS.items():
            node = g.solids[SOLIDS_REF[name]]
            v = cad.brep_volume(gdml.shape(node)) if node["type"] != "G4TessellatedSolid" else gdml.tessellated_mesh(node).volume()
            if vol is not None:
                self.assertAlmostEqual(v / vol, 1.0, delta=1e-6, msg=f"{name}: {v} vs {vol}")   # the ellipsoid is a B-spline (2e-7)
            self.assertGreater(v, 0, name)
        # the boolean conventions: +30 deg keeps the bar's end at x > 25, y > 0 (a few dozen mm3), -30 deg nearly nothing
        v = cad.brep_volume(gdml.shape(g.solids["BarCut0x2e"]))
        self.assertGreater(v, 40)

    def test_volumes_of_analytic_solids_are_exact_so_cad_primitives_stay_recognised(self):
        # CAD solids become exact Geant4 primitives only if the primitive reproduces the B-rep volume to 1e-9
        # (cad.recognize); OCCT's adaptive integration is ~4e-9 off on such solids, so it must not be used for them
        node = {"type": "G4Tubs", "rmin": 13.3, "rmax": 17.1, "dz": 4.2, "sphi": 0.0, "dphi": 360.0}
        shape = gdml.shape(node)
        self.assertAlmostEqual(cad.brep_volume(shape) / (math.pi * (17.1 ** 2 - 13.3 ** 2) * 8.4), 1.0, delta=1e-12)
        self.assertIsNotNone(cad.recognize(shape))

    def test_the_display_tolerance_never_changes_the_simulation(self):
        pkgs = []
        for tol in ("0.1", "0.02"):
            m, path, errs = self.model(f"world material=G4_Galactic\nimport g.gdml name=g tol={tol}\n")
            self.assertEqual(errs, [])
            with open(path) as f:
                pkg, _ = package.write_package(m, path, f.read(), need_beam=False)
            with open(os.path.join(pkg, "geometry.json")) as f:
                doc = json.load(f)
            doc.pop("source", None)                       # the .acc text (and so its checksum) differs by the tol
            pkgs.append(json.dumps(doc, sort_keys=True))
        self.assertEqual(pkgs[0], pkgs[1])

    def test_compiled_model(self):
        m, path, errs = self.model("world material=G4_Galactic\nimport g.gdml name=g tol=0.1\n")
        self.assertEqual(errs, [])
        P = {p.id: p for p in m.placements}
        core = P["g/Mother_PV/Inner_PV/Core_PV"]
        # global = mother o inner o core, with each placement's object rotation F^-1
        def T(angles, pos):
            from accelotl.geom import Transform
            return Transform(mT(rotation_matrix([("X", angles[0]), ("Y", angles[1]), ("Z", angles[2])])), pos)
        G = T((0, 20, 0), (1000, 1000, 1000)) @ T((0, 0, 30), (50, 0, 0)) @ T((90, 0, 0), (10, 0, 0))
        for a, b in zip(core.transform.R + core.transform.t, G.R + G.t):
            self.assertAlmostEqual(a, b, delta=1e-12)
        self.assertEqual((core.parent, P["g/Mother_PV/Inner_PV"].parent, P["g/Mother_PV"].parent), ("g/Mother_PV/Inner_PV", "g/Mother_PV", None))
        # materials: NIST by name, the others from their composition
        self.assertEqual(core.material, "Scint")
        self.assertEqual(P["g/Box_PV"].material, "G4_Cu")
        sc = m.materials["Scint"]
        self.assertEqual((sc["density"], sc["fractions"], sc["mee"], sc["temperature"]), (1.032, [("H", 0.085), ("C", 0.915)], 64.7, 293.15))
        self.assertEqual(m.materials["CH"]["elements"], [("C", 1), ("H", 1)])
        self.assertEqual((m.materials["Gas"]["state"], m.materials["Gas"]["pressure"]), ("gas", 1000.0))
        imp = m.imports[0]
        self.assertEqual((imp["format"], imp["parts"], imp["world"]["material"], imp["world"]["size"]), ("gdml", len(SOLIDS) + 6, "Gas", [4000.0] * 3))

    def test_overrides_move_disable_and_change_material(self):
        m, path, errs = self.model("world material=G4_Galactic\nimport g.gdml name=g tol=0.1\n"
                                   "  override g/Mother_PV offset=0,0,5\n"
                                   "  override g/Mother_PV:2 enabled=0\n"
                                   "  override g/Box_PV material=G4_Al\n")
        self.assertEqual(errs, [])
        P = {p.id: p for p in m.placements}
        m0, _, _ = self.model("world material=G4_Galactic\nimport g.gdml name=g tol=0.1\n")
        Q = {p.id: p for p in m0.placements}
        for pid in ("g/Mother_PV", "g/Mother_PV/Inner_PV/Core_PV"):          # the daughter moves with its mother
            self.assertAlmostEqual(P[pid].transform.t[2] - Q[pid].transform.t[2], 5.0, delta=1e-9)
        for a, b in zip(P["g/Mother_PV/Inner_PV"].local.t, Q["g/Mother_PV/Inner_PV"].local.t):
            self.assertAlmostEqual(a, b, delta=1e-12)                         # ... and keeps its place in it
        self.assertEqual([P[k].enabled for k in ("g/Mother_PV:2", "g/Mother_PV:2/Inner_PV", "g/Mother_PV:2/Inner_PV/Core_PV")], [False] * 3)
        self.assertEqual(P["g/Box_PV"].material, "G4_Al")

    def test_mistakes_are_errors(self):
        for acc, expect in [("world material=G4_Galactic\nimport g.gdml name=g tol=0.1 material=G4_Al\n", "does not apply to a GDML import"),
                            ("world material=G4_Galactic\nimport g.gdml name=g tol=0.1\n  override g/Box_PV mode=mesh\n", "mode= does not apply")]:
            self.assertTrue(any(expect in e for e in self.model(acc)[2]), acc)


@unittest.skipUnless(ACCRUN and OCP, "accrun not built or OpenCASCADE missing")
class Runner(Base):
    def run_acc(self, acc, body=None, **kw):
        m, path, errs = self.model(acc, body)
        self.assertEqual(errs, [])
        with open(path) as f:
            text = f.read()
        pkg, out = package.write_package(m, path, text, need_beam=not kw.get("no_run"))
        dump = os.path.join(self.d, "dump.json")
        lines = []
        rc = runner.run(runner.command(pkg, dump=dump, **kw), on_line=lines.append)
        self.assertEqual(rc, 0, "\n".join(lines[-20:]))
        return m, out, runner.read_json(dump), lines

    def test_geant4_builds_the_same_solids_and_places_them_through_the_hierarchy(self):
        m, out, dump, _ = self.run_acc("world material=G4_Galactic\nimport g.gdml name=g tol=0.1\n", no_run=True)
        P = {p.id: p for p in m.placements}
        self.assertEqual(len(dump["volumes"]), len(P))
        for v in dump["volumes"]:
            p = P[v["id"]]
            for a, b in zip(v["rotation"] + v["position"], p.transform.R + p.transform.t):
                self.assertAlmostEqual(a, b, delta=1e-8, msg=p.id)       # Geant4 rectifies every rotation it composes
            boolean = p.rep["type"] in ("G4UnionSolid", "G4SubtractionSolid", "G4IntersectionSolid", "G4MultiUnion")
            # booleans: Geant4 estimates the volume by sampling (1e6 points); the others are exact
            self.assertAlmostEqual(v["volume_mm3"] / p.rep["volume"], 1.0, delta=0.02 if boolean else 1e-6, msg=f"{p.id} ({v['solid']})")
            self.assertEqual(v["parent"] >= 0, p.parent is not None)
        self.assertEqual(sum(x["rejected"] for x in dump["meshes"]), 0)
        mat = {v["id"]: v for v in dump["volumes"]}
        core = mat["g/Mother_PV/Inner_PV/Core_PV"]
        self.assertEqual((core["material"], core["density"], round(core["mee_eV"], 6), core["temperature_K"]), ("Scint", 1.032, 64.7, 293.15))
        gas = mat["g/Mother_PV"]
        self.assertEqual((gas["state"], round(gas["pressure_Pa"], 6), gas["temperature_K"]), (3, 1000.0, 300.0))   # kStateGas = 3
        self.assertAlmostEqual(mat["g/Box_PV"]["mee_eV"], 322.0, delta=1e-9)       # G4_Cu from NIST

    def test_overlaps_are_checked_like_geant4_siblings_and_mothers(self):
        body = gdml_text(extra_world="""
      <physvol name="Box2_PV0x95"><volumeref ref="OvMother_LV0x97"/><position name="om" unit="mm" x="-1000" y="1000" z="1000"/></physvol>""")
        body = body.replace("</structure>", """</structure>""").replace("<structure>", """<structure>
    <volume name="OvA_LV0x96"><materialref ref="G4_Cu0x77"/><solidref ref="Cube300x30"/></volume>
    <volume name="OvMother_LV0x97"><materialref ref="Gas0x76"/><solidref ref="Inner0x41"/>
      <physvol name="A_PV"><volumeref ref="OvA_LV0x96"/><position name="a" unit="mm" x="-20" y="0" z="0"/></physvol>
      <physvol name="B_PV"><volumeref ref="OvA_LV0x96"/><position name="b" unit="mm" x="0" y="0" z="0"/></physvol>
      <physvol name="C_PV"><volumeref ref="OvA_LV0x96"/><position name="c" unit="mm" x="45" y="0" z="0"/></physvol>
    </volume>""")
        m, out, dump, _ = self.run_acc("world material=G4_Galactic\nimport g.gdml name=g tol=0.1\n", body, no_run=True, overlaps=2000)
        ov = runner.read_json(os.path.join(out, "overlaps.json"))
        pairs = {tuple(sorted((o["a"], o["b"]))): o["depth_mm"] for o in ov["overlaps"] if o["depth_mm"] > 0.01}
        A, B, C, M = "g/Box2_PV/A_PV", "g/Box2_PV/B_PV", "g/Box2_PV/C_PV", "g/Box2_PV"
        self.assertEqual(set(pairs), {tuple(sorted(p)) for p in [(A, B), (C, M)]})   # siblings 10 mm; C sticks out of its mother 10 mm
        self.assertAlmostEqual(pairs[tuple(sorted((A, B)))], 10.0, delta=0.5)
        self.assertAlmostEqual(pairs[tuple(sorted((C, M)))], 10.0, delta=0.5)

    def test_a_particle_is_tracked_into_a_nested_sensitive_volume(self):
        acc = ("world material=G4_Galactic\nimport g.gdml name=g tol=0.1\n"
               "  override g/Mother_PV:2/Inner_PV/Core_PV sensitive=edep\n"
               "beam particle=proton momentum=2000 position=1060,-1200,1000 direction=0,1,0\n"
               "physics FTFP_BERT\nrun events=1 threads=1 seed=1\noutput format=csv\n")
        m, out, dump, lines = self.run_acc(acc)
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from test_fields import read_csv_ntuple
        rows = [r for r in read_csv_ntuple(out, "DetectorOutput") if r["ParticleID"] == "2212"]
        self.assertTrue(rows, "\n".join(lines[-10:]))
        self.assertEqual({r["DetName"] for r in rows}, {"g/Mother_PV:2/Inner_PV/Core_PV"})
        for r in rows:                                   # a 2 GeV/c proton barely scatters
            self.assertAlmostEqual(float(r["pos_x"]), 1060.0, delta=0.5)


if __name__ == "__main__":
    unittest.main()
