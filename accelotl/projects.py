"""The project list of the Projects tab.

A project is one .acc file. The list shows the .acc files found in the folders the user chose, plus every
project opened in the GUI (wherever it is). Its state lives in ONE file, `$ACCELOTL_HOME/projects.json`
(default `~/.config/accelotl/projects.json`):

    {"version": 1, "folders": ["/abs/folder", ...],
     "projects": {"/abs/x.acc": {"pinned": true, "archived": false, "trashed": false, "opened": 1764600000.0}}}

The list never moves or deletes a user's file: pin, archive and trash are flags (trash only hides a project),
"remove from the list" forgets it. Only new, duplicate, rename and import write files, each next to the project.
"""
import json
import os
import re
import shutil
import threading
import time

from . import syntax

VERSION = 1
NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.+-]{0,99}$")
SKIP_DIRS = {"node_modules", "__pycache__"}
MAX_DEPTH = 6               # folder levels searched below a chosen folder
MAX_DIRS = 5000             # directories visited per folder (a home directory would be too much)
CAD_FORMATS = {".step": "step", ".stp": "step", ".igs": "iges", ".iges": "iges", ".brep": "brep", ".brp": "brep",
               ".stl": "stl", ".3mf": "3mf", ".obj": "obj", ".ply": "ply", ".gdml": "gdml"}
MATERIAL_FORMATS = {"step", "iges", "brep", "stl", "3mf", "obj", "ply"}   # files that carry no Geant4 material
UNIT_FORMATS = {"stl", "obj", "ply"}                                     # files that carry no unit
IMPORT_FORMATS = dict(CAD_FORMATS, **{".g4bl": "g4bl"})     # a G4beamline file is converted to a whole project


class ProjectError(ValueError):
    pass


REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def in_container():
    return os.path.exists("/.dockerenv") or os.path.exists("/run/.containerenv")


def home():
    """Accelotl's own folder (the project list, the Geant4 found): $ACCELOTL_HOME; else, in a container (whose home
    folder usually does not survive a rebuild), .accelotl/home in the Accelotl folder; else ~/.config/accelotl"""
    if os.environ.get("ACCELOTL_HOME"):
        return os.environ["ACCELOTL_HOME"]
    if in_container():
        return os.path.join(REPO, ".accelotl", "home")
    return os.path.join(os.path.expanduser("~"), ".config", "accelotl")


LEGACY_HOME = os.path.join(os.path.expanduser("~"), ".config", "accelotl")


def check_name(name):
    name = (name or "").strip()
    if name.lower().endswith(".acc"):
        name = name[:-4]
    if not NAME.match(name) or name.endswith("."):
        raise ProjectError("a project name has letters, digits and _ . + - (no spaces or slashes), "
                           "starts with a letter, digit or _ and is at most 100 characters")
    return name


class Registry:
    def __init__(self, path=None):
        self.migrate = path is None                 # only the default list takes over one kept by earlier versions
        self.path = path or os.path.join(home(), "projects.json")
        self.lock = threading.RLock()

    # ---- storage (read-modify-write on every change: several GUI servers may share the file)
    def load(self):
        legacy = os.path.join(LEGACY_HOME, "projects.json")
        if self.migrate and not os.path.exists(self.path) and os.path.exists(legacy) and os.path.abspath(legacy) != os.path.abspath(self.path):
            try:                                  # the list kept where earlier versions kept it: moved along once
                os.makedirs(os.path.dirname(self.path), exist_ok=True)
                shutil.copyfile(legacy, self.path)
            except OSError:
                pass
        try:
            with open(self.path, encoding="utf-8") as f:
                d = json.load(f)
        except (OSError, ValueError):
            d = {}
        d.setdefault("version", VERSION)
        d.setdefault("folders", [])
        d.setdefault("projects", {})
        return d

    def _save(self, d):
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = f"{self.path}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, indent=1)
        os.replace(tmp, self.path)

    def _change(self, fn):
        with self.lock:
            d = self.load()
            out = fn(d)
            self._save(d)
            return out

    # ---- folders
    def add_folder(self, folder):
        folder = os.path.abspath(os.path.expanduser(folder))
        if not os.path.isdir(folder):
            raise ProjectError(f"{folder} is not a folder")
        def f(d):
            if folder not in d["folders"]:
                d["folders"].append(folder)
        self._change(f)
        return folder

    def remove_folder(self, folder):
        self._change(lambda d: d.__setitem__("folders", [x for x in d["folders"] if x != folder]))

    # ---- projects
    def opened(self, path):
        path = os.path.abspath(path)
        self._change(lambda d: d["projects"].setdefault(path, {}).update(opened=time.time(), trashed=False))

    def set_flag(self, path, flag, value):
        if flag not in ("pinned", "archived", "trashed"):
            raise ProjectError(f"unknown flag {flag}")
        path = os.path.abspath(path)
        def f(d):
            e = d["projects"].setdefault(path, {})
            e[flag] = bool(value)
            if flag == "trashed" and value:
                e["pinned"] = False
        self._change(f)

    def forget(self, path):
        self._change(lambda d: d["projects"].pop(os.path.abspath(path), None))

    def moved(self, old, new):
        def f(d):
            e = d["projects"].pop(old, None)
            if e is not None:
                d["projects"][new] = e
        self._change(f)

    def recent(self):
        """the most recently opened project that still exists (for `acc gui` without a file)"""
        ps = [(e.get("opened", 0), p) for p, e in self.load()["projects"].items() if os.path.isfile(p)]
        return max(ps)[1] if ps else None

    def listing(self, active=None):
        d = self.load()
        found = {}                               # path -> the chosen folder it was found in
        for folder in d["folders"]:
            for p in scan_folder(folder):
                found.setdefault(p, folder)
        paths = set(found) | set(d["projects"])
        if active:
            paths.add(os.path.abspath(active))
        rows = []
        for p in paths:
            e = d["projects"].get(p, {})
            r = summary(p)
            r.update(folder=found.get(p), pinned=bool(e.get("pinned")), archived=bool(e.get("archived")),
                     trashed=bool(e.get("trashed")), opened=e.get("opened"), active=p == (os.path.abspath(active) if active else None),
                     in_folder=p in found)
            rows.append(r)
        folders = [{"path": f, "exists": os.path.isdir(f), "projects": sum(1 for v in found.values() if v == f)} for f in d["folders"]]
        return {"projects": rows, "folders": folders, "registry": self.path, "home": home()}


def scan_folder(folder):
    """the .acc files below `folder` (hidden folders and Accelotl's own .accelotl skipped)"""
    out, visited = [], 0
    root_depth = folder.rstrip(os.sep).count(os.sep)
    for dirpath, dirnames, filenames in os.walk(folder):
        visited += 1
        if visited > MAX_DIRS:
            break
        if dirpath.count(os.sep) - root_depth >= MAX_DEPTH:
            dirnames[:] = []
        dirnames[:] = sorted(x for x in dirnames if not x.startswith(".") and x not in SKIP_DIRS)
        out += [os.path.join(dirpath, f) for f in sorted(filenames) if f.endswith(".acc") and not f.startswith(".")]
    return out


def _leading_comments(text, limit=8):
    out = []
    for line in text.splitlines():
        s = line.strip()
        if not s:
            if out:
                break
            continue
        if not s.startswith("#"):
            break
        out.append(s.lstrip("#").strip())
        if len(out) >= limit:
            break
    return out


def summary(path):
    """cheap facts for the list (one stat and the first 4 kB)"""
    r = {"path": path, "name": os.path.splitext(os.path.basename(path))[0], "dir": os.path.dirname(path)}
    try:
        st = os.stat(path)
        with open(path, encoding="utf-8", errors="replace") as f:
            head = f.read(4096)
    except OSError:
        r.update(missing=True, modified=None, size=None, title="")
        return r
    c = _leading_comments(head, 1)
    r.update(missing=False, modified=st.st_mtime, size=st.st_size, title=c[0] if c else "")
    return r


def details(path):
    """what the details row shows: description, contents, CAD files, the last run"""
    path = os.path.abspath(path)
    if not os.path.isfile(path):
        raise ProjectError(f"{path} does not exist (moved or deleted outside Accelotl?)")
    with open(path, encoding="utf-8", errors="replace") as f:
        text = f.read()
    stmts, _ = syntax.parse(text)
    count = {}
    for s in stmts:
        count[s.command] = count.get(s.command, 0) + 1
    base = os.path.dirname(path)
    imports = []
    for s in stmts:
        if s.command != "import" or not s.positional:
            continue
        rel = s.positional[0].value
        p = os.path.join(base, rel)
        imp = {"file": rel, "name": s.value("name"), "format": CAD_FORMATS.get(os.path.splitext(rel)[1].lower(), "?"),
               "exists": os.path.isfile(p), "cad": s.value("cad")}
        if imp["exists"]:
            imp["size"] = os.path.getsize(p)
        imports.append(imp)
    stem = os.path.splitext(os.path.basename(path))[0]
    out_dir = next((s.value("dir") for s in stmts if s.command == "output" and s.value("dir")), None)
    run = None
    if out_dir is None or "$" not in out_dir:
        rd = os.path.normpath(os.path.join(base, out_dir or os.path.join("results", stem)))
        meta = os.path.join(rd, "metadata.json")
        if os.path.isfile(meta):
            try:
                with open(meta) as f:
                    md = json.load(f)
                import hashlib
                run = {"dir": rd, "when": os.path.getmtime(meta), "events": md.get("events"), "threads": md.get("threads"),
                       "seconds": md.get("run_seconds"), "seed": md.get("seed"),
                       "current": md.get("source_sha256") == hashlib.sha256(text.encode()).hexdigest()}
            except (OSError, ValueError):
                pass
    ex = os.path.join(base, "exports")
    exports = sorted(os.listdir(ex)) if os.path.isdir(ex) else []
    st = os.stat(path)
    from . import switches
    sw_fields, sw_beams = [], []
    for s in switches.scan(text):
        f = s["args"].get("file")
        e = {"kind": s["kind"], "name": s["name"], "line": s["line"], "on": s["on"], "commented": s["commented"], "text": s["text"],
             "file": f, "exists": (os.path.exists(os.path.join(base, f)) if f and "$" not in f else None),
             "args": {k: v for k, v in s["args"].items() if k not in ("file", "enabled")}}
        (sw_beams if s["kind"] == "beam" else sw_fields).append(e)
    return {"switch_fields": sw_fields, "switch_beams": sw_beams,"path": path, "description": _leading_comments(text), "lines": text.count("\n") + 1, "size": st.st_size,
            "modified": st.st_mtime, "parts": count.get("part", 0), "detectors": count.get("virtualdetector", 0),
            "imports": imports, "materials": count.get("material", 0), "fields": count.get("fieldmap", 0) + count.get("field", 0),
            "beam": count.get("beam", 0) > 0, "triggers": count.get("trigger", 0), "run": run, "exports": exports[-5:],
            "nexports": len(exports)}


# --------------------------------------------------------------------------- files

BLANK = """# {name}
# A new Accelotl project. Add parts here or in the GUI tab (edit mode: E), or drop a STEP, STL or GDML
# file on the 3D view. The language: docs/acc-format.md.
world material=G4_Galactic

physics FTFP_BERT
"""


def new_project(folder, name, text=None):
    """<folder>/<name>/<name>.acc (a project per folder: its results, exports and caches live next to it)"""
    name = check_name(name)
    folder = os.path.abspath(os.path.expanduser(folder))
    if not os.path.isdir(folder):
        raise ProjectError(f"{folder} is not a folder")
    d = os.path.join(folder, name)
    if os.path.exists(d):
        raise ProjectError(f"{d} already exists: choose another name")
    os.makedirs(d)
    p = os.path.join(d, name + ".acc")
    with open(p, "w", encoding="utf-8") as f:
        f.write(text if text is not None else BLANK.format(name=name))
    return p


def duplicate(path):
    """a copy next to the original (so its CAD files, maps and beam files resolve the same way): NAME_1.acc, NAME_2.acc, ..."""
    path = os.path.abspath(path)
    if not os.path.isfile(path):
        raise ProjectError(f"{path} does not exist")
    stem, d = os.path.splitext(os.path.basename(path))[0], os.path.dirname(path)
    k = 1
    while True:
        new = os.path.join(d, f"{stem}_{k}.acc")
        if not os.path.exists(new):
            break
        k += 1
    shutil.copyfile(path, new)
    return new


def rename(path, name):
    path = os.path.abspath(path)
    name = check_name(name)
    new = os.path.join(os.path.dirname(path), name + ".acc")
    if new == path:
        return path
    if os.path.exists(new):
        raise ProjectError(f"{new} already exists")
    os.rename(path, new)
    return new


def import_project(folder, name, filename, stream, size, material=None, units=None, tol=None, source=None):
    """A new project made from one file: <folder>/<name>/<name>.acc, the file kept in <folder>/<name>/cad/.
    STEP, STL, GDML: the .acc imports the file (so later versions of it can be compared and locked, as for any
    import). G4beamline (.g4bl): converted to .acc statements (+ <name>_geometry.gdml); `source`, the file's own
    path, lets the conversion find the files it refers to (.tess, beam files, includes).
    The file comes from `stream` (an upload of `size` bytes) or is copied from `source`.
    -> (acc path, kept file path, conversion report or None). Removes what it wrote if anything fails."""
    name = check_name(name)
    fname = os.path.basename(filename or (source or ""))
    ext = os.path.splitext(fname)[1].lower()
    if ext not in IMPORT_FORMATS or not re.match(r"[^\x00-\x1f\"#]+$", fname):
        raise ProjectError("import a CAD file (.step, .stp, .igs, .iges, .brep, .stl, .3mf, .obj, .ply), .gdml or .g4bl (no quotes or # in its name)")
    fmt_ = IMPORT_FORMATS[ext]
    if fmt_ in MATERIAL_FORMATS and not material:
        raise ProjectError("choose the material of the parts (CAD files carry none)")
    if material and not re.match(r"[A-Za-z_][A-Za-z0-9_+-]*$", material):
        raise ProjectError(f"material: {material!r} is not a material name")
    units = {"in": "inch"}.get(units, units)
    if units and units not in ("mm", "cm", "m", "inch", "um"):
        raise ProjectError("units: mm, cm, m, inch or um")
    if source is not None and not os.path.isfile(source):
        raise ProjectError(f"{source} is not a file")
    if (size or 0) > 4 * 1024 ** 3 or (source and os.path.getsize(source) > 4 * 1024 ** 3):
        raise ProjectError("files up to 4 GB")
    p = new_project(folder, name, text="")
    d = os.path.dirname(p)
    try:
        os.makedirs(os.path.join(d, "cad"))
        dst = os.path.join(d, "cad", fname)
        if source is not None:
            shutil.copyfile(source, dst)
        else:
            left = size
            with open(dst, "wb") as f:
                while left > 0:
                    chunk = stream.read(min(left, 1 << 20))
                    if not chunk:
                        raise ProjectError("the upload was cut off")
                    f.write(chunk)
                    left -= len(chunk)
        if fmt_ == "g4bl":
            from . import g4bl
            report = g4bl.convert(source or dst, d, name)
            return p, dst, report
        rel = "cad/" + fname
        q = f'"{rel}"' if re.search(r"\s", rel) else rel
        line = f"import {q} name={_part_name(name)}"
        if material and fmt_ != "gdml":
            line += f" material={material}"
        if units and units != "mm" and fmt_ in UNIT_FORMATS:
            line += f" units={units}"
        if tol and fmt_ not in ("stl", "3mf", "obj", "ply"):
            line += f" tol={tol:g}"
        with open(p, "w", encoding="utf-8") as f:
            f.write(f"# {name}\n# Made by Accelotl on {time.strftime('%Y-%m-%d')} from {fname} (kept in cad/). The Projects tab shows\n"
                    f"# how accurately every part is represented (worst deviation, volumes, open meshes).\n"
                    f"world material=G4_Galactic\n{line}\n\nphysics FTFP_BERT\n")
        return p, dst, None
    except BaseException:
        shutil.rmtree(d, ignore_errors=True)      # only what this call created
        raise


def _part_name(name):
    s = re.sub(r"[^A-Za-z0-9_]", "_", name)
    return s if re.match(r"[A-Za-z_]", s) else "p_" + s


def set_world(path, material=None, size=None):
    """rewrite the `world` line of a project made by import_project (from a GDML file's world volume)"""
    with open(path, encoding="utf-8") as f:
        text = f.read()
    w = f"world material={material or 'G4_Galactic'}" + (f" size={','.join(f'{x:.12g}' for x in size)}" if size else "")
    text = re.sub(r"^world material=\S+$", w, text, count=1, flags=re.M)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


# ---- running GUI instances (one server per open project; a project open twice would have two writers)

def _inst_dir():
    return os.path.join(home(), "open")


def _alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except OSError:
        return True


def register_instance(port, path, host="127.0.0.1"):
    os.makedirs(_inst_dir(), exist_ok=True)
    tmp = os.path.join(_inst_dir(), f".{port}.tmp")
    with open(tmp, "w") as f:
        json.dump({"port": port, "pid": os.getpid(), "path": os.path.abspath(path), "host": host, "started": time.time()}, f)
    os.replace(tmp, os.path.join(_inst_dir(), f"{port}.json"))


def unregister_instance(port):
    p = os.path.join(_inst_dir(), f"{port}.json")
    try:
        with open(p) as f:
            if json.load(f).get("pid") == os.getpid():
                os.remove(p)
    except (OSError, ValueError):
        pass


def open_instances():
    """the GUI instances running on this machine: [{"port", "pid", "path", "url"}] (stale entries removed)"""
    out = []
    try:
        names = os.listdir(_inst_dir())
    except OSError:
        return out
    for n in names:
        if not n.endswith(".json"):
            continue
        p = os.path.join(_inst_dir(), n)
        try:
            with open(p) as f:
                d = json.load(f)
        except (OSError, ValueError):
            continue
        if not _alive(int(d.get("pid", 0))):
            try:
                os.remove(p)
            except OSError:
                pass
            continue
        host = d.get("host", "127.0.0.1")
        d["url"] = f"http://{host if host != '0.0.0.0' else '127.0.0.1'}:{d['port']}/"
        out.append(d)
    return sorted(out, key=lambda d: d["port"])


def browse(path=None, exts=(".acc",)):
    """folders and the files with one of `exts` in one folder, for the GUI's file and folder chooser"""
    path = os.path.abspath(os.path.expanduser(path or os.getcwd()))
    if not os.path.isdir(path):
        raise ProjectError(f"{path} is not a folder")
    dirs, accs = [], []
    try:
        for e in sorted(os.scandir(path), key=lambda e: e.name.lower()):
            if e.name.startswith("."):
                continue
            try:
                if e.is_dir():
                    dirs.append(e.name)
                elif e.name.lower().endswith(tuple(exts)) and e.is_file():
                    accs.append(e.name)
            except OSError:
                continue
    except PermissionError:
        raise ProjectError(f"no permission to read {path}") from None
    parent = os.path.dirname(path)
    return {"path": path, "parent": parent if parent != path else None, "dirs": dirs, "acc": accs,
            "home": os.path.expanduser("~")}
