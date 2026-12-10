"""Materials named in STEP files: read from the file's text (both ways CAD programs write them, densities in any unit),
attached to the imported parts, and proposed as Geant4 materials as reviewed edits (never assigned silently)."""
import contextlib
import io
import os
import re
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from accelotl import cad, cadmaterials, cli, compiler, edits, materials  # noqa: E402

# four products: the recommended practice with a density in lb/in^3 (conversion-based units), MATERIAL_DESIGNATION
# with a density in kg/m^3 and an escaped character, a density in a unit that is not one, and a name without density
STEP = r"""ISO-10303-21;
HEADER;
FILE_DESCRIPTION((''),'2;1');
FILE_NAME('t.step','2026-12-10T00:00:00',(''),(''),'','','');
FILE_SCHEMA(('AP242_MANAGED_MODEL_BASED_3D_ENGINEERING_MIM_LF { 1 0 10303 442 1 1 4 }'));
ENDSEC;
DATA;
#1 = PRODUCT('P1','bracket','',(#100));
#2 = PRODUCT_DEFINITION_FORMATION('','',#1);
#3 = PRODUCT_DEFINITION('design','',#2,#101);
#4 = PRODUCT_DEFINITION_SHAPE('','',#3);
#10 = PROPERTY_DEFINITION('material property','material name',#4);
#11 = PROPERTY_DEFINITION_REPRESENTATION(#10,#12);
#12 = REPRESENTATION('material name',(#13),#102);
#13 = DESCRIPTIVE_REPRESENTATION_ITEM('material name','Aluminium 6061-T6');
#14 = PROPERTY_DEFINITION('material property','density of part',#4);
#15 = PROPERTY_DEFINITION_REPRESENTATION(#14,#16);
#16 = REPRESENTATION('density',(#17),#102);
#17 = MEASURE_REPRESENTATION_ITEM('density',POSITIVE_RATIO_MEASURE(0.0975),#18);
#18 = DERIVED_UNIT((#19,#20));
#19 = DERIVED_UNIT_ELEMENT(#21,1.);
#20 = DERIVED_UNIT_ELEMENT(#22,-3.);
#21 = ( CONVERSION_BASED_UNIT('POUND',#23) MASS_UNIT() NAMED_UNIT(*) );
#22 = ( CONVERSION_BASED_UNIT('INCH',#24) LENGTH_UNIT() NAMED_UNIT(*) );
#23 = MASS_MEASURE_WITH_UNIT(MASS_MEASURE(0.45359237),#25);
#24 = ( LENGTH_MEASURE_WITH_UNIT() MEASURE_WITH_UNIT(LENGTH_MEASURE(25.4),#26) );
#25 = ( MASS_UNIT() NAMED_UNIT(*) SI_UNIT(.KILO.,.GRAM.) );
#26 = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT(.MILLI.,.METRE.) );
#40 = PRODUCT('P2','screw','',(#100));
#41 = PRODUCT_DEFINITION_FORMATION('','',#40);
#42 = PRODUCT_DEFINITION('design','',#41,#101);
#43 = PRODUCT_DEFINITION_SHAPE('','',#42);
#44 = MATERIAL_DESIGNATION('Stainless steel 1.4404 (Edelst\X2\00E4\X0\hle)',(#43));
#45 = PROPERTY_DEFINITION('material property','density',#43);
#46 = PROPERTY_DEFINITION_REPRESENTATION(#45,#47);
#47 = REPRESENTATION('density',(#48),#102);
#48 = MEASURE_REPRESENTATION_ITEM('density',POSITIVE_RATIO_MEASURE(8000.),#49);
#49 = DERIVED_UNIT((#50,#51));
#50 = DERIVED_UNIT_ELEMENT(#25,1.);
#51 = DERIVED_UNIT_ELEMENT(#52,-3.);
#52 = ( LENGTH_UNIT() NAMED_UNIT(*) SI_UNIT($,.METRE.) );
#60 = PRODUCT('P3','foil','',(#100));
#61 = PRODUCT_DEFINITION_FORMATION('','',#60);
#62 = PRODUCT_DEFINITION('design','',#61,#101);
#63 = PRODUCT_DEFINITION_SHAPE('','',#62);
#64 = PROPERTY_DEFINITION('material property','density',#63);
#65 = PROPERTY_DEFINITION_REPRESENTATION(#64,#66);
#66 = REPRESENTATION('density',(#67),#102);
#67 = MEASURE_REPRESENTATION_ITEM('density',POSITIVE_RATIO_MEASURE(2.7),#68);
#68 = DERIVED_UNIT((#50,#69));
#69 = DERIVED_UNIT_ELEMENT(#52,-2.);
#70 = PROPERTY_DEFINITION('material property','material name',#63);
#71 = PROPERTY_DEFINITION_REPRESENTATION(#70,#72);
#72 = REPRESENTATION('material name',(#73),#102);
#73 = DESCRIPTIVE_REPRESENTATION_ITEM('Kapton HN','');
#80 = PRODUCT('P4','window','',(#100));
#81 = PRODUCT_DEFINITION_FORMATION('','',#80);
#82 = PRODUCT_DEFINITION('design','',#81,#101);
#83 = PRODUCT_DEFINITION_SHAPE('','',#82);
#84 = MATERIAL_DESIGNATION('Mylar',(#83));
ENDSEC;
END-ISO-10303-21;
"""


class Reader(unittest.TestCase):
    """the STEP text itself (no OpenCASCADE needed)"""

    @classmethod
    def setUpClass(cls):
        cls.d = tempfile.mkdtemp()
        cls.path = os.path.join(cls.d, "t.step")
        with open(cls.path, "w") as f:
            f.write(STEP)
        cls.mats, cls.mentions = cadmaterials.read_step(cls.path)

    def test_both_conventions_and_units(self):
        self.assertTrue(self.mentions)
        b = self.mats["bracket"]                                    # the recommended practice, lb/in^3
        self.assertEqual(b["name"], "Aluminium 6061-T6")
        self.assertAlmostEqual(b["density"], 0.0975 * 453.59237 / 2.54 ** 3, places=12)     # 2.6988 g/cm^3
        self.assertEqual(self.mats["P1"], b)                        # also found by the product's id
        s = self.mats["screw"]                                      # MATERIAL_DESIGNATION, kg/m^3, an escaped ä
        self.assertEqual(s["name"], "Stainless steel 1.4404 (Edelstähle)")
        self.assertAlmostEqual(s["density"], 8.0, places=12)

    def test_never_guesses_a_density(self):
        f = self.mats["foil"]                                       # kg/m^2 is not a density
        self.assertEqual(f["name"], "Kapton HN")
        self.assertIsNone(f["density"])
        self.assertIn("not mass per volume", f["note"])
        w = self.mats["window"]                                     # a name, no density at all
        self.assertEqual((w["name"], w["density"]), ("Mylar", None))

    def test_files_without_materials(self):
        self.assertEqual(cadmaterials.read_step(os.path.join(ROOT, "examples", "demo", "demo.step")), ({}, False))

    def test_proposals(self):
        nist = materials.nist()
        from accelotl.onshape import propose_material
        self.assertEqual(propose_material("Aluminium 6061-T6", self.mats["bracket"]["density"], nist, source="the file")["material"], "G4_Al")
        self.assertEqual(propose_material(self.mats["screw"]["name"], 8.0, nist, source="the file")["material"], "G4_STAINLESS-STEEL")
        pr = propose_material("Steel", 7.5, nist, source="the file")           # 5 % off G4_Fe: its composition, this density
        self.assertEqual(pr["define"], "material Steel density=7.5 fractions=G4_Fe:1")
        self.assertIn("the file's density", pr["note"])


@unittest.skipUnless(cad.ocp_available(), "needs OpenCASCADE")
class Import(unittest.TestCase):
    """a STEP file with materials, written by OpenCASCADE: parts, an assembly whose material its part inherits, and a
    part without one; imported, proposed, applied as edits and compiled again"""

    @classmethod
    def setUpClass(cls):
        from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
        from OCP.STEPCAFControl import STEPCAFControl_Writer
        from OCP.STEPControl import STEPControl_StepModelType
        from OCP.TCollection import TCollection_ExtendedString, TCollection_HAsciiString
        from OCP.TDataStd import TDataStd_Name
        from OCP.TDocStd import TDocStd_Document
        from OCP.TopLoc import TopLoc_Location
        from OCP.XCAFDoc import XCAFDoc_DocumentTool
        from OCP.gp import gp_Pnt, gp_Trsf, gp_Vec
        cls.d = tempfile.mkdtemp()
        doc = TDocStd_Document(TCollection_ExtendedString("t"))
        st = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())
        mt = XCAFDoc_DocumentTool.MaterialTool_s(doc.Main())

        def part(name, x, mat=None, dens=0.0):
            lab = st.AddShape(BRepPrimAPI_MakeBox(gp_Pnt(x, 0, 0), 10, 10, 10).Shape(), False)
            TDataStd_Name.Set_s(lab, TCollection_ExtendedString(name))
            if mat:
                mt.SetMaterial(lab, TCollection_HAsciiString(mat), TCollection_HAsciiString(""), dens,
                               TCollection_HAsciiString("density"), TCollection_HAsciiString("POSITIVE_RATIO_MEASURE"))
            return lab
        part("plate", 0, "Aluminium 6061", 2.7)
        part("bolt", 20, "Steel", 7.85)
        part("bare", 40)
        spacer = part("spacer", 0)                                   # placed only inside the assembly
        asm = st.NewShape()
        TDataStd_Name.Set_s(asm, TCollection_ExtendedString("frame"))
        tr = gp_Trsf()
        tr.SetTranslation(gp_Vec(0, 0, 60))
        st.AddComponent(asm, spacer, TopLoc_Location(tr))
        st.UpdateAssemblies()
        mt.SetMaterial(asm, TCollection_HAsciiString("PEEK"), TCollection_HAsciiString(""), 1.32,
                       TCollection_HAsciiString("density"), TCollection_HAsciiString("POSITIVE_RATIO_MEASURE"))
        w = STEPCAFControl_Writer()
        w.SetNameMode(True)
        w.SetMaterialMode(True)
        step = os.path.join(cls.d, "mats.step")
        with cad._quiet_stdout():
            w.Transfer(doc, STEPControl_StepModelType.STEPControl_AsIs)
            w.Write(step)
        # OpenCASCADE writes an assembly's material onto its parts: move PEEK to the assembly product itself, so the
        # part has none of its own and must inherit it
        with open(step) as f:
            text = f.read()

        def pd_of(name):
            prod = re.search(rf"#(\d+) = PRODUCT\('{name}'", text).group(1)
            pdf = re.search(rf"#(\d+) = PRODUCT_DEFINITION_FORMATION\('[^']*','[^']*',#{prod}\)", text).group(1)
            return re.search(rf"#(\d+) = PRODUCT_DEFINITION\('[^']*','[^']*',#{pdf},", text).group(1)
        text, n = re.subn(rf"(PROPERTY_DEFINITION\('material property','[^']*',#){pd_of('spacer')}\)", rf"\g<1>{pd_of('frame')})", text)
        assert n == 2, n
        with open(step, "w") as f:
            f.write(text)
        cls.acc = os.path.join(cls.d, "m.acc")
        cls.text = "world material=G4_Galactic\nimport mats.step name=t material=G4_Al\n"
        with open(cls.acc, "w") as f:
            f.write(cls.text)
        cls.m, _ = compiler.compile_file(cls.acc)

    def spacer(self):
        """the part inside the assembly (its instance has no name in the file)"""
        return next(p.id for p in self.m.placements if p.cad["product"] == "spacer")

    def test_parts_carry_the_files_materials(self):
        self.assertEqual([d.message for d in self.m.diagnostics if d.severity == "error"], [])
        fm = {p.id: (p.cad["file_material"] or {}).get("name") for p in self.m.placements}
        dens = {p.id: (p.cad["file_material"] or {}).get("density") for p in self.m.placements}
        spacer = self.spacer()
        self.assertEqual({k: fm[k] for k in ("t/plate", "t/bolt", "t/bare")}, {"t/plate": "Aluminium 6061", "t/bolt": "Steel", "t/bare": None})
        self.assertEqual(fm[spacer], "PEEK")                         # inherited from its assembly
        self.assertNotIn("spacer", cadmaterials.read_step(os.path.join(self.d, "mats.step"))[0])   # not its own
        self.assertAlmostEqual(dens["t/bolt"], 7.85)
        self.assertEqual(self.m.imports[0]["file_materials"], 3)
        self.assertEqual({p.material for p in self.m.placements}, {"G4_Al"})   # nothing assigned silently

    def test_material_types_one_by_one(self):
        """the user's design: every material type of the file once, its choice applied to ALL its parts (No: vacuum)"""
        gs = cadmaterials.import_groups(self.m, "t", materials.nist())
        spacer = self.spacer()
        self.assertEqual([g["name"] for g in gs], ["Aluminium 6061", "Steel", "PEEK", None])    # file order; none last
        self.assertEqual([g["proposal"] for g in gs], ["G4_Al", "G4_Fe", "PEEK", None])
        self.assertEqual([g["parts"] for g in gs], [["t/plate"], ["t/bolt"], [spacer], ["t/bare"]])
        self.assertAlmostEqual(gs[1]["density_kg_m3"], 7850.0)
        self.assertAlmostEqual(gs[1]["proposal_density_kg_m3"], 7874.0)
        self.assertIn("kg/m³", gs[1]["note"])
        decisions = [{"name": "Aluminium 6061", "material": "G4_Al", "define": None},
                     {"name": "Steel", "material": "G4_Galactic", "define": None},                  # No: vacuum
                     {"name": "PEEK", "material": "PEEK", "define": gs[2]["define"]},
                     {"name": None, "material": "G4_Cu", "define": None}]                         # chosen for the rest
        text = "world material=G4_Galactic\nimport mats.step name=t\n"
        new, _ = edits.apply_ops(text, cadmaterials.import_ops("t", decisions), {}, {})
        self.assertEqual(new.splitlines(), [
            "world material=G4_Galactic",
            "material PEEK density=1.32 elements=C:19,H:12,O:3",
            "import mats.step name=t material=G4_Cu",
            '  override t/* cadmaterial="Aluminium 6061" material=G4_Al',
            "  override t/* cadmaterial=Steel material=G4_Galactic",
            "  override t/* cadmaterial=PEEK material=PEEK"])
        # a dropped file (its import not in the text yet): the same lines, as ONE import edit (each edit stands alone)
        ops = cadmaterials.import_ops("t", decisions, new_import="import mats.step name=t")
        self.assertEqual([o["op"] for o in ops], ["define_material", "add_import"])
        self.assertEqual(edits.apply_ops("world material=G4_Galactic\n", ops, {}, {})[0], new)
        m2 = self.compiled(new)
        self.assertEqual({p.id: p.material for p in m2.placements},
                         {"t/plate": "G4_Al", "t/bolt": "G4_Galactic", spacer: "PEEK", "t/bare": "G4_Cu"})
        # a single part's own override still wins over its material type; choosing again changes the line, never adds one
        new2, _ = edits.apply_ops(new + "  override t/bolt material=G4_Ti\n",
                                  [{"op": "cad_material", "import": "t", "cadmaterial": "Steel", "material": "G4_Fe"}], {}, {})
        self.assertEqual(new2.count("cadmaterial=Steel"), 1)
        self.assertIn("cadmaterial=Steel material=G4_Fe", new2)
        self.assertEqual({p.id: p.material for p in self.compiled(new2).placements}["t/bolt"], "G4_Ti")

    def compiled(self, text):
        path = os.path.join(self.d, "c.acc")
        with open(path, "w") as f:
            f.write(text)
        m, _ = compiler.compile_file(path)
        self.assertEqual([d.message for d in m.diagnostics if d.severity == "error"], [])
        return m

    def test_export_writes_material_types(self):
        """export: every Geant4 material under a CAD name (or none), with its density in units readers understand,
        and read back as the same materials"""
        src = os.path.join(self.d, "src.acc")
        with open(src, "w") as f:
            f.write("world material=G4_Galactic\nmaterial Scint density=1.032 elements=C:9,H:10\n"
                    "part a box size=10,10,10 material=G4_Al\npart b box size=10,10,10 material=G4_Al position=20,0,0\n"
                    "part c box size=10,10,10 material=G4_STAINLESS-STEEL position=40,0,0\n"
                    "part d box size=10,10,10 material=Scint position=60,0,0\n")
        m, _ = compiler.compile_file(src)
        nist = materials.nist()
        gs = cadmaterials.export_groups(m, nist)
        self.assertEqual([(g["material"], g["cad_name"], g["count"]) for g in gs],
                         [("G4_Al", "Aluminium", 2), ("G4_STAINLESS-STEEL", "Stainless steel", 1), ("Scint", "Scint", 1)])
        self.assertAlmostEqual(gs[0]["density_kg_m3"], 2699.0)
        from accelotl import exports
        with contextlib.redirect_stdout(io.StringIO()):
            out = exports.export(m, self.d, "src", "step", materials=cadmaterials.export_materials(
                m, nist, {"G4_Al": "Aluminium 6061", "G4_STAINLESS-STEEL": "Stainless steel", "Scint": ""}))
        back, _ = cadmaterials.read_step(out["path"])
        self.assertEqual({k: back[k]["name"] for k in ("a", "b", "c")}, {"a": "Aluminium 6061", "b": "Aluminium 6061", "c": "Stainless steel"})
        self.assertNotIn("d", back)                                            # No: no material in the file
        self.assertAlmostEqual(back["c"]["density"], 8.0, places=9)
        self.assertIsNone(back["c"]["note"])                                   # the unit is a proper density unit now
        with open(out["path"]) as f:
            text = f.read()
        self.assertNotRegex(text, r"DERIVED_UNIT_ELEMENT\(#\d+,(3|2)\.\)")      # not OpenCASCADE's g^3 cm^2
        self.assertEqual(cadmaterials.nist_by_cad_name("Stainless steel", nist), "G4_STAINLESS-STEEL")   # and back

    def test_a_missing_material_points_to_the_file(self):
        path = os.path.join(self.d, "nomat.acc")
        with open(path, "w") as f:
            f.write("world material=G4_Galactic\nimport mats.step name=t\n")
        m, _ = compiler.compile_file(path)
        errs = [d.message for d in m.diagnostics if d.severity == "error"]
        self.assertTrue(any("no material for" in e and "names materials for 3 of them" in e for e in errs), errs)

    def test_command_line(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cli.main(["materials", self.acc])
        self.assertIn("3 material types named in the file (4 parts)", out.getvalue())
        self.assertRegex(out.getvalue(), r"Steel +7850 +1 +G4_Fe ")                   # type, kg/m3, parts, proposal
        self.assertIn("override t/* cadmaterial=Steel material=G4_Fe", out.getvalue())


if __name__ == "__main__":
    unittest.main()
