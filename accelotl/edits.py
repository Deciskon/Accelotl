"""GUI edits -> text patches of the .acc source, and their before/after diff.

An edit never regenerates the file: it replaces one value, appends one key=value,
or inserts one `override` line, so comments, formatting and parameter expressions
elsewhere stay as they are. If an edit replaces a value that was an expression
(e.g. `$injR*cosd($Phi)`), the change says so.

Operations (from the GUI, JSON):
  {"op": "set",   "target": <placement id>, "key": k, "value": "text"}
  {"op": "unset", "target": <placement id>, "key": k}
  {"op": "move",  "target": <placement id>, "rotation": [9], "position": [3]}   # new global transform
  {"op": "set_import", "target": <import id>, "key": k, "value": "text"}
  {"op": "cad_material", "import": <import id>, "cadmaterial": "Steel", "material": "G4_Fe"}   (all parts the CAD
                                                                     file says are of that material: one override line)
  {"op": "define_material", "name": N, "line": "material N density=... elements=..."}
  {"op": "add_part",       "name": N, "line": "part N box size=... material=... position=..."}
  {"op": "remove_part",    "target": <part name>}                        # a part/virtualdetector statement
  {"op": "duplicate_part", "target": <part name>, "name": N, "position": [3] (optional)}
  {"op": "add_import",     "name": N, "line": "import FILE name=N ..."}
  {"op": "import_file",    "target": <import id>, "value": "new/file.step"}   # a new version of the CAD file
Each may carry "label" (a description for the review list).
"""
import difflib
import re

from . import cad, expr, syntax
from .expr import fmt
from .geom import Transform, mmul, mT, mvec, rotation_string


class EditError(ValueError):
    pass


# --------------------------------------------------------------------------- text primitives

def set_value(text, st, key, value):
    a = st.get(key)
    v = syntax.quote(value)
    if a is not None:
        return text[:a.vstart] + v + text[a.vend:]
    return text[:st.end] + f" {key}={v}" + text[st.end:]


def unset_value(text, st, key):
    a = st.get(key)
    if a is None:
        return text
    s = a.start
    while s > 0 and text[s - 1] in " \t":
        s -= 1
    return text[:s] + text[a.end:]


def insert_after(text, st, line):
    return text[:st.line_end] + "\n" + line + text[st.line_end:]


def remove_statement(text, st):
    s = text.rfind("\n", 0, st.start) + 1
    e = st.line_end + 1 if st.line_end < len(text) else st.line_end
    return text[:s] + text[e:]


def _is_expression(value):
    return "$" in value or any(c.isalpha() for c in re.sub(r"[eE][+-]?\d", "", value).replace("X(", "").replace("Y(", "").replace("Z(", ""))


# --------------------------------------------------------------------------- locating statements

def _import_id(st, params):
    if st.value("name"):
        return cad._sanitize(st.value("name"))
    import os
    try:
        f = expr.substitute(st.positional[0].value, params)
    except expr.ExprError:
        f = st.positional[0].value
    return cad._sanitize(os.path.splitext(os.path.basename(f))[0])


def _find(stmts, kind, ident, params):
    for st in stmts:
        if kind == "statement" and st.command in ("part", "virtualdetector") and st.positional and st.positional[0].value == ident:
            return st
        if kind == "import" and st.command == "import" and st.positional and _import_id(st, params) == ident:
            return st
        if kind == "override" and st.command == "override" and st.positional and st.positional[0].value == ident:
            return st
    return None


def part_line(op):
    """`part NAME SHAPE k=v ... material= position= rotation=` from an add_part operation's fields (numbers written
    like every move: 9 decimals, rotation as X(a),Y(b),Z(c))"""
    words = [op.get("command", "part"), op["name"], op["shape"]]
    words += [f"{k}={v if isinstance(v, str) else (','.join(_num(x) for x in v) if isinstance(v, (list, tuple)) else _num(v))}"
              for k, v in (op.get("params") or {}).items()]
    if op.get("material"):
        words.append(f"material={op['material']}")
    pos = op.get("position")
    if pos is not None and any(abs(x) > 1e-12 for x in pos):
        words.append("position=" + ",".join(_num(x) for x in pos))
    if op.get("rotation") is not None:
        rs = rotation_string(op["rotation"], 10)
        if rs:
            words.append(f"rotation={rs}")
    return " ".join(words)


def _last(stmts, commands):
    found = None
    for st in stmts:
        if st.command in commands:
            found = st
    return found


def _override_anchor(stmts, import_st, import_id, params):
    """The statement after which a new override line for this import goes."""
    anchor, seen = import_st, False
    for st in stmts:
        if st is import_st:
            seen = True
            continue
        if seen and st.command == "override" and st.positional:
            pat = st.positional[0].value
            if pat == import_id or pat.startswith(import_id + "/") or pat.startswith(import_id + "*"):
                anchor = st
    return anchor


# --------------------------------------------------------------------------- operations

def _num(x, digits=9):
    x = round(float(x), digits)
    return fmt(0.0 if abs(x) < 10 ** -digits else x)


def apply_op(text, op, scene_index, params):
    """One operation -> (new_text, label)."""
    stmts, _ = syntax.parse(text)
    kind = op.get("op")
    if kind == "trajectories":                # the display colours of the tracks: `trajectories colors=...`
        value = op.get("value") or ""
        st = next((s for s in stmts if s.command == "trajectories"), None)
        if st is not None:
            text = set_value(text, st, "colors", value) if value else remove_statement(text, st)
        elif value:
            anchor = next((s for s in stmts if s.command == "run"), stmts[-1] if stmts else None)
            line = f"trajectories colors={syntax.quote(value)}"
            text = insert_after(text, anchor, line) if anchor is not None else text.rstrip("\n") + "\n" + line + "\n"
        return text, op.get("label") or f"track colours: {value or 'Geant4 defaults'}"
    if kind == "define_material":            # a new `material NAME ...` line (e.g. proposed from the CAD's materials)
        name, line = op["name"], op["line"]
        if any(s.command == "material" and s.positional and s.positional[0].value == name for s in stmts):
            raise EditError(f"material {name} is already defined")
        anchor = ([s for s in stmts if s.command == "material"] or [s for s in stmts if s.command == "world"] or [None])[-1]
        text = insert_after(text, anchor, line) if anchor is not None else line + "\n" + text
        return text, op.get("label") or f"define material {name}"
    if kind == "add_part":                   # a new part (e.g. dropped from the GUI's palette)
        name = op["name"]
        if not op.get("line"):
            op = dict(op, line=part_line(op))
        if _find(stmts, "statement", name, params) is not None:
            raise EditError(f"a part named {name} exists already")
        anchor = _last(stmts, ("part", "virtualdetector")) or _last(stmts, ("override", "import")) \
            or _last(stmts, ("material",)) or _last(stmts, ("world",))
        text = insert_after(text, anchor, op["line"]) if anchor is not None else text.rstrip("\n") + "\n" + op["line"] + "\n"
        return text, op.get("label") or f"add {name}"
    if kind == "remove_part":
        st = _find(stmts, "statement", op["target"], params)
        if st is None:
            raise EditError(f"'{op['target']}' is not a part statement (CAD parts are excluded instead: enabled=0)")
        return remove_statement(text, st), op.get("label") or f"remove {op['target']}"
    if kind == "duplicate_part":
        st = _find(stmts, "statement", op["target"], params)
        if st is None:
            raise EditError(f"only part statements can be duplicated, not '{op['target']}'")
        name = op["name"]
        if _find(stmts, "statement", name, params) is not None:
            raise EditError(f"a part named {name} exists already")
        s0 = text.rfind("\n", 0, st.start) + 1
        seg, nm = text[s0:st.line_end], st.positional[0]
        seg = seg[:nm.start - s0] + name + seg[nm.end - s0:]
        text = insert_after(text, st, seg)
        if op.get("position") is not None:
            new = _find(syntax.parse(text)[0], "statement", name, params)
            text = set_value(text, new, "position", ",".join(_num(x) for x in op["position"]))
        if op.get("rotation") is not None:
            new = _find(syntax.parse(text)[0], "statement", name, params)
            rs = rotation_string(op["rotation"], 10)
            text = set_value(text, new, "rotation", rs) if rs else unset_value(text, new, "rotation")
        return text, op.get("label") or f"duplicate {op['target']} as {name}"
    if kind == "add_import":
        if _find(stmts, "import", op["name"], params) is not None:
            raise EditError(f"an import named {op['name']} exists already")
        imps = [s for s in stmts if s.command == "import"]
        anchor = _override_anchor(stmts, imps[-1], _import_id(imps[-1], params), params) if imps else \
            (_last(stmts, ("material",)) or _last(stmts, ("world",)))
        text = insert_after(text, anchor, op["line"]) if anchor is not None else text.rstrip("\n") + "\n" + op["line"] + "\n"
        return text, op.get("label") or f"import {op['name']}"
    if kind == "import_file":
        st = _find(stmts, "import", op["target"], params)
        if st is None:
            raise EditError(f"import '{op['target']}' not found")
        a = st.positional[0]
        if st.get("name") is None:             # the import's name came from the old file name: keep it (and its parts' names)
            text = set_value(text, st, "name", op["target"])
        return text[:a.vstart] + syntax.quote(op["value"]) + text[a.vend:], \
            op.get("label") or f"{op['target']}: new CAD file {a.value} → {op['value']}"
    if kind == "cad_material":               # every part the CAD file says is made of <cadmaterial>: one override line
        st = _find(stmts, "import", op["import"], params)
        if st is None:
            raise EditError(f"import '{op['import']}' not found")
        iid, name, mat = _import_id(st, params), op["cadmaterial"].strip(), op["material"]
        if '"' in name:
            raise EditError(f"the CAD material name {name!r} has a double quote, which an .acc file cannot hold: set these parts by hand")
        label = op.get("label") or f"{iid}: parts made of {name} (in the CAD file) → {mat}"
        mine = [s for s in stmts if s.command == "override" and s.positional and s.positional[0].value == iid + "/*"
                and s.get("cadmaterial") is not None]
        for s in mine:                       # this material has a line already: change its material
            if s.get("cadmaterial").value.strip() == name:
                return set_value(text, s, "material", mat), label
        # right after the import (and its other material lines): a broad rule, so overrides of single parts still win
        line = f"  override {iid}/* cadmaterial={syntax.quote(name)} material={mat}"
        return insert_after(text, mine[-1] if mine else st, line), label
    if kind == "set_import":
        st = _find(stmts, "import", op["target"], params)
        if st is None:
            raise EditError(f"import '{op['target']}' not found")
        old = st.value(op["key"])
        return set_value(text, st, op["key"], op["value"]), op.get("label") or f"{op['target']}: {op['key']} {old or '—'} → {op['value']}"
    p = scene_index.get(op.get("target"))
    if p is None:
        raise EditError(f"'{op.get('target')}' is not a placement of the current geometry")
    src = p["source"]
    if kind == "move":
        R, t = tuple(op["rotation"]), tuple(op["position"])
        if src["type"] == "statement":
            st = _find(stmts, "statement", src["name"], params)
            if st is None:
                raise EditError(f"statement for '{p['id']}' not found")
            old_p, old_r = st.value("position"), st.value("rotation")
            text = set_value(text, st, "position", ",".join(_num(x) for x in t))
            st = _find(syntax.parse(text)[0], "statement", src["name"], params)
            rs = rotation_string(R, 10)
            text = set_value(text, st, "rotation", rs) if rs else unset_value(text, st, "rotation")
            note = " (replaces an expression)" if (old_p and _is_expression(old_p)) or (old_r and _is_expression(old_r)) else ""
            return text, op.get("label") or f"move {p['id']} to ({', '.join(_num(x, 4) for x in t)}) mm{note}"
        # CAD part: offset/rotate relative to the CAD placement, about the part's centre (import frame)
        c = p["cad"]
        I = Transform(c["import_transform"]["rotation"], c["import_transform"]["position"])
        C = Transform(c["cad_transform"]["rotation"], c["cad_transform"]["position"])
        L = Transform(c["local_frame"]["rotation"], c["local_frame"]["position"])
        F = I.inverse() @ Transform(R, t) @ L.inverse()
        Rr = mmul(F.R, mT(C.R))
        piv = c["pivot"]
        d = [C.t[i] - piv[i] for i in range(3)]
        Rd = mvec(Rr, d)
        off = [F.t[i] - piv[i] - Rd[i] for i in range(3)]
        rs = rotation_string(Rr, 10)
        offs = None if all(abs(x) < 1e-9 for x in off) else ",".join(_num(x) for x in off)
        text = _set_override(text, p, "offset", offs, params)
        text = _set_override(text, p, "rotate", rs or None, params)
        what = "back to its CAD placement" if offs is None and not rs else \
            f"offset ({', '.join(_num(x, 4) for x in off)}) mm" + (f", rotate {rs}" if rs else "") + " from its CAD placement"
        return text, op.get("label") or f"move {p['id']} {what}"
    if kind in ("set", "unset"):
        key, value = op["key"], op.get("value")
        if src["type"] == "statement":
            st = _find(stmts, "statement", src["name"], params)
            if st is None:
                raise EditError(f"statement for '{p['id']}' not found")
            old = st.value(key)
            text = set_value(text, st, key, value) if kind == "set" else unset_value(text, st, key)
        else:
            old = (p.get(key) if key in ("material",) else None)
            text = _set_override(text, p, key, value if kind == "set" else None, params)
        note = " (replaces an expression)" if old and "$" in old and (kind == "unset" or "$" not in (value or "")) else ""
        return text, op.get("label") or f"{p['id']}: {key} {old if old is not None else '—'} → {value if kind == 'set' else '(removed)'}{note}"
    raise EditError(f"unknown operation '{kind}'")


def _set_override(text, p, key, value, params):
    """Set (value) or remove (None) key on the exact-id override line of a CAD part."""
    stmts, _ = syntax.parse(text)
    st = _find(stmts, "override", p["id"], params)
    if st is None:
        if value is None:
            return text
        imp = _find(stmts, "import", p["cad"]["import"], params)
        if imp is None:
            raise EditError(f"import '{p['cad']['import']}' not found")
        anchor = _override_anchor(stmts, imp, p["cad"]["import"], params)
        return insert_after(text, anchor, f"  override {syntax.quote(p['id'])} {key}={syntax.quote(value)}")
    if value is not None:
        return set_value(text, st, key, value)
    text = unset_value(text, st, key)
    st = _find(syntax.parse(text)[0], "override", p["id"], params)
    if st is not None and not [a for a in st.args if a.key]:
        text = remove_statement(text, st)
    return text


def _dedupe(ops):
    """The last operation per (op, target, key, name, import, cadmaterial) wins; move replaces earlier moves."""
    out, index = [], {}
    for op in ops:
        k = (op.get("op"), op.get("target"), op.get("key"), op.get("name"), op.get("import"), op.get("cadmaterial"))
        if k in index:
            out[index[k]] = None
        index[k] = len(out)
        out.append(op)
    return [o for o in out if o is not None]


def apply_ops(text, ops, scene_index, params):
    labels = []
    for op in _dedupe(ops):
        text, label = apply_op(text, op, scene_index, params)
        labels.append(label)
    return text, labels


# --------------------------------------------------------------------------- diffs

def _changed(a_lines, b_lines):
    """Changed line numbers (0-based) in a and in b."""
    sm = difflib.SequenceMatcher(a=a_lines, b=b_lines, autojunk=False)
    ca, cb = set(), set()
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag != "equal":
            ca.update(range(i1, i2)); cb.update(range(j1, j2))
    return sorted(ca), sorted(cb)


def propose(text, ops, scene_index, params):
    """-> {before, after, before_changed, after_changed, changes: [{id, label, before, after, ...}]}"""
    ops = _dedupe(ops)
    after, labels = apply_ops(text, ops, scene_index, params)
    a_lines, b_lines = text.split("\n"), after.split("\n")
    ca, cb = _changed(a_lines, b_lines)
    changes = []
    for i, op in enumerate(ops):
        single, label = apply_op(text, op, scene_index, params)
        s_lines = single.split("\n")
        x, y = _changed(a_lines, s_lines)
        changes.append({"id": i, "op": op, "label": label,
                        "before_lines": x, "after_lines": y,
                        "before": [a_lines[k] for k in x], "after": [s_lines[k] for k in y]})
    return {"before": text, "after": after, "before_changed": ca, "after_changed": cb, "changes": changes}


def accept(text, ops, keep_ids, scene_index, params):
    ops = _dedupe(ops)
    chosen = [op for i, op in enumerate(ops) if i in set(keep_ids)]
    new, _ = apply_ops(text, chosen, scene_index, params)
    return new
