"""The GUI backend: a small local HTTP server (Python standard library only).

It serves ui/ and a JSON API. It listens on 127.0.0.1 by default and every POST
needs the per-session token embedded in the page, so other web pages open in the
browser cannot drive it.
"""
import gzip
import hashlib
import json
import os
import secrets
import subprocess
import sys
import threading
import time
import traceback
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

from . import cad, compiler, edits, exports, materials, package, projects, runner

UI_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ui")


class App:
    def __init__(self, acc_path, params=None, registry=None):
        self.lock = threading.RLock()
        self.token = secrets.token_hex(16)
        self.registry = registry or projects.Registry()
        self.proc = None
        self.prober = None
        self.other_caches = {}           # CAD caches of projects exported without opening them (dir -> CadCache)
        self.export_lock = threading.Lock()
        self._open(acc_path, params)

    def _open(self, acc_path, params=None):
        """everything that belongs to one project (the GUI shows one at a time)"""
        from .fields import Prober
        if self.prober:
            self.prober.close()
        self.path = os.path.abspath(acc_path)
        self.dir = os.path.dirname(self.path)
        self.params = dict(params or {})
        self.cache = compiler.CadCache(os.path.join(self.dir, ".accelotl", "cache"))
        self.models = {}           # text hash -> (model, scene) (small LRU)
        self.last_saved_model = None
        self.job = {"state": "idle"}   # the one Geant4 job (run / check / build) at a time
        self.prober = Prober()
        try:
            self.registry.opened(self.path)
        except OSError:
            pass                   # the list is a convenience: never stop the GUI for it

    def compile_other(self, acc_path):
        """a project that is not open (export from the Projects tab): its saved file, with its own CAD cache"""
        acc_path = os.path.abspath(acc_path)
        if not acc_path.endswith(".acc") or not os.path.isfile(acc_path):
            raise projects.ProjectError(f"{acc_path} is not an .acc file")
        d = os.path.dirname(acc_path)
        cache = self.other_caches.pop(d, None) or compiler.CadCache(os.path.join(d, ".accelotl", "cache"))
        self.other_caches[d] = cache                    # most recent last; keep a few
        while len(self.other_caches) > 4:
            self.other_caches.pop(next(iter(self.other_caches)))
        with open(acc_path, encoding="utf-8") as f:
            text = f.read()
        return compiler.compile_text(text, acc_path, None, cache)

    def known_project(self, acc_path):
        """downloads come only from the exports/ of projects in the list"""
        acc_path = os.path.abspath(acc_path)
        if acc_path == self.path:
            return True
        d = self.registry.load()
        return acc_path in d["projects"] or any(acc_path.startswith(f.rstrip(os.sep) + os.sep) for f in d["folders"])

    def switch(self, acc_path):
        """open another project (the page reloads afterwards); refused while Geant4 runs for this one"""
        acc_path = os.path.abspath(acc_path)
        if not os.path.isfile(acc_path) or not acc_path.endswith(".acc"):
            raise projects.ProjectError(f"{acc_path} is not an .acc file")
        with self.lock:
            if self.job.get("state") == "running":
                raise Conflict("a Geant4 job is running for this project: stop it or wait before opening another")
            self._open(acc_path)
            m, sc = self.compile(self.read()[0])
            self.last_saved_model = m
            return sc

    # ---- compile
    def compile(self, text):
        h = hashlib.sha256(text.encode()).hexdigest()
        with self.lock:
            hit = self.models.get(h)
            if hit and self._imports_unchanged(hit[0]):
                return hit
            t = time.time()
            m = compiler.compile_text(text, self.path, self.params, self.cache)
            sc = compiler.scene(m, os.path.basename(self.path), self.path)
            sc["compile_seconds"] = time.time() - t
            self.models[h] = (m, sc)
            while len(self.models) > 6:
                self.models.pop(next(iter(self.models)))
            return m, sc

    def _imports_unchanged(self, m):
        for imp in m.imports:
            try:
                st = os.stat(os.path.join(self.dir, imp["file"]))
            except OSError:
                return False
            if st.st_mtime != imp["mtime"] or st.st_size != imp["size"]:
                return False
        return True

    def read(self):
        with open(self.path, encoding="utf-8") as f:
            return f.read(), os.stat(self.path).st_mtime

    def write(self, text, base_mtime):
        with self.lock:
            cur = os.stat(self.path).st_mtime if os.path.exists(self.path) else None
            if base_mtime is not None and cur is not None and abs(cur - base_mtime) > 1e-6:
                raise Conflict("the file changed on disk since it was loaded (edited elsewhere?); reload first")
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                f.write(text)
            os.replace(tmp, self.path)
            return os.stat(self.path).st_mtime

    def config(self):
        cfg = {}
        p = os.path.join(os.path.expanduser("~"), ".config", "accelotl", "config.json")
        if os.path.exists(p):
            try:
                with open(p) as f:
                    cfg = json.load(f)
            except (OSError, ValueError):
                pass
        return cfg


class Conflict(Exception):
    pass


def start_job(app, kind, req):
    """Run accrun (or build it) in a background thread; progress in app.job."""
    from collections import deque
    with app.lock:
        if app.job.get("state") == "running":
            raise Conflict("a Geant4 job is already running")
        text, _ = app.read()
        log = deque(maxlen=300)
        job = {"state": "running", "kind": kind, "progress": 0, "total": 0, "log": log, "started": time.time(), "out": None, "returncode": None}
        if kind == "replay":
            # one event of the last run, again, with all its trajectories: same seed, into <run>/replay_<EventID>
            m, sc = app.compile(text)
            pkg, run_out = package.write_package(m, app.path, text)
            event = int(req["event"])
            seed, out, md = runner.replay_source(run_out, event)
            cmd = runner.command(pkg, None, 1, 0, None, None, None, False, seed, output=out, event=event)
            job.update(total=1, out=out, cmd=cmd, points=0, event=event, run_out=run_out, seed=seed)
            if md.get("source_sha256") != hashlib.sha256(text.encode()).hexdigest():
                job["warning"] = "the .acc file changed since that run: the replay simulates the current model"
            os.makedirs(out, exist_ok=True)
            for f in os.listdir(out):
                if f == "metadata.json" or f.startswith("DetectorOutput"):
                    os.remove(os.path.join(out, f))
        elif kind != "build":
            m, sc = app.compile(text)
            pkg, out = package.write_package(m, app.path, text, need_beam=(kind == "run"))
            events = int(req.get("events") or (m.run or {}).get("events", 1000)) if kind == "run" else 0
            threads = int(req.get("threads") or (m.run or {}).get("threads", 1))
            points = int(req.get("overlaps") or (2000 if kind == "check" else 0))
            cmd = runner.command(pkg, events if kind == "run" else None, threads, points, req.get("overlap_tol"), None, None, kind == "check")
            job.update(total=events, out=out, cmd=cmd, points=points)
            for f in ("overlaps.json", "check.json" if kind == "check" else "metadata.json"):   # a check keeps the last run's record
                try:
                    os.remove(os.path.join(out, f))
                except OSError:
                    pass
        app.job = job

    def work():
        try:
            if kind == "build":
                runner.build(log=log.append)
                job["returncode"] = 0
            else:
                def hook(p):
                    app.proc = p
                job["returncode"] = runner.run(job["cmd"], on_line=log.append, on_progress=lambda n: job.__setitem__("progress", n + 1), popen_hook=hook)
        except Exception as e:
            log.append(f"error: {e}")
            job["returncode"] = -1
        finally:
            app.proc = None
            job["finished"] = time.time()
            job["state"] = "done" if job["returncode"] == 0 else ("stopped" if job.get("stopped") else "failed")
    threading.Thread(target=work, daemon=True).start()
    return job


UPLOAD_TYPES = compiler.IMPORT_FORMATS            # every importable file: CAD (B-rep and mesh formats) and GDML


def upload(app, name, stream, size):
    """A CAD file dropped onto the GUI -> saved as <acc dir>/imports/<name> (never over an existing file)."""
    import re
    base = os.path.basename(name.replace("\\", "/"))
    stem, ext = os.path.splitext(base)
    if ext.lower() not in UPLOAD_TYPES:
        raise ValueError(f"{base}: only CAD files (STEP, IGES, BREP, STL, 3MF, OBJ, PLY) and GDML can be imported")
    if size <= 0 or size > 4 << 30:
        raise ValueError(f"{base}: empty or larger than 4 GB")
    stem = re.sub(r"[^\w.\- ]+", "_", stem).strip() or "part"
    d = os.path.join(app.dir, "imports")
    os.makedirs(d, exist_ok=True)
    fn, k = stem + ext.lower(), 1
    while os.path.exists(os.path.join(d, fn)):
        k += 1
        fn = f"{stem}-{k}{ext.lower()}"
    tmp = os.path.join(d, "." + fn + ".part")
    left = size
    with open(tmp, "wb") as f:
        while left > 0:
            chunk = stream.read(min(left, 1 << 20))
            if not chunk:
                break
            f.write(chunk)
            left -= len(chunk)
    if left:
        os.remove(tmp)
        raise ValueError(f"{base}: the upload stopped after {size - left} of {size} bytes")
    os.replace(tmp, os.path.join(d, fn))
    fmt_ = UPLOAD_TYPES[ext.lower()]
    m = app.last_saved_model
    taken = {i["id"] for i in (m.imports if m else [])}
    ident, k = cad._sanitize(stem), 1
    while ident in taken:
        k += 1
        ident = f"{cad._sanitize(stem)}{k}"
    same = [i["id"] for i in (m.imports if m else []) if i["format"] == fmt_]
    return {"path": "imports/" + fn, "format": fmt_, "name": ident, "size": size, "same_format_imports": same}


def run_tracks(app):
    """the last run on disk (not a replay): its trajectories and record"""
    if app.last_saved_model is None:
        return {"tracks": []}
    d = package.output_dir(app.last_saved_model, app.path)
    return {"out": d, "tracks": runner.read_tracks(d), "metadata": runner.read_json(os.path.join(d, "metadata.json"))}


def job_status(app, with_tracks=False):
    j = app.job
    out = {k: v for k, v in j.items() if k not in ("log", "cmd")}
    out["log"] = list(j.get("log", []))[-40:]
    out["accrun"] = bool(runner.accrun_path())
    if app.last_saved_model is not None:             # the last run's record (a replay needs its seed)
        out["run"] = runner.read_json(os.path.join(package.output_dir(app.last_saved_model, app.path), "metadata.json"))
    if j.get("state") == "idle" and app.last_saved_model is not None:
        # nothing run since the server started: offer the last run on disk (its trajectories and record)
        d = package.output_dir(app.last_saved_model, app.path)
        if os.path.exists(os.path.join(d, "metadata.json")):
            out.update(previous=True, out=d, metadata=runner.read_json(os.path.join(d, "metadata.json")))
            if with_tracks:
                out["tracks"] = runner.read_tracks(d)
    if j.get("state") in ("done", "failed", "stopped") and j.get("out"):
        # a geometry check records itself in check.json; the last run's metadata.json stays as it was
        out["metadata"] = runner.read_json(os.path.join(j["out"], "check.json" if j.get("kind") == "check" else "metadata.json"))
        out["overlaps"] = runner.read_json(os.path.join(j["out"], "overlaps.json"))
        if with_tracks:
            out["tracks"] = runner.read_tracks(j["out"])
    return out


def _scene_for(sc, have):
    """The scene without the solids the client already has (solid keys are content-addressed)."""
    have = set(have or ())
    out = dict(sc)
    out["solids"] = {k: v for k, v in sc["solids"].items() if k not in have}
    out["solid_keys"] = list(sc["solids"].keys())
    return out


def cad_report(old_model, new_model, import_id):
    """Per part of one import: added / removed / moved / changed volume."""
    def parts(m):
        return {p.id: p for p in (m.placements if m else []) if p.cad and p.cad["import"] == import_id}
    a, b = parts(old_model), parts(new_model)
    rows = []
    for pid in sorted(set(a) | set(b)):
        if pid not in a:
            rows.append({"id": pid, "change": "added"}); continue
        if pid not in b:
            rows.append({"id": pid, "change": "removed"}); continue
        pa, pb = a[pid], b[pid]
        ca, cb = pa.cad["pivot_global"], pb.cad["pivot_global"]
        d = sum((x - y) ** 2 for x, y in zip(ca, cb)) ** 0.5
        Ra, Rb = pa.cad["cad_transform"]["rotation"], pb.cad["cad_transform"]["rotation"]
        dr = max(abs(x - y) for x, y in zip(Ra, Rb))
        va, vb = pa.rep.get("brep_volume"), pb.rep.get("brep_volume")
        dv = (vb - va) / va * 100 if va and vb else 0.0
        if d > 1e-6 or dr > 1e-9 or abs(dv) > 1e-7:
            rows.append({"id": pid, "change": "changed", "moved_mm": d, "rotated": dr > 1e-9, "dvol_pct": dv})
    return rows


def project_action(app, req):
    """POST /api/projects {action, ...}: the Projects tab. Files are only written by new, duplicate and rename."""
    a, R = req.get("action"), app.registry
    path = req.get("path")
    if a == "details":
        return projects.details(path)
    if a == "open":
        app.switch(path)
        return {"ok": True, "path": app.path}
    if a in ("pin", "archive", "trash"):
        R.set_flag(path, {"pin": "pinned", "archive": "archived", "trash": "trashed"}[a], bool(req.get("value", True)))
        return {"ok": True}
    if a == "forget":
        if os.path.abspath(path) == app.path:
            raise projects.ProjectError("the open project stays in the list")
        R.forget(path)
        return {"ok": True}
    if a == "new":
        p = projects.new_project(req["folder"], req["name"])
        R.opened(p)
        return {"ok": True, "path": p}
    if a == "duplicate":
        p = projects.duplicate(path)
        R.opened(p)
        return {"ok": True, "path": p}
    if a == "rename":
        old = os.path.abspath(path)
        with app.lock:
            if old == app.path and app.job.get("state") == "running":
                raise Conflict("a Geant4 job is running for this project")
            new = projects.rename(old, req["name"])
            R.moved(old, new)
            if old == app.path:
                app.path, app.models = new, {}      # the scene carries the file name
        return {"ok": True, "path": new}
    if a == "add-folder":
        return {"ok": True, "folder": R.add_folder(req["folder"])}
    if a == "remove-folder":
        R.remove_folder(req["folder"])
        return {"ok": True}
    if a == "browse":
        exts = tuple(e.lower() for e in (req.get("exts") or [".acc"]) if isinstance(e, str) and e.startswith("."))
        return projects.browse(req.get("dir") or os.path.dirname(app.path), exts or (".acc",))
    if a == "import":           # a file on disk (not uploaded): copied into the new project; a .g4bl finds its .tess files
        q = {k: req.get(k) for k in ("folder", "name", "material", "units", "tol")}
        return import_project(app, q, None, 0, source=req.get("source"))
    raise ValueError("action: details, open, pin, archive, trash, forget, new, duplicate, rename, add-folder, remove-folder or browse")


def import_project(app, q, stream, size, source=None):
    """a STEP/STL/GDML/G4beamline file -> a new project; compiled once (warms its cache) for the accuracy report"""
    tol = float(q["tol"]) if q.get("tol") else None
    p, cad_path, conv = projects.import_project(q.get("folder", ""), q.get("name", ""), q.get("file") or "", stream, size,
                                                q.get("material"), q.get("units"), tol, source=source)
    cache = compiler.CadCache(os.path.join(os.path.dirname(p), ".accelotl", "cache"))
    with open(p, encoding="utf-8") as f:
        text = f.read()
    m = compiler.compile_text(text, p, None, cache)
    imp = m.imports[0] if m.imports else None
    if conv is None and imp and imp.get("world"):   # GDML: the world of the source application
        w = imp["world"]
        mat = w["material"] if materials.is_known(w["material"], {}) else None
        if mat or w.get("size"):
            projects.set_world(p, mat, w.get("size"))
            with open(p, encoding="utf-8") as f:
                text = f.read()
            m = compiler.compile_text(text, p, None, cache)
            imp = m.imports[0] if m.imports else None
    app.registry.opened(p)
    sc = compiler.scene(m, os.path.basename(p), p)
    keep = ("id", "file", "format", "parts", "exact", "ntri", "worst_deviation", "tol", "tol_misses", "not_watertight",
            "max_dvol_pct", "max_brep_tolerance", "size", "read_seconds")
    out = {"path": p, "cad": cad_path, "text": text, "format": projects.IMPORT_FORMATS.get(os.path.splitext(cad_path)[1].lower())}
    if conv is not None:            # G4beamline: what the conversion made, and what it could not convert
        out["conversion"] = {"parts": conv["parts"], "statements": conv["native"], "gdml": conv["gdml"] and os.path.basename(conv["gdml"]),
                             "skipped": conv["skipped"], "commented": conv["commented"], "notes": conv["notes"]}
        out["placements"] = len(m.placements)
    out.update({"import": {k: v for k, v in (next(iter(sc["imports"]), None) or {}).items() if k in keep},
                "errors": [d.message for d in m.diagnostics if d.severity == "error"][:8],
                "warnings": [d.message for d in m.diagnostics if d.severity == "warning"][:8]})
    return out


def make_handler(app):
    class H(BaseHTTPRequestHandler):
        server_version = "accelotl"

        def log_message(self, fmt, *args):
            pass

        def _send(self, code, body, ctype="application/json"):
            if isinstance(body, (dict, list)):
                body = json.dumps(body).encode()
            elif isinstance(body, str):
                body = body.encode()
            gz = len(body) > 4096 and "gzip" in self.headers.get("Accept-Encoding", "")
            if gz:
                body = gzip.compress(body, 1)
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            if gz:
                self.send_header("Content-Encoding", "gzip")
            self.end_headers()
            self.wfile.write(body)

        def _err(self, code, msg):
            self._send(code, {"error": msg})

        def do_GET(self):
            u = urlparse(self.path)
            try:
                if u.path in ("/", "/index.html"):
                    with open(os.path.join(UI_DIR, "index.html"), encoding="utf-8") as f:
                        html = f.read().replace("__ACCELOTL_TOKEN__", app.token)
                    return self._send(200, html, "text/html; charset=utf-8")
                if u.path.startswith("/ui/"):
                    p = os.path.normpath(os.path.join(UI_DIR, u.path[4:]))
                    if not p.startswith(UI_DIR + os.sep) or not os.path.isfile(p):
                        return self._err(404, "not found")
                    ctype = {".js": "text/javascript", ".css": "text/css", ".html": "text/html", ".txt": "text/plain"}.get(os.path.splitext(p)[1], "application/octet-stream")
                    with open(p, "rb") as f:
                        return self._send(200, f.read(), ctype + "; charset=utf-8")
                if u.path == "/api/state":
                    text, mtime = app.read()
                    m, sc = app.compile(text)
                    app.last_saved_model = m
                    return self._send(200, {"path": app.path, "text": text, "mtime": mtime, "scene": _scene_for(sc, []),
                                            "config": {"accrun": bool(runner.accrun_path()),
                                                       "onshape_keys": bool(__import__("accelotl.onshape", fromlist=["x"]).credentials(app.config()))},
                                            "job": job_status(app)})
                if u.path == "/api/job":
                    if parse_qs(u.query).get("tracks") == ["run"]:          # back from a replay to the run
                        return self._send(200, run_tracks(app))
                    return self._send(200, job_status(app, with_tracks=parse_qs(u.query).get("tracks") == ["1"]))
                if u.path == "/api/poll":
                    mtime = os.stat(app.path).st_mtime
                    imps = []
                    m = app.last_saved_model
                    for imp in (m.imports if m else []):
                        try:
                            st = os.stat(os.path.join(app.dir, imp["file"]))
                            changed = st.st_mtime != imp["mtime"] or st.st_size != imp["size"]
                        except OSError:
                            changed = True
                        imps.append({"id": imp["id"], "file": imp["file"], "changed": changed})
                    return self._send(200, {"mtime": mtime, "imports": imps})
                if u.path == "/api/projects":
                    return self._send(200, app.registry.listing(active=app.path))
                if u.path == "/api/materials":
                    return self._send(200, {"nist": list(materials.nist().values())})
                if u.path == "/api/download":
                    q = parse_qs(u.query)
                    name = os.path.basename(q.get("f", [""])[0])
                    proj = q.get("p", [""])[0]
                    if proj and not (proj.endswith(".acc") and app.known_project(proj)):
                        return self._err(404, "not found")
                    p = os.path.join(os.path.dirname(os.path.abspath(proj)) if proj else app.dir, "exports", name)
                    if not name or not os.path.isfile(p):
                        return self._err(404, "not found")
                    with open(p, "rb") as f:
                        data = f.read()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Disposition", f'attachment; filename="{name}"')
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                return self._err(404, "not found")
            except Exception as e:
                traceback.print_exc()
                return self._err(500, f"{type(e).__name__}: {e}")

        def do_POST(self):
            if self.headers.get("X-Accelotl-Token") != app.token:
                return self._err(403, "missing or wrong session token")
            try:
                if urlparse(self.path).path == "/api/upload":      # a dropped CAD file: raw bytes, not JSON
                    return self._send(200, upload(app, parse_qs(urlparse(self.path).query).get("name", [""])[0],
                                                  self.rfile, int(self.headers.get("Content-Length", "0"))))
                if urlparse(self.path).path == "/api/projects/import":   # a CAD file as a new project: raw bytes
                    q = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
                    return self._send(200, import_project(app, q, self.rfile, int(self.headers.get("Content-Length", "0"))))
                n = int(self.headers.get("Content-Length", "0"))
                req = json.loads(self.rfile.read(n) or b"{}")
                u = urlparse(self.path).path
                if u == "/api/projects":
                    return self._send(200, project_action(app, req))
                if u == "/api/compile":
                    m, sc = app.compile(req["text"])
                    return self._send(200, {"scene": _scene_for(sc, req.get("have"))})
                if u == "/api/save":
                    m, sc = app.compile(req["text"])
                    mtime = app.write(req["text"], req.get("base_mtime"))
                    app.last_saved_model = m
                    return self._send(200, {"mtime": mtime, "scene": _scene_for(sc, req.get("have"))})
                if u == "/api/propose":
                    m, sc = app.compile(req["text"])
                    idx = {p["id"]: p for p in sc["placements"]}
                    return self._send(200, edits.propose(req["text"], req["ops"], idx, m.params))
                if u == "/api/accept":
                    m, sc = app.compile(req["text"])
                    idx = {p["id"]: p for p in sc["placements"]}
                    new = edits.accept(req["text"], req["ops"], req.get("keep", []), idx, m.params)
                    m2, sc2 = app.compile(new)
                    mtime = app.write(new, req.get("base_mtime"))
                    app.last_saved_model = m2
                    return self._send(200, {"text": new, "mtime": mtime, "scene": _scene_for(sc2, req.get("have"))})
                if u == "/api/cad-report":
                    old = app.last_saved_model
                    text, mtime = app.read()
                    m, sc = app.compile(text)
                    rows = cad_report(old, m, req["import"])
                    imp = next((i for i in sc["imports"] if i["id"] == req["import"]), None)
                    return self._send(200, {"rows": rows, "import": imp, "scene": _scene_for(sc, req.get("have"))})
                if u == "/api/cad-accept":
                    text, mtime = app.read()
                    m, sc = app.compile(text)
                    app.last_saved_model = m
                    return self._send(200, {"ok": True})
                if u == "/api/measure":
                    from . import measure
                    text = req["text"]
                    if req.get("ops"):          # parts that pending edits add (previews in the GUI) exist only with them
                        m0, sc0 = app.compile(text)
                        text, _ = edits.apply_ops(text, req["ops"], {p["id"]: p for p in sc0["placements"]}, m0.params)
                    m, sc = app.compile(text)
                    p, shape, T = measure.shape_and_transform(m, req["part"], req["rotation"], req["position"])
                    if shape is None:
                        return self._send(200, {"exact": False})
                    with app.lock:     # OCCT objects are shared with the compiler cache
                        if req.get("what") == "dims":
                            return self._send(200, {"exact": True, "world_bounds": measure.dimensions(shape, T)})
                        if req.get("what") == "feature":          # a mate feature (plane, axis, point) at a click
                            from . import mates
                            f = measure.feature(shape, T, req["point"], float(req.get("snap_mm", 0)))
                            return self._send(200, {"exact": True, "feature": mates.feature_from_measure(f, bool(req.get("snap")))})
                        return self._send(200, dict(measure.feature(shape, T, req["point"], float(req.get("snap_mm", 0))) or {}, exact=True))
                if u == "/api/job":          # {kind: run | check | build | replay, events?, threads?, overlaps?, event? (replay)}
                    if req.get("kind") not in ("run", "check", "build", "replay"):
                        return self._err(400, "kind: run, check, build or replay")
                    if req["kind"] == "replay" and not isinstance(req.get("event"), int):
                        return self._err(400, "replay: event (an EventID) must be an integer")
                    try:
                        start_job(app, req["kind"], req)
                    except ValueError as e:
                        return self._err(400, str(e))
                    return self._send(200, job_status(app))
                if u == "/api/field":         # {text, points: [[x, y, z, t?], ...]} -> B (T), E (kV/mm) as accrun computes them
                    m, sc = app.compile(req["text"])
                    if not m.fields:
                        return self._send(200, {"values": [[0.0] * 6 for _ in req["points"]], "fields": 0})
                    if not runner.accrun_path():
                        return self._err(400, "the field probe needs the Geant4 runner: build it first")
                    d, key = package.write_probe_package(m, app.path)
                    pts = req["points"][:5000]
                    try:
                        vals = app.prober.probe(d, key, pts)
                    except RuntimeError as e:
                        return self._err(400, str(e))
                    return self._send(200, {"values": vals, "fields": len(m.fields)})
                if u == "/api/job-stop":
                    p = app.proc
                    if p and p.poll() is None:
                        app.job["stopped"] = True
                        p.terminate()
                    return self._send(200, job_status(app))
                if u == "/api/cad-preview":   # {import, file}: what a new version of a CAD file changes, part by part
                    text, _ = app.read()
                    m0, sc0 = app.compile(text)
                    op = {"op": "import_file", "target": req["import"], "value": req["file"]}
                    after, _ = edits.apply_ops(text, [op], {p["id"]: p for p in sc0["placements"]}, m0.params)
                    m1, sc1 = app.compile(after)
                    imp = next((i for i in m1.imports if i["id"] == req["import"]), None)
                    return self._send(200, {"rows": cad_report(m0, m1, req["import"]), "parts": imp["parts"] if imp else 0,
                                            "errors": [d.message for d in m1.diagnostics if d.severity == "error"][:5]})
                if u == "/api/mate":          # {moving, target: features, gap, flip} -> the rigid motion of the moving part
                    from . import mates
                    try:
                        return self._send(200, mates.solve(req["moving"], req["target"], float(req.get("gap") or 0), bool(req.get("flip"))))
                    except ValueError as e:
                        return self._err(400, str(e))
                if u == "/api/preview-part":  # {text, op} (a new part) or {text, ops, name} (a resized part) -> as the scene will show it
                    m0, sc0 = app.compile(req["text"])
                    idx = {p["id"]: p for p in sc0["placements"]}
                    after, _ = edits.apply_ops(req["text"], req.get("ops") or [req["op"]], idx, m0.params)
                    m, sc = app.compile(after)
                    name = req.get("name") or req["op"]["name"]
                    pl = next((p for p in sc["placements"] if p["id"] == name), None)
                    errs = [d.message for d in m.diagnostics if d.severity == "error" and (pl is None or d.line == pl["line"])]
                    if pl is None or errs:
                        return self._err(400, "; ".join(errs[:3]) or f"{name} could not be built")
                    return self._send(200, {"placement": pl, "solids": {pl["solid"]: sc["solids"][pl["solid"]]}})
                if u == "/api/onshape":      # {import, what: status | materials | volumes}: READ-ONLY requests to Onshape
                    from . import onshape
                    text, _ = app.read()
                    m, sc = app.compile(text)
                    try:
                        _, link = onshape.link_of(m, req["import"])
                        client = onshape.Client(link["base"], onshape.credentials(app.config()))
                        what = req.get("what")
                        if what == "status":
                            return self._send(200, onshape.status_report(m, req["import"], client))
                        if what == "materials":
                            return self._send(200, onshape.materials_report(m, req["import"], client, materials.nist()))
                        if what == "volumes":
                            return self._send(200, onshape.volume_report(m, req["import"], client))
                        return self._err(400, "what: status, materials or volumes")
                    except onshape.OnshapeError as e:
                        return self._err(400, str(e))
                if u == "/api/export":        # {format, text} (the open project) or {format, path} (any project); root: ROOT-compatible GDML
                    path = os.path.abspath(req["path"]) if req.get("path") else app.path
                    root = bool(req.get("root"))
                    if path == app.path:
                        m, sc = app.compile(req.get("text") or app.read()[0])
                        out = exports.export(m, app.dir, os.path.splitext(os.path.basename(app.path))[0], req["format"], root=root)
                    else:
                        with app.export_lock:
                            m = app.compile_other(path)
                            out = exports.export(m, os.path.dirname(path), os.path.splitext(os.path.basename(path))[0], req["format"], root=root)
                    return self._send(200, dict(out, project=path))
                return self._err(404, "not found")
            except Conflict as e:
                return self._err(409, str(e))
            except (edits.EditError, ValueError) as e:
                return self._err(400, str(e))
            except Exception as e:
                traceback.print_exc()
                return self._err(500, f"{type(e).__name__}: {e}")
    return H


def _wsl():
    if os.environ.get("WSL_DISTRO_NAME"):
        return True
    try:
        with open("/proc/version") as f:
            return "microsoft" in f.read().lower()
    except OSError:
        return False


def open_browser(url):
    """Open the GUI in the user's OWN default browser, never in one that merely happens to be installed (Python's
    webbrowser picks e.g. Firefox ESR inside WSL or a container, often without working WebGL). Tried in order:
    VS Code's browser helper ($BROWSER in VS Code terminals, also in dev containers: the host's browser), Windows'
    default browser from WSL, macOS `open`, a $BROWSER the user set, `xdg-open` on a Linux desktop (not in a
    container). -> a description of what opened it, or None (the address is printed instead)"""
    import shutil as sh
    from .projects import in_container
    env = os.environ
    b = env.get("BROWSER", "")

    def run(args, cwd=None):
        try:
            subprocess.Popen(args, cwd=cwd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                             start_new_session=True)
            return True
        except OSError:
            return False
    if b and "/helpers/browser" in b and run([b, url]):
        return "your default browser (through VS Code)"
    if _wsl():
        if sh.which("wslview") and run(["wslview", url]):
            return "your Windows default browser"
        cmd = sh.which("cmd.exe") or ("/mnt/c/Windows/System32/cmd.exe" if os.path.exists("/mnt/c/Windows/System32/cmd.exe") else None)
        if cmd and run([cmd, "/c", "start", "", url], cwd="/mnt/c" if os.path.isdir("/mnt/c") else None):
            return "your Windows default browser"
        return None                              # never a Linux browser inside WSL
    if sys.platform == "darwin" and run(["open", url]):
        return "your default browser"
    if b and not in_container():
        if run(b.split(os.pathsep)[0].split() + [url]):
            return f"$BROWSER ({b})"
    if in_container():
        return None                              # a browser inside the container is not the user's
    if (env.get("DISPLAY") or env.get("WAYLAND_DISPLAY")) and sh.which("xdg-open") and run(["xdg-open", url]):
        return "your default browser"
    return None


def serve(acc_path, host="127.0.0.1", port=8765, params=None, open_browser_=True):
    app = App(acc_path, params)
    print(f"accelotl: compiling {app.path} (the first STEP import can take a minute; it is cached afterwards)", flush=True)
    t = time.time()
    m, sc = app.compile(app.read()[0])
    app.last_saved_model = m
    errs = sum(1 for d in sc["diagnostics"] if d["severity"] == "error")
    print(f"accelotl: {len(sc['placements'])} placements, {errs} errors, {time.time() - t:.1f}s", flush=True)
    httpd = ThreadingHTTPServer((host, port), make_handler(app))
    url = f"http://{host if host != '0.0.0.0' else '127.0.0.1'}:{port}/"
    how = open_browser(url) if open_browser_ else None
    print(f"accelotl: the GUI is at {url}" + (f"  (opened in {how})" if how else
          "  <- open this address in your browser (Chrome, Edge or Firefox; the 3D view needs WebGL)"), flush=True)
    print("accelotl: Ctrl+C stops the server", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\naccelotl: stopped")
