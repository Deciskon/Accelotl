"""The speed-ups of large CAD imports change nothing in the results (needs OpenCASCADE; skipped without it):
the deviation check that projects only the samples that can be the worst, colours read per label, meshing in
worker processes, per-part checks cached on disk, and parts excluded from the simulation only shown."""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from accelotl import cad, compiler, geom, meshpool  # noqa: E402

HAVE_OCP = cad.ocp_available()


def loft(radii, dz=10.0):
    """a solid of revolution-like loft through circles: one free-form (B-spline) side face and two flat ends"""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeWire
    from OCP.BRepOffsetAPI import BRepOffsetAPI_ThruSections
    from OCP.gp import gp_Ax2, gp_Circ, gp_Dir, gp_Pnt
    ts = BRepOffsetAPI_ThruSections(True, False)
    for i, r in enumerate(radii):
        c = gp_Circ(gp_Ax2(gp_Pnt(0.3 * i, 0, i * dz), gp_Dir(0, 0.05 * i, 1)), r)
        ts.AddWire(BRepBuilderAPI_MakeWire(BRepBuilderAPI_MakeEdge(c).Edge()).Wire())
    ts.Build()
    return ts.Shape()


def filleted_block(r):
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.BRepFilletAPI import BRepFilletAPI_MakeFillet
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopoDS import TopoDS
    from OCP.gp import gp_Pnt
    blk = BRepPrimAPI_MakeBox(gp_Pnt(0, 0, 0), 10, 12, 8).Shape()
    f = BRepFilletAPI_MakeFillet(blk)
    e = TopExp_Explorer(blk, TopAbs_EDGE)
    for _ in range(3):
        f.Add(r, TopoDS.Edge(e.Current()))
        e.Next()
    return f.Shape()


def torus():
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeTorus
    return BRepPrimAPI_MakeTorus(9.0, 2.0).Shape()


def parts():
    """name -> shape: free-form, analytic and mixed solids that all need a mesh"""
    return {"loft1": loft([5, 8, 4]), "loft2": loft([3, 6, 6, 2], 7.0), "loft3": loft([10, 7], 15.0),
            "block1": filleted_block(1.5), "block2": filleted_block(2.5), "ring": torus(),
            "box": cad.primitive_shape("box", {"size": [6, 6, 6]})}


def make_step(path):
    items = []
    for i, (name, shape) in enumerate(parts().items()):
        col = (0.1 * i, 0.5, 1.0 - 0.1 * i)
        items.append({"name": name, "shape": shape, "transform": geom.Transform(t=(40.0 * i, 0, 0)), "color": col})
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Copy
    items.append({"name": "loft1b", "shape": BRepBuilderAPI_Copy(items[0]["shape"]).Shape(), "transform": geom.Transform(t=(0, 60, 0)),
                  "color": (0.9, 0.1, 0.1)})       # a copy: its own part (sharing the shape would make one part of both)
    cad.write_step(path, items)


def clean(x):
    if isinstance(x, dict):
        return {k: clean(v) for k, v in x.items() if k not in ("seconds", "read_seconds", "mtime")}
    if isinstance(x, list):
        return [clean(v) for v in x]
    return x


def scene_of(acc, cache):
    m, _ = compiler.compile_file(acc, None, cache)
    return m, json.dumps(clean(compiler.scene(m, "t", acc)), sort_keys=True)


def cache_files(d):
    out = {}
    for f in sorted(os.listdir(d)):
        p = os.path.join(d, f)
        if f.endswith(".json"):
            with open(p) as fh:
                out[f] = clean(json.load(fh))
        else:
            with open(p, "rb") as fh:
                out[f] = fh.read()
    return out


def free_form_samples(shape, lin):
    """(bound, OCCT's projected distance or None, true distance) for every sample point of the free-form faces of
    `shape` meshed at lin; the true distance by an independent method (BRepExtrema, to the untrimmed surface)"""
    from OCP.BRep import BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakeVertex
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.BRepTools import BRepTools
    from OCP.GeomAbs import GeomAbs_BSplineSurface
    from OCP.GeomAPI import GeomAPI_ProjectPointOnSurf
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopLoc import TopLoc_Location
    from OCP.TopoDS import TopoDS
    BRepTools.Clean_s(shape)
    BRepMesh_IncrementalMesh(shape, lin, False, 0.349065850398866, True)
    out = []
    e = TopExp_Explorer(shape, TopAbs_FACE)
    while e.More():
        face = TopoDS.Face(e.Current())
        if BRepAdaptor_Surface(face).GetType() == GeomAbs_BSplineSurface:
            tr = BRep_Tool.Triangulation_s(face, TopLoc_Location())
            surf = BRep_Tool.Surface_s(face, TopLoc_Location())
            whole = BRepBuilderAPI_MakeFace(surf, 1e-7).Face()
            nodes = [tr.Node(k) for k in range(1, tr.NbNodes() + 1)]
            ftris = [tr.Triangle(k).Get() for k in range(1, tr.NbTriangles() + 1)]
            ub = cad._upper_bounds(surf, tr, nodes, ftris)
            proj = None
            for i, (a, b, c) in enumerate(ftris):
                for k in range(4):
                    q = cad._sample(nodes[a - 1], nodes[b - 1], nodes[c - 1], k)
                    if proj is None:
                        proj = GeomAPI_ProjectPointOnSurf(q, surf)
                    else:
                        proj.Perform(q)
                    true = BRepExtrema_DistShapeShape(BRepBuilderAPI_MakeVertex(q).Vertex(), whole).Value()
                    out.append((ub[4 * i + k], proj.LowerDistance() if proj.NbPoints() else None, true))
        e.Next()
    return out


class WorkerCount(unittest.TestCase):
    """at most half the processor cores, fewer only when fewer are available (or memory is short)"""
    def count(self, cores, usable, mem_gb=1000.0, env=None, jobs=10_000, quota=None):
        with tempfile.TemporaryDirectory() as d:
            cg = os.path.join(d, "cpu.max")
            with open(cg, "w") as f:
                f.write(f"{quota} 100000\n" if quota else "max 100000\n")
            with mock.patch.object(meshpool.os, "cpu_count", return_value=cores), \
                    mock.patch.object(meshpool.os, "sched_getaffinity", return_value=set(range(usable)), create=True), \
                    mock.patch.object(meshpool, "CGROUP_CPU_MAX", cg), mock.patch.object(meshpool, "_meminfo_gb", return_value=mem_gb), \
                    mock.patch.dict(os.environ, {"ACCELOTL_MESH_WORKERS": env} if env else {}, clear=False):
                if not env:
                    os.environ.pop("ACCELOTL_MESH_WORKERS", None)
                return meshpool.workers_for(jobs)

    def test_half_the_cores(self):
        self.assertEqual(self.count(64, 64), 32)
        self.assertEqual(self.count(20, 20), 10)
        self.assertEqual(self.count(3, 3), 1)

    def test_fewer_only_when_fewer_cores_are_available(self):
        self.assertEqual(self.count(64, 16), 16)                   # a cluster job's allocation (CPU affinity)
        self.assertEqual(self.count(64, 64, quota=1200000), 12)    # a container limited to 12 cores
        self.assertEqual(self.count(64, 40), 32)

    def test_memory_and_the_setting_only_lower_it(self):
        self.assertEqual(self.count(64, 64, mem_gb=4.5), 4)        # 1 GB per worker, 0.5 GB kept free
        self.assertEqual(self.count(64, 64, env="100"), 32)
        self.assertEqual(self.count(64, 64, env="3"), 3)
        self.assertEqual(self.count(64, 64, env="1"), 1)
        self.assertEqual(self.count(64, 64, jobs=5), 5)


@unittest.skipUnless(HAVE_OCP, "OpenCASCADE (OCP) not installed")
class DeviationCheck(unittest.TestCase):
    def test_the_same_as_projecting_every_sample(self):
        """where OCCT's projection finds the nearest surface point (here: every part but loft2), the worst distance,
        the surface, the mesh, refinements: all exactly as when every sample is projected"""
        for name, shape in parts().items():
            if name == "loft2":
                continue
            with self.subTest(part=name):
                full = cad._mesh_once(shape, 0.01, 20.0, exhaustive=True)
                fast = cad._mesh_once(shape, 0.01, 20.0)
                self.assertEqual(full, fast)
                m1, r1, v1 = cad.tessellate(shape, 0.01, 20.0, exhaustive=True)
                m2, r2, v2 = cad.tessellate(shape, 0.01, 20.0)
                self.assertEqual((m1.vertices, m1.faces, r1), (m2.vertices, m2.faces, r2))
                self.assertEqual(v1 is None, v2 is None)

    def test_never_below_the_true_distance_where_occt_misprojects(self):
        """loft2: OCCT's projection overstates some samples' distance (0.0145 mm where a surface point and an
        independent measurement both give 0.0050 mm). The fast check then reports less than projecting every sample,
        but never less than the true worst distance."""
        shape = parts()["loft2"]
        samples = free_form_samples(shape, 0.01)
        true_worst = max(t for _, _, t in samples)
        self.assertTrue(any(d is not None and d > t + 1e-4 for _, d, t in samples))     # OCCT misprojects here
        full = cad._mesh_once(shape, 0.01, 20.0, exhaustive=True)
        fast = cad._mesh_once(shape, 0.01, 20.0)
        self.assertEqual(full[:2], fast[:2])                                            # the same mesh
        self.assertLessEqual(fast[2], full[2])
        self.assertGreaterEqual(fast[2], true_worst - 1e-9)

    def test_bounds_are_never_below_the_true_distance(self):
        for name in ("loft1", "loft2", "loft3"):
            with self.subTest(part=name):
                samples = free_form_samples(parts()[name], 0.05)
                self.assertGreater(len(samples), 100)
                for ub, _, true in samples:
                    self.assertGreaterEqual(ub, true - 1e-9)

    def test_occt_threads_do_not_change_a_mesh(self):
        for name, shape in parts().items():
            with self.subTest(part=name):
                try:
                    cad.OCCT_THREADS = False
                    m1, r1, v1 = cad.mesh_result(shape, 0.01, 20.0)
                finally:
                    cad.OCCT_THREADS = True
                m2, r2, v2 = cad.mesh_result(shape, 0.01, 20.0)
                r1.pop("seconds"); r2.pop("seconds")
                self.assertEqual((m1.vertices, m1.faces, r1), (m2.vertices, m2.faces, r2))


@unittest.skipUnless(HAVE_OCP, "OpenCASCADE (OCP) not installed")
class LargeImports(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dir = cls.tmp.name
        make_step(os.path.join(cls.dir, "asm.step"))
        cls.acc = os.path.join(cls.dir, "t.acc")
        with open(cls.acc, "w") as f:
            f.write("world material=G4_Galactic\nimport asm.step name=asm tol=0.01 material=G4_Al\n")

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def cache_dir(self, name):
        return os.path.join(self.dir, name)

    def test_colours_are_read_per_part_and_instance(self):
        solids, _ = cad.read_step(os.path.join(self.dir, "asm.step"))
        colours = {s.path[-1]: s.color for s in solids}
        for i, name in enumerate(parts()):
            for got, want in zip(colours[name], (0.1 * i, 0.5, 1.0 - 0.1 * i)):
                self.assertAlmostEqual(got, want, places=6)
        self.assertAlmostEqual(colours["loft1b"][0], 0.9, places=6)

    def test_meshing_in_worker_processes_gives_the_same_results(self):
        if not meshpool.available():
            self.skipTest("worker processes need fork (Linux)")
        used = []
        run = meshpool.run

        def counting(jobs, cache_dir):
            used.append(run(jobs, cache_dir))
            return used[-1]
        with mock.patch.dict(os.environ, {"ACCELOTL_MESH_WORKERS": "1"}):
            m1, s1 = scene_of(self.acc, compiler.CadCache(self.cache_dir("serial")))
        with mock.patch.dict(os.environ, {"ACCELOTL_MESH_WORKERS": "3"}), mock.patch.object(compiler, "PARALLEL_MIN", 2), \
                mock.patch.object(meshpool, "run", counting), mock.patch.object(meshpool, "_meminfo_gb", return_value=100.0), \
                mock.patch.object(meshpool, "max_workers", return_value=8):
            m2, s2 = scene_of(self.acc, compiler.CadCache(self.cache_dir("parallel")))
        self.assertEqual(used, [3])
        self.assertEqual(s1, s2)
        self.assertEqual(cache_files(self.cache_dir("serial")), cache_files(self.cache_dir("parallel")))
        self.assertEqual(sum(p.rep["mode"] == "mesh" for p in m2.placements), 7)

    def test_a_worker_that_dies_changes_nothing(self):
        if not meshpool.available():
            self.skipTest("worker processes need fork (Linux)")
        parent, real = os.getpid(), cad.mesh_result

        def dying(shape, tol, angtol):
            if os.getpid() != parent and cad.face_count(shape) == 3:      # the lofts, in a worker: it crashes
                os._exit(9)
            return real(shape, tol, angtol)
        with mock.patch.dict(os.environ, {"ACCELOTL_MESH_WORKERS": "1"}):
            _, s1 = scene_of(self.acc, compiler.CadCache(self.cache_dir("serial2")))
        with mock.patch.dict(os.environ, {"ACCELOTL_MESH_WORKERS": "2"}), mock.patch.object(compiler, "PARALLEL_MIN", 2), \
                mock.patch.object(cad, "mesh_result", dying), mock.patch.object(meshpool, "_meminfo_gb", return_value=100.0), \
                mock.patch.object(meshpool, "max_workers", return_value=8):
            _, s2 = scene_of(self.acc, compiler.CadCache(self.cache_dir("dying")))
        self.assertEqual(s1, s2)
        self.assertEqual(cache_files(self.cache_dir("serial2")), cache_files(self.cache_dir("dying")))

    def test_part_checks_are_cached_on_disk_exactly(self):
        d = self.cache_dir("checks")
        _, s1 = scene_of(self.acc, compiler.CadCache(d))
        self.assertTrue(any(f.startswith("checks-") for f in os.listdir(d)))

        def boom(*a, **k):
            raise AssertionError("computed again instead of read from the cache")
        with mock.patch.object(cad, "recognize", boom), mock.patch.object(cad, "brep_bounds", boom), \
                mock.patch.object(cad, "brep_tolerance", boom):
            m, s2 = scene_of(self.acc, compiler.CadCache(d))          # a new process would start like this
        self.assertEqual(s1, s2)
        self.assertEqual(sorted(p.rep["type"] for p in m.placements).count("box"), 1)      # recognised, from the cache

    def test_a_part_excluded_from_the_simulation_is_only_shown(self):
        acc = os.path.join(self.dir, "off.acc")
        with open(acc, "w") as f:
            f.write("world material=G4_Galactic\nimport asm.step name=asm tol=0.01 material=G4_Al\n  override asm/loft2 enabled=0\n")
        d = self.cache_dir("off")
        meshed = []
        real = cad.mesh_result

        def recording(shape, tol, angtol):
            meshed.append(cad.face_count(shape))
            return real(shape, tol, angtol)
        with mock.patch.dict(os.environ, {"ACCELOTL_MESH_WORKERS": "1"}), mock.patch.object(cad, "mesh_result", recording):
            m, _ = compiler.compile_file(acc, None, compiler.CadCache(d))
            n_off = len(meshed)
            full, _ = compiler.compile_file(self.acc, None, compiler.CadCache(self.cache_dir("all")))
        self.assertEqual((n_off, len(meshed) - n_off), (5, 6))      # loft2's simulation mesh was never made
        off = next(p for p in m.placements if p.id == "asm/loft2")
        self.assertFalse(off.enabled)
        self.assertTrue(off.rep["display_only"])
        self.assertIsNone(off.rep["deviation"])
        self.assertTrue(m.solids[off.solid]["display_only"])
        self.assertNotIn("_mesh", m.solids[off.solid])
        self.assertTrue(any(f.endswith("-shown.json") for f in os.listdir(d)))
        self.assertIn("shown only", " ".join(compiler.describe(off, m)))
        # the parts still simulated are exactly as before, and the totals count only them
        others = {p.id: (m.solids[p.solid].get("_mesh"), p.rep.get("deviation")) for p in m.placements if p.enabled}
        same = {p.id: (full.solids[p.solid].get("_mesh"), p.rep.get("deviation")) for p in full.placements if p.id in others}
        self.assertEqual({k: (v[0] and (v[0].vertices, v[0].faces), v[1]) for k, v in others.items()},
                         {k: (v[0] and (v[0].vertices, v[0].faces), v[1]) for k, v in same.items()})
        imp = m.imports[0]
        self.assertEqual(imp["ntri"], sum(p.rep.get("ntri", 0) for p in m.placements if p.enabled and p.rep["mode"] == "mesh"))
        self.assertEqual([d_.message for d_ in m.diagnostics if "loft2" in d_.message], [])

    def test_the_gui_gets_the_meshes_as_one_binary_block(self):
        """a large model's meshes as JSON text are more than a browser can read: /api/state?bin=1 + /api/meshes"""
        import base64
        import threading
        from accelotl import server
        m, _ = compiler.compile_file(self.acc, None, compiler.CadCache(self.cache_dir("bin")))
        scene = server._scene_for(compiler.scene(m, "t", self.acc), [])
        app = type("App", (), {"lock": threading.RLock()})()
        out = server._scene_binary(app, scene)
        blob = dict(app.mesh_blobs)[out["mesh_blob"]]
        self.assertEqual(out["mesh_bytes"], len(blob))           # the page fetches it in pieces and checks the total
        n = 0
        for k, s in scene["solids"].items():
            t = out["solids"][k]
            if "vertices_b64" not in s:
                self.assertEqual(t, s)
                continue
            self.assertNotIn("vertices_b64", t)
            self.assertEqual(t["bin_v"] % 4, 0)
            self.assertEqual(blob[t["bin_v"]:t["bin_v"] + 12 * s["nv"]], base64.b64decode(s["vertices_b64"]))
            self.assertEqual(blob[t["bin_f"]:t["bin_f"] + 12 * s["nf"]], base64.b64decode(s["faces_b64"]))
            n += 1
        self.assertGreater(n, 3)
        self.assertEqual(out["placements"], scene["placements"])

    def test_the_page_data_is_made_once_per_model(self):
        """a large model's page data (JSON + mesh block) is built once and shared by every page load; the mesh text
        is shared by every compile of the model (each pending change in the GUI is one)"""
        import threading
        from accelotl import server
        cache = compiler.CadCache(self.cache_dir("once"))
        m1, _ = compiler.compile_file(self.acc, None, cache)
        m2, _ = compiler.compile_file(self.acc, None, cache)
        k = next(k for k, v in m1.solids.items() if "vertices_b64" in v)
        self.assertIs(m1.solids[k]["vertices_b64"], m2.solids[k]["vertices_b64"])
        sc = compiler.scene(m1, "t", self.acc)
        app = type("App", (), {"lock": threading.RLock(), "state_lock": threading.Lock(), "state_cache": None})()
        a = server.App.scene_json(app, sc, True)
        self.assertIs(server.App.scene_json(app, sc, True), a)
        self.assertEqual(len(app.mesh_blobs), 1)
        self.assertEqual(json.loads(a)["mesh_blob"], app.mesh_blobs[0][0])


@unittest.skipUnless(HAVE_OCP, "OpenCASCADE (OCP) not installed")
class SurfaceBodies(unittest.TestCase):
    def test_bodies_without_a_closed_solid_are_reported_together(self):
        """surfaces only (PCB prints, open vendor models): left out, ONE warning for the file, grouped by part"""
        from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace, BRepBuilderAPI_Sewing
        from OCP.gp import gp_Pln
        from OCP.TopAbs import TopAbs_FACE
        from OCP.TopExp import TopExp_Explorer
        print_ = BRepBuilderAPI_MakeFace(gp_Pln(), 0.0, 3.0, 0.0, 2.0).Face()
        box = cad.primitive_shape("box", {"size": [10, 10, 10]})
        sew, e, k = BRepBuilderAPI_Sewing(1e-6), TopExp_Explorer(box, TopAbs_FACE), 0
        while e.More():
            if k:                                   # all faces but one: an open shell
                sew.Add(e.Current())
            k += 1
            e.Next()
        sew.Perform()
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "s.step")
            cad.write_step(path, [{"name": "print", "shape": print_, "transform": geom.Transform(t=(0, 0, 20.0 * i)), "color": None}
                                  for i in range(3)] + [
                {"name": "open_part", "shape": sew.SewedShape(), "transform": geom.Transform(t=(50, 0, 0)), "color": None},
                {"name": "block", "shape": box, "transform": geom.Transform(t=(-50, 0, 0)), "color": None}])
            solids, warns = cad.read_step(path)
        self.assertEqual([s_.path[-1] for s_ in solids], ["block"])
        self.assertEqual(len(warns), 1, warns)
        self.assertIn("4 bodies of the file are only surfaces", warns[0])
        self.assertIn("print ×3", warns[0])
        self.assertIn("open_part ×1", warns[0])
        self.assertLess(warns[0].index("print ×3"), warns[0].index("open_part ×1"))      # the most frequent first

    def test_the_summary_lists_at_most_twenty_kinds(self):
        w = cad._skipped_summary({(f"p{i}", False): i + 1 for i in range(25)} | {("void", True): 1})
        self.assertIn("p24 ×25", w)
        self.assertIn("and 6 more kinds of part", w)
        self.assertNotIn("p0 ×", w)
        self.assertIn("1 body of the file is", cad._skipped_summary({("x", True): 1}))
        self.assertIn("x ×1 (empty)", cad._skipped_summary({("x", True): 1}))


if __name__ == "__main__":
    unittest.main()
