"""Fields and spin, checked against exact answers (synthetic maps, analytic motion).

Needs the runner (./acc build); skipped otherwise.
"""
import csv
import math
import os
import random
import shutil
import struct
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from accelotl import compiler, fields, geom, package, runner  # noqa: E402

ACCRUN = runner.accrun_path()


def write_map3d(path, fn, lo, hi, step, kind="B", header_extra="# Field: tesla # Length: mm", unit=1.0):
    nx = [round((h - l) / s) + 1 for l, h, s in zip(lo, hi, step)]
    with open(path, "w") as f:
        f.write(f"Grid Output Min: [{lo[0]}mm {lo[1]}mm {lo[2]}mm] Max: [{hi[0]}mm {hi[1]}mm {hi[2]}mm] Grid Size: [{step[0]}mm {step[1]}mm {step[2]}mm]\n")
        f.write(f'Vector data "Smooth({kind}_Vector)" {header_extra}\n')
        for i in range(nx[0]):
            for j in range(nx[1]):
                for k in range(nx[2]):
                    x, y, z = lo[0] + i * step[0], lo[1] + j * step[1], lo[2] + k * step[2]
                    v = fn(x, y, z)
                    f.write(f"{x / unit!r} {y / unit!r} {z / unit!r} {v[0]!r} {v[1]!r} {v[2]!r}\n")


def write_radial(path, fn, lo, hi, step):
    with open(path, "w") as f:
        f.write(f"Grid Output Min: [{lo[0]} mm {lo[1]}mm] Max: [{hi[0]}mm {hi[1]}mm] Grid Size: [{step[0]}mm {step[1]}mm]\n")
        f.write('Vector data "Smooth(B_Vector)" # Radial: True # Field: tesla # Length: mm\n')
        for i in range(round((hi[0] - lo[0]) / step[0]) + 1):
            for k in range(round((hi[1] - lo[1]) / step[1]) + 1):
                r, z = lo[0] + i * step[0], lo[1] + k * step[1]
                br, bz = fn(r, z)
                f.write(f"{r!r}\t{z!r}\t{br!r}\t{bz!r}\n")



def f32(v):
    """v rounded to single precision (map values that a text file and the reference hold identically)"""
    return struct.unpack("f", struct.pack("f", v))[0]


def centripetal_ref(p, t):
    """reference: the centripetal Catmull-Rom spline through the vectors p[0..3] at t in the cell p[1]..p[2]"""
    p0, p1, p2, p3 = p
    knot = lambda a, b: sum((y - x) ** 2 for x, y in zip(a, b)) ** 0.25
    t0 = 0.0
    t1 = t0 + knot(p0, p1)
    t2 = t1 + knot(p1, p2)
    t3 = t2 + knot(p2, p3)
    if t1 == t0 or t2 == t1 or t3 == t2:                 # zero knot interval: linear in the cell
        return [(1 - t) * a + t * b for a, b in zip(p1, p2)]
    t = (t2 - t1) * t + t1
    A1 = [(t1 - t) / (t1 - t0) * a + (t - t0) / (t1 - t0) * b for a, b in zip(p0, p1)]
    A2 = [(t2 - t) / (t2 - t1) * a + (t - t1) / (t2 - t1) * b for a, b in zip(p1, p2)]
    A3 = [(t3 - t) / (t3 - t2) * a + (t - t2) / (t3 - t2) * b for a, b in zip(p2, p3)]
    B1 = [(t2 - t) / (t2 - t0) * a + (t - t0) / (t2 - t0) * b for a, b in zip(A1, A2)]
    B2 = [(t3 - t) / (t3 - t1) * a + (t - t1) / (t3 - t1) * b for a, b in zip(A2, A3)]
    return [(t2 - t) / (t2 - t1) * a + (t - t1) / (t2 - t1) * b for a, b in zip(B1, B2)]


def centripetal_grid_ref(node, n, lo, step, c):
    """reference for a grid (node(i, j, k) also gives the ghost nodes): x first, then y, then z"""
    cell = []
    for a in range(len(n)):
        u = min(max((c[a] - lo[a]) / step[a], 0.0), n[a] - 1)
        i = min(math.floor(u), n[a] - 2)
        cell.append((i, u - i))
    if len(n) == 2:                                      # radial: r, then z
        (ir, tr), (iz, tz) = cell
        R = [centripetal_ref([node(ir - 1 + a, iz - 1 + k) for a in range(4)], tr) for k in range(4)]
        return centripetal_ref(R, tz)
    (ix, tx), (iy, ty), (iz, tz) = cell
    X = [[centripetal_ref([node(ix - 1 + a, iy - 1 + b, iz - 1 + k) for a in range(4)], tx) for k in range(4)] for b in range(4)]
    Y = [centripetal_ref([X[b][k] for b in range(4)], ty) for k in range(4)]
    return centripetal_ref(Y, tz)


def ghost_nodes(values, n, mirror_r=False):
    """node(i, ...) of a grid of vectors, extended beyond the border by quadratic extrapolation from the three
    nearest nodes; mirror_r: the node at r < 0 of a radial map starting at r = 0 is (-Fr, Fz) at -r"""
    def node(*idx):
        for axis, i in enumerate(idx):
            if 0 <= i < n[axis]:
                continue
            if axis == 0 and i < 0 and mirror_r:
                fr, fz = node(-i, *idx[1:])
                return [-fr, fz]
            near = (0, 1, 2) if i < 0 else (n[axis] - 1, n[axis] - 2, n[axis] - 3)
            a, b, c = (node(*(idx[:axis] + (j,) + idx[axis + 1:])) for j in near)
            return [3 * x - 3 * y + z for x, y, z in zip(a, b, c)]
        v = values
        for i in idx:
            v = v[i]
        return v
    return node

class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.prober = fields.Prober()

    def tearDown(self):
        self.prober.close()
        shutil.rmtree(self.d, ignore_errors=True)

    def model(self, text):
        path = os.path.join(self.d, "t.acc")
        with open(path, "w") as f:
            f.write(text)
        m, _ = compiler.compile_file(path)
        errs = [d.message for d in m.diagnostics if d.severity == "error"]
        return m, path, errs

    def probe(self, text, points):
        m, path, errs = self.model(text)
        self.assertEqual(errs, [])
        d, key = package.write_probe_package(m, path)
        return self.prober.probe(d, key, points)


@unittest.skipUnless(ACCRUN, "accrun not built (./acc build)")
class Maps(Base):
    def test_linear_field_is_exact_with_linear_interpolation(self):
        fn = lambda x, y, z: (0.1 + 0.002 * y, -0.003 * x + 0.001 * z, 1.5 + 0.004 * z)
        write_map3d(os.path.join(self.d, "lin.fld"), fn, (-20, -10, -30), (20, 10, 30), (2, 2, 3))
        rnd = random.Random(1)
        pts = [[rnd.uniform(-20, 20), rnd.uniform(-10, 10), rnd.uniform(-30, 30)] for _ in range(300)]
        for interp in ("linear", "spline", "centripetal"):
            vals = self.probe(f"fieldmap m file=lin.fld interpolation={interp}\n", pts)
            for p, v in zip(pts, vals):
                for a, b in zip(v[:3], fn(*p)):
                    self.assertAlmostEqual(a, b, delta=2e-7 * max(1, abs(b)))
                self.assertEqual(v[3:], [0.0, 0.0, 0.0])

    def test_quadratic_field_is_exact_with_spline_interpolation_up_to_the_border(self):
        fn = lambda x, y, z: (0.001 * x * x, 0.002 * y * z, 1 - 0.0005 * z * z)
        write_map3d(os.path.join(self.d, "q.fld"), fn, (-20, -20, -20), (20, 20, 20), (2, 2, 2))
        rnd = random.Random(2)
        pts = [[rnd.uniform(-20, 20), rnd.uniform(-20, 20), rnd.uniform(-20, 20)] for _ in range(200)]
        pts += [[rnd.uniform(-20, -18), rnd.uniform(18, 20), rnd.choice((-20, 20)) * rnd.uniform(0.9, 1)] for _ in range(100)]   # corner cells
        pts += [[20, 20, 20], [-20, -20, -20], [19.5, 0.3, -19.7]]
        spline = self.probe("fieldmap m file=q.fld\n", pts)                       # the default
        cubic = self.probe("fieldmap m file=q.fld interpolation=cubic\n", pts)    # accepted alias
        linear = self.probe("fieldmap m file=q.fld interpolation=linear\n", pts)
        worst_s = max(abs(a - b) for p, v in zip(pts, spline) for a, b in zip(v[:3], fn(*p)))
        worst_l = max(abs(a - b) for p, v in zip(pts, linear) for a, b in zip(v[:3], fn(*p)))
        self.assertLess(worst_s, 1e-6)
        self.assertEqual(cubic, spline)
        self.assertGreater(worst_l, 1e-4)        # linear interpolation cannot be exact here

    def test_radial_spline_uses_the_axis_symmetry(self):
        # a vacuum field of a coil, to second order: B0(z) = 1 + 1e-3 z^2 on the axis,
        # Bz = B0 - r^2/4 B0'' and Br = -r/2 B0' (Br odd in r, Bz even)
        fn = lambda r, z: (-1e-3 * r * z, 1 + 1e-3 * z * z - 5e-4 * r * r)
        write_radial(os.path.join(self.d, "c.fld"), fn, (0, -30), (20, 30), (2, 2))
        rnd = random.Random(3)
        pts = []
        for _ in range(300):
            r, phi, z = rnd.uniform(0, 2) if len(pts) % 2 else rnd.uniform(0, 20), rnd.uniform(0, 2 * math.pi), rnd.uniform(-30, 30)
            pts.append([r * math.cos(phi), r * math.sin(phi), z])
        pts += [[0.0, 0.0, -30.0], [0.0, 0.0, 30.0], [20.0, 0.0, 30.0]]
        for p, v in zip(pts, self.probe("fieldmap m file=c.fld\n", pts)):
            r = math.hypot(p[0], p[1])
            br, bz = fn(r, p[2])
            expect = (br * p[0] / r, br * p[1] / r) if r > 0 else (0.0, 0.0)
            self.assertAlmostEqual(v[0], expect[0], delta=1e-6)
            self.assertAlmostEqual(v[1], expect[1], delta=1e-6)
            self.assertAlmostEqual(v[2], bz, delta=1e-6)
        # the ghost node at r = -1 comes from the symmetry (B_r odd: -B_r(1)), not from extrapolation:
        # with B_r = c r^3 the first cell is the Catmull-Rom spline through -c, 0, c, 8c
        # (quadratic extrapolation from the nodes 0, 1, 2 would put 5c at r = -1)
        write_radial(os.path.join(self.d, "o.fld"), lambda r, z: (1e-4 * r ** 3, 0.0), (0, -4), (20, 4), (1, 1))
        pts = [[x, 0.0, 0.0] for x in (0.25, 0.5, 0.75)]
        v = self.probe("fieldmap m file=o.fld\n", pts)
        for p, val in zip(pts, v):
            t, c = p[0], 1e-4
            cr = 0.5 * (2 * 0 + (c - (-c)) * t + (2 * (-c) - 5 * 0 + 4 * c - 8 * c) * t * t + (3 * (0 - c) + 8 * c - (-c)) * t ** 3)
            self.assertAlmostEqual(val[0], cr, delta=1e-10)

    def test_centripetal_spline_matches_the_reference_implementation(self):
        # a nonlinear field, zero for x <= -8 (equal neighbouring vectors: zero knot intervals),
        # with different steps per axis; points everywhere, the border cells and corners included
        def fn(x, y, z):
            if x <= -8:
                return (0.0, 0.0, 0.0)
            return (f32(0.3 * math.sin(0.2 * x) * math.cos(0.1 * y) + 0.01 * z),
                    f32(0.2 * math.exp(-(x * x + y * y) / 100) + 0.001 * z * z),
                    f32(1 + 0.005 * x * y - 0.0002 * z ** 3))
        lo, hi, step = (-12, -10, -8), (12, 10, 8), (2, 2.5, 4)
        write_map3d(os.path.join(self.d, "n.fld"), fn, lo, hi, step)
        n = [round((h - l) / st) + 1 for l, h, st in zip(lo, hi, step)]
        values = [[[list(fn(lo[0] + i * step[0], lo[1] + j * step[1], lo[2] + k * step[2])) for k in range(n[2])] for j in range(n[1])] for i in range(n[0])]
        node = ghost_nodes(values, n)
        rnd = random.Random(4)
        pts = [[rnd.uniform(l, h) for l, h in zip(lo, hi)] for _ in range(300)]
        pts += [[rnd.choice((rnd.uniform(-12, -10), rnd.uniform(10, 12))), rnd.choice((rnd.uniform(-10, -7.5), rnd.uniform(7.5, 10))),
                 rnd.choice((rnd.uniform(-8, -4), rnd.uniform(4, 8)))] for _ in range(100)]            # corner cells
        pts += [[12, 10, 8], [-12, -10, -8], [0, 0, 0], [-8, 1, 2], [-7.3, 9.9, -7.9]]
        cen = self.probe("fieldmap m file=n.fld interpolation=centripetal\n", pts)
        spl = self.probe("fieldmap m file=n.fld\n", pts)
        # the runner stores the nodes as floats in Geant4 units (T * 1e-3), i.e. to ~6e-8; the tolerance
        # still separates the algorithm from its variants (e.g. the axes in the order z, y, x: 1.7e-4)
        for p, v in zip(pts, cen):
            ref = centripetal_grid_ref(node, n, lo, step, p)
            for a, b in zip(v[:3], ref):
                self.assertAlmostEqual(a, b, delta=2e-7 * max(1, abs(b)), msg=f"at {p}")
        self.assertGreater(max(abs(a - b) for u, w in zip(cen, spl) for a, b in zip(u[:3], w[:3])), 1e-4)   # not the uniform spline
        self.assertTrue(all(v[0] == 0 and v[1] == 0 and v[2] == 0 for p, v in zip(pts, cen) if p[0] <= -10))  # no 0/0 in the field-free region
        # radial: the r axis first, the node at r = -1 by symmetry
        rf = lambda r, z: (f32(0.02 * r * math.cos(0.3 * z) + 0.001 * r ** 3), f32(1 + 0.1 * math.exp(-r * r / 20) * math.sin(0.25 * z)))
        lo, hi, step = (0, -6), (10, 6), (1, 1.5)
        write_radial(os.path.join(self.d, "rc.fld"), rf, lo, hi, step)
        n = [round((h - l) / st) + 1 for l, h, st in zip(lo, hi, step)]
        node = ghost_nodes([[list(rf(i * step[0], lo[1] + k * step[1])) for k in range(n[1])] for i in range(n[0])], n, mirror_r=True)
        pts = []
        for _ in range(200):
            r, phi = rnd.uniform(0, 1.5) if len(pts) % 2 else rnd.uniform(0, 10), rnd.uniform(0, 2 * math.pi)
            pts.append([r * math.cos(phi), r * math.sin(phi), rnd.uniform(-6, 6)])
        pts += [[10.0, 0.0, 6.0], [0.0, 0.0, -6.0], [0.3, 0.0, 5.9]]
        for p, v in zip(pts, self.probe("fieldmap m file=rc.fld interpolation=centripetal\n", pts)):
            r = math.hypot(p[0], p[1])
            br, bz = centripetal_grid_ref(node, n, lo, step, [r, p[2]])
            expect = (br * p[0] / r, br * p[1] / r, bz) if r > 0 else (0.0, 0.0, bz)
            for a, b in zip(v[:3], expect):
                self.assertAlmostEqual(a, b, delta=2e-7 * max(1, abs(b)), msg=f"at {p}")

    def test_radial_map(self):
        write_radial(os.path.join(self.d, "r.fld"), lambda r, z: (0.01 * r, 2.0 - 0.02 * z), (0, -50), (40, 50), (1, 1))
        pts = [[3.0, 4.0, 10.0], [-12.0, 5.0, -20.0], [0.0, 0.0, 7.0], [30.0, 30.0, 0.0]]   # the last: r > 40, outside
        v = self.probe("fieldmap m file=r.fld\n", pts)
        self.assertAlmostEqual(v[0][0], 0.03, places=7); self.assertAlmostEqual(v[0][1], 0.04, places=7); self.assertAlmostEqual(v[0][2], 1.8, places=6)
        self.assertAlmostEqual(v[1][0], -0.12, places=7); self.assertAlmostEqual(v[1][2], 2.4, places=6)
        self.assertEqual(v[2][:2], [0.0, 0.0])
        self.assertEqual(v[3][:3], [0.0, 0.0, 0.0])

    def test_header_placement_and_acc_placement_compose(self):
        fn = lambda x, y, z: (0.0, 0.0, 1.0 + 0.01 * x)       # a gradient along the map's own x
        write_map3d(os.path.join(self.d, "p.fld"), fn, (-10, -10, -10), (10, 10, 10), (1, 1, 1),
                    header_extra="# Field: tesla # Length: mm Rotation: x 0 y 30 z 0 deg Translation: x 5 y 0 z 0 mm")
        H = geom.Transform(geom.rotation_matrix([("Y", 30)]), (5, 0, 0))
        A = geom.Transform(geom.rotation_matrix([("Z", 90)]), (0, 100, 0))
        G = A @ H
        local = [(3.0, -2.0, 4.0), (-7.5, 1.0, 0.5)]
        pts = [list(G.apply(p)) for p in local]
        v = self.probe("fieldmap m file=p.fld position=0,100,0 rotation=Z(90)\n", pts)
        for p, val in zip(local, v):
            expect = geom.mvec(G.R, fn(*p))
            for a, b in zip(val[:3], expect):
                self.assertAlmostEqual(a, b, places=6)

    def test_length_unit_is_inferred_from_the_grid(self):
        fn = lambda x, y, z: (0.0, 0.5, 0.0)
        write_map3d(os.path.join(self.d, "m.fld"), fn, (0, 0, 0), (10, 10, 10), (5, 5, 5), header_extra="", unit=1000.0)   # data in metres, no Length:
        v = self.probe("fieldmap m file=m.fld\n", [[5.0, 5.0, 5.0], [12.0, 5.0, 5.0]])
        self.assertAlmostEqual(v[0][1], 0.5, places=7)
        self.assertEqual(v[1][:3], [0.0, 0.0, 0.0])

    def test_electric_map_units_time_profile_and_regions(self):
        write_map3d(os.path.join(self.d, "e.fld"), lambda x, y, z: (1.0, 0.0, 0.0), (-5, -5, -5), (5, 5, 5), (5, 5, 5),
                    kind="E", header_extra="# Field: kV/cm # Length: mm")
        with open(os.path.join(self.d, "pulse.txt"), "w") as f:
            f.write("0 100 50\n0 0\n50 1\n100 0\n")
        text = ("fieldmap e file=e.fld scale=2\n"
                "field kick uniform B=0,0.5,0 time=pulse.txt t0=10\n"
                "field box uniform B=0.1,0,0 size=4,4,4 position=0,0,100\n")
        v = self.probe(text, [[0, 0, 0, 0], [0, 0, 0, 35], [0, 0, 0, 60], [0, 0, 0, 200], [0, 0, 101, 0], [0, 0, 103, 0]])
        self.assertAlmostEqual(v[0][3], 0.2, places=7)                    # 1 kV/cm x 2 = 0.2 kV/mm
        self.assertEqual(v[0][:3], [0.0, 0.0, 0.0])                      # the pulse starts at t0 = 10 ns
        self.assertAlmostEqual(v[1][1], 0.25, places=7)                  # t - t0 = 25 ns: I = 0.5
        self.assertAlmostEqual(v[2][1], 0.5, places=7)                   # 50 ns: I = 1
        self.assertEqual(v[3][1], 0.0)                                    # after the profile: no field
        self.assertAlmostEqual(v[4][0], 0.1, places=7)                   # inside the box
        self.assertEqual(v[5][0], 0.0)                                    # outside

    def test_malformed_maps_are_rejected(self):
        p = os.path.join(self.d, "bad.fld")
        write_map3d(p, lambda x, y, z: (0, 0, 1), (0, 0, 0), (4, 4, 4), (2, 2, 2))
        with open(p) as fh:
            lines = fh.read().splitlines()
        lines[7] = lines[7].replace("2.0 ", "3.0 ", 1) if "2.0 " in lines[7] else "9 9 9 0 0 1"
        with open(p, "w") as fh:
            fh.write("\n".join(lines) + "\n")
        m, path, errs = self.model("fieldmap m file=bad.fld\n")
        d, key = package.write_probe_package(m, path)
        with self.assertRaises(RuntimeError) as cm:
            self.prober.probe(d, key, [[0, 0, 0]])
        self.assertIn("bad.fld:8:", str(cm.exception))        # the line edited above (lines[7])
        m, path, errs = self.model("fieldmap m file=missing.fld\n")
        self.assertTrue(any("not found" in e for e in errs))


def read_csv_ntuple(out_dir, name):
    path = os.path.join(out_dir, f"DetectorOutput_nt_{name}.csv")
    cols, rows = [], []
    with open(path) as f:
        for line in f:
            if line.startswith("#column"):
                cols.append(line.split(None, 2)[2].strip())
            elif not line.startswith("#") and line.strip():
                rows.append(dict(zip(cols, next(csv.reader([line])))))
    return rows


@unittest.skipUnless(ACCRUN, "accrun not built (./acc build)")
class Motion(Base):
    P, B = 28.0, 1.0
    M = 105.6583755
    A_MU = 0.0011659208

    def run_acc(self, extra, events=1):
        text = ("world material=G4_Galactic size=600,600,100\n"
                f"field b uniform B=0,0,{self.B}\n"
                "virtualdetector gate box size=0.01,40,40 position=30,0,0\n"
                f"beam particle=mu+ momentum={self.P} position=-1,0,0 direction=1,0,0 polarization=1,0,0\n"
                "physics FTFP_BERT\n"
                f"run events={events} threads=1 seed=7 tracks=1\n"
                "output format=csv\n"
                "tracking deltaOneStep=1e-5 deltaChord=0.001 epsMax=1e-9 epsMin=1e-12\n" + extra)
        m, path, errs = self.model(text)
        self.assertEqual(errs, [])
        pkg, out = package.write_package(m, path, text)
        lines = []
        self.assertEqual(runner.run(runner.command(pkg), on_line=lines.append), 0, "\n".join(lines[-15:]))
        return out

    def test_gyroradius(self):
        out = self.run_acc("")
        tr = next(t for t in runner.read_tracks(out) if t["track"] == 1)
        import array, base64
        xyz = array.array("f", base64.b64decode(tr["xyz"]))
        pts = [(xyz[i], xyz[i + 1]) for i in range(0, len(xyz), 3)][:400]
        # algebraic circle fit (Kasa): x^2 + y^2 + D x + E y + F = 0
        n = len(pts)
        sx = sum(x for x, _ in pts); sy = sum(y for _, y in pts)
        sxx = sum(x * x for x, _ in pts); syy = sum(y * y for _, y in pts); sxy = sum(x * y for x, y in pts)
        sz = [x * x + y * y for x, y in pts]
        b1 = -sum(z * x for z, (x, _) in zip(sz, pts)); b2 = -sum(z * y for z, (_, y) in zip(sz, pts)); b3 = -sum(sz)
        A = [[sxx, sxy, sx], [sxy, syy, sy], [sx, sy, n]]
        det = lambda M: M[0][0] * (M[1][1] * M[2][2] - M[1][2] * M[2][1]) - M[0][1] * (M[1][0] * M[2][2] - M[1][2] * M[2][0]) + M[0][2] * (M[1][0] * M[2][1] - M[1][1] * M[2][0])
        D0 = det(A)
        sol = []
        for c in range(3):
            Mc = [row[:] for row in A]
            for r_, b in zip(range(3), (b1, b2, b3)):
                Mc[r_][c] = b
            sol.append(det(Mc) / D0)
        D, E, F = sol
        R = math.sqrt(D * D / 4 + E * E / 4 - F)
        expect = self.P / (0.299792458 * self.B)
        self.assertAlmostEqual(R / expect, 1.0, delta=1e-5, msg=f"R {R} vs {expect}")

    def test_g_minus_2_precession(self):
        out = self.run_acc("spin decay=0\n")
        hits = [h for h in read_csv_ntuple(out, "VirtualOutput") if h["ParticleID"] == "-13" and h["TrackID"] == "1"]
        self.assertGreater(len(hits), 10)
        def angle(h):        # signed angle from the momentum to the spin, in the bending plane
            px, py, sx, sy = (float(h[k]) for k in ("mom_x,MeV/c", "mom_y,MeV/c", "s_x", "s_y"))
            return math.atan2(px * sy - py * sx, px * sx + py * sy)
        a = [angle(hits[0])]
        for h in hits[1:]:   # unwrapped: a muon that lives long precesses by more than pi
            d = angle(h) - a[-1]
            a.append(a[-1] + d - 2 * math.pi * round(d / (2 * math.pi)))
        gamma = math.hypot(self.P, self.M) / self.M
        per_turn = (a[-1] - a[0]) / (len(a) - 1)
        self.assertAlmostEqual(abs(per_turn) / (2 * math.pi * self.A_MU * gamma), 1.0, delta=1e-4,
                               msg=f"{per_turn} rad per turn, expected {2 * math.pi * self.A_MU * gamma}")

    def test_edm_tilts_the_spin_out_of_the_plane(self):
        eta = 1e-3
        out = self.run_acc(f"spin eta={eta} decay=0\n")
        hits = [h for h in read_csv_ntuple(out, "VirtualOutput") if h["ParticleID"] == "-13" and h["TrackID"] == "1"]
        gamma = math.hypot(self.P, self.M) / self.M
        beta = self.P / math.hypot(self.P, self.M)
        delta = math.atan(eta * beta / (2 * self.A_MU))
        phi_turn = 2 * math.pi * self.A_MU * gamma / math.cos(delta)
        # the muon starts at x = -1 on a circle of radius R around (-1, -R); the gate at x = 30 is
        # reached after the fraction f of a turn, so crossing n happens after n + f turns
        R = self.P / (0.299792458 * self.B)
        f = math.asin(31 / R) / (2 * math.pi)
        self.assertGreater(len(hits), 100)
        for n, h in enumerate(hits):
            expect = math.sin(delta) * math.sin((n + f) * phi_turn)       # spin about the tilted axis
            # against the amplitude sin(delta), not |expect|: that passes through 0 twice per precession period
            self.assertLess(abs(abs(float(h["s_z"])) - abs(expect)), 1e-4 * math.sin(delta), msg=f"crossing {n}")
        self.assertAlmostEqual(max(abs(float(h["s_z"])) for h in hits) / math.sin(delta), 1.0, delta=1e-3)   # tan(delta) = eta beta / 2a


if __name__ == "__main__":
    unittest.main()
