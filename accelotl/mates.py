"""Mates: place a part by a feature of its exact geometry against a feature of another part, as in CAD.

Features (global coordinates, from the exact B-rep via accelotl.measure):
  plane  {"kind": "plane", "point": p, "normal": n}            a planar face, n pointing out of the part
  axis   {"kind": "axis",  "point": p, "dir": d, "centre": bool} a cylinder/cone axis, or a circular edge
                                                                 (point = the circle's centre, centre = True)
  point  {"kind": "point", "point": p}                          a vertex or the centre of a sphere

Mates (moving feature -> target feature):
  plane -> plane   flush: the faces touch (normals opposed), `gap` apart along the target normal;
                   flip: aligned instead (same normal, coplanar + gap)
  axis  -> axis    concentric: the axes coincide (flip reverses the moving axis); two circular edges are also made
                   to share their centre ("insert"), `gap` apart along the target axis
  point -> point   coincident
  point -> plane   the point onto the plane (+ gap); plane -> point: the plane through the point
  point -> axis    the point onto the axis; axis -> point: the axis through the point

The result is the rigid motion x' = R x + t with the smallest rotation that lines up the directions (about the moving
feature's point), and a translation only along the directions the mate constrains: the part keeps its other freedom
(where it sits on a face, how far along an axis, its angle about an axis). Everything in double precision.
"""
import math

EPS = 1e-12


def _sub(a, b):
    return [a[i] - b[i] for i in range(3)]


def _add(a, b):
    return [a[i] + b[i] for i in range(3)]


def _mul(a, k):
    return [x * k for x in a]


def _dot(a, b):
    return sum(a[i] * b[i] for i in range(3))


def _cross(a, b):
    return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]


def _unit(a):
    n = math.sqrt(_dot(a, a))
    if n < EPS:
        raise ValueError("a feature direction has zero length")
    return _mul(a, 1.0 / n)


def _mv(R, v):
    return [R[3 * i] * v[0] + R[3 * i + 1] * v[1] + R[3 * i + 2] * v[2] for i in range(3)]


def rotation_between(a, b):
    """the smallest rotation (row-major 3x3) taking unit vector a onto unit vector b"""
    a, b = _unit(a), _unit(b)
    c = max(-1.0, min(1.0, _dot(a, b)))
    if c > 1 - 1e-15:
        return [1.0, 0, 0, 0, 1.0, 0, 0, 0, 1.0]
    if c < -1 + 1e-15:                      # opposite: half a turn about an axis perpendicular to a
        e = min(range(3), key=lambda i: abs(a[i]))
        k = _unit(_cross(a, [1.0 if i == e else 0.0 for i in range(3)]))
        return [2 * k[i] * k[j] - (1.0 if i == j else 0.0) for i in range(3) for j in range(3)]
    k = _unit(_cross(a, b))
    s = math.sqrt(max(0.0, 1 - c * c))
    K = [0, -k[2], k[1], k[2], 0, -k[0], -k[1], k[0], 0]
    KK = [sum(K[3 * i + m] * K[3 * m + j] for m in range(3)) for i in range(3) for j in range(3)]
    return [(1.0 if i == j else 0.0) + s * K[3 * i + j] + (1 - c) * KK[3 * i + j] for i in range(3) for j in range(3)]


def kinds(moving, target):
    """the mate for a pair of features, or None if they do not mate"""
    pair = (moving["kind"], target["kind"])
    return {("plane", "plane"): "flush", ("axis", "axis"): "concentric", ("point", "point"): "coincident",
            ("point", "plane"): "point on plane", ("plane", "point"): "plane through point",
            ("point", "axis"): "point on axis", ("axis", "point"): "axis through point"}.get(pair)


def solve(moving, target, gap=0.0, flip=False):
    """-> dict(rotation=[9], translation=[3], kind, residual) for x' = R x + t; raises ValueError if they do not mate"""
    kind = kinds(moving, target)
    if kind is None:
        raise ValueError(f"a {moving['kind']} does not mate with a {target['kind']} "
                         "(plane–plane, axis–axis, point–point, or a point with a plane or an axis)")
    pm, pt = list(map(float, moving["point"])), list(map(float, target["point"]))
    R = [1.0, 0, 0, 0, 1.0, 0, 0, 0, 1.0]
    if kind == "flush":
        nm, nt = _unit(moving["normal"]), _unit(target["normal"])
        R = rotation_between(nm, nt if flip else _mul(nt, -1))
    elif kind == "concentric":
        dm, dt = _unit(moving["dir"]), _unit(target["dir"])
        same = _dot(dm, dt) >= 0
        R = rotation_between(dm, dt if same != bool(flip) else _mul(dt, -1))
    # rotate about the moving feature's point, then translate
    t = _sub(pm, _mv(R, pm))
    pm2 = pm                                   # the moving point does not move under the rotation about it
    if kind == "flush":
        nt = _unit(target["normal"])
        t = _add(t, _mul(nt, _dot(_sub(pt, pm2), nt) + float(gap)))
    elif kind == "concentric":
        dt = _unit(target["dir"])
        d = _sub(pt, pm2)
        if moving.get("centre") and target.get("centre"):          # two circular edges: share the centre
            t = _add(t, _add(d, _mul(dt, float(gap))))
        else:                                                      # only perpendicular to the axis
            t = _add(t, _sub(d, _mul(dt, _dot(d, dt))))
    elif kind == "coincident":
        t = _add(t, _sub(pt, pm2))
    elif kind == "point on plane":
        nt = _unit(target["normal"])
        t = _add(t, _mul(nt, _dot(_sub(pt, pm2), nt) + float(gap)))
    elif kind == "plane through point":
        nm = _unit(moving["normal"])
        t = _add(t, _mul(nm, _dot(_sub(pt, pm2), nm)))
    elif kind in ("point on axis", "axis through point"):
        ax = _unit(target["dir"] if kind == "point on axis" else moving["dir"])
        d = _sub(pt, pm2)
        t = _add(t, _sub(d, _mul(ax, _dot(d, ax))))
    return {"rotation": R, "translation": t, "kind": kind + (" (flipped)" if flip and kind in ("flush", "concentric") else ""),
            "residual": residual(moving, target, R, t, gap, flip, kind)}


def apply(R, t, p):
    return _add(_mv(R, p), t)


def residual(moving, target, R, t, gap, flip, kind):
    """how far the moved feature is from satisfying the mate (mm, or radians for directions): ~1e-13"""
    p = apply(R, t, moving["point"])
    pt = target["point"]
    if kind == "flush":
        n = _mv(R, moving["normal"])
        nt = _unit(target["normal"])
        want = nt if flip else _mul(nt, -1)
        return max(abs(_dot(_sub(p, pt), nt) - gap), math.sqrt(_dot(_sub(_unit(n), want), _sub(_unit(n), want))))
    if kind == "concentric":
        d = _unit(_mv(R, moving["dir"]))
        dt = _unit(target["dir"])
        off = _sub(p, pt)
        perp = _sub(off, _mul(dt, _dot(off, dt)))
        r = max(math.sqrt(_dot(perp, perp)), 1 - abs(_dot(d, dt)))
        if moving.get("centre") and target.get("centre"):
            r = max(r, abs(_dot(off, dt) - gap))
        return r
    if kind == "coincident":
        return math.sqrt(_dot(_sub(p, pt), _sub(p, pt)))
    if kind == "point on plane":
        return abs(_dot(_sub(p, pt), _unit(target["normal"])) - gap)
    if kind == "plane through point":
        return abs(_dot(_sub(pt, p), _unit(_mv(R, moving["normal"]))))
    ax = _unit(target["dir"] if kind == "point on axis" else _mv(R, moving["dir"]))
    d = _sub(pt, p)
    perp = _sub(d, _mul(ax, _dot(d, ax)))
    return math.sqrt(_dot(perp, perp))


def feature_from_measure(f, snap):
    """an /api/measure answer -> a mate feature: the surface (plane, axis, sphere centre); with snap, a circular edge
    (axis with its centre) or a vertex"""
    if not f:
        return None
    s = f.get("surface") or {}
    if snap:
        e = f.get("edge")
        if e and e.get("type") == "circle":
            return {"kind": "axis", "point": e["centre"], "dir": e["axis"], "centre": True, "what": f"circular edge, r {e['radius']:.4f} mm"}
        if f.get("vertex"):
            return {"kind": "point", "point": f["vertex"]["point"], "what": "vertex"}
    if s.get("type") == "Plane" and s.get("normal"):
        return {"kind": "plane", "point": s["point"], "normal": s["normal"], "what": "planar face"}
    if s.get("axis_dir"):
        return {"kind": "axis", "point": s["axis_point"], "dir": s["axis_dir"], "what": f"{s['type'].lower()} axis"}
    if s.get("centre"):
        return {"kind": "point", "point": s["centre"], "what": f"centre of the {s['type'].lower()}"}
    return None
