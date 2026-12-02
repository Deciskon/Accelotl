"""CAD formats besides STEP and STL: IGES and BREP (exact, through OpenCASCADE), 3MF, OBJ and PLY (meshes, pure Python).
Each is exported and imported again; the readers are also checked on files written by hand (groups, polygons,
negative indices, binary byte orders, units, components, instancing, colours, scaled items) and on an IGES file
with surfaces only (sewn into solids)."""
import io
import math
import os
import shutil
import struct
import sys
import tempfile
import unittest
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from accelotl import cad, compiler, exports, meshio  # noqa: E402

OCP = cad.ocp_available()
MODEL = ("world material=G4_Galactic\n"
         "part b box size=10,20,30 material=G4_Al position=5,6,7 rotation=X(30) color=1,0,0\n"
         "part t tubs rIn=2 rOut=5 length=8 material=G4_Cu position=50,0,0\n"
         "part s sphere rOut=4 material=G4_Fe position=0,40,0\n")
EXACT = {"b": 6000.0, "t": math.pi * (25 - 4) * 8, "s": 4 / 3 * math.pi * 64}
CENTRE = {"b": (5.0, 6.0, 7.0), "t": (50.0, 0.0, 0.0), "s": (0.0, 40.0, 0.0)}


def write(path, data, mode="w"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, mode) as f:
        f.write(data)
    return path


class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def compile(self, name, line):
        acc = write(os.path.join(self.d, name + ".acc"), "world material=G4_Galactic\n" + line + "\n")
        m, _ = compiler.compile_file(acc)
        return m, [x.message for x in m.diagnostics if x.severity == "error"], [x.message for x in m.diagnostics if x.severity == "warning"]


@unittest.skipUnless(OCP, "needs OpenCASCADE")
class RoundTrip(Base):
    def setUp(self):
        super().setUp()
        self.model, _ = compiler.compile_file(write(os.path.join(self.d, "m.acc"), MODEL))

    def back(self, fmt):
        out = exports.export(self.model, self.d, "m", fmt)
        name = os.path.basename(out["path"])
        m, errs, warns = self.compile("i_" + fmt, f"import exports/{name} name=x material=G4_Al")
        self.assertEqual(errs, [], fmt)
        return {p.id: p for p in m.placements}, out

    def centre(self, p):
        b = p.rep["bounds_local"]
        return p.transform.apply(((b[0] + b[3]) / 2, (b[1] + b[4]) / 2, (b[2] + b[5]) / 2))

    def test_exact_formats_keep_the_exact_shapes(self):
        for fmt in ("step", "iges", "brep"):
            P, out = self.back(fmt)
            ids = {"b": "x/b", "t": "x/t", "s": "x/s"} if fmt != "brep" else {"b": "x/solid1", "t": "x/solid2", "s": "x/solid3"}
            self.assertEqual(sorted(P), sorted(ids.values()), fmt)
            for k, pid in ids.items():
                p = P[pid]
                vol = p.rep.get("brep_volume") or p.rep.get("volume")
                self.assertAlmostEqual(vol / EXACT[k], 1.0, delta=1e-7, msg=f"{fmt} {k}")
                if k != "b":                                   # the box is rotated: its bounding box is not centred on it
                    for a, b in zip(self.centre(p), CENTRE[k]):
                        self.assertAlmostEqual(a, b, delta=1e-6, msg=f"{fmt} {k}")
            if fmt == "brep":
                self.assertTrue(any("no part names" in n for n in out["notes"]))

    def test_mesh_formats_keep_the_triangles(self):
        ref = {nm: m.volume() for nm, m, T, c in exports._mesh_items(self.model, [])}
        for fmt in ("3mf", "obj"):                              # one part per part, with its name
            P, out = self.back(fmt)
            self.assertEqual(sorted(P), ["x/b", "x/s", "x/t"], fmt)
            for k in ("b", "t", "s"):
                self.assertAlmostEqual(P["x/" + k].rep["mesh_volume"], ref[k], delta=1e-9 * ref[k], msg=f"{fmt} {k}")
                self.assertAlmostEqual(ref[k] / EXACT[k], 1.0, delta=1e-2)
        for fmt in ("stl", "ply"):                              # one mesh
            P, out = self.back(fmt)
            self.assertEqual(list(P), ["x"], fmt)
            self.assertAlmostEqual(P["x"].rep["mesh_volume"], sum(ref.values()), delta=(1e-5 if fmt == "stl" else 1e-9) * sum(ref.values()), msg=fmt)
        c = P["x"]
        self.assertTrue(c.rep["watertight"])

    def test_3mf_colours_and_precision(self):
        out = exports.export(self.model, self.d, "m", "3mf")
        parts, _ = meshio.read_3mf(out["path"])
        col = {p.name: p.color for p in parts}
        self.assertEqual(col["b"], (1.0, 0.0, 0.0))
        with zipfile.ZipFile(out["path"]) as z:
            self.assertIn('unit="millimeter"', z.read("3D/3dmodel.model").decode())


class Readers(Base):
    def test_obj_groups_polygons_negative_indices(self):
        p = write(os.path.join(self.d, "a.obj"), """# two objects; a quad, negative and v/vt/vn indices
o cube_top
v 0 0 0
v 1 0 0
v 1 1 0
v 0 1 0
v 0 0 1
vt 0 0
vn 0 0 1
f 1/1/1 2/1/1 3/1/1 4/1/1
f -5 -4 -1
o other
g ignored_group
v 5 5 5
v 6 5 5
v 5 6 5
f -3 -2 -1
""")
        parts, warns = meshio.read_obj(p, 10.0)
        self.assertEqual([x.path for x in parts], [["cube_top"], ["other"]])
        self.assertEqual(parts[0].mesh.ntri, 3)
        self.assertEqual(parts[1].mesh.bounds(), [50.0, 50.0, 50.0, 60.0, 60.0, 50.0])
        self.assertTrue(any("split into triangles" in w for w in warns))

    def test_ply_ascii_and_big_endian_binary(self):
        tet = [(0, 0, 0), (10, 0, 0), (0, 10, 0), (0, 0, 10)]
        faces = [(0, 2, 1), (0, 1, 3), (0, 3, 2), (1, 2, 3)]
        head = lambda fmt: (f"ply\nformat {fmt} 1.0\ncomment x\nelement vertex 4\nproperty float x\nproperty float y\nproperty float z\n"
                            "property uchar red\nelement face 4\nproperty list uchar int vertex_indices\nproperty uchar flags\nend_header\n")
        a = write(os.path.join(self.d, "a.ply"), head("ascii") + "".join("%g %g %g 255\n" % v for v in tet) + "".join("3 %d %d %d 0\n" % f for f in faces))
        body = b"".join(struct.pack(">fffB", *v, 7) for v in tet) + b"".join(struct.pack(">BiiiB", 3, *f, 0) for f in faces)
        b = write(os.path.join(self.d, "b.ply"), head("binary_big_endian").encode() + body, "wb")
        for p in (a, b):
            parts, _ = meshio.read_ply(p)
            self.assertEqual(len(parts), 1)
            self.assertAlmostEqual(parts[0].mesh.volume(), 1000 / 6, delta=1e-9, msg=p)
            self.assertTrue(parts[0].mesh.watertight(), p)

    def test_3mf_units_components_instances_colours(self):
        model = """<?xml version="1.0" encoding="UTF-8"?>
<model unit="centimeter" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">
 <resources>
  <basematerials id="9"><base name="red" displaycolor="#FF0000"/><base name="blue" displaycolor="#0000FFFF"/></basematerials>
  <object id="1" type="model" name="tet" pid="9" pindex="1"><mesh><vertices>
   <vertex x="0" y="0" z="0"/><vertex x="1" y="0" z="0"/><vertex x="0" y="1" z="0"/><vertex x="0" y="0" z="1"/></vertices>
   <triangles><triangle v1="0" v2="2" v3="1"/><triangle v1="0" v2="1" v3="3"/><triangle v1="0" v2="3" v3="2"/><triangle v1="1" v2="2" v3="3"/></triangles></mesh></object>
  <object id="2" type="model" name="pair"><components><component objectid="1"/><component objectid="1" transform="1 0 0 0 1 0 0 0 1 5 0 0"/></components></object>
 </resources>
 <build>
  <item objectid="2" transform="0 1 0 -1 0 0 0 0 1 0 0 2"/>
  <item objectid="1" transform="2 0 0 0 2 0 0 0 2 0 0 0"/>
 </build>
</model>"""
        p = os.path.join(self.d, "a.3mf")
        with zipfile.ZipFile(p, "w") as z:
            z.writestr("3D/3dmodel.model", model)
        parts, warns = meshio.read_3mf(p)
        self.assertEqual([x.path for x in parts], [["tet"], ["tet~2"], ["tet~3"]])
        a, b, c = parts
        self.assertEqual(a.mesh.bounds(), [0.0, 0.0, 0.0, 10.0, 10.0, 10.0])          # cm -> mm
        self.assertEqual((a.shape_key, b.shape_key), ("3mf#1", "3mf#1"))               # one mesh, two placements
        self.assertEqual(a.transform.R, (0.0, -1.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0))  # 3MF rows: p' = p M
        self.assertEqual(a.transform.t, (0.0, 0.0, 20.0))
        self.assertEqual([round(x, 12) for x in b.transform.apply((0, 0, 0))], [0.0, 50.0, 20.0])
        self.assertEqual(a.color, (0.0, 0.0, 1.0))
        self.assertAlmostEqual(c.mesh.volume(), 8 * 1000 / 6, delta=1e-9)             # scaled by 2: baked
        self.assertTrue(any("scaling" in w for w in warns))

    def test_units_for_files_without_one(self):
        p = write(os.path.join(self.d, "a.obj"), "v 0 0 0\nv 1 0 0\nv 0 1 0\nv 0 0 1\nf 1 3 2\nf 1 2 4\nf 1 4 3\nf 2 3 4\n")
        m, errs, _ = self.compile("u", "import a.obj name=o material=G4_Al units=cm")
        self.assertEqual(errs, [])
        self.assertAlmostEqual(m.placements[0].rep["mesh_volume"], 1000 / 6, delta=1e-9)
        self.assertEqual(m.imports[0]["format"], "obj")


@unittest.skipUnless(OCP, "needs OpenCASCADE")
class Iges(Base):
    def test_surfaces_only_are_sewn_into_solids(self):
        from OCP.IGESControl import IGESControl_Writer
        p = os.path.join(self.d, "faces.igs")
        w = IGESControl_Writer("MM", 0)                       # mode 0: trimmed surfaces, no solids
        w.AddShape(cad.primitive_shape("tubs", {"rIn": 2, "rOut": 5, "length": 8}))
        w.ComputeModel()
        self.assertTrue(w.Write(p))
        sols, warns = cad.read_iges(p)
        self.assertEqual(len(sols), 1)
        self.assertAlmostEqual(cad.brep_volume(sols[0].shape), math.pi * 21 * 8, delta=1e-6)
        self.assertTrue(any("sewn into 1 closed solid" in x for x in warns), warns)
        m, errs, warns = self.compile("ig", "import faces.igs name=f material=G4_Al units=cm")
        self.assertEqual(errs, [])
        self.assertTrue(any("units= does not apply" in x for x in warns))


if __name__ == "__main__":
    unittest.main()
