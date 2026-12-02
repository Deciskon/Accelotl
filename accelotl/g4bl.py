"""G4beamline (.g4bl) input <-> Accelotl.

IMPORT (`convert`): a G4beamline input is read as G4beamline 3 reads it -- `param` (with -unset), `$name`
substitution, expressions, `if`/`elseif`/`else`/`endif` (block and one-line), `do`/`enddo`, `include`,
`group`/`endgroup`, `start`/`corner` centerline coordinates, `place` (x y z rotation rename copies front parent
coordinates, and per-place element arguments) -- and written as an Accelotl project:

- box, tubs, sphere and polycone placed in the world -> `part` lines (the numbers and the rotation string as
  written; enclosing groups and the centerline frame are appended to the string, which composes exactly);
- virtualdetector -> `virtualdetector`; detector -> a part with sensitive=edep;
- what the .acc language has no statement for (boolean, extrusion, tessellatedsolid, torus) and every volume
  placed inside another (parent=, groups with their own material) -> NAME_geometry.gdml with Geant4's own
  solids, imported by the .acc file (materials by name; colours, step limits, detectors as overrides);
- material, beam (ascii -> beam file=, gaussian -> particle gun at the mean), physics, nEvents -> run events.

Fields, kill=1, trackcuts and output commands have no Accelotl counterpart: they are listed in the report and
kept as comments, never dropped silently.

EXPORT (`write`): an Accelotl model as G4beamline input; see write().

Conventions (verified on the 187 placements of a G4beamline 3.08 model in reference/): `rotation=X90,Y30`
turns the element about the fixed axes in order, R = R_Y(30) R_X(90) (the .acc convention); a boolean's
rotation= is the FRAME rotation of element2 (Geant4's boolean constructor), so element2 is turned by R^T.
The rest follows the G4beamline 3 user's guide as far as it could be checked: G4beamline itself was not
available, so assumptions are named in the report (e.g. defaults) and exported files are not validated by it.
"""
import math
import os
import re
import time

from . import expr, materials
from .geom import I3, Transform, decompose_xyz, mmul, mT, mvec, rotation_matrix


class G4blError(ValueError):
    pass


SOLID_CMDS = {"box", "tubs", "sphere", "polycone", "torus", "extrusion", "tessellatedsolid", "boolean"}
ELEMENT_CMDS = SOLID_CMDS | {"virtualdetector", "detector"}
FIELD_CMDS = {"fieldmap", "fieldexpr", "genericbend", "genericquad", "genericsextupole", "solenoid", "coil", "multipole",
              "idealsectorbend", "helicaldipole", "lilens", "pillbox", "rfdevice", "absorber", "fieldlines", "tune"}
PHYSICS_NOTES = {"trackcuts": "track cuts (killed particles / energy cuts) are not converted: Accelotl tracks every particle",
                 "particlefilter": "particle filters are not converted", "usertrackfilter": "user track filters are not converted",
                 "spacecharge": "space charge is not converted", "collective": "collective effects are not converted"}
QUIET = {"particlecolor", "trace", "printf", "output", "newparticlentuple", "zntuple", "beamlossntuple", "trackfile", "histogram",
         "g4ui", "geometry", "showmaterial", "list", "printfield", "probefield", "histofile", "profile", "totalenergy",
         "ntuple", "timentuple", "eventcuts", "reference", "randomseed", "define", "demo", "help", "label", "material_list"}
PLACE_KEYS = {"x", "y", "z", "rotation", "rename", "parent", "copies", "front", "coordinates"}
# G4beamline's own material names -> Geant4 NIST (anything else: the NIST name, with or without G4_)
G4BL_MATERIALS = {"vacuum": ("G4_Galactic", "G4beamline's Vacuum (an extremely thin gas, like G4_Galactic)"),
                  "air": ("G4_AIR", None), "scintillator": ("G4_PLASTIC_SC_VINYLTOLUENE", "G4beamline's Scintillator taken as polyvinyltoluene"),
                  "lh2": ("G4_lH2", None), "stainless304": ("G4_STAINLESS-STEEL", "Stainless304 taken as G4_STAINLESS-STEEL (check the composition)"),
                  "stainless316": ("G4_STAINLESS-STEEL", "Stainless316 taken as G4_STAINLESS-STEEL (check the composition)"),
                  "brass": ("G4_BRASS", None), "bronze": ("G4_BRONZE", None), "concrete": ("G4_CONCRETE", None),
                  "water": ("G4_WATER", None), "lucite": ("G4_PLEXIGLASS", None), "polyethylene": ("G4_POLYETHYLENE", None)}
_REF = re.compile(r"\$\{(\w+)\}|\$\((\w+)\)|\$(\w+)")


def _n(x):
    """a number as text: the shortest exact form (60 for 60.0)"""
    x = float(x) + 0.0
    if x == int(x) and abs(x) < 1e15:
        return str(int(x))
    return repr(x)


class Element:
    def __init__(self, cmd, name, args, pos, where):
        self.cmd, self.name, self.args, self.pos, self.where = cmd, name, dict(args), list(pos), where

    def with_args(self, extra):
        return Element(self.cmd, self.name, dict(self.args, **extra), self.pos, self.where) if extra else self


class Group:
    def __init__(self, name, args, where):
        self.name, self.args, self.where, self.members = name, dict(args), where, []


class Placed:
    """one physical volume: its element, its transform (global, or local in its mother) and how it was placed"""
    def __init__(self, name, element, local, ops, mother, where, material=None):
        self.name, self.element, self.local, self.ops, self.mother, self.where = name, element, local, ops, mother, where
        self.children = []
        self.material = material
        self.T = mother.T @ local if mother else local


# --------------------------------------------------------------------------- reading

def _logical_lines(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        lines = f.read().replace("\r", "").split("\n")
    out, buf, start = [], "", None
    for i, raw in enumerate(lines, 1):
        s = raw.rstrip()
        if not buf:
            t = s.strip()
            if not t or t[0] in "#*":
                continue
            start = i
        if s.endswith("\\"):
            buf += s[:-1] + " "
            continue
        buf += s
        out.append((path, start, buf.strip()))
        buf = ""
    if buf.strip():
        out.append((path, start, buf.strip()))
    return out


def _tokens(line):
    toks, cur, q, quoted = [], [], None, False
    for ch in line:
        if q:
            if ch == q:
                q = None
            else:
                cur.append(ch)
        elif ch in "\"'":
            q, quoted = ch, True
        elif ch.isspace():
            if cur or quoted:
                toks.append("".join(cur))
            cur, quoted = [], False
        else:
            cur.append(ch)
    if q:
        raise G4blError("a quote is not closed")
    if cur or quoted:
        toks.append("".join(cur))
    return toks


def _args(tokens):
    """-> (positional, {key: value}); a key is a word before '=' (G4beamline argument names)"""
    pos, kw = [], {}
    for t in tokens:
        m = re.match(r"([A-Za-z_][\w.+-]*)=(.*)$", t, re.S)
        if m:
            kw[m.group(1)] = m.group(2)
        else:
            pos.append(t)
    return pos, kw


def _blocks(lines, i=0, until=()):
    """the input as a tree: ("cmd", where, text) | ("if", where, [(cond|None, items)]) | ("do", where, spec, items)"""
    items = []
    while i < len(lines):
        f, n, text = lines[i]
        w = text.split(None, 1)
        cmd, rest = w[0], (w[1] if len(w) > 1 else "")
        if cmd in until:
            return items, i
        if cmd == "if" and '"' not in rest and "'" not in rest:
            branches, cond = [], rest
            i += 1
            while True:
                body, i = _blocks(lines, i, ("elseif", "else", "endif"))
                branches.append((cond, body))
                if i >= len(lines):
                    raise G4blError(f"{f}:{n}: if without endif")
                c2 = lines[i][2].split(None, 1)
                if c2[0] == "endif":
                    break
                cond = c2[1] if c2[0] == "elseif" and len(c2) > 1 else None
                i += 1
            items.append(("if", (f, n), branches))
            i += 1
            continue
        if cmd == "do":
            body, j = _blocks(lines, i + 1, ("enddo",))
            if j >= len(lines):
                raise G4blError(f"{f}:{n}: do without enddo")
            items.append(("do", (f, n), rest, body))
            i = j + 1
            continue
        items.append(("cmd", (f, n), text))
        i += 1
    if until:
        raise G4blError(f"missing {until[-1]}")
    return items, i


_COND = {"pi": math.pi, "e": math.e}


def _condition(text):
    """G4beamline's if: numeric comparisons with == != < <= > >= && || ! (strings compare as text)"""
    t = text.replace("&&", " and ").replace("||", " or ")
    t = re.sub(r"!(?!=)", " not ", t)
    import ast
    try:
        tree = ast.parse(t, mode="eval").body
    except SyntaxError:
        m = re.match(r"\s*(.*?)\s*(==|!=)\s*(.*?)\s*$", text)
        if m:
            return (m.group(1) == m.group(3)) == (m.group(2) == "==")
        raise G4blError(f"cannot evaluate the condition '{text}'")

    def ev(n):
        if isinstance(n, ast.BoolOp):
            vals = [ev(v) for v in n.values]
            return all(vals) if isinstance(n.op, ast.And) else any(vals)
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.Not):
            return not ev(n.operand)
        if isinstance(n, ast.Compare):
            left = ev(n.left)
            for op, c in zip(n.ops, n.comparators):
                right = ev(c)
                ok = {ast.Eq: left == right, ast.NotEq: left != right, ast.Lt: left < right, ast.LtE: left <= right,
                      ast.Gt: left > right, ast.GtE: left >= right}.get(type(op))
                if not ok:
                    return False
                left = right
            return True
        return expr.evaluate(ast.unparse(n), {})
    return bool(ev(tree))


class Reader:
    def __init__(self, params=None):
        self.params = {}
        self.fixed = dict(params or {})          # given by the caller (G4beamline's command-line parameters)
        self.elements, self.groups, self.defining = {}, {}, []
        self.placed, self.by_element, self.names = [], {}, set()
        self.materials, self.material_notes = {}, {}
        self.beam = self.physics = None
        self.events = None
        self.frames = [(0.0, Transform(), [])]   # centerline segments: (centerline z, frame, rotation ops)
        self.next_z = {}                          # group name ('' at the top) -> front of the next element
        self.notes, self.comments, self.files = [], [], set()
        self.unknown_refs = set()
        self.field_names = set()                  # fields are noted once and not placed

    def note(self, where, msg):
        self.notes.append((os.path.basename(where[0]), where[1], msg))

    # ---- control flow
    def read(self, path):
        path = os.path.abspath(path)
        if path in self.files:
            raise G4blError(f"{path} is included twice (a cycle?)")
        self.files.add(path)
        items, _ = _blocks(_logical_lines(path))
        self._run(items)

    def _run(self, items):
        for it in items:
            try:
                if it[0] == "cmd":
                    self._command(it[1], self._expand(it[2], it[1]))
                elif it[0] == "if":
                    for cond, body in it[2]:
                        if cond is None or _condition(self._expand(cond, it[1])):
                            self._run(body)
                            break
                else:
                    self._do(it)
            except (G4blError, expr.ExprError) as e:
                self.note(it[1], str(e))

    def _do(self, it):
        spec = self._expand(it[2], it[1]).replace("=", " ").replace(",", " ").split()
        if len(spec) not in (3, 4):
            raise G4blError(f"do: 'do VAR FIRST LAST [STEP]', not '{it[2]}'")
        var, a, b = spec[0], expr.evaluate(spec[1], {}), expr.evaluate(spec[2], {})
        step = expr.evaluate(spec[3], {}) if len(spec) == 4 else 1.0
        if step == 0 or (b - a) / step > 100000:
            raise G4blError("do: the loop is empty or too long")
        v = a
        while (step > 0 and v <= b + 1e-12) or (step < 0 and v >= b - 1e-12):
            self.params[var] = _n(v)
            self._run(it[3])
            v += step

    def _expand(self, text, where):
        def repl(m):
            k = m.group(1) or m.group(2) or m.group(3)
            if k in self.fixed:
                return self.fixed[k]
            if k in self.params:
                return self.params[k]
            if k not in self.unknown_refs:
                self.unknown_refs.add(k)
                self.note(where, f"${k} is not defined (left as is)")
            return m.group(0)
        for _ in range(20):
            new = _REF.sub(repl, text)
            if new == text:
                return new
            text = new
        raise G4blError("parameters nest too deeply (a cycle?)")

    # ---- commands
    def _command(self, where, text):
        if text.startswith("if") and ('"' in text or "'" in text) and text.split(None, 1)[0] == "if":
            # the one-line form: if CONDITION "command" "command" ... (the commands run when the condition holds)
            rest = text.split(None, 1)[1]
            q = min(i for i in (rest.find('"'), rest.find("'")) if i >= 0)
            if _condition(rest[:q]):
                for c in _tokens(rest[q:]):
                    if c.strip():
                        self._command(where, self._expand(c.strip(), where))
            return
        toks = _tokens(text)
        cmd, pos, kw = toks[0], *_args(toks[1:])
        if cmd == "param":
            unset = "-unset" in pos
            for k, v in kw.items():
                if k in self.fixed or (unset and k in self.params):
                    continue
                try:
                    self.params[k] = _n(expr.evaluate(v, {}))
                except (expr.ExprError, ValueError, TypeError, OverflowError):
                    self.params[k] = v
        elif cmd == "include":
            if not pos:
                raise G4blError("include FILE")
            self.read(os.path.join(os.path.dirname(where[0]), pos[0]))
        elif cmd in ELEMENT_CMDS:
            if not pos:
                raise G4blError(f"{cmd} needs a name")
            if pos[0] in self.elements or pos[0] in self.groups:
                self.note(where, f"{pos[0]} is defined again (the new definition is used from here on)")
            self.elements[pos[0]] = Element(cmd, pos[0], kw, pos[1:], where)
        elif cmd == "group":
            if not pos:
                raise G4blError("group needs a name")
            g = Group(pos[0], kw, where)
            self.groups[g.name] = g
            self.defining.append(g)
        elif cmd == "endgroup":
            if not self.defining:
                raise G4blError("endgroup without group")
            self.defining.pop()
        elif cmd == "place":
            if not pos:
                raise G4blError("place needs an element name")
            if self.defining:
                self.defining[-1].members.append((pos[0], kw, where))
            else:
                self._place_top(pos[0], kw, where)
        elif cmd == "material":
            self._material(pos, kw, where)
        elif cmd == "beam":
            self.beam = {"type": pos[0] if pos else "gaussian", "args": kw, "where": where, "frame": self.frames[-1]}
            if kw.get("nEvents"):
                self.events = int(expr.evaluate(kw["nEvents"], {}))
            if len(pos) > 1 or self.beam["type"] not in ("ascii", "gaussian", "rectangular", "ellipse"):
                self.note(where, f"beam {self.beam['type']}: converted as well as possible (check the beam line)")
        elif cmd == "physics":
            self.physics = pos[0] if pos else "QGSP_BERT"
            if kw:
                self.note(where, f"physics options {', '.join(f'{k}={v}' for k, v in kw.items())} are not converted")
        elif cmd == "start":
            R, ops = self._rotation(kw.get("rotation", ""))
            T = Transform(R, [self._num(kw, k, 0.0) for k in "xyz"])
            self.frames = [(self._num(kw, "initialZ", 0.0), T, ops)]
        elif cmd == "corner":
            if "z" not in kw:
                raise G4blError("corner needs z=")
            zc = self._num(kw, "z")
            z0, T0, ops0 = self.frames[-1]
            R, ops = self._rotation(kw.get("rotation", ""))
            self.frames.append((zc, Transform(mmul(T0.R, R), T0.apply((0.0, 0.0, zc - z0))), ops + ops0))
            self.note(where, "corner: the centerline turns here (positions after it are converted to global coordinates)")
        elif cmd in FIELD_CMDS:
            if pos:
                self.field_names.add(pos[0])
            self.comments.append((where, text))
            self.note(where, f"{cmd} {pos[0] if pos else ''}: not converted (Accelotl's fields are `fieldmap`/`field` lines; "
                             "G4beamline's map format and its magnet/RF elements are not read yet); kept as a comment")
        elif cmd in PHYSICS_NOTES:
            self.comments.append((where, text))
            self.note(where, PHYSICS_NOTES[cmd])
        elif cmd in QUIET:
            self.comments.append((where, text))
        else:
            self.comments.append((where, text))
            self.note(where, f"unknown command '{cmd}': kept as a comment")

    def _num(self, kw, key, default=None):
        if key not in kw or kw[key] == "":
            if default is None:
                raise G4blError(f"{key}= is required")
            return float(default)
        return float(expr.evaluate(kw[key], {}))

    def _list(self, kw, key):
        return [float(expr.evaluate(x, {})) for x in expr.split_top(kw[key])] if kw.get(key) else []

    def _rotation(self, text):
        """'X90,Y-30' -> (R, [('X', 90.0), ('Y', -30.0)])"""
        ops = []
        for item in expr.split_top(text or ""):
            item = item.strip()
            if not item:
                continue
            ax = item[0].upper()
            if ax not in "XYZ":
                raise G4blError(f"rotation: '{item}' should be X, Y or Z followed by an angle in degrees")
            ops.append((ax, float(expr.evaluate(item[1:].strip("()") if item[1:].startswith("(") and item.endswith(")") else item[1:], {}))))
        return rotation_matrix(ops), ops

    def _material(self, pos, kw, where):
        if not pos:
            raise G4blError("material needs a name")
        name = pos[0]
        known = {"density", "a", "z", "A", "Z", "pressure", "temperature", "state", "keep", "kill", "color"}
        comps = [(k, v) for k, v in kw.items() if k not in known] + [tuple(p.split(",", 1)) for p in pos[1:] if "," in p]
        d = {"density": self._num(kw, "density"), "state": kw.get("state"), "where": where}
        for k in ("pressure", "temperature"):
            if kw.get(k):
                d[k] = self._num(kw, k)
        zz = kw.get("Z", kw.get("z"))
        if zz and not comps:
            Z = int(round(float(expr.evaluate(zz, {}))))
            if not 1 <= Z <= len(materials.ELEMENTS):
                raise G4blError(f"material {name}: Z = {Z}")
            d["fractions"] = [(materials.ELEMENTS[Z - 1], 1.0)]
            self.note(where, f"material {name}: Z={Z} taken as the natural element {materials.ELEMENTS[Z - 1]} (A= is not used)")
        elif comps:
            d["fractions"] = [(self.material_name(c, where), float(expr.evaluate(v, {}))) if c not in materials.ELEMENTS else (c, float(expr.evaluate(v, {})))
                              for c, v in comps]
        else:
            raise G4blError(f"material {name}: no composition (Z= or components)")
        if "pressure" in d:
            self.note(where, f"material {name}: pressure= is taken as pascal (check the unit)")
        self.materials[name] = d

    def material_name(self, name, where=None):
        """a G4beamline material name -> the .acc name (NIST or defined), with a note when it is a guess"""
        if not name:
            return None
        if name in self.materials:
            return name
        nist = materials.nist()
        if name in nist:
            return name
        low = name.lower()
        if low in G4BL_MATERIALS:
            target, why = G4BL_MATERIALS[low]
            if why and name not in self.material_notes:
                self.material_notes[name] = why
            return target
        for n in nist:
            if n.lower() == "g4_" + low:
                return n
        if name not in self.material_notes:
            self.material_notes[name] = f"'{name}' is not a NIST or G4beamline material: define it (material {name} density=... fractions=...)"
        return name

    # ---- placements
    def _length(self, el):
        a = el.args
        try:
            if el.cmd in ("box", "tubs", "extrusion", "virtualdetector", "detector") and a.get("length"):
                return self._num(a, "length")
            if el.cmd == "polycone":
                z = self._list(a, "z")
                return max(z) - min(z)
            if el.cmd == "sphere":
                return 2 * self._num(a, "outerRadius")
            if el.cmd == "torus":
                return 2 * self._num(a, "outerRadius")
            if el.cmd == "boolean":
                e1 = self.elements.get(a.get("element1") or (el.pos[0] if el.pos else ""))
                return self._length(e1) if e1 else 0.0
            if el.cmd == "detector" and a.get("solid") in self.elements:
                return self._length(self.elements[a["solid"]])
        except (G4blError, expr.ExprError):
            pass
        return 0.0

    def _unique(self, name):
        base, k = re.sub(r"\s+", "_", name), 1
        n = base
        while n in self.names:
            k += 1
            n = f"{base}_{k}"
        self.names.add(n)
        return n

    def _place_top(self, name, kw, where):
        if kw.get("parent"):
            mothers = self.by_element.get(kw["parent"], [])
            if not mothers:
                raise G4blError(f"place {name} parent={kw['parent']}: {kw['parent']} is not placed (yet)")
            for mo in mothers:
                self._place(name, {k: v for k, v in kw.items() if k != "parent"}, mo, Transform(), [], where, "")
            return
        if kw.get("coordinates", "centerline").lower().startswith("g"):
            frame, fops, z0 = Transform(), [], 0.0
        else:
            z0, frame, fops = self.frames[-1]
        self._place(name, kw, None, frame, fops, where, "", z0)

    def _place(self, name, kw, mother, outer, outer_ops, where, scope, z0=0.0):
        el = self.elements.get(name)
        grp = self.groups.get(name)
        if el is None and grp is None and name in self.field_names:
            self.comments.append((where, f"place {name} " + " ".join(f"{k}={v}" for k, v in kw.items())))
            return
        if el is None and grp is None:
            raise G4blError(f"place {name}: no element or group of that name")
        extra = {k: v for k, v in kw.items() if k not in PLACE_KEYS}
        if el is not None and extra:
            el = el.with_args(extra)
        R, ops = self._rotation(kw.get("rotation", ""))
        L = self._group_length(grp) if grp else self._length(el)
        copies = int(self._num(kw, "copies", 1))
        front = self._num(kw, "front", 0) != 0
        x, y = self._num(kw, "x", 0), self._num(kw, "y", 0)
        if "z" in kw:
            z = self._num(kw, "z") - z0
        else:
            z = self.next_z.get(scope, 0.0) - z0 + (0.0 if front else L / 2)
            if copies == 1:
                self.note(where, f"place {name}: no z=, placed right after the previous element (z = {_n(z + z0)})")
        for k in range(copies):
            zk = z + k * L + (L / 2 if front else 0.0)
            local = outer @ Transform(R, (x, y, zk))
            self.next_z[scope] = zk + z0 + L / 2
            rename = kw.get("rename")
            nm = rename.replace("#", str(k + 1 if copies > 1 else len(self.by_element.get(name, [])) + 1)) if rename else name
            if grp is not None:
                self._place_group(grp, nm, local, ops + outer_ops, mother, kw, where)
                continue
            p = Placed(self._unique(nm), el, local, ops + outer_ops, mother, where)
            if mother:
                mother.children.append(p)
            self.placed.append(p)
            self.by_element.setdefault(name, []).append(p)

    def _group_length(self, g):
        try:
            return self._num(g.args, "length", 0)
        except (G4blError, expr.ExprError):
            return 0.0

    def _place_group(self, g, nm, T, ops, mother, kw, where):
        mat = g.args.get("material")
        mo = mother
        if mat:
            if g.args.get("radius"):
                shape = Element("tubs", g.name, {"outerRadius": g.args["radius"], "length": g.args.get("length", "0"), "material": mat,
                                                 "color": g.args.get("color", "invisible")}, [], g.where)
            else:
                shape = Element("box", g.name, {"width": g.args.get("width", "0"), "height": g.args.get("height", "0"),
                                                "length": g.args.get("length", "0"), "material": mat, "color": g.args.get("color", "invisible")}, [], g.where)
            try:
                ok = all(self._num(shape.args, k) > 0 for k in (("outerRadius", "length") if shape.cmd == "tubs" else ("width", "height", "length")))
            except (G4blError, expr.ExprError):
                ok = False
            if ok:
                mo = Placed(self._unique(nm), shape, T, ops, mother, where)
                if mother:
                    mother.children.append(mo)
                self.placed.append(mo)
                self.by_element.setdefault(g.name, []).append(mo)
                T, ops = Transform(), []
            else:
                self.note(where, f"group {g.name} has material={mat} but no complete size (length, width/height or radius): "
                                 "its members are placed directly and the group's own material is NOT converted")
        scope = g.name + "@" + nm
        # members without z follow one another from the group's front (its length, else theirs added up)
        Lg = self._group_length(g) or sum(self._length(self.elements[e]) for e, k, _ in g.members if "z" not in k and e in self.elements)
        self.next_z[scope] = -Lg / 2
        for (ename, mkw, mwhere) in g.members:
            self._place(ename, mkw, mo, T, ops, mwhere, scope)


# --------------------------------------------------------------------------- solids

def _tess(path):
    """a tessellated solid's file: ASCII STL, 'v x y z' / 'f i j k' lines, or 'vertexes'/'facets' sections with
    numbers; indices from 0 or 1 (detected). -> list of facets (lists of 3 or 4 vertices)"""
    with open(path, encoding="utf-8", errors="replace") as f:
        text = f.read()
    if text.lstrip().lower().startswith("solid") and "vertex" in text:
        vs = [[float(x) for x in m.groups()] for m in re.finditer(r"vertex\s+(\S+)\s+(\S+)\s+(\S+)", text)]
        return [vs[i:i + 3] for i in range(0, len(vs) - 2, 3)]
    verts, faces, section = [], [], None
    for raw in text.split("\n"):
        s = raw.split("#", 1)[0].strip().replace(",", " ").replace(";", " ")
        if not s:
            continue
        w = s.split()
        head = w[0].lower()
        if head in ("vertexes", "vertices", "facets", "faces"):
            section = "v" if head.startswith("vert") else "f"
            w = w[1:]
            if not w:
                continue
        if head in ("v", "f"):
            section, w = head, w[1:]
        nums = w
        if section == "f" or (section is None and all(re.match(r"^\d+$", x) for x in nums) and len(nums) in (3, 4)):
            faces.append([int(x) for x in nums])
        else:
            verts.append([float(x) for x in nums[:3]])
    if not verts or not faces:
        raise G4blError(f"{os.path.basename(path)}: no vertices or facets found")
    one = min(min(f) for f in faces) == 1 and max(max(f) for f in faces) == len(verts)
    return [[verts[i - 1 if one else i] for i in f] for f in faces]


class Solids:
    """G4beamline elements -> Geant4 nodes (accelotl/gdml.py's form: class name and arguments, mm and deg)"""
    def __init__(self, reader, base):
        self.r, self.base = reader, base

    def node(self, el):
        r, a = self.r, el.args
        num = lambda k, d=None: r._num(a, k, d)
        sphi = num("initialPhi", 0)
        dphi = num("finalPhi", 360) - sphi
        c = el.cmd
        if c == "box" or (c in ("virtualdetector", "detector") and not a.get("radius") and not a.get("solid")):
            return {"type": "G4Box", "dx": num("width") / 2, "dy": num("height") / 2, "dz": num("length", 1 if c == "virtualdetector" else None) / 2, "name": el.name}
        if c == "tubs" or (c in ("virtualdetector", "detector") and a.get("radius") and not a.get("solid")):
            rmax = num("outerRadius") if c == "tubs" else num("radius")
            return {"type": "G4Tubs", "rmin": num("innerRadius", 0), "rmax": rmax, "dz": num("length", 1 if c == "virtualdetector" else None) / 2,
                    "sphi": sphi, "dphi": dphi, "name": el.name}
        if c == "detector":
            s = r.elements.get(a["solid"])
            if s is None:
                raise G4blError(f"detector {el.name}: solid={a['solid']} is not defined")
            return dict(self.node(s), name=el.name)
        if c == "sphere":
            st = num("initialTheta", 0)
            return {"type": "G4Sphere", "rmin": num("innerRadius", 0), "rmax": num("outerRadius"), "sphi": sphi, "dphi": dphi,
                    "stheta": st, "dtheta": num("finalTheta", 180) - st, "name": el.name}
        if c == "polycone":
            z, ro = r._list(a, "z"), r._list(a, "outerRadius")
            ri = r._list(a, "innerRadius") or [0.0] * len(z)
            if not (len(z) == len(ro) == len(ri)) or len(z) < 2:
                raise G4blError(f"polycone {el.name}: z, innerRadius and outerRadius need the same number (>= 2) of values")
            return {"type": "G4Polycone", "sphi": sphi, "dphi": dphi, "z": z, "rmin": ri, "rmax": ro, "name": el.name}
        if c == "torus":
            return {"type": "G4Torus", "rmin": num("innerRadius", 0), "rmax": num("outerRadius"), "rtor": num("majorRadius"),
                    "sphi": sphi, "dphi": dphi, "name": el.name}
        if c == "extrusion":
            pts = [[float(expr.evaluate(v, {})) for v in p.split(",")] for p in a.get("vertices", "").split(";") if p.strip()]
            if len(pts) < 3 or any(len(p) != 2 for p in pts):
                raise G4blError(f"extrusion {el.name}: vertices='x,y;x,y;...' with at least 3 points")
            L = num("length")
            return {"type": "G4ExtrudedSolid", "polygon": pts, "sections": [[-L / 2, 0.0, 0.0, num("scale1", 1)], [L / 2, 0.0, 0.0, num("scale2", 1)]],
                    "name": el.name}
        if c == "tessellatedsolid":
            if a.get("file"):
                p = os.path.join(self.base, a["file"])
                if not os.path.isfile(p):
                    raise G4blError(f"tessellatedsolid {el.name}: file {a['file']} not found next to the .g4bl file")
                facets = _tess(p)
            else:
                vs = [[float(expr.evaluate(v, {})) for v in p.split(",")] for p in a.get("vertexes", a.get("vertices", "")).split(";") if p.strip()]
                facets = [[vs[int(i)] for i in f.split(",")] for f in a.get("facets", "").split(";") if f.strip()]
            if not facets:
                raise G4blError(f"tessellatedsolid {el.name}: no facets")
            return {"type": "G4TessellatedSolid", "facets": [{"v": f, "rel": False} for f in facets], "name": el.name}
        if c == "boolean":
            e1 = a.get("element1") or (el.pos[0] if len(el.pos) > 0 else None)
            e2 = a.get("element2") or (el.pos[1] if len(el.pos) > 1 else None)
            op = a.get("op", "union").lower()
            if op not in ("union", "subtraction", "intersection") or not e1 or not e2:
                raise G4blError(f"boolean {el.name}: op=union|subtraction|intersection and two elements")
            n1, n2 = r.elements.get(e1), r.elements.get(e2)
            if n1 is None or n2 is None:
                raise G4blError(f"boolean {el.name}: element {e1 if n1 is None else e2} is not defined")
            R, _ = r._rotation(a.get("rotation", ""))
            return {"type": {"union": "G4UnionSolid", "subtraction": "G4SubtractionSolid", "intersection": "G4IntersectionSolid"}[op],
                    "a": self.node(n1), "b": self.node(n2), "rot": list(mT(R)), "pos": [num("x", 0), num("y", 0), num("z", 0)],
                    "name": el.name}
        raise G4blError(f"{c} {el.name}: not a solid")


# --------------------------------------------------------------------------- conversion

def _color(text):
    if not text:
        return None, False
    if text.strip().lower() == "invisible":
        return None, True
    try:
        v = [float(expr.evaluate(x, {})) for x in text.split(",")]
    except expr.ExprError:
        return None, False
    if len(v) not in (3, 4):
        return None, False
    return ",".join(_n(x) for x in v), False


def _rot_text(ops):
    return ",".join(f"{a}({_n(d)})" for a, d in ops if d != 0)


def convert(path, out_dir, name, params=None):
    """Read `path` (.g4bl) and write out_dir/NAME.acc (+ out_dir/NAME_geometry.gdml). -> report dict"""
    r = Reader(params)
    r.read(path)
    base = os.path.dirname(os.path.abspath(path))
    S = Solids(r, base)
    world_mat = "G4_Galactic"
    native_kinds = {"box", "tubs", "sphere", "polycone"}
    acc_lines, gdml_parts, overrides = [], [], []
    report = {"parts": 0, "native": 0, "gdml": 0, "skipped": 0}

    def mat_of(p):
        el = p.element
        m = el.args.get("material")
        if el.cmd == "detector" and not m and el.args.get("solid") in r.elements:
            m = r.elements[el.args["solid"]].args.get("material")
        if not m:
            if el.cmd not in ("virtualdetector",):
                r.note(el.where, f"{el.name}: no material= (taken as the enclosing volume's, as G4beamline does for virtual detectors)")
            return p.mother.material if p.mother else world_mat
        return r.material_name(m, el.where)

    nodes = {}
    for p in r.placed:                                   # mothers first (they were placed first)
        p.material = mat_of(p)
        try:
            nodes[id(p)] = S.node(p.element)
        except (G4blError, expr.ExprError) as e:
            r.note(p.where, str(e))
            report["skipped"] += 1
    for p in r.placed:
        if id(p) not in nodes:
            continue
        el, node = p.element, nodes[id(p)]
        report["parts"] += 1
        col, invisible = _color(el.args.get("color"))
        if el.args.get("kill") not in (None, "", "0"):
            r.note(el.where, f"{el.name}: kill={el.args['kill']} (G4beamline kills every particle entering it) is not converted: "
                             "Accelotl simulates it as ordinary matter")
        sens = "virtual" if el.cmd == "virtualdetector" else "edep" if el.cmd == "detector" else None
        step = el.args.get("maxStep")
        is_native = p.mother is None and not p.children and node["type"] in ("G4Box", "G4Tubs", "G4Sphere", "G4Polycone")
        if is_native:
            report["native"] += 1
            t = node["type"]
            if t == "G4Box":
                shape = f"box size={_n(2 * node['dx'])},{_n(2 * node['dy'])},{_n(2 * node['dz'])}"
            elif t == "G4Tubs":
                shape = (f"tubs rIn={_n(node['rmin'])} " if node["rmin"] else "tubs ") + f"rOut={_n(node['rmax'])} length={_n(2 * node['dz'])}" + _phi(node)
            elif t == "G4Sphere":
                shape = (f"sphere rIn={_n(node['rmin'])} " if node["rmin"] else "sphere ") + f"rOut={_n(node['rmax'])}" + _phi(node) + \
                        ("" if node["stheta"] == 0 and node["dtheta"] == 180 else f" theta0={_n(node['stheta'])} dtheta={_n(node['dtheta'])}")
            else:
                shape = (f"polycone z={','.join(_n(v) for v in node['z'])} rOut={','.join(_n(v) for v in node['rmax'])}" +
                         (f" rIn={','.join(_n(v) for v in node['rmin'])}" if any(node["rmin"]) else "") + _phi(node))
            cmd = "virtualdetector" if sens == "virtual" else "part"
            line = f"{cmd} {p.name} {shape}"
            if cmd == "part" or p.material != world_mat:
                line += f" material={p.material}"
            if any(p.T.t):
                line += " position=" + ",".join(_n(v) for v in p.T.t)
            rot = _rot_text(p.ops)
            if rot:
                line += f" rotation={rot}"
            if col:
                line += f" color={col}"
            if sens == "edep":
                line += " sensitive=edep"
            if step:
                line += f" stepmax={_n(expr.evaluate(step, {}))}"
            acc_lines.append(line + f"      # {os.path.basename(el.where[0])}:{p.where[1]}" + (" (invisible in G4beamline)" if invisible else ""))
        else:
            report["gdml"] += 1
            gdml_parts.append(p)
            path_ids = []
            q = p
            while q:
                path_ids.append(_gname(q.name))
                q = q.mother
            pid = "g4bl/" + "/".join(reversed(path_ids))
            o = []
            if col:
                o.append(f"color={col}")
            if sens:
                o.append(f"sensitive={sens}")
            if step:
                o.append(f"stepmax={_n(expr.evaluate(step, {}))}")
            if o:
                overrides.append(f"  override {pid} {' '.join(o)}")
    # ---- the .acc file
    out = [f"# {name}: converted from {os.path.basename(path)} (G4beamline) by Accelotl on {time.strftime('%Y-%m-%d')}.",
           "# Every element keeps its G4beamline name; numbers as in G4beamline (mm, degrees, MeV/c). Booleans, extrusions,",
           f"# tessellated solids and volumes inside other volumes are Geant4 solids in {name}_geometry.gdml, imported below.",
           f"world material={world_mat}      # G4beamline's world: Vacuum"]
    for mname, d in r.materials.items():
        out.append(f"material {mname} density={_n(d['density'])} fractions=" + ",".join(f"{c}:{_n(f)}" for c, f in d["fractions"]) +
                   (f" state={d['state']}" if d.get("state") in ("solid", "liquid", "gas") else "") +
                   "".join(f" {k}={_n(d[k])}" for k in ("temperature", "pressure") if k in d))
    out += acc_lines
    if gdml_parts:
        out.append(f"import {name}_geometry.gdml name=g4bl tol=0.01")
        out += overrides
    out += _beam_lines(r, base, out_dir)
    out.append(f"physics {r.physics or 'QGSP_BERT'}" + ("" if r.physics else "      # G4beamline's default"))
    if r.events:
        out.append(f"run events={r.events}")
    for (where, text) in r.comments:
        out.append(f"# not converted ({os.path.basename(where[0])}:{where[1]}): {text}")
    for mname, why in r.material_notes.items():
        r.notes.append((os.path.basename(path), 0, f"material {mname}: {why}"))
    acc_path = os.path.join(out_dir, name + ".acc")
    gdml_path = os.path.join(out_dir, name + "_geometry.gdml") if gdml_parts else None
    if gdml_path:
        _write_gdml(gdml_parts, nodes, gdml_path)
    with open(acc_path, "w", encoding="utf-8") as f:
        f.write("\n".join(out) + "\n")
    report.update(acc=acc_path, gdml=gdml_path, notes=[f"{f}:{n}: {m}" if n else f"{f}: {m}" for f, n, m in r.notes],
                  commented=len(r.comments))
    return report


def _phi(node):
    return "" if node["sphi"] == 0 and node["dphi"] == 360 else f" phi0={_n(node['sphi'])} dphi={_n(node['dphi'])}"


def _gname(name):
    s = re.sub(r"[^A-Za-z0-9_.-]+", "_", name).strip("_") or "x"
    return s if re.match(r"[A-Za-z_]", s) else "_" + s


def _beam_lines(r, src_dir=None, out_dir=None):
    b = r.beam
    if not b:
        return ["# no beam in the G4beamline file"]
    a, (z0, frame, fops) = b["args"], b["frame"]
    num = lambda k, d=0.0: r._num(a, k, d)
    R, ops = r._rotation(a.get("rotation", ""))
    T = frame @ Transform(R, (num("beamX"), num("beamY"), num("beamZ") - z0))
    ops = ops + fops
    where = f"      # G4beamline line {b['where'][1]}"
    if b["type"] == "ascii":
        f = a.get("file") or a.get("filename") or ""
        if f and src_dir and out_dir and not os.path.isabs(f):      # relative to the .g4bl file -> to the new .acc file
            f = os.path.relpath(os.path.join(src_dir, f), out_dir)
        line = f"beam file={f}"
        if any(T.t):
            line += " position=" + ",".join(_n(v) for v in T.t)
        if _rot_text(ops):
            line += " rotation=" + _rot_text(ops)
        if a.get("firstEvent"):
            line += f" first={int(num('firstEvent'))}"
        if a.get("lastEvent"):
            line += f" last={int(num('lastEvent'))}"
        return [line + where]
    # gaussian, rectangular, ellipse: the mean particle (Accelotl's gun has no spreads yet)
    d = mvec(T.R, _unit((num("meanXp"), num("meanYp"), 1.0)))
    line = f"beam particle={a.get('particle', 'mu+')} position={','.join(_n(v) for v in T.t)} direction={','.join(_n(v) for v in d)}"
    if a.get("meanMomentum"):
        line += f" momentum={_n(num('meanMomentum'))}"
    elif a.get("meanKE"):
        line += f" energy={_n(num('meanKE'))}"
    else:
        line += " momentum=200      # G4beamline's default meanMomentum (assumed)"
    spreads = [k for k in a if k.startswith("sigma") and r._num(a, k, 0) != 0]
    if spreads:
        r.note(b["where"], f"beam {b['type']}: the spreads ({', '.join(spreads)}) are not converted: Accelotl's gun shoots the mean "
                           "particle; give the distribution as a beam file instead")
    return [line + where]


def _unit(v):
    L = math.sqrt(sum(x * x for x in v))
    return [x / L for x in v]


def _write_gdml(parts, nodes, path):
    """the sidecar GDML: Geant4 solids, mothers with their daughters, materials by name (NIST or the .acc's)"""
    from .exports import _Names, _g4_solid, _pos_rot, _r
    names = _Names()
    define, solids_out, done = [], [], {}
    sname = {id(p): _g4_solid(nodes[id(p)], names, solids_out, define, done) for p in parts}
    lv = {id(p): names(p.name, "_lv") for p in parts}
    pv = {id(p): _gname(p.name) for p in parts}
    struct, ext = [], 1000.0

    def physvol(p, ind):
        T = p.local
        out = [f'{ind}<physvol name="{pv[id(p)]}">', f'{ind} <volumeref ref="{lv[id(p)]}"/>']
        _pos_rot(out, ind + " ", names, lv[id(p)], T.t, mT(T.R))
        return out + [f"{ind}</physvol>"]

    def emit(p):
        for c in p.children:
            emit(c)
        body = [f'  <volume name="{lv[id(p)]}">', f'   <materialref ref="{p.material}"/>', f'   <solidref ref="{sname[id(p)]}"/>']
        for c in p.children:
            body += physvol(c, "   ")
        struct.extend(body + ["  </volume>"])
    top = [p for p in parts if p.mother is None]
    for p in top:
        emit(p)
        ext = max(ext, *(abs(v) for v in p.T.t))
    W = 2 * (ext + 10000.0)
    wsolid, wlv = names("World", "_s"), names("World", "_lv")
    solids_out.append(f'  <box name="{wsolid}" lunit="mm" x="{_r(W)}" y="{_r(W)}" z="{_r(W)}"/>')
    struct += [f'  <volume name="{wlv}">', '   <materialref ref="G4_Galactic"/>', f'   <solidref ref="{wsolid}"/>']
    for p in top:
        struct += physvol(p, "   ")
    struct.append("  </volume>")
    with open(path, "w", encoding="utf-8") as f:
        f.write('<?xml version="1.0" encoding="UTF-8"?>\n<!-- written by Accelotl from a G4beamline file: the elements the .acc '
                'language has no statement for, as Geant4 solids (mm, deg). Materials by name: NIST, or defined in the .acc file. -->\n'
                '<gdml xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
                'xsi:noNamespaceSchemaLocation="http://service-spi.web.cern.ch/service-spi/app/releases/GDML/schema/gdml.xsd">\n')
        for tag, lines in (("define", define), ("materials", []), ("solids", solids_out), ("structure", struct)):
            f.write(f" <{tag}>\n" + "".join(ln + "\n" for ln in lines) + f" </{tag}>\n")
        f.write(f' <setup name="Default" version="1.0">\n  <world ref="{wlv}"/>\n </setup>\n</gdml>\n')


# --------------------------------------------------------------------------- export

# standard atomic weights (IUPAC, abridged) for atom-count materials, which G4beamline takes as mass fractions
ATOMIC_WEIGHT = dict(zip(materials.ELEMENTS, (
    1.008, 4.0026, 6.94, 9.0122, 10.81, 12.011, 14.007, 15.999, 18.998, 20.180, 22.990, 24.305, 26.982, 28.085, 30.974,
    32.06, 35.45, 39.948, 39.098, 40.078, 44.956, 47.867, 50.942, 51.996, 54.938, 55.845, 58.933, 58.693, 63.546, 65.38,
    69.723, 72.630, 74.922, 78.971, 79.904, 83.798, 85.468, 87.62, 88.906, 91.224, 92.906, 95.95, 98.0, 101.07, 102.91,
    106.42, 107.87, 112.41, 114.82, 118.71, 121.76, 127.60, 126.90, 131.29, 132.91, 137.33, 138.91, 140.12, 140.91,
    144.24, 145.0, 150.36, 151.96, 157.25, 158.93, 162.50, 164.93, 167.26, 168.93, 173.05, 174.97, 178.49, 180.95, 183.84,
    186.21, 190.23, 192.22, 195.08, 196.97, 200.59, 204.38, 207.2, 208.98, 209.0, 210.0, 222.0, 223.0, 226.0, 227.0,
    232.04, 231.04, 238.03, 237.0, 244.0, 243.0, 247.0, 247.0, 251.0)))
MASS = {"mu+": 105.6583755, "mu-": 105.6583755, "e-": 0.51099895, "e+": 0.51099895, "pi+": 139.57039, "pi-": 139.57039,
        "proton": 938.27208816, "neutron": 939.56542052, "gamma": 0.0, "kaon+": 493.677, "kaon-": 493.677}


def _angles(R):
    """(x, y, z) degrees with R = Rz Ry Rx; short values when they rebuild R to the last bits"""
    a = decompose_xyz(R)
    r = tuple(float(f"{x:.12g}") + 0.0 for x in a)
    if r != a and max(abs(x - y) for x, y in zip(rotation_matrix([("X", r[0]), ("Y", r[1]), ("Z", r[2])]), R)) <= 4.5e-16:
        return r
    return a


def _g4rot(R):
    """G4beamline's rotation= text of an object rotation R (X first, about the fixed axes)"""
    return ",".join(f"{ax}{_n(v)}" for ax, v in zip("XYZ", _angles(R)) if v != 0)


def _rz_to_polycones(r, z):
    """a G4GenericPolycone outline (any simple polygon in r, z) -> G4Polycone z-plane sets (z, rmin, rmax) whose
    union is exactly that solid: the outline is cut into slabs between its corner heights; a slab's cross-section is a
    set of r-intervals between two straight edges; slabs with one interval continue one polycone (a step becomes two
    planes at one z), anything else starts new ones. Checked: area and revolved volume reproduced to 1e-12. -> list|None"""
    pts = list(zip(r, z))
    pts = [p for i, p in enumerate(pts) if p != pts[i - 1]]
    n = len(pts)
    if n < 3:
        return None
    edges = [(pts[i], pts[(i + 1) % n]) for i in range(n) if pts[i][1] != pts[(i + 1) % n][1]]
    levels = sorted({p[1] for p in pts})
    if len(levels) < 2:
        return None
    at = lambda e, zz: e[0][0] + (e[1][0] - e[0][0]) * (zz - e[0][1]) / (e[1][1] - e[0][1])
    pieces, open_ = [], None
    for z0, z1 in zip(levels, levels[1:]):
        zm = (z0 + z1) / 2
        cross = sorted((at(e, zm), e) for e in edges if min(e[0][1], e[1][1]) < zm < max(e[0][1], e[1][1]))
        if len(cross) % 2 or not cross:
            return None
        ivs = [(cross[k][1], cross[k + 1][1]) for k in range(0, len(cross), 2)]
        if len(ivs) == 1 and open_ is not None:
            lo, hi = ivs[0]
            a0, b0 = at(lo, z0), at(hi, z0)
            if (a0, b0) != (open_[1][-1], open_[2][-1]):
                open_[0].append(z0); open_[1].append(a0); open_[2].append(b0)
            open_[0].append(z1); open_[1].append(at(lo, z1)); open_[2].append(at(hi, z1))
            continue
        if open_ is not None:
            pieces.append(open_)
            open_ = None
        for lo, hi in ivs:
            pc = ([z0, z1], [at(lo, z0), at(lo, z1)], [at(hi, z0), at(hi, z1)])
            if len(ivs) == 1:
                open_ = pc
            else:
                pieces.append(pc)
    if open_ is not None:
        pieces.append(open_)

    def moments(P):
        A = V = 0.0
        for k in range(len(P)):
            (r1, z1), (r2, z2) = P[k], P[(k + 1) % len(P)]
            c = r1 * z2 - r2 * z1
            A += c / 2
            V += c * (r1 + r2) / 6
        return abs(A), abs(V)
    a0, v0 = moments(pts)
    a1 = v1 = 0.0
    for zs, rmin, rmax in pieces:
        a, v = moments(list(zip(rmax, zs)) + list(reversed(list(zip(rmin, zs)))))
        a1 += a
        v1 += v
    if abs(a0 - a1) > 1e-12 * max(a0, 1e-300) or abs(v0 - v1) > 1e-12 * max(v0, 1e-300):
        return None
    return pieces


def _rz_to_zplanes(r, z):
    """the outline as ONE polycone's z-planes, else None"""
    p = _rz_to_polycones(r, z)
    return p[0] if p and len(p) == 1 else None


def _cut_tubs(n):
    """G4CutTubs = a long enough tube intersected with two boxes whose faces are the cut planes (exact)"""
    low, high = list(n["low"]), list(n["high"])
    rmax, dz = n["rmax"], n["dz"]
    tubs = {"type": "G4Tubs", "rmin": n["rmin"], "rmax": rmax, "dz": dz, "sphi": n["sphi"], "dphi": n["dphi"], "name": n.get("name", "cut")}
    if low == [0.0, 0.0, -1.0] and high == [0.0, 0.0, 1.0]:
        return tubs
    from .mates import rotation_between
    ext = lambda v: rmax * math.hypot(v[0], v[1]) / abs(v[2]) if v[2] else 1e9
    dze = dz + max(ext(low), ext(high)) + 1.0
    H = 2 * (rmax + dze) + 10.0
    tubs["dz"] = dze

    def half_space(nrm, p0, tag):
        u = _unit(nrm)
        return ({"type": "G4Box", "dx": H, "dy": H, "dz": H, "name": f"{tubs['name']}_{tag}"}, list(rotation_between([0.0, 0.0, 1.0], u)),
                [p0[i] - u[i] * H for i in range(3)])
    b1, R1, c1 = half_space(low, (0.0, 0.0, -dz), "low")
    b2, R2, c2 = half_space(high, (0.0, 0.0, dz), "high")
    return {"type": "G4IntersectionSolid", "name": tubs["name"],
            "a": {"type": "G4IntersectionSolid", "a": tubs, "b": b1, "rot": R1, "pos": c1, "name": tubs["name"] + "_l"},
            "b": b2, "rot": R2, "pos": c2}


class _Writer:
    def __init__(self, base_dir, tess_dir):
        self.base, self.tess_dir = base_dir, tess_dir
        self.defs, self.names, self.counts, self.worst = [], set(), {}, {}

    def name(self, base):
        s = re.sub(r"[^A-Za-z0-9_]+", "_", base).strip("_") or "e"
        if not re.match(r"[A-Za-z_]", s):
            s = "e_" + s
        n, k = s, 1
        while n in self.names:
            k += 1
            n = f"{s}_{k}"
        self.names.add(n)
        return n

    def count(self, what, dev=None):
        self.counts[what] = self.counts.get(what, 0) + 1
        if dev is not None:
            self.worst[what] = max(self.worst.get(what, 0.0), dev)

    def tess(self, name, verts, faces):
        os.makedirs(os.path.join(self.base, self.tess_dir), exist_ok=True)
        rel = f"{self.tess_dir}/{name}.tess"
        with open(os.path.join(self.base, rel), "w") as f:
            f.write(f"# tessellated solid {name} (Accelotl): {len(verts)} vertices, {len(faces)} facets, mm, the element's frame;\n"
                    "# facets list vertex indices from 0, counterclockwise seen from outside\nvertexes\n")
            f.write("".join(f"{_n(v[0])} {_n(v[1])} {_n(v[2])}\n" for v in verts))
            f.write("facets\n" + "".join(" ".join(str(i) for i in fc) + "\n" for fc in faces))
        return rel

    def define(self, node, name, mat, extra=""):
        """element definition lines for a Geant4 node -> (element name, S): node = S applied to the element"""
        t, L, m = node["type"], self.defs.append, (f" material={mat}" if mat else "")
        phi = "" if node.get("sphi", 0) == 0 and node.get("dphi", 360) == 360 else f" initialPhi={_n(node['sphi'])} finalPhi={_n(node['sphi'] + node['dphi'])}"
        if t == "G4Box":
            L(f"box {name} width={_n(2 * node['dx'])} height={_n(2 * node['dy'])} length={_n(2 * node['dz'])}{m}{extra}")
        elif t == "G4Tubs":
            L(f"tubs {name} innerRadius={_n(node['rmin'])} outerRadius={_n(node['rmax'])} length={_n(2 * node['dz'])}{phi}{m}{extra}")
        elif t in ("G4Sphere", "G4Orb"):
            if t == "G4Orb":
                L(f"sphere {name} outerRadius={_n(node['r'])}{m}{extra}")
            else:
                th = "" if node["stheta"] == 0 and node["dtheta"] == 180 else f" initialTheta={_n(node['stheta'])} finalTheta={_n(node['stheta'] + node['dtheta'])}"
                L(f"sphere {name} innerRadius={_n(node['rmin'])} outerRadius={_n(node['rmax'])}{phi}{th}{m}{extra}")
        elif t in ("G4Polycone", "G4Cons"):
            if t == "G4Cons":
                z, rmin, rmax = [-node["dz"], node["dz"]], [node["rmin1"], node["rmin2"]], [node["rmax1"], node["rmax2"]]
                self.count("G4Cons as a two-plane polycone (exact)")
            else:
                z, rmin, rmax = node["z"], node["rmin"], node["rmax"]
            L(f"polycone {name} z={','.join(map(_n, z))} innerRadius={','.join(map(_n, rmin))} outerRadius={','.join(map(_n, rmax))}{phi}{m}{extra}")
        elif t == "G4Torus":
            L(f"torus {name} innerRadius={_n(node['rmin'])} outerRadius={_n(node['rmax'])} majorRadius={_n(node['rtor'])}{phi}{m}{extra}")
        elif t == "G4GenericPolycone" and _rz_to_polycones(node["r"], node["z"]):
            pcs = _rz_to_polycones(node["r"], node["z"])
            if len(pcs) == 1:
                z, rmin, rmax = pcs[0]
                self.count("G4GenericPolycone as a polycone (exact)")
                L(f"polycone {name} z={','.join(map(_n, z))} innerRadius={','.join(map(_n, rmin))} outerRadius={','.join(map(_n, rmax))}{phi}{m}{extra}")
            else:
                self.count("G4GenericPolycone as polycones joined by unions (exact)")
                parts = [{"type": "G4Polycone", "sphi": node["sphi"], "dphi": node["dphi"], "z": zs, "rmin": a, "rmax": b} for zs, a, b in pcs]
                acc = parts[0]
                for q in parts[1:]:
                    acc = {"type": "G4UnionSolid", "a": acc, "b": q, "rot": list(I3), "pos": [0.0, 0.0, 0.0]}
                return self.define(acc, name, mat, extra)
        elif t == "G4CutTubs":
            cut = _cut_tubs(dict(node, name=name))
            if cut["type"] != "G4Tubs":
                self.count("G4CutTubs as a tube cut by two boxes (exact)")
            return self.define(cut, name, mat, extra)
        elif t == "G4ExtrudedSolid" and len(node["sections"]) == 2 and not any(s[1] or s[2] for s in node["sections"]) \
                and node["sections"][0][0] < node["sections"][1][0]:
            (z1, _, _, s1), (z2, _, _, s2) = node["sections"]
            L(f"extrusion {name} length={_n(z2 - z1)} vertices=\"{';'.join(f'{_n(x)},{_n(y)}' for x, y in node['polygon'])}\""
              + (f" scale1={_n(s1)}" if s1 != 1 else "") + (f" scale2={_n(s2)}" if s2 != 1 else "") + f"{m}{extra}")
            return name, Transform.translation((0.0, 0.0, (z1 + z2) / 2))
        elif t == "G4TessellatedSolid":
            verts, index, faces = [], {}, []
            for fc in node["facets"]:
                vs = fc["v"] if not fc.get("rel") else [fc["v"][0]] + [[a + b for a, b in zip(fc["v"][0], v)] for v in fc["v"][1:]]
                ids = []
                for v in vs:
                    key = tuple(v)
                    if key not in index:
                        index[key] = len(verts)
                        verts.append(v)
                    ids.append(index[key])
                faces.append(ids)
            L(f"tessellatedsolid {name} file={self.tess(name, verts, faces)}{m}{extra}")
        elif t in ("G4UnionSolid", "G4SubtractionSolid", "G4IntersectionSolid"):
            an, Sa = self.define(node["a"], self.name(name + "_a"), mat)
            bn, Sb = self.define(node["b"], self.name(name + "_b"), mat)
            M = Sa.inverse() @ Transform(node["rot"], node["pos"]) @ Sb
            op = {"G4UnionSolid": "union", "G4SubtractionSolid": "subtraction", "G4IntersectionSolid": "intersection"}[t]
            rot = _g4rot(mT(M.R))
            L(f"boolean op={op} {name} {an} {bn} x={_n(M.t[0])} y={_n(M.t[1])} z={_n(M.t[2])}" + (f" rotation={rot}" if rot else "") + f"{m}{extra}")
            return name, Sa
        elif t == "G4DisplacedSolid":
            inner, Si = self.define(node["solid"], name, mat, extra)
            return inner, Transform(node["rot"], node["pos"]) @ Si
        elif t == "G4MultiUnion":
            ns = node["nodes"]
            acc = {"type": "G4DisplacedSolid", "solid": ns[0]["solid"], "rot": ns[0]["rot"], "pos": ns[0]["pos"]}
            for x in ns[1:]:
                acc = {"type": "G4UnionSolid", "a": acc, "b": x["solid"], "rot": x["rot"], "pos": x["pos"]}
            self.count("G4MultiUnion as unions (exact)")
            return self.define(acc, name, mat, extra)
        else:                                          # no G4beamline element: the exact B-rep as facets (measured)
            from . import cad, gdml
            if not cad.ocp_available():
                raise G4blError(f"{t}: needs OpenCASCADE to be written as a tessellated solid")
            mesh, rep, _ = cad.tessellate(gdml.shape(node), 0.01, 20.0)
            v, f = mesh.vertices, mesh.faces
            self.count(f"{t} as a tessellated solid", rep.get("deviation", 0.0))
            L(f"tessellatedsolid {name} file={self.tess(name, [v[3 * i:3 * i + 3] for i in range(len(v) // 3)], [f[3 * i:3 * i + 3] for i in range(len(f) // 3)])}{m}{extra}")
        return name, Transform()


def _acc_node(s):
    """an Accelotl solid (statement primitive, recognised CAD primitive) as a Geant4 node; meshes: None"""
    k = s["kind"]
    sphi = s.get("initialPhi", 0.0)
    dphi = s.get("finalPhi", 360.0) - sphi
    if k == "box":
        return {"type": "G4Box", "dx": s["width"] / 2, "dy": s["height"] / 2, "dz": s["length"] / 2}
    if k == "tubs":
        return {"type": "G4Tubs", "rmin": s["innerRadius"], "rmax": s["outerRadius"], "dz": s["length"] / 2, "sphi": sphi, "dphi": dphi}
    if k == "polycone":
        return {"type": "G4Polycone", "sphi": sphi, "dphi": dphi, "z": list(s["z"]), "rmin": list(s["innerRadius"]), "rmax": list(s["outerRadius"])}
    if k == "sphere":
        st = s.get("initialTheta", 0.0)
        return {"type": "G4Sphere", "rmin": s["innerRadius"], "rmax": s["outerRadius"], "sphi": sphi, "dphi": dphi,
                "stheta": st, "dtheta": s.get("finalTheta", 180.0) - st}
    return None


def write(model, path):
    """The model as a G4beamline 3 input file: every enabled part as an element + place (daughters of GDML imports
    with parent=), the simulation's materials, beam and physics. Tessellated solids go to NAME_tess/*.tess.
    -> {"elements", "places", "notes"}"""
    stem = os.path.splitext(os.path.basename(path))[0]
    W = _Writer(os.path.dirname(os.path.abspath(path)), stem + "_tess")
    notes = ["written from the G4beamline 3 user's guide without G4beamline at hand: not validated by G4beamline itself "
             "(boolean element names are positional; .tess files list 'vertexes' then 'facets')"]
    head = [f"# {stem}.g4bl: written by Accelotl on {time.strftime('%Y-%m-%d')} from the geometry as simulated (mm, degrees, MeV/c).",
            "# Every element is placed once, under its Accelotl name; daughters of GDML imports are placed with parent=.",
            f"physics {(model.physics or {}).get('list', 'FTFP_BERT')}"]
    if model.world["material"] != "G4_Galactic":
        notes.append(f"the world material {model.world['material']} is not written (G4beamline's world is Vacuum)")
    for mname, md in model.materials.items():
        if "elements" in md:
            tot = sum(ATOMIC_WEIGHT[e] * k for e, k in md["elements"])
            comps = [(e, ATOMIC_WEIGHT[e] * k / tot) for e, k in md["elements"]]
            notes.append(f"material {mname}: atom counts written as mass fractions (standard atomic weights)")
        else:
            comps = md["fractions"]
        line = f"material {mname} density={_n(md['density'])}" + (f" state={md['state']}" if md.get("state") else "")
        line += "".join(f" {k}={_n(md[k])}" for k in ("temperature", "pressure") if md.get(k) is not None)
        head.append(line + "".join(f" {c}={_n(f)}" for c, f in comps))
    # beam and events
    run = model.run or {}
    ev = int(run.get("events", 1000))
    b = model.beams[0] if model.beams else None
    if b and b["type"] == "file":
        T = b["placement"]
        line = f"beam ascii file={b['file']} nEvents={ev} beamX={_n(T.t[0])} beamY={_n(T.t[1])} beamZ={_n(T.t[2])}"
        line += (f" rotation={_g4rot(T.R)}" if _g4rot(T.R) else "")
        line += (f" firstEvent={b['first']}" if b.get("first") is not None else "") + (f" lastEvent={b['last']}" if b.get("last") is not None else "")
        head.append(line)
        if b.get("scale", 1.0) != 1.0:
            notes.append(f"beam scale={b['scale']} (momentum factor) is not written")
    elif b:
        from .mates import rotation_between
        p = b.get("momentum")
        if p is None:
            mass = MASS.get(b["particle"])
            if mass is None:
                notes.append(f"beam: kinetic energy of {b['particle']} not converted to a momentum (unknown mass)")
                p = 0.0
            else:
                p = math.sqrt(b["energy"] ** 2 + 2 * b["energy"] * mass)
        rot = _g4rot(rotation_between([0.0, 0.0, 1.0], b["direction"]))
        head.append(f"beam gaussian particle={b['particle']} nEvents={ev} beamX={_n(b['position'][0])} beamY={_n(b['position'][1])} "
                    f"beamZ={_n(b['position'][2])} meanMomentum={_n(p)} sigmaX=0 sigmaY=0 sigmaXp=0 sigmaYp=0 sigmaP=0 sigmaT=0"
                    + (f" rotation={rot}" if rot else ""))
    if run.get("seed") is not None:
        head.append(f"randomseed Set {int(run['seed'])}")
    body, enames, places = [], {}, 0
    for p in model.placements:
        if not p.enabled:
            continue
        s = model.solids[p.solid]
        mesh = s.get("_mesh") if "_g4" not in s else None
        node = s["_g4"] if "_g4" in s else _acc_node(s)
        E = W.name(p.id)
        enames[p.id] = E
        col = ",".join(f"{c:.4g}" for c in (p.color or [])[:4])
        extra = (f" color={col}" if col else "") + (f" maxStep={_n(p.stepmax)}" if getattr(p, "stepmax", None) else "")
        sens = getattr(p, "sensitive", "none")
        S = Transform()
        try:
            if node is None and mesh is None:
                raise G4blError(f"{p.kind} cannot be written")
            vd = node and sens == "virtual" and ((node["type"] == "G4Tubs" and node["dphi"] == 360) or node["type"] == "G4Box")
            if vd:
                shape = (f"radius={_n(node['rmax'])} innerRadius={_n(node['rmin'])}" if node["type"] == "G4Tubs"
                         else f"width={_n(2 * node['dx'])} height={_n(2 * node['dy'])}")
                W.defs.append(f"virtualdetector {E} {shape} length={_n(2 * node['dz'])} material={p.material}{extra}")
            elif sens == "edep" or sens == "virtual":
                if sens == "virtual":
                    W.count("sensitive=virtual on a solid that is no disk or box: written as a detector")
                if node is None:
                    sn = W.name(E + "_solid")
                    v, f = mesh.vertices, mesh.faces
                    W.defs.append(f"tessellatedsolid {sn} file={W.tess(sn, [v[3*i:3*i+3] for i in range(len(v)//3)], [f[3*i:3*i+3] for i in range(len(f)//3)])} material={p.material}")
                else:
                    sn, S = W.define(node, W.name(E + "_solid"), p.material)
                W.defs.append(f"detector {E} solid={sn} material={p.material}{extra}")
            elif node is None:
                v, f = mesh.vertices, mesh.faces
                W.defs.append(f"tessellatedsolid {E} file={W.tess(E, [v[3*i:3*i+3] for i in range(len(v)//3)], [f[3*i:3*i+3] for i in range(len(f)//3)])} material={p.material}{extra}")
                W.count("meshed part as its simulation mesh")
            else:
                _, S = W.define(node, E, p.material, extra)
        except G4blError as e:
            notes.append(f"{p.id}: not written ({e})")
            continue
        parent = getattr(p, "parent", None)
        T = (p.local if parent is not None else p.transform) @ S
        rot = _g4rot(T.R)
        body.append(f"place {E}" + (f" parent={enames[parent]}" if parent is not None else "") +
                    f" x={_n(T.t[0])} y={_n(T.t[1])} z={_n(T.t[2])}" + (f" rotation={rot}" if rot else "") +
                    ("" if parent is not None else " coordinates=global"))
        places += 1
    tail = []
    for f in model.fields:
        tail.append(f"# field {f['name']} ({f['kind']}) is not written: G4beamline's field elements and map format differ")
    if model.fields:
        notes.append(f"{len(model.fields)} field(s) not written (G4beamline's field elements and map format differ): listed as comments")
    if model.triggers:
        notes.append(f"{len(model.triggers)} trigger(s) not written (no G4beamline equivalent)")
    if model.spin:
        notes.append("spin tracking settings not written")
    for what, n in sorted(W.counts.items()):
        dev = W.worst.get(what)
        notes.append(f"{n} × {what}" + (f", largest measured deviation {dev:.2g} mm" if dev else ""))
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(head + W.defs + body + tail) + "\n")
    return {"elements": len(W.defs), "places": places, "notes": notes}
