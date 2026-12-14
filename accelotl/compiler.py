"""The .acc compiler: source text -> model (parts, materials, imports, ...) -> scene.

The scene is what the GUI draws; the same model is written as the geometry package for
the Geant4 runner (package.py), so viewer and simulation cannot disagree.
Every placement remembers where it came from in the source (statement, line, and
for CAD parts the import and the part path), which is what GUI edits use.
"""
import base64
import fnmatch
import json
import math
import os
import time

from . import cad, expr, materials, syntax
from .expr import ExprError, fmt
from .geom import I3, Transform, rotation_matrix, rotation_string, mvec
from .syntax import Diagnostic

SHAPES = {
    # shape: (required keys, optional keys with defaults)
    "box": (("size",), {}),
    "tubs": (("rOut", "length"), {"rIn": "0", "phi0": "0", "dphi": "360"}),
    "cons": (("rOut1", "rOut2", "length"), {"rIn1": "0", "rIn2": "0", "phi0": "0", "dphi": "360"}),
    "sphere": (("rOut",), {"rIn": "0", "phi0": "0", "dphi": "360", "theta0": "0", "dtheta": "180"}),
    "polycone": (("z", "rOut"), {"rIn": None, "phi0": "0", "dphi": "360"}),
}
PLACEMENT_KEYS = {"position", "rotation", "material", "color", "enabled", "sensitive", "stepmax"}
BREP_FORMATS = {".step": "step", ".stp": "step", ".igs": "iges", ".iges": "iges", ".brep": "brep", ".brp": "brep"}
MESH_FORMATS = {".stl": "stl", ".3mf": "3mf", ".obj": "obj", ".ply": "ply"}
IMPORT_FORMATS = dict(BREP_FORMATS, **MESH_FORMATS, **{".gdml": "gdml"})
IMPORT_KEYS = {"name", "tol", "angtol", "mode", "material", "color", "position", "rotation", "units", "sha", "cad", "cadv", "sensitive", "stepmax"}
OVERRIDE_KEYS = {"material", "color", "mode", "tol", "angtol", "offset", "rotate", "enabled", "sensitive", "stepmax",
                 "cadmaterial"}    # cadmaterial="Steel": only the parts the CAD file says are made of that material
SENSITIVE = ("none", "edep", "virtual")    # virtual: every crossing is recorded (VirtualOutput), as for virtualdetector
MODES = ("auto", "exact", "mesh")
DEFAULT_TOL = 0.01           # mm
DEFAULT_ANGTOL = 20.0        # deg
CACHE_VERSION = 4
CHECKS_VERSION = 1           # bump when cad.recognize / brep_tolerance / brep_bounds change (their results are cached)
PARALLEL_MIN = 8             # missing meshes before worker processes are worth starting (meshpool)
SHOWN_TOL = 0.1              # mm: parts excluded from the simulation are only shown, meshed at least this coarsely


class CompileError(Exception):
    pass


# --------------------------------------------------------------------------- CAD cache

def _no_occt(what):
    import sys
    return (f"{what} needs OpenCASCADE, which this Python ({sys.executable}) does not have: run ./acc build, which "
            "sets up ./.venv with it (or pip install cadquery-ocp-novtk into this Python)")


class CadCache:
    """Keeps STEP/STL reads and meshes in memory and on disk (<dir>/.accelotl/cache)."""

    def __init__(self, cache_dir=None):
        self.cache_dir = cache_dir
        self.files = {}      # abs path -> (mtime, size, digest, solids|mesh, warnings, read_seconds)
        self.meshes = {}     # key -> (Mesh, report)
        self.recognized = {}
        self.tolerances = {}
        self.bounds = {}
        self.checks = {}     # B-rep digest -> per-part check results (also on disk)

    def read(self, path, fmt_, scale):
        st = os.stat(path)
        key = (path, scale)
        hit = self.files.get(key)
        if hit and hit[0] == st.st_mtime and hit[1] == st.st_size:
            return hit
        t = time.time()
        digest = cad.file_digest(path)
        if fmt_ in ("step", "iges", "brep"):
            if not cad.ocp_available():
                raise CompileError(_no_occt(f"{fmt_.upper()} import"))
            data, warns = {"step": cad.read_step, "iges": cad.read_iges, "brep": cad.read_brep}[fmt_](path)
            # each solid's own geometry, hashed as read (before meshing): the meshes of parts a CAD revision did
            # not change are found again in the cache, wherever the part now is
            by_key = {}
            for sol in data:
                if sol.shape_key not in by_key:
                    by_key[sol.shape_key] = cad.shape_digest(sol.shape)
                sol.content = by_key[sol.shape_key]
        elif fmt_ == "gdml":
            from . import gdml
            data, warns = gdml.read(path), []
        elif fmt_ == "stl":
            from .meshio import MeshPart
            data, warns = [MeshPart([], "stl", cad.read_stl(path, scale), Transform(), None, "stl")], []
        else:                                   # 3mf, obj, ply: one part or several
            from . import meshio
            data, warns = meshio.read(path, fmt_, scale)
        entry = (st.st_mtime, st.st_size, digest, data, warns, time.time() - t)
        self.files[key] = entry
        return entry

    @staticmethod
    def _key(digest, solid, tol, angtol, shown=False):
        """STEP solids are keyed by their own B-rep (content), the others by the file digest and their key in the file;
        a display-only mesh (a part excluded from the simulation) by the same plus '-shown'"""
        content = getattr(solid, "content", None)
        key = (f"v{CACHE_VERSION}-c{content[:32]}-{tol:g}-{angtol:g}" if content else
               f"v{CACHE_VERSION}-{digest[:16]}-{solid.shape_key.replace(':', '_').replace('#', '_')}-{tol:g}-{angtol:g}")
        return key + "-shown" if shown else key

    def _result(self, key, compute):
        if key not in self.meshes:
            hit = cad.load_result(self.cache_dir, key) if self.cache_dir else None
            if hit is None:
                hit = compute()
                if self.cache_dir:
                    cad.save_result(self.cache_dir, key, *hit)
            self.meshes[key] = hit
        return self.meshes[key]

    def mesh(self, digest, solid, tol, angtol):
        """-> (simulation Mesh, report, display Mesh or None)"""
        return self._result(self._key(digest, solid, tol, angtol), lambda: cad.mesh_result(solid.shape, tol, angtol))

    def shown(self, digest, solid, tol, angtol):
        """the mesh of a part excluded from the simulation, only to be looked at -> (Mesh, report)"""
        mesh, rep, _ = self._result(self._key(digest, solid, tol, angtol, True), lambda: cad.display_result(solid.shape, tol, angtol))
        return mesh, rep

    def prefetch(self, jobs):
        """jobs: [(digest, solid, tol, angtol, shown)] = the meshes an import is about to ask for. When enough of them
        are not in the cache yet, they are made several at once in worker processes (meshpool), and the import
        then finds them in the cache. Only a speed-up: results are the same functions' on the same shapes."""
        from . import meshpool
        if not self.cache_dir or not meshpool.available():
            return 0
        todo, seen = [], set()
        for digest, solid, tol, angtol, shown in jobs:
            key = self._key(digest, solid, tol, angtol, shown)
            if key in seen or key in self.meshes or os.path.exists(os.path.join(self.cache_dir, key + ".json")):
                continue
            seen.add(key)
            todo.append((key, solid.shape, tol, angtol, shown))
        if len(todo) < PARALLEL_MIN:
            return 0
        todo.sort(key=lambda j: -cad.face_count(j[1]))          # the largest first: they take longest
        return meshpool.run(todo, self.cache_dir)

    # results of the per-part checks, cached on disk by the part's B-rep digest (plain numbers: JSON keeps floats
    # exactly). The STEP file itself is read again each time: a B-rep saved and read back is not bit-identical.
    def _check(self, solid, name, compute):
        content = getattr(solid, "content", None)
        if not content:
            return compute()
        d = self.checks.get(content)
        p = os.path.join(self.cache_dir, f"checks-v{CHECKS_VERSION}-c{content[:32]}.json") if self.cache_dir else None
        if d is None:
            d = {}
            if p and os.path.exists(p):
                try:
                    with open(p) as f:
                        d = json.load(f)
                except (OSError, ValueError):
                    d = {}
            self.checks[content] = d
        if name not in d:
            d[name] = compute()
            if p:
                os.makedirs(self.cache_dir, exist_ok=True)
                tmp = f"{p}.{os.getpid()}.tmp"
                with open(tmp, "w") as f:
                    json.dump(d, f)
                os.replace(tmp, p)
        return d[name]

    def brep_tolerance(self, digest, solid):
        key = getattr(solid, "content", None) or (digest, solid.shape_key)
        if key not in self.tolerances:
            self.tolerances[key] = self._check(solid, "brep_tolerance", lambda: cad.brep_tolerance(solid.shape))
        return self.tolerances[key]

    def brep_bounds(self, digest, solid):
        key = getattr(solid, "content", None) or (digest, solid.shape_key)
        if key not in self.bounds:
            self.bounds[key] = self._check(solid, "brep_bounds", lambda: cad.brep_bounds(solid.shape))
        return list(self.bounds[key])

    def recognize(self, digest, solid):
        key = getattr(solid, "content", None) or (digest, solid.shape_key)
        if key not in self.recognized:
            def compute():
                prim = cad.recognize(solid.shape)
                if prim is not None:
                    prim = dict(prim, frame={"R": list(prim["frame"].R), "t": list(prim["frame"].t)})
                return prim
            prim = self._check(solid, "recognize", compute)
            if prim is not None:
                prim = dict(prim, frame=Transform(prim["frame"]["R"], prim["frame"]["t"]))
            self.recognized[key] = prim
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
        self.fields, self.beams, self.physics, self.output, self.run = [], [], None, None, None
        self.spin, self.tracking = None, {}
        self.triggers = []        # `trigger` statements (resolved to part names after the imports)
        self.trajectories = None  # `trajectories colors=...`: display colours of the run's tracks per particle
        self.diagnostics = []


def _text(st, key, m, default=None):
    """a text value (a name: material, particle, mode, ...) with its $parameters substituted"""
    v = st.value(key)
    return default if v is None else expr.substitute(v, m.params)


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
        v = expr.substitute(a.value, m.params).strip()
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
    pending_triggers = []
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
                check_keys(st, {"material", "size", "margin", "stepmax"})
                m.world.update(material=_text(st, "material", m, "G4_Galactic"), line=st.line,
                               size=vec(st, "size", 3), margin=num(st, "margin", "50"),
                               stepmax=_stepmax(m, st.get("stepmax"), diag), stepmax_node=st.get("stepmax"))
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
                mat = _text(st, "material", m, m.world["material"] if cmd == "virtualdetector" else None)
                en = st.get("enabled")
                sens = "virtual" if cmd == "virtualdetector" else _text(st, "sensitive", m, "none")
                if sens not in SENSITIVE + ("virtual",):
                    diag("error", st.get("sensitive"), f"sensitive: one of {', '.join(SENSITIVE)}"); sens = "none"
                # colour: color= if given, else (display only) the material's colour; detectors a faint cyan
                dflt = [0.2, 0.75, 0.95, 0.35] if group == "detectors" else materials.display_color(mat, materials.density_of(mat, m.materials))
                m.placements.append(Placement(
                    id=name, name=name, kind=shape, group=group, line=st.line, solid=key, sensitive=sens,
                    stepmax=_stepmax(m, st.get("stepmax"), diag), stepmax_node=st.get("stepmax"),
                    transform=transform_of(st), material=mat,
                    color=color_of(st, dflt), default_color=dflt, color_set=st.get("color") is not None,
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
            elif cmd in ("fieldmap", "field"):
                if not _enabled(st, m):              # enabled=0: switched off (the Projects tab also comments it out)
                    continue
                _field(st, m, base, cmd, num, vec, transform_of, check_keys, diag)
            elif cmd == "trigger":
                check_keys(st, TRIGGER_KEYS)
                pending_triggers.append(_trigger(st, m, num))
            elif cmd == "spin":
                check_keys(st, {"edm", "eta", "particle", "decay", "anomaly"})
                if st.get("edm") and st.get("eta"):
                    raise ExprError("spin: give edm= (e*cm) or eta=, not both")
                sp = {"decay": num(st, "decay", "1") != 0, "line": st.line}
                if st.get("anomaly"):
                    sp["anomaly"] = num(st, "anomaly")
                if st.get("eta"):
                    sp["eta"] = num(st, "eta")
                elif st.get("edm"):
                    part = _text(st, "particle", m, "mu+")
                    if part not in PARTICLE_MASS:
                        raise ExprError(f"spin particle=: one of {', '.join(PARTICLE_MASS)} (needed to turn edm= into eta)")
                    sp["edm_ecm"] = num(st, "edm")
                    sp["eta"] = 4 * PARTICLE_MASS[part] * sp["edm_ecm"] / HBARC_MEV_CM    # d = eta e hbar / (4 m c)
                    sp["particle"] = part
                m.spin = sp
            elif cmd == "tracking":
                check_keys(st, TRACKING_KEYS)
                tr = {}
                for a in st.args:
                    if a.key == "stepper":
                        stepper = expr.substitute(a.value, m.params)
                        if stepper not in ("dp745", "rk4"):
                            diag("error", a, "stepper: dp745 (Dormand-Prince 7/4/5) or rk4 (classical Runge-Kutta)"); continue
                        tr["stepper"] = stepper
                    elif a.key:
                        v = num(st, a.key)
                        if v <= 0:
                            raise ExprError(f"{a.key} must be > 0")
                        tr[a.key] = v
                m.tracking = tr
            elif cmd == "beam":
                check_keys(st, BEAM_KEYS)
                if not _enabled(st, m):
                    continue
                b = _beam(st, m, base, num, vec, diag)
                b["percent"] = num(st, "percent", required=False)
                if b["percent"] is not None and b["percent"] <= 0:
                    diag("error", st.get("percent"), "percent= must be > 0 (switch the beam off instead: enabled=0)")
                m.beams.append(b)
            elif cmd == "trajectories":
                check_keys(st, {"colors"})
                m.trajectories = {"colors": trajectory_colors(expr.substitute(st.value("colors", ""), m.params)), "line": st.line}
            elif cmd == "physics":
                check_keys(st, {"stepmax"})
                sm = num(st, "stepmax", required=False)
                if sm is not None and sm <= 0:
                    raise ExprError("stepmax must be > 0 (mm)")
                m.physics = {"list": expr.substitute(st.positional[0].value, m.params) if st.positional else "FTFP_BERT", "stepmax": sm, "line": st.line}
            elif cmd == "output":
                check_keys(st, {"dir", "virtual", "edep", "trigger", "decays", "seeds", "format"})
                if _text(st, "format", m, "root") not in ("root", "csv"):
                    raise ExprError("output format: root or csv")
                m.output = {"dir": expr.substitute(st.value("dir", ""), m.params) or None, "line": st.line, "format": _text(st, "format", m, "root"),
                            "virtual": num(st, "virtual", "1") != 0, "edep": num(st, "edep", "1") != 0,
                            "trigger": num(st, "trigger", "1") != 0, "decays": _decays(expr.substitute(st.value("decays", "mu+,mu-"), m.params)),
                            "seeds": num(st, "seeds", "0") != 0}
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
    _resolve_triggers(m, pending_triggers)
    _check_step_limits(m, diag)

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
        named = {p.id for p in missing if p.cad and p.cad.get("file_material")}
        for line, ids in by_line.items():
            more = f" and {len(ids) - 3} more" if len(ids) > 3 else ""
            hint = ""
            if any(i in named for i in ids):
                n = sum(1 for i in ids if i in named)
                hint = (f"; the CAD file names materials for {n} of them: Projects tab → CAD files → "
                        f"\"materials in the file\" (or ./acc materials FILE.acc) proposes Geant4 materials")
            m.diagnostics.append(Diagnostic("error", line, 1, f"no material for {', '.join(ids[:3])}{more} (set material=, or Ctrl+Shift+Click in the GUI){hint}", 200))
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
    if len(m.beams) > 1:                           # Multi-Beam Mode: each event from one beam, drawn by percent=
        for b in m.beams:
            if b.get("percent") is None:
                m.diagnostics.append(Diagnostic("error", b["line"], 1, "several beams are switched on (Multi-Beam Mode): give each a "
                                                "percent= (its share of the events), or switch all but one off (enabled=0)", 200))
        shares = [b["percent"] for b in m.beams if b.get("percent")]
        if len(shares) == len(m.beams) and abs(sum(shares) - 100) > 1e-6:
            m.diagnostics.append(Diagnostic("warning", m.beams[0]["line"], 1, f"the beams' percent= add up to {sum(shares):g}, not 100: "
                                            "they are used as relative shares", 200))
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
            for item in expr.split_top(expr.substitute(a.value, m.params)):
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
    m.materials[name] = {"name": name, "density": dens, kind: comp, "state": _text(st, "state", m, "solid"), "line": st.line}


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


BEAM_KEYS = {"enabled", "percent", "file", "first", "last", "scale", "particle", "momentum", "energy", "position", "rotation", "direction", "polarization"}
TRACKING_KEYS = {"stepper", "deltaChord", "deltaOneStep", "deltaIntersection", "epsMin", "epsMax", "minStep", "maxStep"}
PARTICLE_MASS = {"mu+": 105.6583755, "mu-": 105.6583755, "e+": 0.51099895, "e-": 0.51099895, "proton": 938.27208816}   # MeV
HBARC_MEV_CM = 1.973269804e-11                                                                                      # hbar c in MeV*cm


TRIGGER_KEYS = {"start", "veto", "window", "particle", "vetoParticle"}


def trajectory_colors(text):
    """'mu+:#f08c00,e-:#ff2a2a' (Geant4 particle names; # optional) -> {name: [r, g, b]} (display only)"""
    out = {}
    for item in [x.strip() for x in text.split(",") if x.strip()]:
        name, _, hexv = item.rpartition(":")
        h = hexv.strip().lstrip("#")
        if not name or len(h) != 6 or any(c not in "0123456789abcdefABCDEF" for c in h):
            raise ExprError(f"trajectories colors: '{item}' should be particle:#rrggbb (e.g. mu+:#f08c00)")
        out[name.strip()] = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    return out


def _profile_onset(path):
    """The earliest time (ns) at which a time profile ('t_min t_max t_step', then 't I' lines; linear
    between the points, zero outside) can be non-zero; None if it is zero everywhere."""
    pts = []
    with open(path) as fh:
        head = True
        for line in fh:
            if line.startswith("#"):
                continue
            v = line.split()
            if not v:
                continue
            try:
                v = [float(x) for x in v]
            except ValueError:
                raise ExprError(f"time profile '{os.path.basename(path)}': not a number in '{line.strip()}'") from None
            if head:
                head = False
                continue
            if len(v) == 2:
                pts.append(v)
    for k, (t, i) in enumerate(pts):
        if i != 0:
            return pts[k - 1][0] if k > 0 else t
    return None


def _decays(text):
    """output decays=: the particles whose decays DecayOutput records; 0 or none: no DecayOutput"""
    if text.strip().lower() in ("0", "none", "off"):
        return []
    return _particle_list(text, "decays")


def _stepmax(m, node, diag):
    """stepmax= of a part, import, override or the world: a step limit in mm, or None. Evaluated once per value
    (an import's limit applies to all its parts, and an error is reported once)."""
    if node is None:
        return None
    memo = m.__dict__.setdefault("_stepmax_memo", {})
    if id(node) in memo:
        return memo[id(node)][1]
    v = None
    try:
        v = float(expr.evaluate(node.value, m.params))
        if not v > 0:
            raise ExprError("stepmax must be > 0 (mm)")
    except ExprError as e:
        diag("error", node, str(e))
        v = None
    memo[id(node)] = (node, v)             # keeps node alive, so its id stays unique
    return v


def effective_stepmax(own, default):
    """The step limit Geant4 applies: the finer of a volume's own limit and the physics default (a volume's own
    limit can only make steps shorter, so no setting loses detail by accident). None: no limit."""
    vals = [v for v in (own, default) if v is not None]
    return min(vals) if vals else None


def _check_step_limits(m, diag):
    """A volume's own stepmax that is not finer than `physics stepmax` has no effect: say so, once per value."""
    default = (m.physics or {}).get("stepmax")
    if default is None:
        return
    seen = set()
    for holder in [m.world] + [p.__dict__ for p in m.placements]:
        own, node = holder.get("stepmax"), holder.get("stepmax_node")
        if own is not None and own >= default and node is not None and id(node) not in seen:
            seen.add(id(node))
            diag("warning", node, f"stepmax={own:g} mm is not finer than physics stepmax={default:g} mm: the finer limit applies "
                                  f"(a volume's own limit can only make steps shorter)")


def _particle_list(text, what):
    names = [n for n in text.split(",") if n]
    if not names:
        raise ExprError(f"{what}: particle names (e.g. mu+ or mu+,e+), 'any' or 'charged'")
    return names


def _trigger(st, m, num):
    """`trigger NAME start=PARTS [veto=PARTS window=ns] [particle=mu+] [vetoParticle=...]` (parts resolved later)"""
    if not st.positional:
        raise ExprError("trigger NAME start=PARTS [veto=PARTS window=ns] [particle=mu+] [vetoParticle=...]")
    name = st.positional[0].value
    if any(t["name"] == name for t in m.triggers):
        raise ExprError(f"trigger name '{name}' is already used")
    if not st.get("start"):
        raise ExprError(f"trigger {name}: start= (the parts whose crossing arms it; names or patterns, comma-separated)")
    t = {"name": name, "line": st.line,
         "start_patterns": [p for p in expr.substitute(st.value("start"), m.params).split(",") if p],
         "veto_patterns": [p for p in expr.substitute(st.value("veto", ""), m.params).split(",") if p],
         "particle": _particle_list(expr.substitute(st.value("particle", "mu+"), m.params), "particle")}
    t["vetoParticle"] = (_particle_list(expr.substitute(st.value("vetoParticle"), m.params), "vetoParticle")
                         if st.get("vetoParticle") else list(t["particle"]))
    if t["veto_patterns"] and not st.get("window"):
        raise ExprError(f"trigger {name}: veto= needs window= (ns after the trigger time in which a veto counts)")
    if st.get("vetoParticle") and not t["veto_patterns"]:
        raise ExprError(f"trigger {name}: vetoParticle= without veto=")
    t["window"] = num(st, "window", "0")
    if t["window"] < 0:
        raise ExprError(f"trigger {name}: window must be >= 0 (ns)")
    m.triggers.append(t)
    return t


def _resolve_triggers(m, triggers):
    """Part patterns -> part names (enabled parts only); fields' trigger= -> index; causality."""
    enabled = [p.id for p in m.placements if p.enabled]
    def err(line, msg):
        m.diagnostics.append(Diagnostic("error", line, 1, msg, 200))
    for t in triggers:
        for role in ("start", "veto"):
            names = []
            for pat in t[role + "_patterns"]:
                hit = [pid for pid in enabled if pid == pat or fnmatch.fnmatchcase(pid, pat)]
                if not hit:
                    err(t["line"], f"trigger {t['name']}: {role}={pat} matches no (enabled) part")
                names += [h for h in hit if h not in names]
            t[role] = names
        both = set(t["start"]) & set(t["veto"])
        if both:
            err(t["line"], f"trigger {t['name']}: {', '.join(sorted(both))} is both a start and a veto part")
    index = {t["name"]: i for i, t in enumerate(m.triggers)}
    for f in m.fields:
        if "trigger" not in f:
            continue
        if f["trigger"] not in index:
            err(f["line"], f"field {f['name']}: no trigger named '{f['trigger']}'" + (f" (defined: {', '.join(index)})" if index else ""))
            continue
        t = m.triggers[index[f["trigger"]]]
        f["trigger_index"] = index[f["trigger"]]
        # the field may only start once the trigger has decided (the end of the veto window)
        if "time" in f:
            onset = f.get("time_onset")
            start = None if onset is None else f["t0"] + onset
        else:
            start = f["t0"]
        if start is not None and start < t["window"]:
            err(f["line"], f"field {f['name']}: it would start {start:g} ns after the trigger, before the trigger's decision at the end of "
                           f"its {t['window']:g} ns veto window; increase t0 (the delay after the trigger) to at least "
                           f"{f['t0'] + t['window'] - start:g} ns")


def _enabled(st, m):
    """enabled= on a fieldmap, field or beam: 1 (default) or 0"""
    a = st.get("enabled")
    if a is None:
        return True
    v = expr.evaluate(a.value, m.params)
    if v not in (0, 1):
        raise ExprError("enabled: 1 (on) or 0 (off)")
    return v == 1


def _field(st, m, base, cmd, num, vec, transform_of, check_keys, diag):
    """`fieldmap NAME file= ...` or `field NAME uniform B= E= [size=] ...`"""
    from . import fields
    pos = st.positional
    name = pos[0].value if pos else f"field{len(m.fields) + 1}"
    if any(f["name"] == name for f in m.fields):
        raise ExprError(f"field name '{name}' is already used")
    common = {"scale", "position", "rotation", "time", "t0", "trigger", "enabled"}
    f = {"name": name, "line": st.line, "scale": num(st, "scale", "1"), "transform": transform_of(st), "t0": num(st, "t0", "0")}
    if st.get("time"):
        tp = os.path.normpath(os.path.join(base, expr.substitute(st.value("time"), m.params)))
        if not os.path.isfile(tp):
            raise ExprError(f"time profile '{st.value('time')}' not found")
        f["time"] = tp
        f["time_onset"] = _profile_onset(tp)
    if st.get("trigger"):
        f["trigger"] = expr.substitute(st.value("trigger"), m.params)
    if cmd == "fieldmap":
        check_keys(st, common | {"file", "interpolation"})
        rel = expr.substitute(st.value("file", ""), m.params)
        if not rel:
            raise ExprError("fieldmap NAME file=MAP (a grid export, or a folder of z slices)")
        path = os.path.normpath(os.path.join(base, rel))
        if not os.path.exists(path):
            raise ExprError(f"field map '{rel}' not found")
        interp = expr.substitute(st.value("interpolation", "spline"), m.params)
        interp = {"cubic": "spline"}.get(interp, interp)
        if interp not in ("spline", "centripetal", "linear"):
            raise ExprError("interpolation: spline (uniform Catmull-Rom, exact for quadratic fields; the default), "
                            "centripetal (centripetal Catmull-Rom) or linear (trilinear)")
        try:
            h = fields.read_header(path)
        except (fields.FieldMapError, OSError) as e:
            raise ExprError(f"field map '{rel}': {e}") from None
        f.update(kind="map", file=rel, path=path, interpolation=interp, header=h)
    else:
        if len(pos) < 2 or pos[1].value != "uniform":
            raise ExprError("field NAME uniform B=bx,by,bz (tesla) E=ex,ey,ez (kV/mm) [size=x,y,z position= rotation=]")
        check_keys(st, common | {"B", "E", "size"})
        f.update(kind="uniform", B=vec(st, "B", 3, [0.0, 0.0, 0.0]), E=vec(st, "E", 3, [0.0, 0.0, 0.0]))
        size = vec(st, "size", 3)
        if size is not None:
            if min(size) <= 0:
                raise ExprError("size must be > 0")
            f["half"] = [s / 2 for s in size]
    m.fields.append(f)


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
        return {"type": "gun", "particle": _text(st, "particle", m), "momentum": num(st, "momentum", required=False),
                "energy": num(st, "energy", required=False), "position": pos, "direction": [x / L for x in d], "line": st.line, "n": 1,
                "polarization": vec(st, "polarization", 3)}
    scale = num(st, "scale", "1")
    first, last = num(st, "first", required=False), num(st, "last", required=False)
    if st.get("direction"):
        raise ExprError("direction= is for the particle gun; a beam file is placed with position= and rotation=")
    rot = st.get("rotation")
    place = Transform(rotation_matrix(expr.rotation_ops(rot.value, m.params)) if rot else I3, vec(st, "position", 3, [0.0, 0.0, 0.0]))
    b = {"type": "file", "file": f, "path": os.path.normpath(os.path.join(base, f)), "first": None if first is None else int(first),
         "polarization": vec(st, "polarization", 3), "placement": place,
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
                pts.append(list(place.apply([x * pscale for x in v[:3]])) + list(mvec(place.R, v[3:6])))
            if len(pts) >= 200:
                break
    if pts:
        n = len(pts)
        c = [sum(p[i] for p in pts) / n for i in range(3)]
        d = [sum(p[i] for p in pts) / n for i in range(3, 6)]
        L = math.sqrt(sum(x * x for x in d)) or 1.0
        b.update(position=c, direction=[x / L for x in d], n=n, mean_momentum=L * scale,
                 preview_max=[max(abs(p[i]) for p in pts) for i in range(3)])
    return b


def _import(st, m, base, cache, overrides, names_seen, diag, num, vec, transform_of, color_of):
    if not st.positional:
        raise ExprError("import FILE [name=] [tol=] [mode=auto|exact|mesh] [material=] ...")
    rel = expr.substitute(st.positional[0].value, m.params)
    path = os.path.normpath(os.path.join(base, rel))
    if not os.path.exists(path):
        raise ExprError(f"file '{rel}' not found")
    ext = os.path.splitext(path)[1].lower()
    fmt_ = IMPORT_FORMATS.get(ext)
    if fmt_ is None:
        raise ExprError("import supports CAD files (.step/.stp, .igs/.iges, .brep, .stl, .3mf, .obj, .ply) and .gdml")
    iname = _text(st, "name", m) or os.path.splitext(os.path.basename(path))[0]
    iname = cad._sanitize(iname)
    if iname in names_seen:
        raise ExprError(f"name '{iname}' is already used on line {names_seen[iname]} (give the import a name=)")
    names_seen[iname] = st.line
    tol = num(st, "tol", fmt(DEFAULT_TOL))
    angtol = num(st, "angtol", fmt(DEFAULT_ANGTOL))
    mode = _text(st, "mode", m, "auto")
    if mode not in MODES:
        raise ExprError(f"mode: one of {', '.join(MODES)}")
    if tol <= 0:
        raise ExprError("tol must be > 0 (mm)")
    units = _text(st, "units", m, "mm")
    scale = {"mm": 1.0, "cm": 10.0, "m": 1000.0, "inch": 25.4, "um": 1e-3}.get(units)
    if scale is None:
        raise ExprError("units: mm, cm, m, inch or um (STL, OBJ and PLY files carry no unit)")
    if st.get("units") and fmt_ in ("step", "iges", "3mf"):
        diag("warning", st.get("units"), f"units= does not apply: {fmt_.upper()} files carry their unit (converted to mm)")
    T_imp = transform_of(st)
    if fmt_ == "gdml":
        return _import_gdml(st, m, cache, overrides, diag, color_of, rel, path, iname, tol, angtol, T_imp)
    mtime, size, digest, data, warns, secs = cache.read(path, fmt_, scale)
    pin = st.get("sha")
    pin_ok = None
    if pin:
        pin_ok = digest.startswith(expr.substitute(pin.value, m.params).lower())
        if not pin_ok:
            diag("error", pin, f"'{rel}' changed since its version was locked (sha {expr.substitute(pin.value, m.params)} -> {digest[:12]}); review the change in the Projects tab")
    for w in warns:
        diag("warning", st, w)
    imp = {"id": iname, "file": rel, "abs": path, "format": fmt_, "sha": digest, "pinned": expr.substitute(pin.value, m.params) if pin else None,
           "pin_ok": pin_ok, "line": st.line, "tol": tol, "angtol": angtol, "mode": mode, "mtime": mtime, "size": size,
           "read_seconds": secs, "cad": _text(st, "cad", m), "cadv": _text(st, "cadv", m), "transform": T_imp.as_dict(), "parts": 0,
           "ntri": 0, "worst_deviation": 0.0, "tol_misses": 0, "not_watertight": 0, "exact": 0, "max_dvol_pct": 0.0,
           "max_brep_tolerance": 0.0, "coarse_cad": 0, "file_materials": 0}
    m.imports.append(imp)
    default_mat = _text(st, "material", m)
    default_color = None
    try:
        default_color = color_of(st, None)
    except ExprError as e:
        diag("error", st.get("color"), str(e))

    meshfile = fmt_ in MESH_FORMATS.values()
    solids = data
    if not meshfile:
        _prefetch_meshes(solids, iname, overrides, m, cache, digest, tol, angtol, mode)
    for sol in solids:
        pid = iname + "/" + "/".join(sol.path) if sol.path else iname
        o = _cad_overrides(sol, pid, overrides, m)
        def ov(key, default=None):
            return expr.substitute(o[key][0].value, m.params) if key in o else default
        try:
            ptol = expr.evaluate(ov("tol"), m.params) if "tol" in o else tol
            pang = expr.evaluate(ov("angtol"), m.params) if "angtol" in o else angtol
        except ExprError as e:
            diag("error", o.get("tol", o.get("angtol"))[0], str(e)); ptol, pang = tol, angtol
        pmode = ov("mode", mode)
        if pmode not in MODES:
            diag("error", o["mode"][0], f"mode: one of {', '.join(MODES)}"); pmode = mode
        material = ov("material", default_mat)
        # colour: an override's, else the import's color=, else the CAD file's, else the material's (display only)
        dflt = default_color or (list(sol.color) + [1.0] if sol.color else materials.display_color(material, materials.density_of(material, m.materials)))
        color = dflt
        if "color" in o:
            try:
                color = color_of(o["color"][1], color)
            except ExprError as e:
                diag("error", o["color"][0], str(e))
        enabled = True
        if "enabled" in o:
            enabled = expr.evaluate(ov("enabled"), m.params) != 0
        sens = ov("sensitive", _text(st, "sensitive", m, "none"))
        if sens not in SENSITIVE:
            diag("error", o["sensitive"][0] if "sensitive" in o else st.get("sensitive"), f"sensitive: one of {', '.join(SENSITIVE)}"); sens = "none"
        # representation
        rep, solid_key, T_local = None, None, Transform()
        if meshfile:
            mesh = sol.mesh
            V = mesh.volume()
            rep = {"mode": "mesh", "type": fmt_, "ntri": mesh.ntri, "watertight": mesh.watertight(),
                   "deviation": 0.0, "tol_met": True, "mesh_volume": V, "brep_volume": None,
                   "note": f"{fmt_.upper()} triangles are used as they are (the file carries no exact geometry)"}
            solid_key = f"{iname}:{digest[:12]}:stl" if fmt_ == "stl" else f"{iname}:{digest[:12]}:{fmt_}:{sol.shape_key}"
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
            elif enabled:
                mesh, mrep, view = cache.mesh(digest, sol, ptol, pang)
                solid_key = f"{iname}:{digest[:12]}:{sol.shape_key}:{ptol:g}:{pang:g}"
                if solid_key not in m.solids:
                    m.solids[solid_key] = _mesh_solid(view or mesh)
                    m.solids[solid_key]["display_only"] = view is not None
                m.solids[solid_key]["_mesh"] = mesh
                m.solids[solid_key]["_shape"] = sol.shape
                rep = dict(mrep, mode="mesh", type="tessellated")
            else:              # excluded from the simulation: only shown, so OCCT's mesh as it comes (not measured)
                view, vrep = cache.shown(digest, sol, max(ptol, SHOWN_TOL), pang)
                solid_key = f"{iname}:{digest[:12]}:{sol.shape_key}:{ptol:g}:{pang:g}:shown"
                if solid_key not in m.solids:
                    m.solids[solid_key] = _mesh_solid(view)
                    m.solids[solid_key]["display_only"] = True
                m.solids[solid_key]["_shape"] = sol.shape
                rep = dict(vrep, mode="mesh", type="tessellated")
            bl = cache.brep_bounds(digest, sol)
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
        sm_node = o["stepmax"][0] if "stepmax" in o else st.get("stepmax")
        m.placements.append(Placement(
            id=pid, name=pid.split("/")[-1], kind=rep["type"], group="solids", line=st.line, solid=solid_key, sensitive=sens,
            stepmax=_stepmax(m, sm_node, diag), stepmax_node=sm_node,
            transform=G, material=material, color=color, enabled=enabled, default_color=dflt, color_set=bool(default_color) or "color" in o,
            source={"type": "cad", "import": iname, "line": st.line,
                    "override_lines": sorted({ost.line for (_, ost) in o.values()})},
            rep=rep,
            cad={"import": iname, "path": "/".join(sol.path), "product": sol.name if sol.path else iname,
                 "cad_transform": C.as_dict(), "import_transform": T_imp.as_dict(), "local_frame": T_local.as_dict(),
                 "pivot": list(pivot), "pivot_global": list(T_imp.apply(pivot)),
                 "offset": offset_txt, "rotate": rotate_txt, "deviates": deviates,
                 "mode": pmode, "tol": ptol, "enabled_override": "enabled" in o,
                 "file_material": getattr(sol, "material", None)}))
        imp["parts"] += 1
        if getattr(sol, "material", None):
            imp["file_materials"] += 1
        bt = rep.get("brep_tolerance")
        if bt is not None:
            imp["max_brep_tolerance"] = max(imp["max_brep_tolerance"], bt)
            if bt > ptol:
                imp["coarse_cad"] += 1
        if rep["mode"] == "exact":
            imp["exact"] += 1
        elif not rep.get("display_only"):        # (a part only shown is not simulated: its mesh is not measured)
            imp["ntri"] += rep.get("ntri", 0)
            imp["worst_deviation"] = max(imp["worst_deviation"], rep.get("deviation", 0.0))
            imp["tol_misses"] += 0 if rep.get("tol_met", True) else 1
            imp["not_watertight"] += 0 if rep.get("watertight", True) else 1
            if dv is not None:
                imp["max_dvol_pct"] = max(imp["max_dvol_pct"], abs(dv))
        if rep["mode"] == "mesh" and not rep.get("display_only") and not rep.get("tol_met", True):
            m.diagnostics.append(Diagnostic("warning", st.line, 1,
                f"'{pid}': measured deviation {rep['deviation']:.4f} mm exceeds tol {ptol:g} mm ({rep.get('worst_surface')} surface; OCCT cannot refine it further)", 200))
        if rep["mode"] == "mesh" and not rep.get("display_only") and not rep.get("watertight", True):
            m.diagnostics.append(Diagnostic("warning", st.line, 1,
                f"'{pid}': the mesh is not watertight; Geant4 navigation in it may be unreliable", 200))


def _cad_overrides(sol, pid, overrides, m):
    """the override arguments that apply to one CAD part: key -> (argument, statement); later lines win"""
    o = {}
    fm = getattr(sol, "material", None)
    for ost in overrides:
        pat = expr.substitute(ost.positional[0].value, m.params)
        if pat == pid or fnmatch.fnmatchcase(pid, pat):
            sel = ost.get("cadmaterial")
            if sel is not None and (fm is None or fm["name"] != expr.substitute(sel.value, m.params).strip()):
                continue                  # a part the file says is made of another material (or of none)
            ost._used = True
            for a in ost.args:
                if a.key and a.key != "cadmaterial":
                    o[a.key] = (a, ost)
    return o


def _prefetch_meshes(solids, iname, overrides, m, cache, digest, tol, angtol, mode):
    """The meshes _import is about to ask for, made ahead and several at once (CadCache.prefetch); _import then finds
    them in the cache. Decided as _import decides; a part this gets wrong only costs time (_import meshes it)."""
    def ov(o, key):
        return expr.substitute(o[key][0].value, m.params)
    jobs = []
    for sol in solids:
        pid = iname + "/" + "/".join(sol.path) if sol.path else iname
        o = _cad_overrides(sol, pid, overrides, m)
        try:
            ptol = expr.evaluate(ov(o, "tol"), m.params) if "tol" in o else tol
            pang = expr.evaluate(ov(o, "angtol"), m.params) if "angtol" in o else angtol
            enabled = expr.evaluate(ov(o, "enabled"), m.params) != 0 if "enabled" in o else True
        except ExprError:
            continue
        pmode = ov(o, "mode") if "mode" in o else mode
        if pmode not in MODES:
            pmode = mode
        if pmode == "exact" or (pmode == "auto" and cache.recognize(digest, sol) is not None):
            continue
        jobs.append((digest, sol, ptol, pang, False) if enabled else (digest, sol, max(ptol, SHOWN_TOL), pang, True))
    cache.prefetch(jobs)


class _LazySolid:
    """a GDML solid for CadCache.mesh: its exact B-rep is built only when a mesh is not in the cache"""

    def __init__(self, node, key):
        self.node, self.shape_key, self._shape = node, "g4", None
        self.key = key

    @property
    def shape(self):
        if self._shape is None:
            from . import gdml
            self._shape = gdml.shape(self.node)
        return self._shape


def _overrides_for(pid, overrides, m):
    o = {}
    for ost in overrides:
        pat = expr.substitute(ost.positional[0].value, m.params)
        if pat == pid or fnmatch.fnmatchcase(pid, pat):
            if ost.get("cadmaterial") is not None:
                continue                      # GDML volumes have their own materials, none named by a CAD file
            ost._used = True
            for a in ost.args:
                if a.key:
                    o[a.key] = (a, ost)
    return o


def _gdml_materials(g, m, iname, line):
    """GDML materials -> Accelotl materials: Geant4's NIST materials by name; the others defined from their
    composition (elements by Z, as Geant4's natural isotope mixtures), with density, state, temperature,
    pressure and mean excitation energy as in the file. -> {file material name: Accelotl name}"""
    from . import gdml
    nist = materials.nist()
    out = {}

    def resolve(fname):
        if fname in out:
            return out[fname]
        d = g.materials.get(fname)
        if d is None:
            # not defined in the file: Geant4's reader takes a material the application already built (here: defined
            # in the .acc file before the import), else one from its NIST database
            if gdml.clean(fname) in m.materials or gdml.clean(fname) in nist:
                out[fname] = gdml.clean(fname)
                return out[fname]
            raise ExprError(f"GDML: unknown material {fname} (define it in the .acc file before the import, or in the GDML file)")
        name = d["name"]
        if name in nist:
            out[fname] = name
            return name
        if d["components"]:
            kinds = {c[2] for c in d["components"]}
            if len(kinds) > 1:
                raise ExprError(f"GDML material {name}: mixes atom counts and mass fractions")
            kind = "elements" if kinds == {"composite"} else "fractions"
            comps = []
            for ref, n, _ in d["components"]:
                if ref in g.elements or gdml.clean(ref) in materials.ELEMENTS:
                    # an undefined element: Geant4's reader builds the NIST element of that symbol (and an element
                    # wins over a material of the same name, as there)
                    z = g.elements[ref] if ref in g.elements else materials.ELEMENTS.index(gdml.clean(ref)) + 1
                    if not 1 <= z <= len(materials.ELEMENTS):
                        raise ExprError(f"GDML material {name}: element with Z = {z}")
                    comps.append((materials.ELEMENTS[z - 1], int(round(n)) if kind == "elements" else n))
                elif kind == "fractions" and (ref in g.materials or gdml.clean(ref) in nist):
                    comps.append((resolve(ref), n))
                else:
                    raise ExprError(f"GDML material {name}: unknown component {ref}")
        else:
            kind, comps = "fractions", [(materials.ELEMENTS[d["Z"] - 1], 1.0)]
        target = name if name not in m.materials and name not in materials.ELEMENTS else f"{iname}_{name}"
        mat = {"name": target, "density": d["density"], kind: comps, "state": d["state"], "line": line, "source": f"GDML import {iname}"}
        for k, v in (("temperature", d["T"]), ("pressure", d["P"]), ("mee", d["mee"])):
            if v is not None:
                mat[k] = v
        m.materials[target] = mat
        out[fname] = target
        return target
    for p in g.placed:
        resolve(p["material"])
    return out


def _import_gdml(st, m, cache, overrides, diag, color_of, rel, path, iname, tol, angtol, T_imp):
    """`import FILE.gdml`: every placed volume of the file (below its world volume) becomes a part, in its mother."""
    from . import gdml
    for k in ("material", "mode", "units"):
        if st.get(k):
            diag("error", st.get(k), f"{k}= does not apply to a GDML import (the file carries its materials and units; "
                                     "change a material with override PATTERN material=)")
    mtime, size, digest, g, warns, secs = cache.read(path, "gdml", 1.0)
    pin = st.get("sha")
    pin_ok = None
    if pin:
        pin_ok = digest.startswith(expr.substitute(pin.value, m.params).lower())
        if not pin_ok:
            diag("error", pin, f"'{rel}' changed since its version was locked (sha {expr.substitute(pin.value, m.params)} -> {digest[:12]}); review the change in the Projects tab")
    wv = g.volumes[g.world]
    wsol = g.solids[wv["solid"]]
    world = {"volume": gdml.clean(g.world), "material": gdml.clean(wv["material"]), "solid": wsol["type"]}
    if wsol["type"] == "G4Box":
        world["size"] = [2 * wsol["dx"], 2 * wsol["dy"], 2 * wsol["dz"]]
    imp = {"id": iname, "file": rel, "abs": path, "format": "gdml", "sha": digest, "pinned": expr.substitute(pin.value, m.params) if pin else None,
           "pin_ok": pin_ok, "line": st.line, "tol": tol, "angtol": angtol, "mode": "exact", "mtime": mtime, "size": size,
           "read_seconds": secs, "cad": _text(st, "cad", m), "cadv": _text(st, "cadv", m), "transform": T_imp.as_dict(), "parts": 0,
           "ntri": 0, "worst_deviation": 0.0, "tol_misses": 0, "not_watertight": 0, "exact": 0, "max_dvol_pct": 0.0,
           "max_brep_tolerance": 0.0, "coarse_cad": 0, "world": world, "materials": {}, "solid_types": []}
    m.imports.append(imp)
    if "property" in g.notes or "skinsurface" in g.notes or "bordersurface" in g.notes:
        diag("warning", st, f"'{iname}': the file's optical properties and surfaces are not used (Accelotl does not track optical photons)")
    try:
        matmap = _gdml_materials(g, m, iname, st.line)
    except ExprError as e:
        diag("error", st, str(e))
        return
    imp["materials"] = {gdml.clean(k): v for k, v in matmap.items()}
    default_color = None
    try:
        default_color = color_of(st, None)
    except ExprError as e:
        diag("error", st.get("color"), str(e))
    finals = []                 # per placed volume: (pid, F in the import frame, enabled)
    types = set()
    for p in g.placed:
        pid = iname + "/" + "/".join(p["path"])
        o = _overrides_for(pid, overrides, m)
        def ov(key, default=None):
            return expr.substitute(o[key][0].value, m.params) if key in o else default
        try:
            ptol = expr.evaluate(ov("tol"), m.params) if "tol" in o else tol
            pang = expr.evaluate(ov("angtol"), m.params) if "angtol" in o else angtol
        except ExprError as e:
            diag("error", o.get("tol", o.get("angtol"))[0], str(e)); ptol, pang = tol, angtol
        if "mode" in o:
            diag("error", o["mode"][0], "mode= does not apply to GDML parts (they are always the file's exact Geant4 solids)")
        node = g.solids[p["solid"]]
        types |= gdml.types_used(node)
        key = gdml.node_key(node)
        solid_key = f"gdml:{key}:{ptol:g}:{pang:g}"
        if solid_key not in m.solids:
            if node["type"] == "G4TessellatedSolid":
                mesh = gdml.tessellated_mesh(node)
                mrep, view, shape_fn = {"deviation": 0.0, "tol_met": True, "ntri": mesh.ntri, "watertight": mesh.watertight(),
                                        "brep_volume": None, "mesh_volume": mesh.volume()}, None, None
            else:
                if not cad.ocp_available():
                    raise CompileError(_no_occt("GDML import (for the display)"))
                sol = _LazySolid(node, key)
                mesh, mrep, view = cache.mesh(key, sol, ptol, pang)
                shape_fn = lambda sol=sol: sol.shape
            sd = _mesh_solid(view or mesh)
            sd["display_only"] = True                   # the simulation uses the Geant4 solid itself
            sd["_mesh_display"] = sd["_mesh"] = mesh     # display, measurement on facets, STL export
            sd["_g4"] = node
            sd["_rep"] = mrep
            if shape_fn:
                sd["_shape_fn"] = shape_fn
            m.solids[solid_key] = sd
        sd = m.solids[solid_key]
        mrep, mesh = sd["_rep"], sd["_mesh_display"]
        bl = mesh.bounds()
        tess = node["type"] == "G4TessellatedSolid"
        rep = {"mode": "exact", "type": node["type"], "gdml_types": sorted(gdml.types_used(node)),
               "volume": mrep.get("brep_volume") or mrep.get("mesh_volume"), "bounds_local": bl,
               "deviation": mrep.get("deviation", 0.0), "tol_met": mrep.get("tol_met", True), "ntri": mrep.get("ntri"),
               "watertight": mrep.get("watertight", True), "brep_volume": mrep.get("brep_volume"), "mesh_volume": mrep.get("mesh_volume"),
               "note": ("the facets of the GDML file, simulated and shown as they are" if tess else
                        "the GDML file's Geant4 solid, simulated as it is; the display mesh is measured against its exact B-rep")}
        # placement in the import frame: the mother's final placement (with its overrides) and this volume's
        parent = p["parent"]
        Fp = finals[parent][1] if parent is not None else Transform()
        C = Fp @ p["local"]
        pivot_local = _bounds_centre(bl)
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
        enabled = expr.evaluate(ov("enabled"), m.params) != 0 if "enabled" in o else True
        if parent is not None and not finals[parent][2]:
            enabled = False                             # a daughter cannot exist without its mother
        finals.append((pid, F, enabled))
        sens = ov("sensitive", _text(st, "sensitive", m, "none"))
        if sens not in SENSITIVE:
            diag("error", o["sensitive"][0] if "sensitive" in o else st.get("sensitive"), f"sensitive: one of {', '.join(SENSITIVE)}"); sens = "none"
        material = ov("material", matmap[p["material"]])
        # a GDML file has no colours: show each part in its material's colour (display only)
        dflt = default_color or materials.display_color(material, materials.density_of(material, m.materials))
        color = dflt
        if "color" in o:
            try:
                color = color_of(o["color"][1], color)
            except ExprError as e:
                diag("error", o["color"][0], str(e))
        sm_node = o["stepmax"][0] if "stepmax" in o else st.get("stepmax")
        m.placements.append(Placement(
            id=pid, name=p["name"], kind=node["type"], group="solids", line=st.line, solid=solid_key, sensitive=sens,
            stepmax=_stepmax(m, sm_node, diag), stepmax_node=sm_node,
            transform=T_imp @ F, material=material, color=color, enabled=enabled, default_color=dflt, color_set=bool(default_color) or "color" in o,
            parent=finals[parent][0] if parent is not None else None,
            local=(Fp.inverse() @ F) if parent is not None else None,
            source={"type": "cad", "import": iname, "line": st.line, "override_lines": sorted({ost.line for (_, ost) in o.values()})},
            rep=rep,
            cad={"import": iname, "path": "/".join(p["path"]), "product": p["volume"], "format": "gdml",
                 "cad_transform": C.as_dict(), "import_transform": T_imp.as_dict(), "local_frame": Transform().as_dict(),
                 "pivot": list(pivot), "pivot_global": list(T_imp.apply(pivot)),
                 "offset": offset_txt, "rotate": rotate_txt, "deviates": bool(offset_txt or rotate_txt),
                 "mode": "exact", "tol": ptol, "enabled_override": "enabled" in o,
                 "parent": finals[parent][0] if parent is not None else None}))
        imp["parts"] += 1
        imp["exact"] += 1
        imp["ntri"] += rep.get("ntri") or 0
        imp["worst_deviation"] = max(imp["worst_deviation"], rep["deviation"] or 0.0)
        imp["tol_misses"] += 0 if rep["tol_met"] else 1
        imp["not_watertight"] += 0 if rep["watertight"] else 1
    imp["solid_types"] = sorted(types)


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


_MESH_TEXT = {}      # id(Mesh) -> (Mesh, vertices_b64, faces_b64), see _mesh_solid


def _mesh_solid(mesh):
    """a mesh for the scene. Its text form is made once per mesh: the GUI server compiles a model again for every
    pending change, and the meshes come from the cache, so a large model's 300 MB of mesh text is not repeated per
    compile (the Mesh is kept with it, so its id cannot be reused)."""
    import array
    hit = _MESH_TEXT.get(id(mesh))
    if hit is None or hit[0] is not mesh:
        if len(_MESH_TEXT) > 200_000:
            _MESH_TEXT.clear()
        hit = _MESH_TEXT[id(mesh)] = (mesh, base64.b64encode(array.array("f", mesh.vertices).tobytes()).decode(),
                                      base64.b64encode(mesh.faces.tobytes()).decode())
    return {"kind": "tessellated", "nv": len(mesh.vertices) // 3, "nf": len(mesh.faces) // 3,
            "vertices_b64": hit[1], "faces_b64": hit[2]}


# --------------------------------------------------------------------------- scene

def _num(x):
    return float(f"{x:.6g}")


def describe(p, m):
    gd = bool(p.cad) and p.cad.get("format") == "gdml"
    lines = [p.id + (f"   ({'GDML volume' if gd else 'CAD'}: {p.cad['product']})" if p.cad else "")]
    r = p.rep
    s = m.solids[p.solid]
    if "_g4" in s:                                   # a GDML solid: simulated as the file's Geant4 solid
        n = s["_g4"]
        parts = sorted(set(r.get("gdml_types", [])) - {n["type"]})
        lines.append(f"exact {n['type']}" + (f" '{n['name']}'" if n.get("name") else "") + " from GDML" + (f" (of {', '.join(parts)})" if parts else "")
                     + f" · volume {_num(r['volume'])} mm3")
        if r.get("brep_volume") is not None:
            lines.append(f"display mesh · {r.get('ntri', 0)} triangles · measured deviation {r.get('deviation', 0):.4f} mm (tol {p.cad['tol']:g})"
                         + ("" if r.get("tol_met", True) else " · TOLERANCE NOT MET"))
        else:
            lines.append(f"facets of the GDML file · {r.get('ntri', 0)} triangles · " + ("watertight" if r.get("watertight") else "NOT watertight"))
        if p.cad.get("parent"):
            lines.append(f"inside {p.cad['parent']}")
    elif r["mode"] == "exact":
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
    elif r.get("display_only"):
        lines.append(f"shown only · {r.get('ntri', 0)} triangles, not measured: excluded from the simulation "
                     f"(meshed at tol {p.cad['tol']:g} mm and measured when it is switched on)")
        if r.get("brep_tolerance") is not None:
            lines.append(f"CAD file tolerance (B-rep): {r['brep_tolerance']:.4f} mm")
    else:
        tol_txt = "" if r.get("type") in MESH_FORMATS.values() else f" (tol {r['tol']:g})"
        dev = r.get("deviation")
        lines.append(f"mesh · {r.get('ntri', 0)} triangles" + (f" · measured deviation {dev:.4f} mm{tol_txt}" if r.get("type") not in MESH_FORMATS.values() else f" · from {r['type'].upper()}"))
        extra = []
        if r.get("dvol_pct") is not None:
            extra.append(f"ΔV {r['dvol_pct']:+.4f} % vs CAD")
        extra.append("watertight" if r.get("watertight") else "NOT watertight")
        if r.get("type") not in MESH_FORMATS.values() and not r.get("tol_met", True):
            extra.append("TOLERANCE NOT MET")
        lines.append(" · ".join(extra))
        if r.get("brep_tolerance") is not None:
            lines.append(f"CAD file tolerance (B-rep): {r['brep_tolerance']:.4f} mm")
        if r.get("display_ntri"):
            lines.append(f"shown with a lighter display mesh ({r['display_ntri']} triangles, {r['display_deviation']:.3f} mm); simulated with the mesh above")
    lines.append(f"material {p.material or '— none —'}" + ({"edep": " · sensitive: energy deposit (DetectorOutput)", "virtual": " · virtual detector (VirtualOutput)"}.get(getattr(p, "sensitive", "none"), "")))
    sm = effective_stepmax(getattr(p, "stepmax", None), (m.physics or {}).get("stepmax"))
    if sm is not None:
        lines.append(f"step limit {sm:g} mm" + (" (its own)" if getattr(p, "stepmax", None) == sm else " (physics stepmax)"))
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


def _field_scene(f):
    """A field for the GUI: its outline (local bounds and global transform) and a description."""
    out = {"name": f["name"], "kind": f["kind"], "line": f["line"], "scale": f["scale"], "time": bool(f.get("time"))}
    trig = ([f"trigger {f['trigger']}: on {f['t0']:g} ns after it fires (probe time = time since the trigger)"]
            if f.get("trigger") else [])
    if f["kind"] == "map":
        h = f["header"]
        G = f["transform"] @ h["transform"]
        out.update(electric=h["electric"], radial=h["radial"], bounds_local=h["lo"] + h["hi"], rotation=list(G.R), position=list(G.t),
                   info=[f"field map {f['name']}: {'E' if h['electric'] else 'B'}, {'radial (r, z)' if h['radial'] else '3D'}, {h['files']} file(s)",
                         f"{f['file']} · grid {' × '.join(str(_num(s)) for s in h['step'])} mm · {f['interpolation']} interpolation",
                         f"scale {_num(f['scale'])}" + (" · time profile" if f.get("time") else "") + f" · line {f['line']}"] + trig)
    else:
        out.update(electric=any(f["E"]), B=f["B"], E=f["E"], rotation=list(f["transform"].R), position=list(f["transform"].t),
                   info=[f"uniform field {f['name']}: B ({', '.join(str(_num(x)) for x in f['B'])}) T, E ({', '.join(str(_num(x)) for x in f['E'])}) kV/mm",
                         ("inside a box " + " × ".join(str(_num(2 * h)) for h in f["half"]) + " mm") if f.get("half") else "everywhere",
                         f"line {f['line']}"] + trig)
        if f.get("half"):
            out["bounds_local"] = [-h for h in f["half"]] + list(f["half"])
    return out


def scene(m, title, path):
    """The JSON the GUI draws (an extension of the reference viewer's SCENE format)."""
    placements = []
    for p in m.placements:
        T = p.transform
        placements.append({
            "id": p.id, "name": p.name, "element": p.id, "kind": p.kind, "group": p.group, "line": p.line,
            "position": list(T.t), "rotation": list(T.R), "rotation_str": rotation_string(T.R, 9),
            "solid": p.solid, "color": [float(c) for c in p.color], "material": p.material, "enabled": p.enabled,
            "material_color": materials.display_color(p.material, materials.density_of(p.material, m.materials)),
            "default_color": [float(c) for c in getattr(p, "default_color", p.color)], "color_set": getattr(p, "color_set", False),
            "kill": 0, "info": describe(p, m), "source": p.source, "rep": {k: v for k, v in p.rep.items() if not k.startswith("_")},
            "cad": p.cad, "material_error": getattr(p, "material_error", False), "sensitive": getattr(p, "sensitive", "none"),
            "stepmax": getattr(p, "stepmax", None),
            "stepmax_effective": effective_stepmax(getattr(p, "stepmax", None), (m.physics or {}).get("stepmax"))})
    solids = {k: {kk: vv for kk, vv in v.items() if not kk.startswith("_")} for k, v in m.solids.items()}
    beams = []
    for b in m.beams:
        if not b.get("position"):
            continue
        if b["type"] == "file":
            info = ["beam (file)", f"file {b['file']}", f"preview of the first {b['n']} particles: mean ({', '.join(str(_num(x)) for x in b['position'])}) mm, "
                    f"mean |p| {_num(b['mean_momentum'])} MeV/c", f"line {b['line']}"]
            if b["placement"].R != I3 or any(b["placement"].t):
                info.insert(2, f"placed at ({', '.join(str(_num(x)) for x in b['placement'].t)}) mm"
                               + (f", rotation {rotation_string(b['placement'].R)}" if b["placement"].R != I3 else ""))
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
        "world": {k: v for k, v in m.world.items() if k != "stepmax_node"}, "physics_stepmax": (m.physics or {}).get("stepmax"), "beam": [{k: (v.as_dict() if isinstance(v, Transform) else v) for k, v in b.items() if k != "path"} for b in m.beams], "fields": [_field_scene(f) for f in m.fields], "trajectories": {"colors": (m.trajectories or {}).get("colors", {})}, "spin": m.spin,
        "physics": m.physics, "run": m.run, "output": m.output,
        "diagnostics": [d.as_dict() for d in m.diagnostics],
    }


def compile_file(path, params=None, cache=None):
    with open(path, encoding="utf-8") as f:
        text = f.read()
    return compile_text(text, path, params, cache), text
