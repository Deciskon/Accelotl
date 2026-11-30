"""Exact measurements on the B-rep of a part (OpenCASCADE), for the GUI's measure tool.

The GUI sends the point it picked on the (display) mesh and the part's CURRENT transform
(which may include a pending move); everything returned is in global coordinates:
  - the nearest point on the exact surface (and how far the mesh point was from it),
  - the face type with its normal (plane) or axis/radius (cylinder, cone, torus) or centre (sphere),
  - the nearest circular/straight edge and vertex of that face within `snap_mm`.
"""
import math

from . import cad
from .geom import Transform, mvec

_prim_shapes = {}


def shape_and_transform(model, pid, R, t):
    """-> (placement, TopoDS_Shape or None, Transform global <- shape frame)"""
    p = next((p for p in model.placements if p.id == pid), None)
    if p is None:
        raise ValueError(f"no part '{pid}'")
    s = model.solids[p.solid]
    G = Transform(R, t)
    if p.cad and cad.solid_shape(s) is not None:
        L = Transform(p.cad["local_frame"]["rotation"], p.cad["local_frame"]["position"])
        return p, s["_shape"], G @ L.inverse()
    if "_mesh" in s or not cad.ocp_available():
        return p, None, G
    from .exports import _prim
    kind, params = _prim(s)
    if params is None:
        return p, None, G
    if p.solid not in _prim_shapes:
        _prim_shapes[p.solid] = cad.primitive_shape(kind, params)
    return p, _prim_shapes[p.solid], G


def _gp(T):
    from OCP.gp import gp_Trsf
    tr = gp_Trsf()
    tr.SetValues(T.R[0], T.R[1], T.R[2], T.t[0], T.R[3], T.R[4], T.R[5], T.t[1], T.R[6], T.R[7], T.R[8], T.t[2])
    return tr


def _xyz(p):
    return (p.X(), p.Y(), p.Z())


def _dist(a, b):
    return math.sqrt(sum((x - y) ** 2 for x, y in zip(a, b)))


def feature(shape, T, point, snap_mm):
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape, BRepExtrema_SupportType
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.BRepAdaptor import BRepAdaptor_Surface, BRepAdaptor_Curve
    from OCP.BRep import BRep_Tool, BRep_Builder
    from OCP.GeomAbs import GeomAbs_SurfaceType as ST, GeomAbs_CurveType as CT
    from OCP.TopAbs import TopAbs_SHELL, TopAbs_FACE, TopAbs_EDGE, TopAbs_VERTEX, TopAbs_REVERSED
    from OCP.TopExp import TopExp_Explorer, TopExp
    from OCP.OCP.collections import IndexedDataMap_TopoDS_Shape_List_TopoDS_Shape_TopTools_ShapeMapHasher as TopTools_IndexedDataMapOfShapeListOfShape
    from OCP.TopoDS import TopoDS, TopoDS_Compound
    from OCP.gp import gp_Pnt

    Ti = T.inverse()
    q = Ti.apply(point)
    # the boundary (shells): distances to a solid are 0 inside it
    comp = TopoDS_Compound(); b = BRep_Builder(); b.MakeCompound(comp)
    exp = TopExp_Explorer(shape, TopAbs_SHELL)
    while exp.More():
        b.Add(comp, exp.Current()); exp.Next()
    vq = BRepBuilderAPI_MakeVertex(gp_Pnt(*q)).Vertex()
    d = BRepExtrema_DistShapeShape(vq, comp)
    if not d.IsDone() or d.NbSolution() == 0:
        return None
    pt = _xyz(d.PointOnShape2(1))
    stype, sup = d.SupportTypeShape2(1), d.SupportOnShape2(1)
    face = None
    if stype == BRepExtrema_SupportType.BRepExtrema_IsInFace:
        face = TopoDS.Face(sup)
    else:
        kind = TopAbs_EDGE if stype == BRepExtrema_SupportType.BRepExtrema_IsOnEdge else TopAbs_VERTEX
        amap = TopTools_IndexedDataMapOfShapeListOfShape()
        TopExp.MapShapesAndAncestors_s(shape, kind, TopAbs_FACE, amap)
        try:
            face = TopoDS.Face(amap.FindFromKey(sup).First())
        except Exception:
            face = None
    G = lambda p: list(T.apply(p))
    Gd = lambda v: list(mvec(T.R, v))
    out = {"point": G(pt), "dist": d.Value(), "type": "unknown"}
    if face is not None:
        a = BRepAdaptor_Surface(face)
        st = a.GetType()
        out["type"] = str(st).split("_")[-1]
        rev = face.Orientation() == TopAbs_REVERSED

        def axis_info(ax):
            o, dd = _xyz(ax.Location()), _xyz(ax.Direction())
            s = sum((pt[i] - o[i]) * dd[i] for i in range(3))
            foot = tuple(o[i] + s * dd[i] for i in range(3))
            return foot, dd
        if st == ST.GeomAbs_Plane:
            n = _xyz(a.Plane().Axis().Direction())
            if rev:
                n = tuple(-x for x in n)
            out["normal"] = Gd(n)
        elif st in (ST.GeomAbs_Cylinder, ST.GeomAbs_Cone, ST.GeomAbs_Torus):
            ax = a.Cylinder().Axis() if st == ST.GeomAbs_Cylinder else a.Cone().Axis() if st == ST.GeomAbs_Cone else a.Torus().Axis()
            foot, dd = axis_info(ax)
            out.update(axis_point=G(foot), axis_dir=Gd(dd), radius=_dist(pt, foot))
            if st == ST.GeomAbs_Cylinder:
                out["radius"] = a.Cylinder().Radius()
            if st == ST.GeomAbs_Torus:
                out.update(centre=G(_xyz(a.Torus().Location())), major_radius=a.Torus().MajorRadius(), minor_radius=a.Torus().MinorRadius())
        elif st == ST.GeomAbs_Sphere:
            out.update(centre=G(_xyz(a.Sphere().Location())), radius=a.Sphere().Radius())
    res = {"surface": out, "edge": None, "vertex": None}
    if face is None or snap_mm <= 0:
        return res
    vp = BRepBuilderAPI_MakeVertex(gp_Pnt(*pt)).Vertex()
    best = None
    exp = TopExp_Explorer(face, TopAbs_EDGE)
    while exp.More():
        e = TopoDS.Edge(exp.Current()); exp.Next()
        de = BRepExtrema_DistShapeShape(vp, e)
        if not de.IsDone() or de.Value() > snap_mm or (best and de.Value() >= best[0]):
            continue
        c = BRepAdaptor_Curve(e)
        info = {"dist": de.Value(), "type": "other"}
        if c.GetType() == CT.GeomAbs_Circle:
            ci = c.Circle()
            info.update(type="circle", centre=G(_xyz(ci.Location())), axis=Gd(_xyz(ci.Axis().Direction())), radius=ci.Radius())
        elif c.GetType() == CT.GeomAbs_Line:
            info.update(type="line", p1=G(_xyz(c.Value(c.FirstParameter()))), p2=G(_xyz(c.Value(c.LastParameter()))))
        best = (de.Value(), info)
    if best:
        res["edge"] = best[1]
    bv = None
    exp = TopExp_Explorer(face, TopAbs_VERTEX)
    while exp.More():
        v = _xyz(BRep_Tool.Pnt_s(TopoDS.Vertex(exp.Current()))); exp.Next()
        dv = _dist(v, pt)
        if dv <= snap_mm and (bv is None or dv < bv[0]):
            bv = (dv, v)
    if bv:
        res["vertex"] = {"point": G(bv[1]), "dist": bv[0]}
    return res


def dimensions(shape, T):
    """Exact (B-rep) axis-aligned bounds in global coordinates."""
    from OCP.TopLoc import TopLoc_Location
    return cad.brep_bounds(shape.Moved(TopLoc_Location(_gp(T))))
