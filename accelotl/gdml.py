"""GDML import: the geometry of an existing Geant4 application (as written by G4GDMLParser) as Accelotl parts.

An optional on-ramp for users coming from Geant4: Accelotl models are normally built from CAD and in the GUI.

Read with the standard library (no Xerces). The conventions are those of Geant4's own reader (G4GDMLRead*,
Geant4 11.4), which were checked against its source:
- default units: lengths mm, angles rad (`lunit`/`aunit`, or `unit` on positions and rotations);
- rotation angles (x, y, z) give F = Rz(z) Ry(y) Rx(x) (CLHEP rotateX, then rotateY, then rotateZ);
- a physvol places its volume with the OBJECT rotation F^-1 (G4Transform3D(F.inverse(), position));
- boolean, multi-union and displaced (first*) solids use F itself (G4Transform3D(F, position));
- full lengths in the file, halved for the Geant4 constructors (box, tube, cone, trd, trap, para; not eltube).

Every solid becomes a node in Geant4's own terms (class name and constructor arguments; lengths mm, angles deg),
which the runner builds with the same classes, so the simulated geometry is the source application's. For the GUI
each node is also built as an exact OCCT B-rep (display mesh, exact measurements, STEP export); tessellated
solids are shown as their facets.
"""
import ast
import hashlib
import json
import math
import operator
import re
import xml.etree.ElementTree as ET

from .geom import I3, Transform, mmul, mT, rotation_matrix

LENGTH = {"mm": 1.0, "millimeter": 1.0, "cm": 10.0, "centimeter": 10.0, "m": 1000.0, "meter": 1000.0, "km": 1e6,
          "um": 1e-3, "micrometer": 1e-3, "nm": 1e-6, "nanometer": 1e-6, "pc": 3.0856775807e19}
ANGLE = {"rad": 180.0 / math.pi, "radian": 180.0 / math.pi, "mrad": 0.18 / math.pi, "milliradian": 0.18 / math.pi,
         "deg": 1.0, "degree": 1.0}              # -> degrees
DENSITY = {"g/cm3": 1.0, "g/cm^3": 1.0, "mg/cm3": 1e-3, "kg/m3": 1e-3, "g/m3": 1e-6}   # -> g/cm3
SUFFIX = re.compile(r"0x[0-9a-fA-F]+$")         # G4GDMLParser appends the object's address to names


class GdmlError(ValueError):
    pass


def clean(name):
    """the name without the address suffix G4GDMLParser adds (Geant4 strips it the same way)"""
    return SUFFIX.sub("", name or "")


# --------------------------------------------------------------------------- expressions

_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
        ast.Pow: operator.pow, ast.USub: operator.neg, ast.UAdd: operator.pos}
_FUNCS = {f: getattr(math, f) for f in ("sin", "cos", "tan", "asin", "acos", "atan", "atan2", "sqrt", "exp", "log",
                                        "log10", "sinh", "cosh", "tanh", "fabs", "floor", "ceil", "pow")}
_FUNCS.update(abs=abs, min=min, max=max)
# units Geant4's evaluator knows (CLHEP: mm = 1, rad = 1, MeV = 1); enough for GDML expressions
_UNITS = {"pi": math.pi, "twopi": 2 * math.pi, "halfpi": math.pi / 2, "e": math.e,
          "mm": 1.0, "cm": 10.0, "m": 1000.0, "um": 1e-3, "nm": 1e-6, "km": 1e6,
          "rad": 1.0, "mrad": 1e-3, "deg": math.pi / 180, "degree": math.pi / 180, "radian": 1.0}


class Evaluator:
    def __init__(self):
        self.names = dict(_UNITS)

    def __call__(self, text, what="value"):
        if text is None:
            return 0.0
        try:
            return float(text)
        except ValueError:
            pass
        try:
            return float(self._eval(ast.parse(text.replace("^", "**"), mode="eval").body))
        except GdmlError:
            raise
        except Exception:
            raise GdmlError(f"cannot evaluate {what} '{text}'") from None

    def _eval(self, n):
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)):
            return n.value
        if isinstance(n, ast.Name):
            if n.id in self.names:
                return self.names[n.id]
            raise GdmlError(f"unknown name '{n.id}' in an expression")
        if isinstance(n, ast.BinOp) and type(n.op) in _OPS:
            return _OPS[type(n.op)](self._eval(n.left), self._eval(n.right))
        if isinstance(n, ast.UnaryOp) and type(n.op) in _OPS:
            return _OPS[type(n.op)](self._eval(n.operand))
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in _FUNCS:
            return _FUNCS[n.func.id](*[self._eval(a) for a in n.args])
        raise GdmlError("unsupported expression")


# --------------------------------------------------------------------------- rotations

def frame_rotation(angles_deg):
    """F = Rz(z) Ry(y) Rx(x): Geant4's GetRotationMatrix (rotateX, rotateY, rotateZ)"""
    return rotation_matrix([("X", angles_deg[0]), ("Y", angles_deg[1]), ("Z", angles_deg[2])])


# --------------------------------------------------------------------------- reading

class GdmlFile:
    """A parsed GDML file: materials, solid nodes, volumes and the placed volumes in depth-first order."""

    def __init__(self):
        self.materials = {}      # clean name -> dict (see _material)
        self.elements = {}       # file name -> Z
        self.solids = {}         # file name -> node
        self.volumes = {}        # file name -> {"name", "material", "solid", "physvols": [...]}
        self.world = None        # file name of the world volume
        self.placed = []         # [{"path", "name", "volume", "solid", "material", "local": Transform, "parent": index|None}]
        self.notes = []          # things read but not used (optical properties, auxiliary tags)


def read(path):
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError as e:
        raise GdmlError(f"not a valid XML/GDML file: {e}") from None
    if root.tag != "gdml":
        raise GdmlError(f"the root element is <{root.tag}>, not <gdml>")
    g = GdmlFile()
    ev = Evaluator()
    positions, rotations, scales = {}, {}, {}
    defs = root.find("define")
    if defs is not None:
        for d in defs:
            name = d.get("name")
            if d.tag in ("constant", "variable"):
                ev.names[name] = ev(d.get("value"), f"constant {name}")
            elif d.tag == "quantity":
                u = d.get("unit")
                ev.names[name] = ev(d.get("value"), f"quantity {name}") * (_UNITS.get(u, 1.0) if u else 1.0)
            elif d.tag == "expression":
                ev.names[name] = ev(d.text, f"expression {name}")
            elif d.tag == "position":
                positions[name] = _vector(d, ev, LENGTH, "mm")
            elif d.tag == "rotation":
                rotations[name] = _vector(d, ev, ANGLE, "rad")
            elif d.tag == "scale":
                scales[name] = [ev(d.get(k, "1")) for k in "xyz"]
            elif d.tag == "matrix":
                g.notes.append("matrix")
            else:
                raise GdmlError(f"<define><{d.tag}> is not supported")
    _read_materials(root.find("materials"), g, ev)
    sols = root.find("solids")
    if sols is None:
        raise GdmlError("no <solids> section")
    raw = {s.get("name"): s for s in sols if s.tag not in ("opticalsurface", "skinsurface", "bordersurface")}
    for name in raw:
        _solid(name, raw, g.solids, ev, positions, rotations, set())
    st = root.find("structure")
    if st is None:
        raise GdmlError("no <structure> section")
    for v in st:
        if v.tag in ("skinsurface", "bordersurface"):
            g.notes.append(v.tag)
            continue
        if v.tag != "volume":
            raise GdmlError(f"<{v.tag}> volumes ({v.get('name')}) are not supported yet (placements of logical volumes are)")
        vol = {"name": v.get("name"), "material": None, "solid": None, "physvols": []}
        for c in v:
            if c.tag == "materialref":
                vol["material"] = c.get("ref")
            elif c.tag == "solidref":
                vol["solid"] = c.get("ref")
            elif c.tag == "physvol":
                vol["physvols"].append(_physvol(c, ev, positions, rotations, scales))
            elif c.tag == "auxiliary":
                g.notes.append("auxiliary")
            else:
                raise GdmlError(f"volume {clean(v.get('name'))}: <{c.tag}> is not supported (replicas, divisions and "
                                "parameterisations are not yet)")
        if vol["solid"] not in g.solids:
            raise GdmlError(f"volume {clean(vol['name'])}: unknown solid {vol['solid']}")
        g.volumes[vol["name"]] = vol
    setup = root.find("setup")
    w = setup.find("world") if setup is not None else None
    if w is None or w.get("ref") not in g.volumes:
        raise GdmlError("no <setup><world ref=...> naming a volume")
    g.world = w.get("ref")
    _flatten(g)
    return g


def _vector(e, ev, units, default):
    u = e.get("unit", default)
    if u not in units:
        raise GdmlError(f"unknown unit '{u}' in <{e.tag} name={e.get('name')}>")
    return [ev(e.get(k, "0")) * units[u] for k in "xyz"]


def _units(e):
    lu, au = e.get("lunit", "mm"), e.get("aunit", "rad")
    if lu not in LENGTH or au not in ANGLE:
        raise GdmlError(f"solid {clean(e.get('name'))}: unknown unit lunit='{lu}' aunit='{au}'")
    return LENGTH[lu], ANGLE[au]


def _read_materials(mats, g, ev):
    if mats is None:
        return
    isotopes = {}
    for m in mats:
        name = m.get("name")
        if m.tag == "isotope":
            isotopes[name] = int(ev(m.get("Z")))
        elif m.tag == "element":
            Z = m.get("Z")
            if Z is not None:
                g.elements[name] = int(ev(Z))
            else:
                zs = {isotopes[f.get("ref")] for f in m.findall("fraction") if f.get("ref") in isotopes}
                if len(zs) != 1:
                    raise GdmlError(f"element {clean(name)}: cannot tell its Z from its isotopes")
                g.elements[name] = zs.pop()
        elif m.tag == "material":
            g.materials[name] = _material(m, g, ev)
        else:
            raise GdmlError(f"<materials><{m.tag}> is not supported")


def _material(m, g, ev):
    name = m.get("name")
    d = {"file_name": name, "name": clean(name), "state": m.get("state", "solid") if m.get("state") in ("solid", "liquid", "gas") else "solid",
         "density": None, "T": None, "P": None, "mee": None, "components": [], "Z": None}
    for c in m:
        if c.tag == "D":
            u = c.get("unit", "g/cm3")
            if u not in DENSITY:
                raise GdmlError(f"material {d['name']}: unknown density unit '{u}'")
            d["density"] = ev(c.get("value")) * DENSITY[u]
        elif c.tag == "T":
            d["T"] = ev(c.get("value")) * {"K": 1.0, "kelvin": 1.0}.get(c.get("unit", "K"), 1.0)
        elif c.tag == "P":
            u = c.get("unit", "pascal")
            d["P"] = ev(c.get("value")) * {"pascal": 1.0, "Pa": 1.0, "bar": 1e5, "atmosphere": 101325.0, "hep_pascal": 1.0}.get(u, 1.0)
        elif c.tag == "MEE":
            d["mee"] = ev(c.get("value")) * {"eV": 1.0, "keV": 1e3, "MeV": 1e6}.get(c.get("unit", "eV"), 1.0)
        elif c.tag in ("fraction", "composite"):
            d["components"].append((c.get("ref"), ev(c.get("n")), c.tag))
        elif c.tag == "atom":
            d["A"] = ev(c.get("value"))
        elif c.tag == "property":
            g.notes.append("property")
        else:
            raise GdmlError(f"material {d['name']}: <{c.tag}> is not supported")
    if m.get("Z") is not None:
        d["Z"] = int(round(ev(m.get("Z"))))
    if d["density"] is None:
        raise GdmlError(f"material {d['name']}: no density <D>")
    if not d["components"] and d["Z"] is None:
        raise GdmlError(f"material {d['name']}: no composition")
    return d


def _physvol(c, ev, positions, rotations, scales):
    pv = {"name": c.get("name"), "copy": int(ev(c.get("copynumber", "0"))), "volume": None,
          "position": [0.0, 0.0, 0.0], "rotation": [0.0, 0.0, 0.0], "scale": [1.0, 1.0, 1.0]}
    for e in c:
        if e.tag == "volumeref":
            pv["volume"] = e.get("ref")
        elif e.tag == "position":
            pv["position"] = _vector(e, ev, LENGTH, "mm")
        elif e.tag == "rotation":
            pv["rotation"] = _vector(e, ev, ANGLE, "rad")
        elif e.tag == "scale":
            pv["scale"] = [ev(e.get(k, "1")) for k in "xyz"]
        elif e.tag == "positionref":
            pv["position"] = list(positions[e.get("ref")])
        elif e.tag == "rotationref":
            pv["rotation"] = list(rotations[e.get("ref")])
        elif e.tag == "scaleref":
            pv["scale"] = list(scales[e.get("ref")])
        elif e.tag == "file":
            raise GdmlError(f"physvol {clean(pv['name'])}: placements of other GDML files are not supported yet")
        else:
            raise GdmlError(f"physvol {clean(pv['name'])}: <{e.tag}> is not supported")
    if any(abs(s - 1.0) > 1e-12 for s in pv["scale"]):
        raise GdmlError(f"physvol {clean(pv['name'])}: scale {pv['scale']} (reflections) is not supported yet")
    return pv


def _solid(name, raw, out, ev, positions, rotations, stack):
    """the node of solid `name` (built recursively for booleans; Geant4 class names and constructor arguments)"""
    if name in out:
        return out[name]
    if name not in raw:
        raise GdmlError(f"unknown solid {name}")
    if name in stack:
        raise GdmlError(f"solid {clean(name)} refers to itself")
    stack.add(name)
    e = raw[name]
    t = e.tag
    L, A = _units(e)
    f = lambda k, d="0": ev(e.get(k, d), f"{k} of {clean(name)}")
    ln = lambda k, d="0": f(k, d) * L
    an = lambda k, d="0": f(k, d) * A
    if t == "box":
        n = {"type": "G4Box", "dx": ln("x") / 2, "dy": ln("y") / 2, "dz": ln("z") / 2}
    elif t == "tube":
        n = {"type": "G4Tubs", "rmin": ln("rmin"), "rmax": ln("rmax"), "dz": ln("z") / 2, "sphi": an("startphi"), "dphi": an("deltaphi")}
    elif t == "cutTube":
        n = {"type": "G4CutTubs", "rmin": ln("rmin"), "rmax": ln("rmax"), "dz": ln("z") / 2, "sphi": an("startphi"), "dphi": an("deltaphi"),
             "low": [f("lowX"), f("lowY"), f("lowZ")], "high": [f("highX"), f("highY"), f("highZ")]}
    elif t == "cone":
        n = {"type": "G4Cons", "rmin1": ln("rmin1"), "rmax1": ln("rmax1"), "rmin2": ln("rmin2"), "rmax2": ln("rmax2"),
             "dz": ln("z") / 2, "sphi": an("startphi"), "dphi": an("deltaphi")}
    elif t in ("polycone", "polyhedra"):
        planes = [[ev(p.get(k, "0")) * L for k in ("z", "rmin", "rmax")] for p in e.findall("zplane")]
        if len(planes) < 2:
            raise GdmlError(f"{t} {clean(name)}: needs at least two zplanes")
        n = {"type": "G4Polycone" if t == "polycone" else "G4Polyhedra", "sphi": an("startphi"), "dphi": an("deltaphi"),
             "z": [p[0] for p in planes], "rmin": [p[1] for p in planes], "rmax": [p[2] for p in planes]}
        if t == "polyhedra":
            n["nside"] = int(f("numsides"))
    elif t in ("genericPolycone", "genericPolyhedra"):
        pts = [[ev(p.get(k, "0")) * L for k in ("r", "z")] for p in e.findall("rzpoint")]
        if len(pts) < 3:
            raise GdmlError(f"{t} {clean(name)}: needs at least three rzpoints")
        n = {"type": "G4GenericPolycone" if t == "genericPolycone" else "G4GenericPolyhedra", "sphi": an("startphi"), "dphi": an("deltaphi"),
             "r": [p[0] for p in pts], "z": [p[1] for p in pts]}
        if t == "genericPolyhedra":
            n["nside"] = int(f("numsides"))
    elif t == "sphere":
        n = {"type": "G4Sphere", "rmin": ln("rmin"), "rmax": ln("rmax"), "sphi": an("startphi"), "dphi": an("deltaphi"),
             "stheta": an("starttheta"), "dtheta": an("deltatheta")}
    elif t == "orb":
        n = {"type": "G4Orb", "r": ln("r")}
    elif t == "torus":
        n = {"type": "G4Torus", "rmin": ln("rmin"), "rmax": ln("rmax"), "rtor": ln("rtor"), "sphi": an("startphi"), "dphi": an("deltaphi")}
    elif t == "trd":
        n = {"type": "G4Trd", "dx1": ln("x1") / 2, "dx2": ln("x2") / 2, "dy1": ln("y1") / 2, "dy2": ln("y2") / 2, "dz": ln("z") / 2}
    elif t == "trap":
        n = {"type": "G4Trap", "dz": ln("z") / 2, "theta": an("theta"), "phi": an("phi"), "dy1": ln("y1") / 2, "dx1": ln("x1") / 2,
             "dx2": ln("x2") / 2, "alpha1": an("alpha1"), "dy2": ln("y2") / 2, "dx3": ln("x3") / 2, "dx4": ln("x4") / 2, "alpha2": an("alpha2")}
    elif t == "para":
        n = {"type": "G4Para", "dx": ln("x") / 2, "dy": ln("y") / 2, "dz": ln("z") / 2, "alpha": an("alpha"), "theta": an("theta"), "phi": an("phi")}
    elif t == "eltube":
        n = {"type": "G4EllipticalTube", "dx": ln("dx"), "dy": ln("dy"), "dz": ln("dz")}
    elif t == "ellipsoid":
        n = {"type": "G4Ellipsoid", "ax": ln("ax"), "by": ln("by"), "cz": ln("cz"), "zcut1": ln("zcut1"), "zcut2": ln("zcut2")}
    elif t == "xtru":
        poly = [[ev(v.get("x")) * L, ev(v.get("y")) * L] for v in e.findall("twoDimVertex")]
        secs = [[ev(s.get("zPosition", "0")) * L, ev(s.get("xOffset", "0")) * L, ev(s.get("yOffset", "0")) * L, ev(s.get("scalingFactor", "1"))]
                for s in e.findall("section")]
        if len(poly) < 3 or len(secs) < 2:
            raise GdmlError(f"xtru {clean(name)}: needs at least 3 vertices and 2 sections")
        n = {"type": "G4ExtrudedSolid", "polygon": poly, "sections": secs}
    elif t == "tessellated":
        facets = []
        for fc in e:
            if fc.tag not in ("triangular", "quadrangular"):
                raise GdmlError(f"tessellated {clean(name)}: <{fc.tag}> is not supported")
            k = 3 if fc.tag == "triangular" else 4
            fl = LENGTH.get(fc.get("lunit", "mm"))
            if fl is None:
                raise GdmlError(f"tessellated {clean(name)}: unknown unit {fc.get('lunit')}")
            try:
                vs = [[c * fl for c in positions[fc.get(f"vertex{i + 1}")]] for i in range(k)]
            except KeyError as ex:
                raise GdmlError(f"tessellated {clean(name)}: unknown vertex {ex}") from None
            facets.append({"v": vs, "rel": fc.get("type") == "RELATIVE"})
        n = {"type": "G4TessellatedSolid", "facets": facets}
    elif t in ("union", "subtraction", "intersection"):
        parts = {"position": [0.0] * 3, "rotation": [0.0] * 3, "firstposition": [0.0] * 3, "firstrotation": [0.0] * 3}
        first = second = None
        for c in e:
            if c.tag == "first":
                first = c.get("ref")
            elif c.tag == "second":
                second = c.get("ref")
            elif c.tag in ("position", "firstposition"):
                parts[c.tag] = _vector(c, ev, LENGTH, "mm")
            elif c.tag in ("rotation", "firstrotation"):
                parts[c.tag] = _vector(c, ev, ANGLE, "rad")
            elif c.tag in ("positionref", "firstpositionref"):
                parts[c.tag[:-3]] = list(positions[c.get("ref")])
            elif c.tag in ("rotationref", "firstrotationref"):
                parts[c.tag[:-3]] = list(rotations[c.get("ref")])
            else:
                raise GdmlError(f"{t} {clean(name)}: <{c.tag}> is not supported")
        a = _solid(first, raw, out, ev, positions, rotations, stack)
        b = _solid(second, raw, out, ev, positions, rotations, stack)
        if any(parts["firstposition"]) or any(parts["firstrotation"]):
            a = {"type": "G4DisplacedSolid", "solid": a, "rot": list(frame_rotation(parts["firstrotation"])), "pos": parts["firstposition"]}
        n = {"type": {"union": "G4UnionSolid", "subtraction": "G4SubtractionSolid", "intersection": "G4IntersectionSolid"}[t],
             "a": a, "b": b, "rot": list(frame_rotation(parts["rotation"])), "pos": parts["position"]}
    elif t == "multiUnion":
        nodes = []
        for nd in e.findall("multiUnionNode"):
            pos, ang, ref = [0.0] * 3, [0.0] * 3, None
            for c in nd:
                if c.tag == "solid":
                    ref = c.get("ref")
                elif c.tag == "position":
                    pos = _vector(c, ev, LENGTH, "mm")
                elif c.tag == "rotation":
                    ang = _vector(c, ev, ANGLE, "rad")
                elif c.tag == "positionref":
                    pos = list(positions[c.get("ref")])
                elif c.tag == "rotationref":
                    ang = list(rotations[c.get("ref")])
            nodes.append({"solid": _solid(ref, raw, out, ev, positions, rotations, stack), "rot": list(frame_rotation(ang)), "pos": pos})
        if not nodes:
            raise GdmlError(f"multiUnion {clean(name)}: no nodes")
        n = {"type": "G4MultiUnion", "nodes": nodes}
    else:
        raise GdmlError(f"solid {clean(name)}: <{t}> is not supported yet")
    stack.discard(name)
    n["name"] = clean(name)
    out[name] = n
    return n


def _flatten(g):
    """placed volumes, depth first (a mother before its daughters); paths of cleaned physvol names, made unique"""
    def walk(vol_name, parent, prefix, depth):
        if depth > 64:
            raise GdmlError("volumes nested deeper than 64 levels (a volume placed inside itself?)")
        seen = {}
        for pv in g.volumes[vol_name]["physvols"]:
            if pv["volume"] not in g.volumes:
                raise GdmlError(f"physvol {clean(pv['name'])}: unknown volume {pv['volume']}")
            base = _sanitize(clean(pv["name"]) or clean(pv["volume"]))
            k = seen.get(base, 0) + 1
            seen[base] = k
            name = base if k == 1 else f"{base}:{k}"
            v = g.volumes[pv["volume"]]
            R = mT(frame_rotation(pv["rotation"]))          # object rotation F^-1 (an orthogonal matrix: transpose)
            g.placed.append({"path": prefix + [name], "name": name, "volume": clean(v["name"]), "solid": v["solid"],
                             "material": v["material"], "local": Transform(R, tuple(pv["position"])), "parent": parent,
                             "copy": pv["copy"]})
            walk(pv["volume"], len(g.placed) - 1, prefix + [name], depth + 1)
    walk(g.world, None, [], 0)
    # rename duplicate paths that only differ after the suffix was stripped (rare)
    seen = {}
    for p in g.placed:
        key = "/".join(p["path"])
        if key in seen:
            raise GdmlError(f"two placements with the path {key}")
        seen[key] = True


def _sanitize(name):
    s = re.sub(r"[^A-Za-z0-9_.:+-]+", "_", name.strip()).strip("_")
    return s or "volume"


def node_key(node):
    """identical keys = identical geometry"""
    return hashlib.sha256(json.dumps(node, sort_keys=True).encode()).hexdigest()[:16]


def has_tessellated(node):
    if node["type"] == "G4TessellatedSolid":
        return True
    return any(has_tessellated(c) for c in _children(node))


def _children(node):
    t = node["type"]
    if t in ("G4UnionSolid", "G4SubtractionSolid", "G4IntersectionSolid"):
        return [node["a"], node["b"]]
    if t == "G4DisplacedSolid":
        return [node["solid"]]
    if t == "G4MultiUnion":
        return [x["solid"] for x in node["nodes"]]
    return []


def types_used(node, out=None):
    out = out if out is not None else set()
    out.add(node["type"])
    for c in _children(node):
        types_used(c, out)
    return out


# --------------------------------------------------------------------------- tessellated: the facets as a mesh

def facet_triangles(node):
    """the triangles of a G4TessellatedSolid node (absolute coordinates; quads split along 1-3)"""
    tris = []
    for f in node["facets"]:
        v = [list(p) for p in f["v"]]
        if f["rel"]:
            v = [v[0]] + [[v[0][i] + p[i] for i in range(3)] for p in v[1:]]
        tris.append((v[0], v[1], v[2]))
        if len(v) == 4:
            tris.append((v[0], v[2], v[3]))
    return tris


def tessellated_mesh(node):
    from . import cad
    pts, tris = [], []
    for t in facet_triangles(node):
        k = len(pts)
        pts.extend(t)
        tris.append((k, k + 1, k + 2))
    return cad.weld(pts, tris)


# --------------------------------------------------------------------------- exact B-reps (OCCT)

def _trsf(R, t):
    from OCP.gp import gp_Trsf
    T = gp_Trsf()
    T.SetValues(R[0], R[1], R[2], t[0], R[3], R[4], R[5], t[1], R[6], R[7], R[8], t[2])
    return T


def _moved(shape, R, t):
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
    return BRepBuilderAPI_Transform(shape, _trsf(R, t), True).Shape()


def _rotz(shape, deg):
    if deg == 0:
        return shape
    return _moved(shape, rotation_matrix([("Z", deg)]), (0.0, 0.0, 0.0))


def _bool(kind, a, b):
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Common, BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
    op = {"fuse": BRepAlgoAPI_Fuse, "cut": BRepAlgoAPI_Cut, "common": BRepAlgoAPI_Common}[kind](a, b)
    if not op.IsDone():
        raise GdmlError(f"OCCT boolean {kind} failed")
    return op.Shape()


def _revolve_profile(pts, sphi, dphi):
    """the solid of revolution of a closed (r, z) polygon about z, from sphi over dphi (deg)"""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakePolygon
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeRevol
    from OCP.gp import gp_Ax1, gp_Dir, gp_Pnt
    clean_pts = []
    for p in pts:
        if not clean_pts or abs(p[0] - clean_pts[-1][0]) > 1e-12 or abs(p[1] - clean_pts[-1][1]) > 1e-12:
            clean_pts.append(p)
    if len(clean_pts) > 1 and abs(clean_pts[0][0] - clean_pts[-1][0]) < 1e-12 and abs(clean_pts[0][1] - clean_pts[-1][1]) < 1e-12:
        clean_pts.pop()
    poly = BRepBuilderAPI_MakePolygon()
    for r, z in clean_pts:
        poly.Add(gp_Pnt(r, 0, z))
    poly.Close()
    face = BRepBuilderAPI_MakeFace(poly.Wire(), True).Face()
    full = dphi >= 360 - 1e-9
    rev = BRepPrimAPI_MakeRevol(face, gp_Ax1(gp_Pnt(0, 0, 0), gp_Dir(0, 0, 1)), 2 * math.pi if full else math.radians(dphi)).Shape()
    return _rotz(rev, sphi)


def _annulus_sector(rmin, rmax, h, sphi, dphi, z0):
    """a tube: rmin..rmax, z0..z0+h, phi sphi..sphi+dphi"""
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeCylinder
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt
    ax = gp_Ax2(gp_Pnt(0, 0, z0), gp_Dir(0, 0, 1), gp_Dir(1, 0, 0))
    full = dphi >= 360 - 1e-9
    ang = 2 * math.pi if full else math.radians(dphi)
    s = BRepPrimAPI_MakeCylinder(ax, rmax, h, ang).Shape()
    if rmin > 0:
        s = _bool("cut", s, BRepPrimAPI_MakeCylinder(ax, rmin, h, ang).Shape())
    return _rotz(s, sphi)


def _poly_solid(points, faces):
    """a closed polyhedral solid from vertices and (planar) faces given as vertex index lists"""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakePolygon, BRepBuilderAPI_MakeSolid, BRepBuilderAPI_Sewing
    from OCP.gp import gp_Pnt
    from OCP.TopoDS import TopoDS
    sew = BRepBuilderAPI_Sewing(1e-7)
    for f in faces:
        poly = BRepBuilderAPI_MakePolygon()
        for i in f:
            poly.Add(gp_Pnt(*points[i]))
        poly.Close()
        sew.Add(BRepBuilderAPI_MakeFace(poly.Wire(), False).Face())
    sew.Perform()
    return _fix_solid(BRepBuilderAPI_MakeSolid(TopoDS.Shell(sew.SewedShape())).Solid())


def _fix_solid(s):
    """orient a solid outward (a solid made from a shell can come out inside-out)"""
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier
    from OCP.BRepLib import BRepLib
    try:
        BRepLib.OrientClosedSolid_s(s)
    except Exception:
        pass
    return s


def _prism_hexahedron(pt):
    """8 vertices (Geant4's order for G4Trap/G4Trd/G4Para) -> solid"""
    faces = [(0, 2, 3, 1), (4, 5, 7, 6), (0, 1, 5, 4), (2, 6, 7, 3), (0, 4, 6, 2), (1, 3, 7, 5)]
    return _poly_solid(pt, faces)


def _ruled_sections(polys):
    """a solid through closed polygons at increasing z (each a list of (x, y, z)), with ruled (planar) sides"""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakePolygon
    from OCP.BRepOffsetAPI import BRepOffsetAPI_ThruSections
    from OCP.gp import gp_Pnt
    ts = BRepOffsetAPI_ThruSections(True, True, 1e-6)
    for poly in polys:
        w = BRepBuilderAPI_MakePolygon()
        for p in poly:
            w.Add(gp_Pnt(*p))
        w.Close()
        ts.AddWire(w.Wire())
    ts.Build()
    if not ts.IsDone():
        raise GdmlError("OCCT could not build the sections")
    return ts.Shape()


def shape(node):
    """the exact OCCT B-rep of a node, in the solid's own frame"""
    from OCP.BRepPrimAPI import (BRepPrimAPI_MakeBox, BRepPrimAPI_MakeCone, BRepPrimAPI_MakeCylinder, BRepPrimAPI_MakePrism,
                                 BRepPrimAPI_MakeSphere, BRepPrimAPI_MakeTorus)
    from OCP.gp import gp_Ax2, gp_Dir, gp_Pnt, gp_Vec
    t = node["type"]
    if t == "G4Box":
        return BRepPrimAPI_MakeBox(gp_Pnt(-node["dx"], -node["dy"], -node["dz"]), 2 * node["dx"], 2 * node["dy"], 2 * node["dz"]).Shape()
    if t == "G4Tubs":
        return _annulus_sector(node["rmin"], node["rmax"], 2 * node["dz"], node["sphi"], node["dphi"], -node["dz"])
    if t == "G4CutTubs":
        # the infinite tube between two planes through (0, 0, -dz) and (0, 0, +dz) with outward normals low, high
        lo, hi = node["low"], node["high"]
        slope = max(math.hypot(n[0], n[1]) / max(abs(n[2]), 1e-12) for n in (lo, hi))
        ext = node["dz"] + node["rmax"] * slope + 1.0
        s = _annulus_sector(node["rmin"], node["rmax"], 2 * ext, node["sphi"], node["dphi"], -ext)
        for n, z in ((lo, -node["dz"]), (hi, node["dz"])):
            s = _bool("cut", s, _half_space((0.0, 0.0, z), n, 4 * (ext + node["rmax"])))
        return s
    if t == "G4Cons":
        ax = gp_Ax2(gp_Pnt(0, 0, -node["dz"]), gp_Dir(0, 0, 1), gp_Dir(1, 0, 0))
        full = node["dphi"] >= 360 - 1e-9
        ang = 2 * math.pi if full else math.radians(node["dphi"])
        h = 2 * node["dz"]
        def cone(r1, r2):
            if abs(r1 - r2) < 1e-12:
                return BRepPrimAPI_MakeCylinder(ax, r1, h, ang).Shape()
            return BRepPrimAPI_MakeCone(ax, r1, r2, h, ang).Shape()
        s = cone(node["rmax1"], node["rmax2"])
        if node["rmin1"] > 0 or node["rmin2"] > 0:
            s = _bool("cut", s, cone(node["rmin1"], node["rmin2"]))
        return _rotz(s, node["sphi"])
    if t == "G4Polycone":
        z, rmin, rmax = node["z"], node["rmin"], node["rmax"]
        pts = [(rmax[i], z[i]) for i in range(len(z))] + [(rmin[i], z[i]) for i in reversed(range(len(z)))]
        return _revolve_profile(pts, node["sphi"], node["dphi"])
    if t == "G4GenericPolycone":
        return _revolve_profile(list(zip(node["r"], node["z"])), node["sphi"], node["dphi"])
    if t in ("G4Polyhedra", "G4GenericPolyhedra"):
        return _polyhedra(node)
    if t == "G4Sphere":
        return _sphere(node)
    if t == "G4Orb":
        return BRepPrimAPI_MakeSphere(node["r"]).Shape()
    if t == "G4Torus":
        ax = gp_Ax2(gp_Pnt(0, 0, 0), gp_Dir(0, 0, 1), gp_Dir(1, 0, 0))
        full = node["dphi"] >= 360 - 1e-9
        ang = 2 * math.pi if full else math.radians(node["dphi"])
        s = BRepPrimAPI_MakeTorus(ax, node["rtor"], node["rmax"], ang).Shape()
        if node["rmin"] > 0:
            s = _bool("cut", s, BRepPrimAPI_MakeTorus(ax, node["rtor"], node["rmin"], ang).Shape())
        return _rotz(s, node["sphi"])
    if t == "G4Trd":
        dx1, dx2, dy1, dy2, dz = (node[k] for k in ("dx1", "dx2", "dy1", "dy2", "dz"))
        pt = [(-dx1, -dy1, -dz), (dx1, -dy1, -dz), (-dx1, dy1, -dz), (dx1, dy1, -dz),
              (-dx2, -dy2, dz), (dx2, -dy2, dz), (-dx2, dy2, dz), (dx2, dy2, dz)]
        return _prism_hexahedron(pt)
    if t == "G4Trap":
        dz, th, ph = node["dz"], math.radians(node["theta"]), math.radians(node["phi"])
        tc, ts = math.tan(th) * math.cos(ph), math.tan(th) * math.sin(ph)
        ta1, ta2 = math.tan(math.radians(node["alpha1"])), math.tan(math.radians(node["alpha2"]))
        dy1, dx1, dx2, dy2, dx3, dx4 = (node[k] for k in ("dy1", "dx1", "dx2", "dy2", "dx3", "dx4"))
        pt = [(-dz * tc - dy1 * ta1 - dx1, -dz * ts - dy1, -dz), (-dz * tc - dy1 * ta1 + dx1, -dz * ts - dy1, -dz),
              (-dz * tc + dy1 * ta1 - dx2, -dz * ts + dy1, -dz), (-dz * tc + dy1 * ta1 + dx2, -dz * ts + dy1, -dz),
              (dz * tc - dy2 * ta2 - dx3, dz * ts - dy2, dz), (dz * tc - dy2 * ta2 + dx3, dz * ts - dy2, dz),
              (dz * tc + dy2 * ta2 - dx4, dz * ts + dy2, dz), (dz * tc + dy2 * ta2 + dx4, dz * ts + dy2, dz)]
        return _prism_hexahedron(pt)
    if t == "G4Para":
        dx, dy, dz = node["dx"], node["dy"], node["dz"]
        ta = math.tan(math.radians(node["alpha"]))
        th, ph = math.radians(node["theta"]), math.radians(node["phi"])
        tc, ts = math.tan(th) * math.cos(ph), math.tan(th) * math.sin(ph)
        pt = [(x + y * ta + z * tc, y + z * ts, z) for z in (-dz, dz) for y in (-dy, dy) for x in (-dx, dx)]
        return _prism_hexahedron(pt)
    if t == "G4EllipticalTube":
        from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakeWire
        from OCP.gp import gp_Elips
        a, b = node["dx"], node["dy"]
        xdir = gp_Dir(1, 0, 0) if a >= b else gp_Dir(0, 1, 0)
        el = gp_Elips(gp_Ax2(gp_Pnt(0, 0, -node["dz"]), gp_Dir(0, 0, 1), xdir), max(a, b), min(a, b))
        face = BRepBuilderAPI_MakeFace(BRepBuilderAPI_MakeWire(BRepBuilderAPI_MakeEdge(el).Edge()).Wire()).Face()
        return BRepPrimAPI_MakePrism(face, gp_Vec(0, 0, 2 * node["dz"])).Shape()
    if t == "G4Ellipsoid":
        from OCP.BRepBuilderAPI import BRepBuilderAPI_GTransform
        from OCP.gp import gp_GTrsf, gp_Mat, gp_XYZ
        g = gp_GTrsf()
        g.SetVectorialPart(gp_Mat(node["ax"], 0, 0, 0, node["by"], 0, 0, 0, node["cz"]))
        g.SetTranslationPart(gp_XYZ(0, 0, 0))
        s = BRepBuilderAPI_GTransform(BRepPrimAPI_MakeSphere(1.0).Shape(), g, True).Shape()
        big = 4 * max(node["ax"], node["by"], node["cz"])
        if node["zcut1"] != 0 and node["zcut1"] > -node["cz"]:
            s = _bool("cut", s, _half_space((0.0, 0.0, node["zcut1"]), (0.0, 0.0, -1.0), big))
        if node["zcut2"] != 0 and node["zcut2"] < node["cz"]:
            s = _bool("cut", s, _half_space((0.0, 0.0, node["zcut2"]), (0.0, 0.0, 1.0), big))
        return s
    if t == "G4ExtrudedSolid":
        polys = [[(x * sc + x0, y * sc + y0, z) for x, y in node["polygon"]] for z, x0, y0, sc in node["sections"]]
        return _ruled_sections(polys)
    if t == "G4TessellatedSolid":
        from . import cad
        return cad.mesh_shape(tessellated_mesh(node))
    if t in ("G4UnionSolid", "G4SubtractionSolid", "G4IntersectionSolid"):
        a = shape(node["a"])
        b = _moved(shape(node["b"]), node["rot"], node["pos"])
        return _bool({"G4UnionSolid": "fuse", "G4SubtractionSolid": "cut", "G4IntersectionSolid": "common"}[t], a, b)
    if t == "G4DisplacedSolid":
        return _moved(shape(node["solid"]), node["rot"], node["pos"])
    if t == "G4MultiUnion":
        s = None
        for x in node["nodes"]:
            p = _moved(shape(x["solid"]), x["rot"], x["pos"])
            s = p if s is None else _bool("fuse", s, p)
        return s
    raise GdmlError(f"no B-rep for {t}")


def _sphere(node):
    """G4Sphere: rmin..rmax, polar angle stheta..stheta+dtheta (bounded by CONES, unlike OCCT's latitude-limited
    sphere, whose zone is bounded by planes), phi sphi..sphi+dphi: the revolution of its exact (r, z) profile"""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakeWire
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeRevol
    from OCP.GC import GC_MakeArcOfCircle
    from OCP.gp import gp_Ax1, gp_Dir, gp_Pnt
    rmin, rmax = node["rmin"], node["rmax"]
    t1, t2 = math.radians(node["stheta"]), math.radians(min(node["stheta"] + node["dtheta"], 180.0))
    P = lambda r, t: gp_Pnt(r * math.sin(t), 0.0, r * math.cos(t))
    arc = lambda r, a, b: BRepBuilderAPI_MakeEdge(GC_MakeArcOfCircle(P(r, a), P(r, (a + b) / 2), P(r, b)).Value()).Edge()
    line = lambda p, q: BRepBuilderAPI_MakeEdge(p, q).Edge()
    w = BRepBuilderAPI_MakeWire()
    w.Add(arc(rmax, t1, t2))
    if rmin > 0:
        w.Add(line(P(rmax, t2), P(rmin, t2)))
        w.Add(arc(rmin, t2, t1))
        w.Add(line(P(rmin, t1), P(rmax, t1)))
    else:
        origin = gp_Pnt(0, 0, 0)
        w.Add(line(P(rmax, t2), origin))
        w.Add(line(origin, P(rmax, t1)))
    face = BRepBuilderAPI_MakeFace(w.Wire(), True).Face()
    full = node["dphi"] >= 360 - 1e-9
    rev = BRepPrimAPI_MakeRevol(face, gp_Ax1(gp_Pnt(0, 0, 0), gp_Dir(0, 0, 1)), 2 * math.pi if full else math.radians(node["dphi"])).Shape()
    return _rotz(rev, node["sphi"])


def _half_space(point, normal, size):
    """a big box on the side of the plane (point, normal) that the normal points to"""
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.gp import gp_Pnt
    n = [c / math.sqrt(sum(x * x for x in normal)) for c in normal]
    box = BRepPrimAPI_MakeBox(gp_Pnt(-size, -size, 0), 2 * size, 2 * size, size).Shape()   # z >= 0
    # rotate +z onto n, then move to the point
    z = (0.0, 0.0, 1.0)
    c = sum(a * b for a, b in zip(z, n))
    v = (z[1] * n[2] - z[2] * n[1], z[2] * n[0] - z[0] * n[2], z[0] * n[1] - z[1] * n[0])
    s = math.sqrt(sum(x * x for x in v))
    if s < 1e-15:
        R = I3 if c > 0 else (1.0, 0.0, 0.0, 0.0, -1.0, 0.0, 0.0, 0.0, -1.0)
    else:
        k = [x / s for x in v]
        ang = math.atan2(s, c)
        ca, sa = math.cos(ang), math.sin(ang)
        K = (0.0, -k[2], k[1], k[2], 0.0, -k[0], -k[1], k[0], 0.0)
        KK = mmul(K, K)
        R = tuple((1.0 if i in (0, 4, 8) else 0.0) + sa * K[i] + (1 - ca) * KK[i] for i in range(9))
    return _moved(box, R, point)


def _polyhedra(node):
    """G4Polyhedra (z planes with radii to the flat sides) or G4GenericPolyhedra (corner (r, z) points)"""
    ns, sphi, dphi = node["nside"], node["sphi"], node["dphi"]
    full = dphi >= 360 - 1e-9
    step = dphi / ns
    angles = [math.radians(sphi + k * step) for k in range(ns + (0 if full else 1))]

    def ring(r, z):
        pts = [(r * math.cos(a), r * math.sin(a), z) for a in angles]
        if not full:
            pts.append((0.0, 0.0, z))
        return pts
    if node["type"] == "G4Polyhedra":
        conv = 1.0 / math.cos(math.radians(step / 2))        # flat-side distance -> corner radius
        outer = _ruled_sections([ring(r * conv, z) for z, r in zip(node["z"], node["rmax"])])
        if any(r > 0 for r in node["rmin"]):
            outer = _bool("cut", outer, _ruled_sections([ring(max(r, 1e-9) * conv, z) for z, r in zip(node["z"], node["rmin"])]))
        return outer
    raise GdmlError("G4GenericPolyhedra has no B-rep yet")
