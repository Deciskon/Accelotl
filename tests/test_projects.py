"""The Projects tab's backend: the project list (folders, flags, details), new / duplicate / rename, a CAD file
imported as a new project, switching the GUI server between projects, and the GDML export (written as Geant4
builds the geometry; checked by reading it back with Accelotl's GDML import, whose conventions follow Geant4's
reader)."""
import io
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from accelotl import cad, compiler, exports, projects, server  # noqa: E402

OCP = cad.ocp_available()
TET = b"solid t\n" + b"".join(b"facet normal 0 0 0\nouter loop\n" + b"".join(b"vertex %g %g %g\n" % v for v in f) + b"endloop\nendfacet\n"
                              for f in [((0, 0, 0), (0, 10, 0), (10, 0, 0)), ((0, 0, 0), (10, 0, 0), (0, 0, 10)),
                                        ((0, 0, 0), (0, 0, 10), (0, 10, 0)), ((10, 0, 0), (0, 10, 0), (0, 0, 10))]) + b"endsolid t\n"
MINI = "# Mini: one box\n# second line\nworld material=G4_Galactic\npart a box size=1,2,3 material=G4_Al\n"


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)
    return path


class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.reg = projects.Registry(os.path.join(self.d, "home", "projects.json"))

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)


class List(Base):
    def test_folders_are_searched_and_flags_kept(self):
        f = os.path.join(self.d, "work")
        a = write(os.path.join(f, "a", "a.acc"), MINI)
        b = write(os.path.join(f, "x", "y", "b.acc"), "world material=G4_Galactic\n")
        write(os.path.join(f, ".hidden", "h.acc"), MINI)                  # hidden folders are skipped
        write(os.path.join(f, "a", ".accelotl", "run", "c.acc"), MINI)    # so are Accelotl's own
        write(os.path.join(f, "a", "notes.txt"), "x")
        self.reg.add_folder(f)
        L = self.reg.listing()
        self.assertEqual(sorted(p["path"] for p in L["projects"]), [a, b])
        row = next(p for p in L["projects"] if p["path"] == a)
        self.assertEqual((row["name"], row["title"], row["folder"], row["in_folder"], row["active"]), ("a", "Mini: one box", f, True, False))
        self.assertEqual(L["folders"], [{"path": f, "exists": True, "projects": 2}])
        self.reg.set_flag(a, "pinned", True)
        self.reg.set_flag(b, "archived", True)
        L = {p["path"]: p for p in self.reg.listing()["projects"]}
        self.assertTrue(L[a]["pinned"] and L[b]["archived"] and not L[a]["archived"])
        self.reg.set_flag(a, "trashed", True)           # trash unpins
        L = {p["path"]: p for p in self.reg.listing()["projects"]}
        self.assertTrue(L[a]["trashed"] and not L[a]["pinned"])
        self.assertTrue(os.path.exists(a))              # the file stays
        self.reg.remove_folder(f)
        self.assertEqual(sorted(p["path"] for p in self.reg.listing()["projects"]), [a, b])   # still remembered (flags)
        self.reg.forget(a); self.reg.forget(b)
        self.assertEqual(self.reg.listing()["projects"], [])

    def test_opened_projects_and_the_active_one(self):
        a = write(os.path.join(self.d, "elsewhere", "a.acc"), MINI)
        b = write(os.path.join(self.d, "other", "b.acc"), MINI)
        self.reg.opened(a)
        self.reg.opened(b)
        self.assertEqual(self.reg.recent(), b)
        rows = {p["path"]: p for p in self.reg.listing(active=a)["projects"]}
        self.assertTrue(rows[a]["active"] and not rows[b]["active"] and not rows[a]["in_folder"])
        os.remove(b)
        rows = {p["path"]: p for p in self.reg.listing(active=a)["projects"]}
        self.assertTrue(rows[b]["missing"])
        self.assertEqual(self.reg.recent(), a)
        with open(self.reg.path) as fh:
            self.assertEqual(json.load(fh)["version"], 1)

    def test_details(self):
        p = write(os.path.join(self.d, "p", "p.acc"), MINI + "import cad/x.step name=x material=G4_Al\nimport gone.stl name=g material=G4_Al\n"
                  "virtualdetector vd tubs rOut=5 length=0.1\nbeam particle=mu+ momentum=28 position=0,0,0 direction=0,0,1\n")
        write(os.path.join(self.d, "p", "cad", "x.step"), "ISO-10303-21;")
        d = projects.details(p)
        self.assertEqual(d["description"], ["Mini: one box", "second line"])
        self.assertEqual((d["parts"], d["detectors"], d["beam"], d["run"]), (1, 1, True, None))
        self.assertEqual([(i["file"], i["format"], i["exists"]) for i in d["imports"]], [("cad/x.step", "step", True), ("gone.stl", "stl", False)])
        import hashlib
        with open(p) as fh:
            sha = hashlib.sha256(fh.read().encode()).hexdigest()
        write(os.path.join(self.d, "p", "results", "p", "metadata.json"), json.dumps({"events": 50, "threads": 2, "run_seconds": 1.5, "source_sha256": sha}))
        r = projects.details(p)["run"]
        self.assertEqual((r["events"], r["threads"], r["current"]), (50, 2, True))
        with open(p, "a") as fh:
            fh.write("# changed\n")
        self.assertFalse(projects.details(p)["run"]["current"])


class Files(Base):
    def test_new_duplicate_rename_never_overwrite(self):
        p = projects.new_project(self.d, "Proj_1")
        self.assertEqual(p, os.path.join(self.d, "Proj_1", "Proj_1.acc"))
        m = compiler.compile_file(p)[0]
        self.assertEqual([x.message for x in m.diagnostics if x.severity == "error"], [])     # the template compiles
        with self.assertRaises(projects.ProjectError):
            projects.new_project(self.d, "Proj_1")                                           # the folder exists
        for bad in ("", "a b", "../x", "x/y", ".hidden", "a" * 101):
            with self.assertRaises(projects.ProjectError, msg=bad):
                projects.new_project(self.d, bad)
        c1, c2 = projects.duplicate(p), projects.duplicate(p)
        self.assertEqual([os.path.basename(c1), os.path.basename(c2)], ["Proj_1_1.acc", "Proj_1_2.acc"])
        r = projects.rename(c1, "other")
        self.assertTrue(os.path.exists(r) and not os.path.exists(c1))
        with self.assertRaises(projects.ProjectError):
            projects.rename(c2, "other")                                                     # exists
        self.assertEqual(projects.rename(r, "other.acc"), r)

    def test_import_an_stl_file_as_a_project(self):
        stl = TET
        p0, _, _ = projects.import_project(self.d, "t0", "tet.stl", io.BytesIO(stl), len(stl))   # no material up front:
        with open(p0) as fh:                                                                    # asked next, type by type
            self.assertIn("import cad/tet.stl name=t0\n", fh.read())
        p, f, _ = projects.import_project(self.d, "t", "tet.stl", io.BytesIO(stl), len(stl), material="G4_Al", units="cm")
        with open(p) as fh:
            text = fh.read()
        self.assertIn("import cad/tet.stl name=t material=G4_Al units=cm\n", text)
        m = compiler.compile_file(p)[0]
        self.assertEqual([x.message for x in m.diagnostics if x.severity == "error"], [])
        self.assertEqual(m.imports[0]["parts"], 1)
        with self.assertRaises(projects.ProjectError):       # cut off: nothing is left behind
            projects.import_project(self.d, "u", "tet.stl", io.BytesIO(stl[:20]), len(stl), material="G4_Al")
        self.assertFalse(os.path.exists(os.path.join(self.d, "u")))
        with self.assertRaises(projects.ProjectError):
            projects.import_project(self.d, "v", "tet.dwg", io.BytesIO(stl), len(stl), material="G4_Al")


@unittest.skipUnless(OCP, "needs OpenCASCADE")
class Server(Base):
    def test_switching_projects(self):
        a = write(os.path.join(self.d, "a", "a.acc"), MINI)
        b = write(os.path.join(self.d, "b", "b.acc"), MINI.replace("size=1,2,3", "size=4,5,6"))
        app = server.App(a, registry=self.reg)
        app.compile(app.read()[0])
        self.assertEqual(self.reg.recent(), a)
        app.job = {"state": "running"}
        with self.assertRaises(server.Conflict):
            server.project_action(app, {"action": "open", "path": b})
        app.job = {"state": "idle"}
        server.project_action(app, {"action": "open", "path": b})
        self.assertEqual((app.path, app.dir, app.cache.cache_dir), (b, os.path.dirname(b), os.path.join(os.path.dirname(b), ".accelotl", "cache")))
        m, sc = app.compile(app.read()[0])
        self.assertEqual(sc["solids"][sc["placements"][0]["solid"]]["width"], 4)
        self.assertEqual(self.reg.recent(), b)
        r = server.project_action(app, {"action": "rename", "path": b, "name": "b2"})
        self.assertEqual(app.path, r["path"])
        self.assertTrue(app.read()[0].startswith("# Mini"))
        with self.assertRaises(projects.ProjectError):
            server.project_action(app, {"action": "forget", "path": app.path})
        with self.assertRaises(ValueError):
            server.project_action(app, {"action": "open", "path": os.path.join(self.d, "none.acc")})

    def test_import_asks_the_material_types_then_writes_them_once(self):
        a = write(os.path.join(self.d, "a", "a.acc"), MINI)
        app = server.App(a, registry=self.reg)
        r = server.import_project(app, {"folder": self.d, "name": "tet", "file": "tet.stl", "units": "cm"}, io.BytesIO(TET), len(TET))
        self.assertEqual([(g["name"], g["count"]) for g in r["material_groups"]], [(None, 1)])   # STL: one question
        self.assertTrue(any("no material" in e for e in r["errors"]))
        done = server.project_action(app, {"action": "assign-materials", "path": r["path"],
                                           "decisions": [{"name": None, "material": "G4_Cu", "define": None}]})
        self.assertEqual(done["errors"], [])
        with open(r["path"]) as f:
            self.assertIn("import cad/tet.stl name=tet units=cm material=G4_Cu\n", f.read())
        with self.assertRaises(ValueError):          # written directly only once, right after the import
            server.project_action(app, {"action": "assign-materials", "path": r["path"], "decisions": []})

    def test_import_a_gdml_file_takes_its_world(self):
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import test_gdml
        body = test_gdml.gdml_text().encode()
        app = server.App(write(os.path.join(self.d, "a", "a.acc"), MINI), registry=self.reg)
        r = server.import_project(app, {"folder": self.d, "name": "geo", "file": "g.gdml", "tol": "0.1"}, io.BytesIO(body), len(body))
        self.assertEqual(r["errors"], [])
        self.assertIn("world material=G4_Galactic size=4000,4000,4000\nimport cad/g.gdml name=geo tol=0.1\n", r["text"])
        self.assertEqual(r["import"]["parts"], len(test_gdml.SOLIDS) + 6)
        self.assertIn(r["path"], {p["path"] for p in self.reg.listing()["projects"]})


@unittest.skipUnless(OCP, "needs OpenCASCADE")
class GdmlExport(Base):
    def test_round_trip(self):
        """every solid type, nesting, user materials (atoms, fractions of elements and of a NIST material), Accelotl's own
        primitives and a mesh: written, read back by the GDML import, identical"""
        import test_gdml
        write(os.path.join(self.d, "g.gdml"), test_gdml.gdml_text())
        stl = os.path.join(self.d, "tet.stl")
        with open(stl, "wb") as fh:
            fh.write(TET)
        src = write(os.path.join(self.d, "t.acc"), "world material=G4_AIR\nmaterial Mix density=2 fractions=G4_Cu:0.5,Al:0.5\n"
                    "material Scint density=1.032 elements=C:9,H:10 state=solid\n"
                    "import g.gdml name=g tol=0.1\n"
                    "part b box size=10,20,30 material=Mix position=2000,0,0 rotation=X(10),Y(20),Z(30) sensitive=edep stepmax=0.5\n"
                    "part t tubs rIn=1 rOut=5 length=7 phi0=10 dphi=190 material=Scint position=2100,0,0 rotation=Y(30)\n"
                    "part s sphere rIn=1 rOut=5 theta0=20 dtheta=100 material=G4_Al position=2200,0,0\n"
                    "part c cons rOut1=3 rOut2=6 rIn2=1 length=9 material=G4_Al position=2300,0,0 rotation=Y(90)\n"
                    "part pc polycone z=0,5,9 rOut=3,6,2 material=G4_Al position=2400,0,0\n"
                    "virtualdetector vd tubs rOut=50 length=0.01 position=2000,0,100\n"
                    "import tet.stl name=tet material=G4_Al position=2500,0,0\n")
        m, _ = compiler.compile_file(src)
        self.assertEqual([x.message for x in m.diagnostics if x.severity == "error"], [])
        out = exports.export(m, self.d, "t", "gdml")
        with open(out["path"]) as fh:
            text = fh.read()
        self.assertIn('<rotation name="t_lv_r" unit="deg" x="0.0" y="-30.0" z="0.0"/>', text)     # exact angles stay short
        self.assertIn('<auxiliary auxtype="StepLimit" auxvalue="0.5" auxunit="mm"/>', text)
        self.assertIn('<auxiliary auxtype="SensDet" auxvalue="EnergyDeposit"/>', text)
        # NIST materials in full, as Geant4 builds them (the file needs no database; ROOT reads it too)
        from accelotl import materials as mats
        air = mats.nist_compositions()["materials"]["G4_AIR"]
        self.assertIn('<material name="G4_AIR" state="gas">\n   <T unit="K" value="293.15"/>\n   <P unit="pascal" value="101325.0"/>\n'
                      '   <MEE unit="eV" value="85.7"/>\n   <D unit="g/cm3" value="%r"/>' % air["density"], text)
        self.assertIn('<element name="H" formula="H"><fraction n="0.999885" ref="H1"/><fraction n="0.000115" ref="H2"/></element>', text)
        self.assertIn('<material name="Mix" state="solid">', text)
        self.assertRegex(text, r'<fraction n="0\.5" ref="G4_Cu"/>\s*<fraction n="0\.5" ref="Al"/>')
        back = write(os.path.join(self.d, "exports", "r.acc"), f"world material=G4_AIR\nimport {os.path.basename(out['path'])} name=r tol=0.1\n")
        m2, _ = compiler.compile_file(back)
        self.assertEqual([x.message for x in m2.diagnostics if x.severity == "error"], [])
        a, b = [p for p in m.placements if p.enabled], m2.placements
        self.assertEqual(len(a), len(b))

        def strip(n):
            if isinstance(n, dict):
                return {k: strip(v) for k, v in n.items() if k != "name"}
            return [strip(v) for v in n] if isinstance(n, list) else n

        def close(x, y):
            if isinstance(x, dict):
                return x.keys() == y.keys() and all(close(x[k], y[k]) for k in x)
            if isinstance(x, list):
                return len(x) == len(y) and all(close(u, v) for u, v in zip(x, y))
            if isinstance(x, float) or isinstance(y, float):
                return abs(x - y) <= 1e-12 * max(1.0, abs(x))
            return x == y
        prim = {"box": "G4Box", "tubs": "G4Tubs", "sphere": "G4Sphere", "cons": "G4Polycone", "polycone": "G4Polycone"}
        for p, q in zip(a, b):
            for x, y in zip(p.transform.R + p.transform.t, q.transform.R + q.transform.t):
                self.assertAlmostEqual(x, y, delta=1e-12 * max(1.0, abs(x)), msg=p.id)
            self.assertEqual(getattr(p, "parent", None) is None, getattr(q, "parent", None) is None, p.id)
            self.assertEqual(p.material, q.material, p.id)
            s1, s2 = m.solids[p.solid], m2.solids[q.solid]
            if "_g4" in s1:
                self.assertTrue(close(strip(s1["_g4"]), strip(s2["_g4"])), p.id)
            elif p.kind in prim:
                self.assertEqual(s2["_g4"]["type"], prim[p.kind], p.id)
        self.assertEqual(text.count('auxtype="SensDet"'), sum(1 for p in a if getattr(p, "sensitive", "none") != "none"))
        self.assertEqual(text.count('auxtype="SensDet" auxvalue="VirtualDetector"'), 1)
        n = {p.id: m2.solids[p.solid]["_g4"] for p in m2.placements}
        self.assertEqual({k: v for k, v in n["r/b"].items() if k != "name"}, {"type": "G4Box", "dx": 5.0, "dy": 10.0, "dz": 15.0})
        self.assertEqual({k: v for k, v in n["r/t"].items() if k != "name"}, {"type": "G4Tubs", "rmin": 1.0, "rmax": 5.0, "dz": 3.5, "sphi": 10.0, "dphi": 190.0})
        for k in ("Mix", "Scint"):
            for key in ("density", "elements", "fractions", "state"):
                self.assertEqual(m.materials[k].get(key), m2.materials[k].get(key), (k, key))
        self.assertEqual(m2.imports[0]["world"]["material"], "G4_AIR")


@unittest.skipUnless(OCP, "needs OpenCASCADE")
class GdmlForRoot(Base):
    def test_root_compatible_export_gives_the_same_shapes(self):
        """ROOT's GDML reader knows neither multi-unions nor generic polycones: the ROOT-compatible export writes them as
        unions and polycones, and every part reads back with the same exact volume and centre of mass"""
        import math
        import test_gdml
        from accelotl import gdml, g4bl
        from OCP.GProp import GProp_GProps
        from OCP.BRepGProp import BRepGProp
        write(os.path.join(self.d, "g.gdml"), test_gdml.gdml_text())
        src = write(os.path.join(self.d, "t.acc"), "world material=G4_Galactic\nimport g.gdml name=g tol=0.1\n"
                    "part ring polycone z=0,2,2,5 rOut=10,10,6,6 rIn=4,4,4,4 material=G4_Al position=3000,0,0\n")
        m, _ = compiler.compile_file(src)
        out = exports.export(m, self.d, "t", "gdml", root=True)
        self.assertTrue(out["file"].endswith("-root.gdml"))
        with open(out["path"]) as fh:
            text = fh.read()
        for tag in ("<multiUnion", "<genericPolycone", "<genericPolyhedra"):
            self.assertNotIn(tag, text)
        note = next(n for n in out["notes"] if n.startswith("ROOT-compatible"))
        self.assertIn("1 generic polycone(s) as polycones (exact)", note)
        self.assertIn("1 multi-union(s) as chains of unions (exact)", note)
        back = write(os.path.join(self.d, "exports", "r.acc"), f"world material=G4_Galactic\nimport {out['file']} name=r tol=0.1\n")
        m2, _ = compiler.compile_file(back)
        self.assertEqual([x.message for x in m2.diagnostics if x.severity == "error"], [])

        def props(mm, p):
            s = mm.solids[p.solid]
            g = GProp_GProps()
            BRepGProp.VolumeProperties_s(gdml.shape(s["_g4"] if "_g4" in s else g4bl._acc_node(s)), g, 1e-9, False)
            c = g.CentreOfMass()
            return g.Mass(), p.transform.apply((c.X(), c.Y(), c.Z()))
        a = [p for p in m.placements if p.enabled]
        self.assertEqual(len(a), len(m2.placements))
        for p, q in zip(a, m2.placements):
            (v1, c1), (v2, c2) = props(m, p), props(m2, q)
            self.assertAlmostEqual(v2 / v1, 1.0, delta=1e-9, msg=p.id)
            self.assertLess(math.dist(c1, c2), 1e-9, msg=p.id)
        types = {m2.solids[q.solid]["_g4"]["type"] for q in m2.placements}
        self.assertFalse(types & {"G4MultiUnion", "G4GenericPolycone"})


if __name__ == "__main__":
    unittest.main()
