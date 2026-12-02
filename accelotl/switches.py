"""Switching fieldmaps, fields and beams on and off in an .acc file (the Projects tab's tickboxes), and adding them.

Off = the statement carries `enabled=0` AND is commented out ("# " in front of each of its lines); on = `enabled=1`
and not commented. A commented statement is recognised as a switched-off one only with `enabled=0` in it, so ordinary
comments that happen to start with "beam" are never touched. Only one beam can be on: switching one on switches the
others off. Every change edits only the lines of the statements concerned (comments, expressions and formatting
elsewhere stay as they are) and keeps the line count, so line numbers stay valid.
"""
import os
import re

from . import syntax

KINDS = ("fieldmap", "field", "beam")
_CMD = re.compile(r"^(\s*)#\s?(\s*)(fieldmap|field|beam)\b")


class SwitchError(ValueError):
    pass


def _statement(text):
    """the first statement of `text` (one logical line), or None"""
    stmts, _ = syntax.parse(text)
    return stmts[0] if stmts else None


def scan(text):
    """every fieldmap, field and beam statement, on or off:
    [{"kind", "name", "line" (first, 1-based), "end_line", "on", "commented", "text", "args"}]"""
    lines = text.split("\n")
    out = []
    stmts, _ = syntax.parse(text)
    for st in stmts:
        if st.command in KINDS:
            en = st.get("enabled")
            seg = "\n".join(lines[st.line - 1:st.end_line])
            out.append({"kind": st.command, "line": st.line, "end_line": st.end_line, "commented": False,
                        "on": not (en is not None and en.value.strip() == "0"), "text": seg,
                        "name": st.positional[0].value if st.command != "beam" and st.positional else None,
                        "args": {a.key: a.value for a in st.args if a.key}})
    i = 0
    while i < len(lines):                       # switched-off statements: commented, with enabled=0
        m = _CMD.match(lines[i])
        if not m:
            i += 1
            continue
        j, body = i, []
        while j < len(lines):
            mm = re.match(r"^(\s*)#\s?", lines[j])
            if not mm:
                break
            raw = lines[j][mm.end():]
            body.append(raw)
            if not raw.rstrip().endswith("\\"):
                break
            j += 1
        st = _statement("\n".join(body))
        if st is not None and st.command in KINDS and st.get("enabled") is not None and st.get("enabled").value.strip() == "0":
            out.append({"kind": st.command, "line": i + 1, "end_line": i + len(body), "commented": True, "on": False,
                        "text": "\n".join(lines[i:i + len(body)]),
                        "name": st.positional[0].value if st.command != "beam" and st.positional else None,
                        "args": {a.key: a.value for a in st.args if a.key}})
        i += max(1, len(body))
    out.sort(key=lambda s: s["line"])
    return out


def _set_key(stmt_text, key, value):
    """stmt_text (uncommented) with key=value (replaced, or added at the end of the statement)"""
    st = _statement(stmt_text)
    a = st.get(key)
    if a is not None:
        return stmt_text[:a.vstart] + value + stmt_text[a.vend:]
    return stmt_text[:st.end] + f" {key}={value}" + stmt_text[st.end:]


def _set_enabled_key(stmt_text, value):
    return _set_key(stmt_text, "enabled", value)


def _uncomment(seg):
    return "\n".join(re.sub(r"^(\s*)#\s?", r"\1", ln, count=1) for ln in seg.split("\n"))


def _comment(seg):
    return "\n".join("# " + ln for ln in seg.split("\n"))


def _replace(text, s, new_seg):
    lines = text.split("\n")
    return "\n".join(lines[:s["line"] - 1] + new_seg.split("\n") + lines[s["end_line"]:])


def _find(text, line, seen_text=None):
    for s in scan(text):
        if s["line"] == line:
            if seen_text is not None and s["text"] != seen_text:
                raise SwitchError("the file changed since it was shown (edited elsewhere?): look again and retry")
            return s
    raise SwitchError(f"no fieldmap, field or beam statement on line {line} any more (the file changed?)")


def set_on(text, s, on):
    """switch statement s (from scan) on or off -> new text"""
    seg = _uncomment(s["text"]) if s["commented"] else s["text"]
    seg = _set_enabled_key(seg, "1" if on else "0")
    if not on:
        seg = _comment(seg)
    return _replace(text, s, seg)


def switch(text, line, on, seen_text=None):
    """switch the statement starting on `line`; a beam switched on switches every other beam off -> new text"""
    s = _find(text, line, seen_text)
    if s["kind"] == "beam" and on:
        for other in scan(text):
            if other["kind"] == "beam" and other["line"] != line and other["on"]:
                text = set_on(text, other, False)
        s = _find(text, line)
    return set_on(text, s, on)


def _pct(x):
    return f"{x:.4f}".rstrip("0").rstrip(".")


def set_beams(text, states, seen=None):
    """Multi-Beam Mode: every beam's state at once. states: {line: (on, percent or None)}; beams not in states stay as
    they are; seen: {line: text shown} (refused if the file changed meanwhile) -> new text"""
    for line, (on, pct) in sorted(states.items()):
        s = _find(text, int(line), (seen or {}).get(line) if seen else None)
        if s["kind"] != "beam":
            raise SwitchError(f"line {line} is not a beam")
        seg = _uncomment(s["text"]) if s["commented"] else s["text"]
        if pct is not None:
            if not pct > 0:
                raise SwitchError("a beam's share must be > 0 %")
            seg = _set_key(seg, "percent", _pct(pct))
        seg = _set_key(seg, "enabled", "1" if on else "0")
        if not on:
            seg = _comment(seg)
        text = _replace(text, s, seg)
    return text


def _fmt(v):
    return f'"{v}"' if re.search(r"[\s#]", v) else v


def add(text, kind, acc_path, file, **keys):
    """a new statement (on) for `file` (kept where it is: a path relative to the .acc file), after the last statement
    of its kind (else before physics/run, else at the end); a beam switches the other beams off -> (new text, line)"""
    if kind not in ("fieldmap", "beam"):
        raise SwitchError("add a fieldmap or a beam")
    rel = os.path.relpath(os.path.abspath(file), os.path.dirname(os.path.abspath(acc_path)))
    if kind == "fieldmap":
        name = keys.pop("name", None) or re.sub(r"\W+", "_", os.path.splitext(os.path.basename(file))[0]).strip("_") or "map"
        if not re.match(r"[A-Za-z_]\w*$", name):
            name = "map_" + name
        taken = {s["name"] for s in scan(text) if s["name"]}
        base, k = name, 1
        while name in taken:
            k += 1
            name = f"{base}_{k}"
        line = f"fieldmap {name} file={_fmt(rel)}"
    else:
        line = f"beam file={_fmt(rel)}"
    for k, v in keys.items():
        if v not in (None, ""):
            line += f" {k}={_fmt(str(v))}"
    line += " enabled=1"
    if kind == "beam":
        for s in scan(text):
            if s["kind"] == "beam" and s["on"]:
                text = set_on(text, s, False)
    lines = text.split("\n")
    same = [s for s in scan(text) if (s["kind"] == kind or (kind == "fieldmap" and s["kind"] == "field"))]
    if same:
        at = max(s["end_line"] for s in same)                          # after the last one (0-based index = end_line)
    else:
        stmts, _ = syntax.parse(text)
        later = [st.line for st in stmts if st.command in (("beam", "physics", "run", "output") if kind == "fieldmap" else ("physics", "run", "output"))]
        at = (min(later) - 1) if later else len(lines) - (1 if lines and lines[-1] == "" else 0)
    lines[at:at] = [line]
    return "\n".join(lines), at + 1
