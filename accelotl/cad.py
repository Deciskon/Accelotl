"""CAD import: STEP, IGES and BREP (through OpenCASCADE, the `OCP` bindings) and STL (pure Python; 3MF, OBJ and
PLY are in meshio.py).

Precision policy: a tessellation is never trusted blindly. For every solid the mesh
is refined until the deviation OCCT reports is within the requested tolerance, and
the result carries the achieved deviation, the exact B-rep volume, the mesh volume
and whether the mesh is watertight. `mode=exact` replaces a solid by a Geant4
primitive only when the B-rep is recognised as one AND the primitive reproduces the
B-rep volume and bounding box.
"""
import array
import hashlib
import math
import os
import struct

from .geom import I3, Transform

_OCP = None


def ocp_available():
    global _OCP
    if _OCP is None:
        try:
            import OCP  # noqa: F401
            _OCP = True
        except ImportError:
            _OCP = False
    return _OCP


def file_digest(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def shape_digest(shape):
    """A hash of a solid's exact B-rep in its own frame (OCCT's binary format, no mesh): identical digests mean
    identical geometry. Take it before meshing: meshing changes the stored shape (same size, other bytes)."""
    import tempfile
    from OCP.BinTools import BinTools, BinTools_FormatVersion
    fd, p = tempfile.mkstemp(suffix=".bin")
    os.close(fd)
    try:
        BinTools.Write_s(shape, p, False, False, BinTools_FormatVersion.BinTools_FormatVersion_CURRENT)
        return file_digest(p)
    finally:
        os.remove(p)


# --------------------------------------------------------------------------- meshes

class Mesh:
    """Triangles in a part's local frame: flat float64 vertices, flat uint32 faces."""
    __slots__ = ("vertices", "faces")

    def __init__(self, vertices, faces):
        self.vertices = vertices if isinstance(vertices, array.array) else array.array("d", vertices)
        self.faces = faces if isinstance(faces, array.array) else array.array("I", faces)

    @property
    def ntri(self):
        return len(self.faces) // 3

    def volume(self):
        v, f, s = self.vertices, self.faces, 0.0
        for i in range(0, len(f), 3):
            a, b, c = 3 * f[i], 3 * f[i + 1], 3 * f[i + 2]
            ax, ay, az, bx, by, bz, cx, cy, cz = v[a], v[a + 1], v[a + 2], v[b], v[b + 1], v[b + 2], v[c], v[c + 1], v[c + 2]
            s += ax * (by * cz - bz * cy) - ay * (bx * cz - bz * cx) + az * (bx * cy - by * cx)
        return s / 6.0

    def watertight(self):
        """Every directed edge has exactly one opposite partner (closed, consistently oriented)."""
        f, count = self.faces, {}
        for i in range(0, len(f), 3):
            for a, b in ((f[i], f[i + 1]), (f[i + 1], f[i + 2]), (f[i + 2], f[i])):
                count[(a, b)] = count.get((a, b), 0) + 1
        return all(n == 1 and count.get((b, a)) == 1 for (a, b), n in count.items())

    def bounds(self):
        v = self.vertices
        xs, ys, zs = v[0::3], v[1::3], v[2::3]
        return [min(xs), min(ys), min(zs), max(xs), max(ys), max(zs)]


def weld(points, tris):
    """Merge identical vertices. points: list of (x,y,z); tris: list of index triples."""
    index, verts, remap = {}, array.array("d"), []
    for p in points:
        k = (round(p[0], 9), round(p[1], 9), round(p[2], 9))
        j = index.get(k)
        if j is None:
            j = index[k] = len(verts) // 3
            verts.extend(p)
        remap.append(j)
    faces = array.array("I")
    for a, b, c in tris:
        a, b, c = remap[a], remap[b], remap[c]
        if a != b and b != c and a != c:
            faces.extend((a, b, c))
    return Mesh(verts, faces)


# --------------------------------------------------------------------------- STL

def read_stl(path, scale=1.0):
    with open(path, "rb") as f:
        data = f.read()
    points, tris = [], []
    if len(data) >= 84:
        n = struct.unpack_from("<I", data, 80)[0]
        binary = len(data) == 84 + 50 * n
    else:
        binary = False
    if binary:
        for i in range(n):
            vals = struct.unpack_from("<12f", data, 84 + 50 * i)
            base = len(points)
            for k in range(3):
                points.append((vals[3 + 3 * k] * scale, vals[4 + 3 * k] * scale, vals[5 + 3 * k] * scale))
            tris.append((base, base + 1, base + 2))
    else:
        cur = []
        for line in data.decode("ascii", errors="replace").splitlines():
            w = line.split()
            if len(w) == 4 and w[0] == "vertex":
                cur.append(tuple(float(x) * scale for x in w[1:]))
            elif w[:1] == ["endfacet"]:
                if len(cur) == 3:
                    base = len(points); points.extend(cur); tris.append((base, base + 1, base + 2))
                cur = []
        if not tris:
            raise ValueError(f"{path}: neither a binary nor an ASCII STL")
    return weld(points, tris)


def write_stl(path, meshes_world, name="accelotl"):
    """meshes_world: list of (Mesh, Transform). Binary STL, mm."""
    tris = []
    for mesh, T in meshes_world:
        v, f = mesh.vertices, mesh.faces
        P = [T.apply((v[3 * i], v[3 * i + 1], v[3 * i + 2])) for i in range(len(v) // 3)]
        for i in range(0, len(f), 3):
            tris.append((P[f[i]], P[f[i + 1]], P[f[i + 2]]))
    with open(path, "wb") as out:
        out.write(name.encode()[:80].ljust(80, b" "))
        out.write(struct.pack("<I", len(tris)))
        for a, b, c in tris:
            u = [b[i] - a[i] for i in range(3)]; w = [c[i] - a[i] for i in range(3)]
            n = (u[1] * w[2] - u[2] * w[1], u[2] * w[0] - u[0] * w[2], u[0] * w[1] - u[1] * w[0])
            L = math.sqrt(sum(x * x for x in n)) or 1.0
            out.write(struct.pack("<12fH", n[0] / L, n[1] / L, n[2] / L, *a, *b, *c, 0))
    return len(tris)


# --------------------------------------------------------------------------- STEP

class CadSolid:
    """One solid of a STEP file, placed in the file's (assembly) frame."""

    def __init__(self, path, name, shape, transform, color, shape_key):
        self.path = path              # list of sanitized instance names
        self.name = name              # product name of the leaf
        self.shape = shape            # TopoDS_Shape without location
        self.transform = transform    # file frame <- shape frame
        self.color = color            # (r, g, b) or None
        self.shape_key = shape_key    # identical keys = identical geometry (instances)


def _sanitize(name):
    import re
    s = re.sub(r"\s*<(\d+)>\s*$", r"_\1", name.strip())   # occurrence suffix "<1>" some CAD tools append
    s = re.sub(r"[^A-Za-z0-9_.:+-]+", "_", s).strip("_")
    return s or "part"


def _trsf_to_transform(trsf):
    R = tuple(trsf.Value(i, j) for i in (1, 2, 3) for j in (1, 2, 3))
    t = tuple(trsf.Value(i, 4) for i in (1, 2, 3))
    s = trsf.ScaleFactor()
    if abs(s - 1.0) > 1e-9:
        R = tuple(x / s for x in R)   # never expected for STEP placements; reported by the caller
    return Transform(R, t)


SEW_TOL = 1e-3      # mm: IGES surfaces (and BREP faces) joined into solids within this gap; reported


def read_step(path):
    """-> (solids, warnings). Lengths in mm whatever the file's unit."""
    return _read_xcaf(path, "step")


def read_iges(path):
    """IGES, with names and colours (XCAF), lengths in mm whatever the file's unit. IGES files often carry surfaces
    rather than solids: faces that belong to no solid are sewn into closed solids (SEW_TOL; reported)."""
    return _read_xcaf(path, "iges")


def _sew_solids(shape, tol=SEW_TOL):
    """faces -> the closed solids they form (sewn within tol) -> (solids, number of open shells left over)"""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Sewing, BRepBuilderAPI_MakeSolid
    from OCP.BRepLib import BRepLib
    from OCP.BRep import BRep_Tool
    from OCP.ShapeFix import ShapeFix_Solid
    from OCP.TopAbs import TopAbs_SHELL
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    sew = BRepBuilderAPI_Sewing(tol)
    sew.Add(shape)
    sew.Perform()
    sewn = sew.SewedShape()
    solids, open_ = [], 0
    exp = TopExp_Explorer(sewn, TopAbs_SHELL)
    while exp.More():
        shell = TopoDS.Shell(exp.Current())
        exp.Next()
        if not BRep_Tool.IsClosed_s(shell):
            open_ += 1
            continue
        sol = BRepBuilderAPI_MakeSolid(shell).Solid()
        fix = ShapeFix_Solid(sol)
        fix.Perform()
        sol = TopoDS.Solid(fix.Solid())
        BRepLib.OrientClosedSolid_s(sol)
        solids.append(sol)
    return solids, open_


def read_brep(path):
    """OpenCASCADE's own .brep (FreeCAD, CadQuery, Build123d write it): one shape, no names; each solid is a part
    (solid1, solid2, ...). Lengths as stored (millimetres by convention)."""
    from OCP.BRepTools import BRepTools
    from OCP.BRep import BRep_Builder
    from OCP.TopoDS import TopoDS_Shape, TopoDS_Compound
    from OCP.TopAbs import TopAbs_SOLID, TopAbs_FACE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopLoc import TopLoc_Location
    shape = TopoDS_Shape()
    if not BRepTools.Read_s(shape, str(path), BRep_Builder()) or shape.IsNull():
        raise ValueError(f"{path}: OpenCASCADE could not read the BREP file")
    found, warns = [], []
    exp = TopExp_Explorer(shape, TopAbs_SOLID)
    while exp.More():
        found.append(exp.Current())
        exp.Next()
    # faces outside every solid
    loose = TopoDS_Compound()
    b = BRep_Builder()
    b.MakeCompound(loose)
    nloose = 0
    exp = TopExp_Explorer(shape, TopAbs_FACE, TopAbs_SOLID)
    while exp.More():
        b.Add(loose, exp.Current())
        nloose += 1
        exp.Next()
    if nloose:
        sewn, open_ = _sew_solids(loose)
        found += sewn
        warns.append(f"{nloose} faces outside any solid: sewn into {len(sewn)} closed solid(s) (gaps up to {SEW_TOL} mm closed)"
                     + (f"; {open_} open shell(s) skipped (Geant4 needs closed solids)" if open_ else ""))
    if not found:
        raise ValueError(f"{path}: no solids in the BREP file")
    out = []
    for k, sol in enumerate(found):
        out.append(CadSolid([f"solid{k + 1}"], f"solid{k + 1}", sol.Located(TopLoc_Location()),
                            _trsf_to_transform(sol.Location().Transformation()), None, f"brep#{k}"))
    return out, warns


def _read_xcaf(path, kind):
    """STEP or IGES through OCCT's XCAF document: the assembly tree with names, colours and placements"""
    from OCP.STEPCAFControl import STEPCAFControl_Reader
    from OCP.TDocStd import TDocStd_Document
    from OCP.TCollection import TCollection_ExtendedString
    from OCP.XCAFDoc import XCAFDoc_DocumentTool, XCAFDoc_ShapeTool, XCAFDoc_ColorType
    from OCP.TDF import TDF_Label, TDF_Tool
    from OCP.OCP.collections import Sequence_TDF_Label
    from OCP.TDataStd import TDataStd_Name
    from OCP.IFSelect import IFSelect_RetDone
    from OCP.Quantity import Quantity_Color
    from OCP.TopAbs import TopAbs_SOLID, TopAbs_SHELL, TopAbs_FACE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopLoc import TopLoc_Location
    from OCP.TCollection import TCollection_AsciiString

    doc = TDocStd_Document(TCollection_ExtendedString("accelotl"))
    if kind == "iges":
        from OCP.IGESCAFControl import IGESCAFControl_Reader
        reader = IGESCAFControl_Reader()
    else:
        reader = STEPCAFControl_Reader()
    reader.SetNameMode(True)
    reader.SetColorMode(True)
    with _quiet_stdout():
        if reader.ReadFile(str(path)) != IFSelect_RetDone:
            raise ValueError(f"{path}: OpenCASCADE could not read the {kind.upper()} file")
        if not reader.Transfer(doc):
            raise ValueError(f"{path}: OpenCASCADE could not transfer the {kind.upper()} file")
    from OCP.TopoDS import TopoDS_Compound
    from OCP.BRep import BRep_Builder
    loose, lb, nloose = TopoDS_Compound(), BRep_Builder(), [0]
    lb.MakeCompound(loose)
    tool = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())
    colors = XCAFDoc_DocumentTool.ColorTool_s(doc.Main())
    warnings, solids = [], []

    def name_of(label):
        attr = TDataStd_Name()
        return attr.Get().ToExtString() if label.FindAttribute(TDataStd_Name.GetID_s(), attr) else ""

    def color_of(shape):
        c = Quantity_Color()
        for t in (XCAFDoc_ColorType.XCAFDoc_ColorSurf, XCAFDoc_ColorType.XCAFDoc_ColorGen):
            if colors.GetColor(shape, t, c):
                return (c.Red(), c.Green(), c.Blue())
        return None

    def entry(label):
        s = TCollection_AsciiString()
        TDF_Tool.Entry_s(label, s)
        return s.ToCString()

    def unique(names, n):
        if n not in names:
            names.add(n); return n
        k = 2
        while f"{n}~{k}" in names:
            k += 1
        names.add(f"{n}~{k}"); return f"{n}~{k}"

    def walk(label, path, T, inherited_color, siblings):
        if XCAFDoc_ShapeTool.IsReference_s(label):
            ref = TDF_Label()
            XCAFDoc_ShapeTool.GetReferredShape_s(label, ref)
            loc = XCAFDoc_ShapeTool.GetLocation_s(label)
            inst = unique(siblings, _sanitize(name_of(label) or name_of(ref)))
            c = color_of(XCAFDoc_ShapeTool.GetShape_s(label)) or inherited_color
            walk(ref, path + [inst], T @ _trsf_to_transform(loc.Transformation()), c, None)
            return
        shape = XCAFDoc_ShapeTool.GetShape_s(label)
        color = color_of(shape) or inherited_color
        if XCAFDoc_ShapeTool.IsAssembly_s(label):
            comps = Sequence_TDF_Label()
            XCAFDoc_ShapeTool.GetComponents_s(label, comps, False)
            names = set()
            for i in range(1, comps.Length() + 1):
                walk(comps.Value(i), path, T, color, names)
            return
        own = _trsf_to_transform(shape.Location().Transformation())
        base = shape.Located(TopLoc_Location())
        exp = TopExp_Explorer(base, TopAbs_SOLID)
        found, names = [], set()
        while exp.More():
            found.append(exp.Current()); exp.Next()
        leafname = name_of(label)
        if not found:
            if kind == "iges" and TopExp_Explorer(base, TopAbs_FACE).More():
                if not T.is_identity():
                    warnings.append(f"'{'/'.join(path) or leafname}': surfaces inside an assembly are sewn in their own frame")
                fe = TopExp_Explorer(shape, TopAbs_FACE)
                while fe.More():                     # surfaces: sewn together with all others at the end
                    lb.Add(loose, fe.Current())
                    nloose[0] += 1
                    fe.Next()
                return
            what = "shells" if TopExp_Explorer(base, TopAbs_SHELL).More() else "faces" if TopExp_Explorer(base, TopAbs_FACE).More() else "nothing"
            warnings.append(f"'{'/'.join(path) or leafname}' has no closed solid ({what}); skipped — Geant4 needs closed solids")
            return
        key = entry(label)
        for k, sol in enumerate(found):
            p = list(path) if path else [_sanitize(leafname)]
            if len(found) > 1:
                p.append(unique(names, f"solid{k + 1}"))
            sub_own = _trsf_to_transform(sol.Location().Transformation())
            solids.append(CadSolid(p, leafname, sol.Located(TopLoc_Location()), T @ own @ sub_own,
                                   color, f"{key}#{k}"))

    free = Sequence_TDF_Label()
    tool.GetFreeShapes(free)
    top = set()
    for i in range(1, free.Length() + 1):
        lab = free.Value(i)
        if XCAFDoc_ShapeTool.IsAssembly_s(lab) and free.Length() == 1:
            # a single root assembly: its components are the top level (no extra path level)
            walk(lab, [], Transform(), None, top)
        else:
            walk(lab, [unique(top, _sanitize(name_of(lab)))], Transform(), None, None)
    if nloose[0]:
        sewn, open_ = _sew_solids(loose)
        for k, sol in enumerate(sewn):
            solids.append(CadSolid([unique(top, f"sewn{k + 1}")], f"sewn{k + 1}", sol.Located(TopLoc_Location()),
                                   _trsf_to_transform(sol.Location().Transformation()), None, f"sewn#{k}"))
        warnings.append(f"{nloose[0]} surfaces without a solid: sewn into {len(sewn)} closed solid(s) (gaps up to {SEW_TOL} mm closed)"
                        + (f"; {open_} open shell(s) skipped (Geant4 needs closed solids)" if open_ else ""))
    return solids, warnings


def brep_volume(shape):
    from OCP.GProp import GProp_GProps
    from OCP.BRepGProp import BRepGProp
    p = GProp_GProps()
    # OCCT's default (Gauss) integration is EXACT for analytic and extruded surfaces, which primitive recognition
    # relies on (1e-9); its adaptive mode is off by ~4e-9 there. Only free-form surfaces (B-spline, Bezier, offset,
    # e.g. a scaled sphere, where the default is ~1e-3 off) are integrated adaptively, to 1e-9.
    if _free_form(shape):
        BRepGProp.VolumeProperties_s(shape, p, 1e-9)
    else:
        BRepGProp.VolumeProperties_s(shape, p)
    return p.Mass()


def _free_form(shape):
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_BezierSurface, GeomAbs_BSplineSurface, GeomAbs_OffsetSurface, GeomAbs_OtherSurface
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    free = (GeomAbs_BezierSurface, GeomAbs_BSplineSurface, GeomAbs_OffsetSurface, GeomAbs_OtherSurface)
    e = TopExp_Explorer(shape, TopAbs_FACE)
    while e.More():
        if BRepAdaptor_Surface(TopoDS.Face(e.Current())).GetType() in free:
            return True
        e.Next()
    return False


def brep_tolerance(shape):
    """The largest vertex/edge tolerance stored in the B-rep (mm): how far the file's own
    edges may lie from its surfaces. STEP exports from CAD tools can carry 0.01 mm or more;
    meshing more finely than this does not make the geometry more accurate."""
    from OCP.ShapeAnalysis import ShapeAnalysis_ShapeTolerance
    from OCP.TopAbs import TopAbs_VERTEX, TopAbs_EDGE
    a = ShapeAnalysis_ShapeTolerance()
    return max(a.Tolerance(shape, 1, TopAbs_VERTEX), a.Tolerance(shape, 1, TopAbs_EDGE))


def brep_bounds(shape, T=None):
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    b = Bnd_Box()
    BRepBndLib.AddOptimal_s(shape, b, False, False)
    lo, hi = b.CornerMin(), b.CornerMax()
    return [lo.X(), lo.Y(), lo.Z(), hi.X(), hi.Y(), hi.Z()]


def _split_faces(shape, max_deg):
    """Split periodic/wide faces into pieces spanning at most max_deg, or None.

    OCCT's mesher caps the subdivision of some surfaces (seen on a full torus: stuck at
    0.047 mm for a 0.01 mm request); meshing the pieces separately removes the cap.
    The split can also produce an INVALID B-rep (seen: 9 faces then fail to mesh,
    -3.8 % volume), so the result is only returned when OCCT's checker accepts it.
    """
    from OCP.ShapeUpgrade import ShapeUpgrade_ShapeDivideAngle
    from OCP.BRepCheck import BRepCheck_Analyzer
    d = ShapeUpgrade_ShapeDivideAngle(math.radians(max_deg), shape)
    if not d.Perform():
        return None
    res = d.Result()
    return res if BRepCheck_Analyzer(res).IsValid() else None


def _mesh_once(shape, lin, ang_deg):
    """Mesh, extract and MEASURE: -> (points, tris, measured_dev, worst_type, occt_dev, missing)."""
    from OCP.BRepMesh import BRepMesh_IncrementalMesh
    from OCP.BRepTools import BRepTools
    from OCP.BRep import BRep_Tool
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_SurfaceType as ST
    from OCP.GeomAPI import GeomAPI_ProjectPointOnSurf
    from OCP.gp import gp_Pnt
    from OCP.TopAbs import TopAbs_FACE, TopAbs_REVERSED
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopLoc import TopLoc_Location
    from OCP.TopoDS import TopoDS

    BRepTools.Clean_s(shape)
    BRepMesh_IncrementalMesh(shape, lin, False, math.radians(ang_deg), True)
    points, tris, occt_dev, true_dev, missing, worst_type = [], [], 0.0, 0.0, 0, None
    samples = ((1 / 3, 1 / 3, 1 / 3), (0.5, 0.5, 0.0), (0.0, 0.5, 0.5), (0.5, 0.0, 0.5))
    exp = TopExp_Explorer(shape, TopAbs_FACE)
    while exp.More():
        face = TopoDS.Face(exp.Current())
        loc = TopLoc_Location()
        tr = BRep_Tool.Triangulation_s(face, loc)
        if tr is None:
            missing += 1
            exp.Next(); continue
        occt_dev = max(occt_dev, tr.Deflection())
        nodes = [tr.Node(k) for k in range(1, tr.NbNodes() + 1)]     # face-local coordinates
        Tr = loc.Transformation()
        base = len(points)
        for p in nodes:
            q = p.Transformed(Tr)
            points.append((q.X(), q.Y(), q.Z()))
        rev = face.Orientation() == TopAbs_REVERSED
        ftris = [tr.Triangle(k).Get() for k in range(1, tr.NbTriangles() + 1)]
        for a, b, c in ftris:
            tris.append((base + a - 1, base + c - 1, base + b - 1) if rev else (base + a - 1, base + b - 1, base + c - 1))
        stype = BRepAdaptor_Surface(face).GetType()
        if stype != ST.GeomAbs_Plane:    # planar facets of a planar face are exact
            surf = BRep_Tool.Surface_s(face, TopLoc_Location())              # same local frame as the nodes
            proj = None
            for a, b, c in ftris:
                A, B, C = nodes[a - 1], nodes[b - 1], nodes[c - 1]
                for (u, v, w) in samples:
                    q = gp_Pnt(u * A.X() + v * B.X() + w * C.X(), u * A.Y() + v * B.Y() + w * C.Y(), u * A.Z() + v * B.Z() + w * C.Z())
                    if proj is None:
                        proj = GeomAPI_ProjectPointOnSurf(q, surf)
                    else:
                        proj.Perform(q)
                    if proj.NbPoints():
                        d = proj.LowerDistance()
                        if d > true_dev:
                            true_dev, worst_type = d, str(stype).split("_")[-1]
        exp.Next()
    return points, tris, true_dev, worst_type, occt_dev, missing


def tessellate(shape, tol, angtol_deg=20.0, max_refine=2, tri_budget=600_000):
    """-> (Mesh, report).

    The deviation is MEASURED, not taken from the mesher (whose own figure was found
    to be both too pessimistic and too optimistic): on every curved face the centroid
    and the edge midpoints of every triangle are projected onto the exact surface.

    1. mesh the solid with (tol, angtol);
    2. while the measured deviation > tol: halve both (angle down to 2 deg), at most
       `max_refine` times and while the mesh stays under `tri_budget` triangles;
    3. still > tol: mesh a copy with faces split into <= 20 deg pieces, used only if
       the split B-rep is valid, the mesh is watertight and the deviation is smaller.
    The report says whether the tolerance was met; nothing is silently accepted.
    """
    best, lin, ang, it, first = None, tol, angtol_deg, 0, None
    for it in range(max_refine + 1):
        res = _mesh_once(shape, lin, ang)
        if first is None:
            first = res
        if best is not None and res[5] <= best[5] and res[2] > 0.75 * best[2]:
            break      # refining no longer helps (OCCT caps some surfaces, e.g. tori): keep the coarser mesh
        if best is None or res[2] < best[2] or res[5] < best[5]:
            best = res
        if best[2] <= tol * (1 + 1e-9) or len(res[1]) > tri_budget:
            break
        lin, ang = lin / 2, max(2.0, ang / 2)
    method = "direct"
    if best[2] > tol * (1 + 1e-9):
        split = _split_faces(shape, 20.0)
        if split is not None:
            res = _mesh_once(split, tol, angtol_deg)
            if res[5] == 0 and res[2] < best[2] and weld(res[0], res[1]).watertight():
                best, method = res, "split faces"
    points, tris, dev, worst, occt_dev, missing = best
    mesh = weld(points, tris)
    report = {"tol": tol, "deviation": dev, "tol_met": dev <= tol * (1 + 1e-9), "worst_surface": worst,
              "occt_reported": occt_dev, "refinements": it, "method": method,
              "faces_missing": missing, "ntri": mesh.ntri, "watertight": mesh.watertight()}
    # a lighter mesh for the GUI when refinement multiplied the triangles (simulation and
    # every reported number use `mesh`; the display mesh is the first, unrefined pass)
    display = None
    if first is not best and len(first[1]) * 3 < len(tris):
        display = weld(first[0], first[1])
        report["display_ntri"], report["display_deviation"] = display.ntri, first[2]
    return mesh, report, display


def recognize(shape, rel=1e-9):
    """An exact Geant4 primitive equivalent to the solid, or None.

    -> {"kind": "box"|"tubs", params..., "frame": Transform(shape <- primitive frame)}
    The primitive must reproduce the B-rep volume (relative `rel`) and its bounds.
    """
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_SurfaceType as ST
    from OCP.TopAbs import TopAbs_FACE, TopAbs_VERTEX
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    from OCP.BRep import BRep_Tool

    faces = []
    exp = TopExp_Explorer(shape, TopAbs_FACE)
    while exp.More():
        faces.append(BRepAdaptor_Surface(TopoDS.Face(exp.Current())))
        exp.Next()
    types = {f.GetType() for f in faces}
    V = brep_volume(shape)
    if V <= 0:
        return None
    verts = []
    exp = TopExp_Explorer(shape, TopAbs_VERTEX)
    while exp.More():
        p = BRep_Tool.Pnt_s(TopoDS.Vertex(exp.Current())); verts.append((p.X(), p.Y(), p.Z())); exp.Next()

    def dot(a, b): return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]
    def cross(a, b): return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])
    def unit(a):
        L = math.sqrt(dot(a, a)); return (a[0] / L, a[1] / L, a[2] / L)

    if types == {ST.GeomAbs_Plane} and len(faces) == 6:
        normals = []
        for f in faces:
            d = f.Plane().Axis().Direction(); n = (d.X(), d.Y(), d.Z())
            if not any(abs(abs(dot(n, m)) - 1) < 1e-12 for m in normals):
                normals.append(n)
        if len(normals) != 3 or any(abs(dot(normals[i], normals[j])) > 1e-12 for i in range(3) for j in range(i + 1, 3)):
            return None
        x, y = unit(normals[0]), unit(normals[1]); z = cross(x, y)
        lo = [min(dot(v, a) for v in verts) for a in (x, y, z)]
        hi = [max(dot(v, a) for v in verts) for a in (x, y, z)]
        size = [h - l for l, h in zip(lo, hi)]
        if abs(size[0] * size[1] * size[2] - V) > rel * V:
            return None
        c = [(l + h) / 2 for l, h in zip(lo, hi)]
        centre = tuple(c[0] * x[i] + c[1] * y[i] + c[2] * z[i] for i in range(3))
        R = (x[0], y[0], z[0], x[1], y[1], z[1], x[2], y[2], z[2])
        return {"kind": "box", "size": size, "frame": Transform(R, centre), "volume": V}

    if types <= {ST.GeomAbs_Plane, ST.GeomAbs_Cylinder} and ST.GeomAbs_Cylinder in types:
        axis, radii, heights = None, set(), set()
        for f in faces:
            if f.GetType() == ST.GeomAbs_Cylinder:
                cyl = f.Cylinder(); a = cyl.Axis(); d = a.Direction(); o = a.Location()
                d, o = (d.X(), d.Y(), d.Z()), (o.X(), o.Y(), o.Z())
                if axis is None:
                    axis = (o, d)
                else:
                    if abs(abs(dot(axis[1], d)) - 1) > 1e-12:
                        return None
                    w = [o[i] - axis[0][i] for i in range(3)]
                    off = cross(w, axis[1])
                    if math.sqrt(dot(off, off)) > 1e-9:
                        return None
                radii.add(round(cyl.Radius(), 12))
        o, d = axis
        for f in faces:
            if f.GetType() == ST.GeomAbs_Plane:
                pl = f.Plane(); n = pl.Axis().Direction(); n = (n.X(), n.Y(), n.Z())
                if abs(abs(dot(n, d)) - 1) > 1e-12:
                    return None
                q = pl.Location(); heights.add(round(dot((q.X() - o[0], q.Y() - o[1], q.Z() - o[2]), d), 9))
        if len(heights) != 2 or not 1 <= len(radii) <= 2:
            return None
        h0, h1 = sorted(heights); rOut = max(radii); rIn = min(radii) if len(radii) == 2 else 0.0
        L = h1 - h0
        if abs(math.pi * (rOut ** 2 - rIn ** 2) * L - V) > rel * V:
            return None
        z = unit(d)
        helper = (1.0, 0.0, 0.0) if abs(z[0]) < 0.9 else (0.0, 1.0, 0.0)
        x = unit(cross(helper, z)); y = cross(z, x)
        mid = (h0 + h1) / 2
        centre = tuple(o[i] + mid * z[i] for i in range(3))
        R = (x[0], y[0], z[0], x[1], y[1], z[1], x[2], y[2], z[2])
        return {"kind": "tubs", "rIn": rIn, "rOut": rOut, "length": L, "frame": Transform(R, centre), "volume": V}
    return None


def write_step(path, items):
    """items: list of dicts {name, shape (TopoDS_Shape in its own frame), transform, color}.

    The shapes are written as one assembly, each placed with its transform, so the
    file overlays the original CAD model when opened in a CAD tool.
    """
    from OCP.STEPCAFControl import STEPCAFControl_Writer
    from OCP.STEPControl import STEPControl_AsIs
    from OCP.IFSelect import IFSelect_RetDone
    doc = _xcaf_doc(items)
    with _quiet_stdout():
        w = STEPCAFControl_Writer()
        if not w.Transfer(doc, STEPControl_AsIs):
            raise ValueError("STEP transfer failed")
        ok = w.Write(str(path)) == IFSelect_RetDone
    if not ok:
        raise ValueError(f"could not write {path}")


def write_iges(path, items):
    """the same assembly as write_step, as IGES 5.3 with solids as B-reps (MSBO entities), names and colours"""
    from OCP.IGESCAFControl import IGESCAFControl_Writer
    from OCP.Interface import Interface_Static
    doc = _xcaf_doc(items, flat=True)
    with _quiet_stdout():
        from OCP.IGESControl import IGESControl_Controller
        IGESControl_Controller.Init_s()           # the parameters exist only after this; the writer reads them when made
        Interface_Static.SetIVal_s("write.iges.brep.mode", 1)
        Interface_Static.SetCVal_s("write.iges.unit", "MM")
        w = IGESCAFControl_Writer()
        w.SetNameMode(True)
        w.SetColorMode(True)
        if not w.Transfer(doc):
            raise ValueError("IGES transfer failed")
        ok = w.Write(str(path))
    if not ok:
        raise ValueError(f"could not write {path}")


def write_brep(path, items):
    """every shape at its placement in one compound, OpenCASCADE's own format (no names: BREP has none)"""
    from OCP.BRepTools import BRepTools
    from OCP.BRep import BRep_Builder
    from OCP.TopoDS import TopoDS_Compound
    from OCP.TopLoc import TopLoc_Location
    from OCP.gp import gp_Trsf
    comp, b = TopoDS_Compound(), BRep_Builder()
    b.MakeCompound(comp)
    for it in items:
        T = it["transform"]
        tr = gp_Trsf()
        tr.SetValues(T.R[0], T.R[1], T.R[2], T.t[0], T.R[3], T.R[4], T.R[5], T.t[1], T.R[6], T.R[7], T.R[8], T.t[2])
        b.Add(comp, it["shape"].Moved(TopLoc_Location(tr)))
    if not BRepTools.Write_s(comp, str(path)):
        raise ValueError(f"could not write {path}")


def _xcaf_doc(items, flat=False):
    """the items as an XCAF document: one assembly of named, coloured components (STEP), or, flat, every item a
    named top-level shape at its placement (IGES has no assemblies: names and colours survive only this way)"""
    from OCP.TDocStd import TDocStd_Document
    from OCP.TCollection import TCollection_ExtendedString
    from OCP.XCAFDoc import XCAFDoc_DocumentTool, XCAFDoc_ColorType
    from OCP.TDataStd import TDataStd_Name
    from OCP.Quantity import Quantity_Color, Quantity_TypeOfColor
    from OCP.gp import gp_Trsf, gp_Ax3, gp_Pnt, gp_Dir
    from OCP.TopLoc import TopLoc_Location
    from OCP.IFSelect import IFSelect_RetDone

    doc = TDocStd_Document(TCollection_ExtendedString("accelotl-export"))
    tool = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())
    ctool = XCAFDoc_DocumentTool.ColorTool_s(doc.Main())
    asm = None if flat else tool.NewShape()
    if asm is not None:
        TDataStd_Name.Set_s(asm, TCollection_ExtendedString("accelotl"))
    for it in items:
        T = it["transform"]
        tr = gp_Trsf()
        tr.SetValues(T.R[0], T.R[1], T.R[2], T.t[0], T.R[3], T.R[4], T.R[5], T.t[1], T.R[6], T.R[7], T.R[8], T.t[2])
        if flat:
            lab = tool.AddShape(it["shape"].Moved(TopLoc_Location(tr)), False)
            TDataStd_Name.Set_s(lab, TCollection_ExtendedString(it["name"]))
        else:
            lab = tool.AddShape(it["shape"], False)
            TDataStd_Name.Set_s(lab, TCollection_ExtendedString(it["name"]))
            comp = tool.AddComponent(asm, lab, TopLoc_Location(tr))
            TDataStd_Name.Set_s(comp, TCollection_ExtendedString(it["name"]))
        if it.get("color"):
            r, g, b = it["color"][:3]
            ctool.SetColor(lab, Quantity_Color(r, g, b, Quantity_TypeOfColor.Quantity_TOC_RGB), XCAFDoc_ColorType.XCAFDoc_ColorSurf)
    tool.UpdateAssemblies()
    return doc


class _quiet_stdout:
    """Silence OCCT's transfer statistics (written to file descriptor 1 by C++)."""
    def __enter__(self):
        import sys
        sys.stdout.flush()
        self.saved = os.dup(1)
        self.null = os.open(os.devnull, os.O_WRONLY)
        os.dup2(self.null, 1)

    def __exit__(self, *exc):
        os.dup2(self.saved, 1)
        os.close(self.saved); os.close(self.null)


def primitive_shape(kind, p):
    """A B-rep of a primitive in its Geant4 frame (centred, axis z)."""
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCylinder, BRepPrimAPI_MakeCone, BRepPrimAPI_MakeSphere
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCP.gp import gp_Pnt, gp_Ax2, gp_Dir
    if kind == "box":
        x, y, z = p["size"]
        return BRepPrimAPI_MakeBox(gp_Pnt(-x / 2, -y / 2, -z / 2), x, y, z).Shape()
    ax = gp_Ax2(gp_Pnt(0, 0, -p["length"] / 2), gp_Dir(0, 0, 1)) if kind in ("tubs", "cons") else None
    if kind == "tubs":
        s = BRepPrimAPI_MakeCylinder(ax, p["rOut"], p["length"]).Shape()
        if p.get("rIn", 0) > 0:
            s = BRepAlgoAPI_Cut(s, BRepPrimAPI_MakeCylinder(ax, p["rIn"], p["length"]).Shape()).Shape()
        return s
    if kind == "cons":
        s = BRepPrimAPI_MakeCone(ax, p["rOut1"], p["rOut2"], p["length"]).Shape()
        if p.get("rIn1", 0) > 0 or p.get("rIn2", 0) > 0:
            s = BRepAlgoAPI_Cut(s, BRepPrimAPI_MakeCone(ax, p["rIn1"], p["rIn2"], p["length"]).Shape()).Shape()
        return s
    if kind == "sphere":
        s = BRepPrimAPI_MakeSphere(p["rOut"]).Shape()
        if p.get("rIn", 0) > 0:
            s = BRepAlgoAPI_Cut(s, BRepPrimAPI_MakeSphere(p["rIn"]).Shape()).Shape()
        return s
    return None


def solid_shape(s):
    """the exact B-rep of a scene solid; some imports (GDML) build it only on first use"""
    if s.get("_shape") is None and s.get("_shape_fn") is not None:
        s["_shape"] = s["_shape_fn"]()
    return s.get("_shape")


def mesh_shape(mesh):
    """A closed polyhedral B-rep from a mesh (slow for large meshes; used for STEP export of STL parts)."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakePolygon, BRepBuilderAPI_MakeFace, BRepBuilderAPI_Sewing, BRepBuilderAPI_MakeSolid
    from OCP.gp import gp_Pnt
    from OCP.TopoDS import TopoDS
    sew = BRepBuilderAPI_Sewing(1e-6)
    v, f = mesh.vertices, mesh.faces
    for i in range(0, len(f), 3):
        poly = BRepBuilderAPI_MakePolygon()
        for j in (f[i], f[i + 1], f[i + 2]):
            poly.Add(gp_Pnt(v[3 * j], v[3 * j + 1], v[3 * j + 2]))
        poly.Close()
        sew.Add(BRepBuilderAPI_MakeFace(poly.Wire(), True).Face())
    sew.Perform()
    shell = sew.SewedShape()
    try:
        return BRepBuilderAPI_MakeSolid(TopoDS.Shell(shell)).Solid()
    except Exception:
        return shell


# --------------------------------------------------------------------------- binary cache

def save_mesh(path, mesh):
    with open(path, "wb") as f:
        f.write(struct.pack("<II", len(mesh.vertices), len(mesh.faces)))
        mesh.vertices.tofile(f)
        mesh.faces.tofile(f)


def load_mesh(path):
    with open(path, "rb") as f:
        nv, nf = struct.unpack("<II", f.read(8))
        v = array.array("d"); v.fromfile(f, nv)
        fa = array.array("I"); fa.fromfile(f, nf)
    return Mesh(v, fa)
