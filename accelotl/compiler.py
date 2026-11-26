"""The .acc compiler: source text -> model (parts, materials, imports, ...) -> scene.

The scene is what the GUI draws; from milestone 2 on the same model is written as
GDML + macro for the Geant4 runner, so viewer and simulation cannot disagree.
Every placement remembers where it came from in the source (statement, line, and
for CAD parts the import and the part path), which is what GUI edits use.
"""
import base64
import fnmatch
import math
import os
import time

from . import cad, expr, materials, syntax
from .expr import ExprError, fmt
from .geom import I3, Transform, rotation_matrix, rotation_string, mvec, mmul, mT
from .syntax import Diagnostic

SHAPES = {
    # shape: (required keys, optional keys with defaults)
    "box": (("size",), {}),
    "tubs": (("rOut", "length"), {"rIn": "0", "phi0": "0", "dphi": "360"}),
    "cons": (("rOut1", "rOut2", "length"), {"rIn1": "0", "rIn2": "0", "phi0": "0", "dphi": "360"}),
    "sphere": (("rOut",), {"rIn": "0", "phi0": "0", "dphi": "360", "theta0": "0", "dtheta": "180"}),
    "polycone": (("z", "rOut"), {"rIn": None, "phi0": "0", "dphi": "360"}),
}
PLACEMENT_KEYS = {"position", "rotation", "material", "color", "enabled", "sensitive"}
IMPORT_KEYS = {"name", "tol", "angtol", "mode", "material", "color", "position", "rotation", "units", "sha", "cad", "sensitive"}
OVERRIDE_KEYS = {"material", "color", "mode", "tol", "angtol", "offset", "rotate", "enabled", "sensitive"}
SENSITIVE = ("none", "edep")
MODES = ("auto", "exact", "mesh")
DEFAULT_TOL = 0.01           # mm
DEFAULT_ANGTOL = 20.0        # deg
CACHE_VERSION = 4


class CompileError(Exception):
    pass


# --------------------------------------------------------------------------- CAD cache

class CadCache:
    """Keeps STEP/STL reads and meshes in memory and on disk (<dir>/.accelotl/cache)."""

    def __init__(self, cache_dir=None):
        self.cache_dir = cache_dir
        self.files = {}      # abs path -> (mtime, size, digest, solids|mesh, warnings, read_seconds)
        self.meshes = {}     # key -> (Mesh, report)
        self.recognized = {}
        self.tolerances = {}

    def read(self, path, fmt_, scale):
        st = os.stat(path)
        key = (path, scale)
        hit = self.files.get(key)
        if hit and hit[0] == st.st_mtime and hit[1] == st.st_size:
            return hit
        t = time.time()
        digest = cad.file_digest(path)
        if fmt_ == "step":
            if not cad.ocp_available():
                raise CompileError("STEP import needs OpenCASCADE: pip install cadquery-ocp-novtk")
            data, warns = cad.read_step(path)
        else:
            data, warns = cad.read_stl(path, scale), []
        entry = (st.st_mtime, st.st_size, digest, data, warns, time.time() - t)
        self.files[key] = entry
        return entry

    def mesh(self, digest, solid, tol, angtol):
        """-> (simulation Mesh, report, display Mesh or None)"""
        import json
        key = f"v{CACHE_VERSION}-{digest[:16]}-{solid.shape_key.replace(':', '_').replace('#', '_')}-{tol:g}-{angtol:g}"
        if key in self.meshes:
            return self.meshes[key]
        if self.cache_dir:
            mp, rp, vp = (os.path.join(self.cache_dir, key + s) for s in (".mesh", ".json", ".view.mesh"))
            if os.path.exists(mp) and os.path.exists(rp):
                with open(rp) as f:
                    rep = json.load(f)
                view = cad.load_mesh(vp) if os.path.exists(vp) else None
                self.meshes[key] = (cad.load_mesh(mp), rep, view)
                return self.meshes[key]
        t = time.time()
        mesh, rep, view = cad.tessellate(solid.shape, tol, angtol)
        rep["seconds"] = time.time() - t
        rep["brep_volume"] = cad.brep_volume(solid.shape)
        rep["mesh_volume"] = mesh.volume()
        self.meshes[key] = (mesh, rep, view)
        if self.cache_dir:
            os.makedirs(self.cache_dir, exist_ok=True)
            cad.save_mesh(mp, mesh)
            if view is not None:
                cad.save_mesh(vp, view)
            with open(rp, "w") as f:
                json.dump(rep, f)
        return self.meshes[key]

    def brep_tolerance(self, digest, solid):
        key = (digest, solid.shape_key)
        if key not in self.tolerances:
            self.tolerances[key] = cad.brep_tolerance(solid.shape)
        return self.tolerances[key]

    def recognize(self, digest, solid):
        key = (digest, solid.shape_key)
        if key not in self.recognized:
            self.recognized[key] = cad.recognize(solid.shape)
        return self.recognized[key]


# --------------------------------------------------------------------------- model

class Placement:
    def __init__(self, **kw):
        self.__dict__.update(kw)


class Model:
    def __init__(self):
        self.params, self.overrides_cli = {}, {}
        self.materials = {}       # user-defined: name -> dict
        self.world = {"material": "G4_Galactic", "size": None, "margin": 50.0, "line": 0}
        self.solids = {}          # key -> scene solid dict (+ "_mesh"/"_shape" for exports)
        self.placements = []
        self.imports = []
        self.fieldmaps, self.beams, self.physics, self.output, self.run = [], [], None, None, None
        self.diagnostics = []


def compile_text(text, path, params=None, cache=None):
    """-> Model. Never raises for problems in the input: they become diagnostics."""
    m = Model()
    base = os.path.dirname(os.path.abspath(path))
    cache = cache or CadCache()
    stmts, diags = syntax.parse(text)
    m.diagnostics.extend(diags)
    m.overrides_cli = dict(params or {})
    m.params.update(m.overrides_cli)

    def diag(sev, node, msg):
        if isinstance(node, syntax.Arg):
            m.diagnostics.append(Diagnostic(sev, node.line, node.col, msg, node.col + (node.end - node.start)))
        else:
            m.diagnostics.append(Diagnostic(sev, node.line, 1, msg, 200))

    def num(st, key, default=None, required=True):
        a = st.get(key)
        if a is None:
            if default is not None:
                return expr.evaluate(default, m.params)
            if required:
                raise ExprError(f"'{st.command}' needs {key}=")
            return None
        try:
            return expr.evaluate(a.value, m.params)
        except ExprError as e:
            raise ExprError(f"{key}: {e}") from None

    def vec(st, key, n, default=None):
        a = st.get(key)
        if a is None:
            return default
        try:
            return expr.vector(a.value, m.params, n)
        except ExprError as e:
            raise ExprError(f"{key}: {e}") from None

    def transform_of(st, pos_key="position", rot_key="rotation"):
        p = vec(st, pos_key, 3, [0.0, 0.0, 0.0])
        a = st.get(rot_key)
        R = rotation_matrix(expr.rotation_ops(a.value, m.params)) if a else I3
        return Transform(R, p)

    def color_of(st, default):
        a = st.get("color")
        if a is None:
            return default
        v = a.value.strip()
        if v.startswith("#") and len(v) in (7, 9):
            c = [int(v[i:i + 2], 16) / 255 for i in range(1, len(v), 2)]
        else:
            c = expr.vector(v, m.params)
        if len(c) == 3:
            c.append(1.0)
        if len(c) != 4 or any(x < 0 or x > 1 for x in c):
            raise ExprError("color: r,g,b[,a] between 0 and 1, or #rrggbb")
        return c

    def check_keys(st, allowed):
        for a in st.args:
            if a.key is not None and a.key not in allowed:
                diag("error", a, f"'{st.command}' has no attribute '{a.key}'")

    names_seen = {}
    overrides = []            # (statement, pattern)
    pending_imports = []
    for idx, st in enumerate(stmts):
        cmd = st.command
        try:
            if cmd == "param":
                for a in st.args:
                    if a.key is None:
                        diag("error", a, "param takes name=value pairs"); continue
                    if a.key in m.overrides_cli:
                        continue            # command-line values win
                    m.params[a.key] = expr.evaluate_param(a.value, m.params)
            elif cmd == "world":
                check_keys(st, {"material", "size", "margin"})
                m.world.update(material=st.value("material", "G4_Galactic"), line=st.line,
                               size=vec(st, "size", 3), margin=num(st, "margin", "50"))
            elif cmd == "material":
                _material(st, m, diag)
            elif cmd in ("part", "virtualdetector"):
                pos = st.positional
                if len(pos) < 2:
                    raise ExprError(f"{cmd} NAME SHAPE key=value ...")
                name, shape = pos[0].value, pos[1].value
                if name in names_seen:
                    diag("error", pos[0], f"name '{name}' is already used on line {names_seen[name]}"); continue
                names_seen[name] = st.line
                if shape not in SHAPES:
                    diag("error", pos[1], f"unknown shape '{shape}' (one of {', '.join(SHAPES)})"); continue
                req, opt = SHAPES[shape]
                check_keys(st, PLACEMENT_KEYS | set(req) | set(opt))
                solid = _shape_solid(shape, st, num, vec, m.params)
                key = f"{name}#{_signature(solid)}"     # content-addressed: the GUI caches solids by key
                m.solids[key] = solid
                group = "detectors" if cmd == "virtualdetector" else "solids"
                mat = st.value("material", m.world["material"] if cmd == "virtualdetector" else None)
                en = st.get("enabled")
                sens = "virtual" if cmd == "virtualdetector" else st.value("sensitive", "none")
                if sens not in SENSITIVE + ("virtual",):
                    diag("error", st.get("sensitive"), f"sensitive: one of {', '.join(SENSITIVE)}"); sens = "none"
                m.placements.append(Placement(
                    id=name, name=name, kind=shape, group=group, line=st.line, solid=key, sensitive=sens,
                    transform=transform_of(st), material=mat,
                    color=color_of(st, [0.2, 0.75, 0.95, 0.35] if group == "detectors" else [0.62, 0.66, 0.72, 1.0]),
                    enabled=(expr.evaluate(en.value, m.params) != 0) if en else True,
                    source={"type": "statement", "command": cmd, "name": name, "line": st.line,
                            "args": {a.key: a.value for a in st.args if a.key}},
                    rep=dict({"mode": "exact", "type": shape}, **primitive_measures(solid)), cad=None))
            elif cmd == "import":
                check_keys(st, IMPORT_KEYS)
                pending_imports.append(st)
            elif cmd == "override":
                check_keys(st, OVERRIDE_KEYS)
                if not st.positional:
                    raise ExprError("override PATTERN key=value ... (PATTERN: import/part/path, * and ? allowed)")
                overrides.append(st)
            elif cmd == "fieldmap":
                pos = st.positional
                m.fieldmaps.append({"name": pos[0].value if pos else f"fieldmap{len(m.fieldmaps) + 1}",
                                    "file": expr.substitute(st.value("file", ""), m.params),
                                    "scale": num(st, "scale", "1"), "transform": transform_of(st), "line": st.line})
                f = m.fieldmaps[-1]["file"]
                if f and not os.path.exists(os.path.join(base, f)):
                    diag("warning", st.get("file"), f"field map '{f}' not found")
            elif cmd == "beam":
                check_keys(st, BEAM_KEYS)
                if m.beams:
                    diag("error", st, f"only one beam per file (the first is on line {m.beams[0]['line']})"); continue
                m.beams.append(_beam(st, m, base, num, vec, diag))
            elif cmd == "physics":
                check_keys(st, {"stepmax"})
                sm = num(st, "stepmax", required=False)
                if sm is not None and sm <= 0:
                    raise ExprError("stepmax must be > 0 (mm)")
                m.physics = {"list": st.positional[0].value if st.positional else "FTFP_BERT", "stepmax": sm, "line": st.line}
            elif cmd == "output":
                check_keys(st, {"dir", "virtual", "edep"})
                m.output = {"dir": expr.substitute(st.value("dir", ""), m.params) or None, "line": st.line,
                            "virtual": num(st, "virtual", "1") != 0, "edep": num(st, "edep", "1") != 0}
            elif cmd == "run":
                check_keys(st, {"events", "threads", "seed", "tracks"})
                ev, th, tr = num(st, "events", "1000"), num(st, "threads", "1"), num(st, "tracks", "20")
                seed = num(st, "seed", required=False)
                if ev < 0 or th < 1 or tr < 0 or any(x != int(x) for x in (ev, th, tr)):
                    raise ExprError("run: events >= 0, threads >= 1 and tracks >= 0 must be integers")
                m.run = {"events": int(ev), "threads": int(th), "tracks": int(tr), "seed": None if seed is None else int(seed), "line": st.line}
            else:
                diag("error", st, f"unknown command '{cmd}'")
        except ExprError as e:
            diag("error", st, str(e))

    for st in pending_imports:
        try:
            _import(st, m, base, cache, overrides, names_seen, diag, num, vec, transform_of, color_of)
        except (ExprError, CompileError, ValueError, OSError) as e:
            diag("error", st, str(e))
    for imp in m.imports:
        if imp["coarse_cad"]:
            m.diagnostics.append(Diagnostic("warning", imp["line"], 1,
                f"'{imp['id']}': {imp['coarse_cad']} of {imp['parts']} parts carry B-rep tolerances coarser than tol "
                f"(up to {imp['max_brep_tolerance']:.4f} mm): the CAD file itself is not more accurate than that", 200))
    for st in overrides:
        if not st.__dict__.get("_used"):
            diag("warning", st.positional[0], f"override '{st.positional[0].value}' matches no imported part")

    # materials: every solid needs a known one (precision: no silent vacuum)
    missing = [p for p in m.placements if p.material is None and p.enabled]
    for p in m.placements:
        if p.material is not None and not materials.is_known(p.material, m.materials):
            m.diagnostics.append(Diagnostic("error", p.line, 1, f"'{p.id}': unknown material '{p.material}'", 200))
            p.material_error = True
    if missing:
        by_line = {}
        for p in missing:
            by_line.setdefault(p.line, []).append(p.id)
        for line, ids in by_line.items():
            more = f" and {len(ids) - 3} more" if len(ids) > 3 else ""
            m.diagnostics.append(Diagnostic("error", line, 1, f"no material for {', '.join(ids[:3])}{more} (set material=, or Ctrl+Shift+Click in the GUI)", 200))
    if not materials.is_known(m.world["material"], m.materials):
        m.diagnostics.append(Diagnostic("error", m.world["line"] or 1, 1, f"unknown world material '{m.world['material']}'", 200))
    _world_box(m)
    return m


def placement_bounds(p, m):
    """Global axis-aligned bounds of a placement (from its exact local bounds)."""
    b = p.rep.get("bounds_local")
    if not b:
        s = m.solids[p.solid]
        b = s["_mesh"].bounds() if "_mesh" in s else None
    if not b:
        return None
    pts = [p.transform.apply((x, y, z)) for x in (b[0], b[3]) for y in (b[1], b[4]) for z in (b[2], b[5])]
    return [min(q[i] for q in pts) for i in range(3)] + [max(q[i] for q in pts) for i in range(3)]


def _world_box(m):
    """World half-lengths (centred at the origin): the given size, or everything + margin. Primaries must start inside."""
    lo, hi = [0.0] * 3, [0.0] * 3
    for p in m.placements:
        if not p.enabled:
            continue
        b = placement_bounds(p, m)
        if b:
            lo = [min(lo[i], b[i]) for i in range(3)]; hi = [max(hi[i], b[i + 3]) for i in range(3)]
    for b in m.beams:
        if b.get("position"):
            lo = [min(lo[i], b["position"][i]) for i in range(3)]; hi = [max(hi[i], b["position"][i]) for i in range(3)]
    need = [max(abs(lo[i]), abs(hi[i])) for i in range(3)]
    if m.world.get("size"):
        half = [s / 2 for s in m.world["size"]]
        if any(n > h for n, h in zip(need, half)):
            m.diagnostics.append(Diagnostic("error", m.world["line"] or 1, 1,
                f"world size {', '.join(fmt(2 * h) for h in half)} mm does not contain the geometry and beam "
                f"(needs at least {', '.join(fmt(round(2 * n, 3)) for n in need)} mm)", 200))
    else:
        half = [n + m.world.get("margin", 50.0) for n in need]
    m.world["half"] = half
    for b in m.beams:
        if b.get("type") == "file" and b.get("position") and b.get("preview_max"):
            mx = b["preview_max"]
            if any(abs(mx[i]) > half[i] for i in range(3)):
                m.diagnostics.append(Diagnostic("error", b["line"], 1, "beam particles start outside the world (Geant4 crashes on this); enlarge the world", 200))


def _material(st, m, diag):
    pos = st.positional
    if not pos:
        raise ExprError("material NAME density=g/cm3 elements=Sym:count,... | fractions=ref:mass,...")
    name = pos[0].value
    if name in materials.nist():
        diag("error", pos[0], f"'{name}' is a NIST material name; choose another name")
        return
    dens = expr.evaluate(st.value("density", ""), m.params) if st.get("density") else None
    if dens is None or dens <= 0:
        raise ExprError("material needs density= (g/cm3) > 0")
    comp, kind = [], None
    for key in ("elements", "fractions"):
        a = st.get(key)
        if a:
            if kind:
                raise ExprError("use either elements= or fractions=")
            kind = key
            for item in expr.split_top(a.value):
                if ":" not in item:
                    raise ExprError(f"{key}: '{item}' should be name:amount")
                ref, amount = item.split(":", 1)
                ref = ref.strip()
                amount = expr.evaluate(amount, m.params)
                if key == "elements" and ref not in materials.ELEMENTS:
                    raise ExprError(f"unknown element '{ref}'")
                if key == "fractions" and not materials.is_known(ref, m.materials) and ref not in materials.ELEMENTS:
                    raise ExprError(f"unknown material or element '{ref}' in fractions")
                comp.append((ref, amount))
    if not comp:
        raise ExprError("material needs elements= or fractions=")
    if kind == "fractions":
        s = sum(a for _, a in comp)
        if abs(s - 1) > 1e-6:
            raise ExprError(f"mass fractions sum to {fmt(s)}, not 1")
    m.materials[name] = {"name": name, "density": dens, kind: comp, "state": st.value("state", "solid"), "line": st.line}


def _shape_solid(shape, st, num, vec, params):
    if shape == "box":
        s = vec(st, "size", 3)
        if min(s) <= 0:
            raise ExprError("box size must be > 0")
        return {"kind": "box", "width": s[0], "height": s[1], "length": s[2]}
    if shape == "tubs":
        return {"kind": "tubs", "innerRadius": num(st, "rIn", "0"), "outerRadius": num(st, "rOut"), "length": num(st, "length"),
                "initialPhi": num(st, "phi0", "0"), "finalPhi": num(st, "phi0", "0") + num(st, "dphi", "360")}
    if shape == "cons":
        L = num(st, "length")
        r = [num(st, "rIn1", "0"), num(st, "rIn2", "0")]
        R = [num(st, "rOut1"), num(st, "rOut2")]
        return {"kind": "polycone", "z": [-L / 2, L / 2], "innerRadius": r, "outerRadius": R, "cons": True,
                "initialPhi": num(st, "phi0", "0"), "finalPhi": num(st, "phi0", "0") + num(st, "dphi", "360")}
    if shape == "sphere":
        return {"kind": "sphere", "innerRadius": num(st, "rIn", "0"), "outerRadius": num(st, "rOut"),
                "initialPhi": num(st, "phi0", "0"), "finalPhi": num(st, "phi0", "0") + num(st, "dphi", "360"),
                "initialTheta": num(st, "theta0", "0"), "finalTheta": num(st, "theta0", "0") + num(st, "dtheta", "180")}
    if shape == "polycone":
        z = expr.vector(st.value("z"), params)
        ro = expr.vector(st.value("rOut"), params)
        ri = expr.vector(st.value("rIn"), params) if st.get("rIn") else [0.0] * len(z)
        if not (len(z) == len(ro) == len(ri)) or len(z) < 2:
            raise ExprError("polycone: z, rOut (and rIn) need the same number (>= 2) of values")
        if any(b < a for a, b in zip(z, z[1:])):
            raise ExprError("polycone: z must not decrease")
        return {"kind": "polycone", "z": z, "innerRadius": ri, "outerRadius": ro,
                "initialPhi": num(st, "phi0", "0"), "finalPhi": num(st, "phi0", "0") + num(st, "dphi", "360")}
    raise ExprError(f"unknown shape {shape}")


BEAM_KEYS = {"file", "first", "last", "scale", "particle", "momentum", "energy", "position", "direction"}


def _beam(st, m, base, num, vec, diag):
    f = expr.substitute(st.value("file", ""), m.params)
    if not f:   # a particle gun
        if not st.get("particle"):
            diag("error", st, "beam needs file= (BLTrackFile: x y z Px Py Pz t PDGid EventID TrackID ParentID Weight [Sx Sy Sz]) "
                              "or particle= with momentum= (MeV/c) or energy= (kinetic, MeV)")
            return {"type": "gun", "line": st.line, "position": None, "direction": None, "n": 0}
        if bool(st.get("momentum")) == bool(st.get("energy")):
            raise ExprError("beam particle=: give exactly one of momentum= (MeV/c) or energy= (kinetic MeV)")
        pos = vec(st, "position", 3, [0.0, 0.0, 0.0])
        d = vec(st, "direction", 3, [0.0, 0.0, 1.0])
        L = math.sqrt(sum(x * x for x in d))
        if L == 0:
            raise ExprError("direction must not be zero")
        return {"type": "gun", "particle": st.value("particle"), "momentum": num(st, "momentum", required=False),
                "energy": num(st, "energy", required=False), "position": pos, "direction": [x / L for x in d], "line": st.line, "n": 1}
    scale = num(st, "scale", "1")
    first, last = num(st, "first", required=False), num(st, "last", required=False)
    b = {"type": "file", "file": f, "path": os.path.normpath(os.path.join(base, f)), "first": None if first is None else int(first),
         "last": None if last is None else int(last), "scale": scale, "line": st.line, "position": None, "direction": None, "n": 0}
    path = b["path"]
    if not os.path.exists(path):
        diag("warning", st.get("file"), f"beam file '{f}' not found")
        return b
    pscale, pts = 1.0, []
    with open(path, errors="replace") as fh:          # a preview: the first particles, for the arrow
        for i, line in enumerate(fh):
            w = line.split()
            if i < 3 and line.startswith("#") and len(w) > 1 and w[1] in ("cm", "m"):
                pscale = 10.0 if w[1] == "cm" else 1000.0
            if not w or line.lstrip().startswith("#"):
                continue
            try:
                v = [float(x) for x in w[:6]]
            except ValueError:
                continue
            if len(v) == 6:
                pts.append(v)
            if len(pts) >= 200:
                break
    if pts:
        n = len(pts)
        c = [sum(p[i] for p in pts) / n * pscale for i in range(3)]
        d = [sum(p[i] for p in pts) / n for i in range(3, 6)]
        L = math.sqrt(sum(x * x for x in d)) or 1.0
        b.update(position=c, direction=[x / L for x in d], n=n, mean_momentum=L * scale,
                 preview_max=[max(abs(p[i]) for p in pts) * pscale for i in range(3)])
    return b


def _import(st, m, base, cache, overrides, names_seen, diag, num, vec, transform_of, color_of):
    if not st.positional:
        raise ExprError("import FILE [name=] [tol=] [mode=auto|exact|mesh] [material=] ...")
    rel = expr.substitute(st.positional[0].value, m.params)
    path = os.path.normpath(os.path.join(base, rel))
    if not os.path.exists(path):
        raise ExprError(f"file '{rel}' not found")
    ext = os.path.splitext(path)[1].lower()
    fmt_ = "step" if ext in (".step", ".stp") else "stl" if ext == ".stl" else None
    if fmt_ is None:
        raise ExprError("import supports .step/.stp and .stl files")
    iname = st.value("name") or os.path.splitext(os.path.basename(path))[0]
    iname = cad._sanitize(iname)
    if iname in names_seen:
        raise ExprError(f"name '{iname}' is already used on line {names_seen[iname]} (give the import a name=)")
    names_seen[iname] = st.line
    tol = num(st, "tol", fmt(DEFAULT_TOL))
    angtol = num(st, "angtol", fmt(DEFAULT_ANGTOL))
    mode = st.value("mode", "auto")
    if mode not in MODES:
        raise ExprError(f"mode: one of {', '.join(MODES)}")
    if tol <= 0:
        raise ExprError("tol must be > 0 (mm)")
    units = st.value("units", "mm")
    scale = {"mm": 1.0, "cm": 10.0, "m": 1000.0, "inch": 25.4, "um": 1e-3}.get(units)
    if scale is None:
        raise ExprError("units: mm, cm, m, inch or um (STL files carry no unit)")
    T_imp = transform_of(st)
    mtime, size, digest, data, warns, secs = cache.read(path, fmt_, scale)
    pin = st.get("sha")
    pin_ok = None
    if pin:
        pin_ok = digest.startswith(pin.value.lower())
        if not pin_ok:
            diag("error", pin, f"'{rel}' changed since it was pinned (sha {pin.value} -> {digest[:12]}); review the change in the CAD tab")
    for w in warns:
        diag("warning", st, w)
    imp = {"id": iname, "file": rel, "abs": path, "format": fmt_, "sha": digest, "pinned": pin.value if pin else None,
           "pin_ok": pin_ok, "line": st.line, "tol": tol, "angtol": angtol, "mode": mode, "mtime": mtime, "size": size,
           "read_seconds": secs, "cad": st.value("cad"), "transform": T_imp.as_dict(), "parts": 0,
           "ntri": 0, "worst_deviation": 0.0, "tol_misses": 0, "not_watertight": 0, "exact": 0, "max_dvol_pct": 0.0,
           "max_brep_tolerance": 0.0, "coarse_cad": 0}
    m.imports.append(imp)
    default_mat = st.value("material")
    default_color = None
    try:
        default_color = color_of(st, None)
    except ExprError as e:
        diag("error", st.get("color"), str(e))

    if fmt_ == "stl":
        solids = [cad.CadSolid([iname], iname, None, Transform(), None, "stl")]
    else:
        solids = data
    for sol in solids:
        pid = iname + "/" + "/".join(sol.path) if fmt_ == "step" else iname
        # overrides, in file order (later ones win)
        o = {}
        for ost in overrides:
            pat = expr.substitute(ost.positional[0].value, m.params)
            if pat == pid or fnmatch.fnmatchcase(pid, pat):
                ost._used = True
                for a in ost.args:
                    if a.key:
                        o[a.key] = (a, ost)
        def ov(key, default=None):
            return o[key][0].value if key in o else default
        try:
            ptol = expr.evaluate(ov("tol"), m.params) if "tol" in o else tol
            pang = expr.evaluate(ov("angtol"), m.params) if "angtol" in o else angtol
        except ExprError as e:
            diag("error", o.get("tol", o.get("angtol"))[0], str(e)); ptol, pang = tol, angtol
        pmode = ov("mode", mode)
        if pmode not in MODES:
            diag("error", o["mode"][0], f"mode: one of {', '.join(MODES)}"); pmode = mode
        material = ov("material", default_mat)
        color = list(sol.color) + [1.0] if sol.color else [0.7, 0.72, 0.76, 1.0]
        if default_color:
            color = default_color
        if "color" in o:
            try:
                color = color_of(o["color"][1], color)
            except ExprError as e:
                diag("error", o["color"][0], str(e))
        enabled = True
        if "enabled" in o:
            enabled = expr.evaluate(ov("enabled"), m.params) != 0
        sens = ov("sensitive", st.value("sensitive", "none"))
        if sens not in SENSITIVE:
            diag("error", o["sensitive"][0] if "sensitive" in o else st.get("sensitive"), f"sensitive: one of {', '.join(SENSITIVE)}"); sens = "none"
        # representation
        rep, solid_key, T_local = None, None, Transform()
        if fmt_ == "stl":
            mesh = data
            V = mesh.volume()
            rep = {"mode": "mesh", "type": "stl", "ntri": mesh.ntri, "watertight": mesh.watertight(),
                   "deviation": 0.0, "tol_met": True, "mesh_volume": V, "brep_volume": None,
                   "note": "STL triangles are used as they are (the file carries no exact geometry)"}
            solid_key = f"{iname}:{digest[:12]}:stl"
            m.solids.setdefault(solid_key, _mesh_solid(mesh))
            m.solids[solid_key]["_mesh"] = mesh
            pivot_local = _bounds_centre(mesh.bounds())
            rep.update(volume=V, bounds_local=mesh.bounds())
        else:
            prim = cache.recognize(digest, sol) if pmode in ("auto", "exact") else None
            if pmode == "exact" and prim is None:
                diag("error", o["mode"][0] if "mode" in o else st, f"'{pid}' is not a box or a tube (the shapes recognised so far); use mode=auto or mesh")
            if prim:
                solid_key = f"{iname}:{digest[:12]}:{sol.shape_key}:exact"
                if prim["kind"] == "box":
                    sd = {"kind": "box", "width": prim["size"][0], "height": prim["size"][1], "length": prim["size"][2]}
                else:
                    sd = {"kind": "tubs", "innerRadius": prim["rIn"], "outerRadius": prim["rOut"], "length": prim["length"], "initialPhi": 0, "finalPhi": 360}
                m.solids.setdefault(solid_key, sd)
                m.solids[solid_key]["_shape"] = sol.shape
                T_local = prim["frame"]
                rep = {"mode": "exact", "type": prim["kind"], "brep_volume": prim["volume"], "deviation": 0.0, "tol_met": True,
                       "volume": prim["volume"], "bounds_local": primitive_measures(sd)["bounds_local"],
                       "note": "recognised as an exact Geant4 primitive (volume and bounds checked against the B-rep)"}
            else:
                mesh, mrep, view = cache.mesh(digest, sol, ptol, pang)
                solid_key = f"{iname}:{digest[:12]}:{sol.shape_key}:{ptol:g}:{pang:g}"
                if solid_key not in m.solids:
                    m.solids[solid_key] = _mesh_solid(view or mesh)
                    m.solids[solid_key]["display_only"] = view is not None
                m.solids[solid_key]["_mesh"] = mesh
                m.solids[solid_key]["_shape"] = sol.shape
                rep = dict(mrep, mode="mesh", type="tessellated")
            bl = cad.brep_bounds(sol.shape)
            pivot_local = _bounds_centre(bl)
            if rep["mode"] == "mesh":
                rep.update(volume=rep.get("brep_volume"), bounds_local=bl)
            rep["brep_tolerance"] = cache.brep_tolerance(digest, sol)
        # placement: import frame <- CAD placement (+ override offset/rotate about the part's centre)
        C = sol.transform
        pivot = C.apply(pivot_local)
        F = C
        offset_txt, rotate_txt = ov("offset"), ov("rotate")
        try:
            if offset_txt or rotate_txt:
                Rr = rotation_matrix(expr.rotation_ops(rotate_txt, m.params)) if rotate_txt else I3
                off = expr.vector(offset_txt, m.params, 3) if offset_txt else [0.0, 0.0, 0.0]
                Tc = Transform.translation(pivot)
                F = Transform.translation(off) @ Tc @ Transform(Rr) @ Tc.inverse() @ C
        except ExprError as e:
            diag("error", (o.get("offset") or o.get("rotate"))[0], str(e))
        G = T_imp @ F @ T_local
        deviates = bool(offset_txt or rotate_txt)
        dv = None
        if rep.get("brep_volume") and rep.get("mesh_volume"):
            dv = 100 * (rep["mesh_volume"] - rep["brep_volume"]) / rep["brep_volume"]
            rep["dvol_pct"] = dv
        m.placements.append(Placement(
            id=pid, name=pid.split("/")[-1], kind=rep["type"], group="solids", line=st.line, solid=solid_key, sensitive=sens,
            transform=G, material=material, color=color, enabled=enabled,
            source={"type": "cad", "import": iname, "line": st.line,
                    "override_lines": sorted({ost.line for (_, ost) in o.values()})},
            rep=rep,
            cad={"import": iname, "path": "/".join(sol.path) if fmt_ == "step" else "", "product": sol.name,
                 "cad_transform": C.as_dict(), "import_transform": T_imp.as_dict(), "local_frame": T_local.as_dict(),
                 "pivot": list(pivot), "pivot_global": list(T_imp.apply(pivot)),
                 "offset": offset_txt, "rotate": rotate_txt, "deviates": deviates,
                 "mode": pmode, "tol": ptol, "enabled_override": "enabled" in o}))
        imp["parts"] += 1
        bt = rep.get("brep_tolerance")
        if bt is not None:
            imp["max_brep_tolerance"] = max(imp["max_brep_tolerance"], bt)
            if bt > ptol:
                imp["coarse_cad"] += 1
        if rep["mode"] == "exact":
            imp["exact"] += 1
        else:
            imp["ntri"] += rep.get("ntri", 0)
            imp["worst_deviation"] = max(imp["worst_deviation"], rep.get("deviation", 0.0))
            imp["tol_misses"] += 0 if rep.get("tol_met", True) else 1
            imp["not_watertight"] += 0 if rep.get("watertight", True) else 1
            if dv is not None:
                imp["max_dvol_pct"] = max(imp["max_dvol_pct"], abs(dv))
        if rep["mode"] == "mesh" and not rep.get("tol_met", True):
            m.diagnostics.append(Diagnostic("warning", st.line, 1,
                f"'{pid}': measured deviation {rep['deviation']:.4f} mm exceeds tol {ptol:g} mm ({rep.get('worst_surface')} surface; OCCT cannot refine it further)", 200))
        if rep["mode"] == "mesh" and not rep.get("watertight", True):
            m.diagnostics.append(Diagnostic("warning", st.line, 1,
                f"'{pid}': the mesh is not watertight; Geant4 navigation in it may be unreliable", 200))


def primitive_measures(s):
    """Exact volume (mm3) and bounds in the primitive's own frame [xmin, ymin, zmin, xmax, ymax, zmax]."""
    k = s["kind"]
    frac = lambda: (s.get("finalPhi", 360) - s.get("initialPhi", 0)) / 360.0
    if k == "box":
        w, h, l = s["width"], s["height"], s["length"]
        return {"volume": w * h * l, "bounds_local": [-w / 2, -h / 2, -l / 2, w / 2, h / 2, l / 2]}
    if k == "tubs":
        ro, ri, L = s["outerRadius"], s["innerRadius"], s["length"]
        return {"volume": math.pi * (ro ** 2 - ri ** 2) * L * frac(), "bounds_local": [-ro, -ro, -L / 2, ro, ro, L / 2]}
    if k == "polycone":
        z, ri, ro = s["z"], s["innerRadius"], s["outerRadius"]
        fr = lambda r1, r2, h: math.pi / 3 * h * (r1 * r1 + r1 * r2 + r2 * r2)
        V = sum(fr(ro[i], ro[i + 1], z[i + 1] - z[i]) - fr(ri[i], ri[i + 1], z[i + 1] - z[i]) for i in range(len(z) - 1)) * frac()
        R = max(ro)
        return {"volume": V, "bounds_local": [-R, -R, z[0], R, R, z[-1]]}
    if k == "sphere":
        ro, ri = s["outerRadius"], s["innerRadius"]
        th0, th1 = math.radians(s.get("initialTheta", 0)), math.radians(s.get("finalTheta", 180))
        V = 4 / 3 * math.pi * (ro ** 3 - ri ** 3) * frac() * (math.cos(th0) - math.cos(th1)) / 2
        return {"volume": V, "bounds_local": [-ro, -ro, -ro, ro, ro, ro]}
    return {}


def _signature(obj):
    import hashlib, json
    return hashlib.sha1(json.dumps(obj, sort_keys=True).encode()).hexdigest()[:10]


def _bounds_centre(b):
    return [(b[i] + b[i + 3]) / 2 for i in range(3)]


def _mesh_solid(mesh):
    import array
    return {"kind": "tessellated", "nv": len(mesh.vertices) // 3, "nf": len(mesh.faces) // 3,
            "vertices_b64": base64.b64encode(array.array("f", mesh.vertices).tobytes()).decode(),
            "faces_b64": base64.b64encode(mesh.faces.tobytes()).decode()}


# --------------------------------------------------------------------------- scene

def _num(x):
    return float(f"{x:.6g}")


def describe(p, m):
    T = p.transform
    lines = [p.id + (f"   (CAD: {p.cad['product']})" if p.cad else "")]
    r = p.rep
    if r["mode"] == "exact":
        s = m.solids[p.solid]
        k = s["kind"]
        if k == "box":
            dims = f"{_num(s['width'])} × {_num(s['height'])} × {_num(s['length'])} mm"
        elif k == "tubs":
            dims = f"r {_num(s['innerRadius'])}–{_num(s['outerRadius'])} mm · length {_num(s['length'])} mm"
        elif k == "sphere":
            dims = f"r {_num(s['innerRadius'])}–{_num(s['outerRadius'])} mm"
        else:
            dims = f"{len(s['z'])} z planes, z {_num(s['z'][0])}…{_num(s['z'][-1])} mm"
        lines.append(f"exact {r['type']} · {dims}" + (" · recognised from CAD" if p.cad else ""))
    else:
        tol_txt = "" if r.get("type") == "stl" else f" (tol {r['tol']:g})"
        dev = r.get("deviation")
        lines.append(f"mesh · {r.get('ntri', 0)} triangles" + (f" · measured deviation {dev:.4f} mm{tol_txt}" if r.get("type") != "stl" else " · from STL"))
        extra = []
        if r.get("dvol_pct") is not None:
            extra.append(f"ΔV {r['dvol_pct']:+.4f} % vs CAD")
        extra.append("watertight" if r.get("watertight") else "NOT watertight")
        if r.get("type") != "stl" and not r.get("tol_met", True):
            extra.append("TOLERANCE NOT MET")
        lines.append(" · ".join(extra))
        if r.get("brep_tolerance") is not None:
            lines.append(f"CAD file tolerance (B-rep): {r['brep_tolerance']:.4f} mm")
        if r.get("display_ntri"):
            lines.append(f"shown with a lighter display mesh ({r['display_ntri']} triangles, {r['display_deviation']:.3f} mm); simulated with the mesh above")
    lines.append(f"material {p.material or '— none —'}" + ({"edep": " · sensitive: energy deposit (DetectorOutput)", "virtual": " · virtual detector (VirtualOutput)"}.get(getattr(p, "sensitive", "none"), "")))
    lines.append(f"centre ({', '.join(str(_num(x)) for x in _centre(p, m))}) mm")
    if p.cad:
        lines.append(f"from {p.cad['import']} (line {p.line})" + ("   MOVED FROM CAD" if p.cad["deviates"] else ""))
    else:
        lines.append(f"line {p.line}")
    if not p.enabled:
        lines.append("excluded from the simulation")
    return lines


def _centre(p, m):
    """Global centre of the part's bounding box (meshes) or of the primitive."""
    s = m.solids[p.solid]
    local = _bounds_centre(s["_mesh"].bounds()) if "_mesh" in s else [0.0, 0.0, 0.0]
    return p.transform.apply(local)


def scene(m, title, path):
    """The JSON the GUI draws (an extension of the reference viewer's SCENE format)."""
    placements = []
    for p in m.placements:
        T = p.transform
        placements.append({
            "id": p.id, "name": p.name, "element": p.id, "kind": p.kind, "group": p.group, "line": p.line,
            "position": list(T.t), "rotation": list(T.R), "rotation_str": rotation_string(T.R, 9),
            "solid": p.solid, "color": [float(c) for c in p.color], "material": p.material, "enabled": p.enabled,
            "kill": 0, "info": describe(p, m), "source": p.source, "rep": {k: v for k, v in p.rep.items() if not k.startswith("_")},
            "cad": p.cad, "material_error": getattr(p, "material_error", False), "sensitive": getattr(p, "sensitive", "none")})
    solids = {k: {kk: vv for kk, vv in v.items() if not kk.startswith("_")} for k, v in m.solids.items()}
    beams = []
    for b in m.beams:
        if not b.get("position"):
            continue
        if b["type"] == "file":
            info = ["beam (file)", f"file {b['file']}", f"preview of the first {b['n']} particles: mean ({', '.join(str(_num(x)) for x in b['position'])}) mm, "
                    f"mean |p| {_num(b['mean_momentum'])} MeV/c", f"line {b['line']}"]
        else:
            what = f"p {_num(b['momentum'])} MeV/c" if b.get("momentum") is not None else f"Ekin {_num(b['energy'])} MeV"
            info = [f"beam (gun): {b['particle']}", f"{what} from ({', '.join(str(_num(x)) for x in b['position'])}) mm", f"line {b['line']}"]
        beams.append({"kind": "beam", "type": b["type"], "position": b["position"], "direction": b["direction"], "info": info})
    return {
        "title": title, "file": path, "params": dict(m.params), "overrides": dict(m.overrides_cli),
        "solids": solids, "placements": placements, "beams": beams, "zplanes": [], "warnings": [],
        "ignored": {}, "zplane_half_mm": 70.0, "beam_arrow_mm": 60.0, "marker_mm": 30.0,
        "imports": [{k: v for k, v in i.items() if k != "abs"} for i in m.imports],
        "materials": {k: {kk: vv for kk, vv in v.items()} for k, v in m.materials.items()},
        "world": m.world, "beam": [{k: v for k, v in b.items() if k != "path"} for b in m.beams], "fieldmaps": [{"name": f["name"], "file": f["file"], "line": f["line"]} for f in m.fieldmaps],
        "physics": m.physics, "run": m.run, "output": m.output,
        "diagnostics": [d.as_dict() for d in m.diagnostics],
    }


def compile_file(path, params=None, cache=None):
    with open(path, encoding="utf-8") as f:
        text = f.read()
    return compile_text(text, path, params, cache), text
