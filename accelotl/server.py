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
import shlex
import subprocess
import threading
import time
import traceback
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

from . import compiler, edits, exports, materials, package, runner

UI_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "ui")


class App:
    def __init__(self, acc_path, params=None):
        self.path = os.path.abspath(acc_path)
        self.dir = os.path.dirname(self.path)
        self.params = dict(params or {})
        self.cache = compiler.CadCache(os.path.join(self.dir, ".accelotl", "cache"))
        self.lock = threading.RLock()
        self.token = secrets.token_hex(16)
        self.models = {}           # text hash -> (model, scene) (small LRU)
        self.last_saved_model = None
        self.job = {"state": "idle"}   # the one Geant4 job (run / check / build) at a time
        from .fields import Prober
        self.prober = Prober()
        self.proc = None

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
        if os.environ.get("ACCELOTL_CAD_COMMAND"):
            cfg["cad_command"] = os.environ["ACCELOTL_CAD_COMMAND"]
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
        if kind != "build":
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


def job_status(app, with_tracks=False):
    j = app.job
    out = {k: v for k, v in j.items() if k not in ("log", "cmd")}
    out["log"] = list(j.get("log", []))[-40:]
    out["accrun"] = bool(runner.accrun_path())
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
                                            "config": {"cad_command": app.config().get("cad_command"), "accrun": bool(runner.accrun_path())},
                                            "job": job_status(app)})
                if u.path == "/api/job":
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
                if u.path == "/api/materials":
                    return self._send(200, {"nist": list(materials.nist().values())})
                if u.path == "/api/download":
                    name = os.path.basename(parse_qs(u.query).get("f", [""])[0])
                    p = os.path.join(app.dir, "exports", name)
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
                n = int(self.headers.get("Content-Length", "0"))
                req = json.loads(self.rfile.read(n) or b"{}")
                u = urlparse(self.path).path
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
                    m, sc = app.compile(req["text"])
                    p, shape, T = measure.shape_and_transform(m, req["part"], req["rotation"], req["position"])
                    if shape is None:
                        return self._send(200, {"exact": False})
                    with app.lock:     # OCCT objects are shared with the compiler cache
                        if req.get("what") == "dims":
                            return self._send(200, {"exact": True, "world_bounds": measure.dimensions(shape, T)})
                        return self._send(200, dict(measure.feature(shape, T, req["point"], float(req.get("snap_mm", 0))) or {}, exact=True))
                if u == "/api/job":          # {kind: run | check | build, events?, threads?, overlaps?}
                    if req.get("kind") not in ("run", "check", "build"):
                        return self._err(400, "kind: run, check or build")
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
                if u == "/api/export":
                    text = req.get("text") or app.read()[0]
                    m, sc = app.compile(text)
                    out = exports.export(m, app.dir, os.path.splitext(os.path.basename(app.path))[0], req["format"])
                    return self._send(200, out)
                if u == "/api/open-cad":
                    cmd = app.config().get("cad_command")
                    if not cmd:
                        return self._err(400, "no CAD tool configured: set ACCELOTL_CAD_COMMAND (e.g. 'freecad {file}') "
                                              "or cad_command in ~/.config/accelotl/config.json")
                    m = app.last_saved_model
                    imp = next((i for i in (m.imports if m else []) if i["id"] == req["import"]), None)
                    if imp is None:
                        return self._err(404, "import not found")
                    args = [a.replace("{file}", imp["abs"]) for a in shlex.split(cmd)]
                    subprocess.Popen(args, cwd=app.dir, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
                    return self._send(200, {"ok": True, "command": " ".join(shlex.quote(a) for a in args)})
                return self._err(404, "not found")
            except Conflict as e:
                return self._err(409, str(e))
            except edits.EditError as e:
                return self._err(400, str(e))
            except Exception as e:
                traceback.print_exc()
                return self._err(500, f"{type(e).__name__}: {e}")
    return H


def serve(acc_path, host="127.0.0.1", port=8765, params=None, open_browser=True):
    app = App(acc_path, params)
    print(f"accelotl: compiling {app.path} (the first STEP import can take a minute; it is cached afterwards)")
    t = time.time()
    m, sc = app.compile(app.read()[0])
    app.last_saved_model = m
    errs = sum(1 for d in sc["diagnostics"] if d["severity"] == "error")
    print(f"accelotl: {len(sc['placements'])} placements, {errs} errors, {time.time() - t:.1f}s")
    httpd = ThreadingHTTPServer((host, port), make_handler(app))
    url = f"http://{host if host != '0.0.0.0' else '127.0.0.1'}:{port}/"
    print(f"accelotl: open {url}  (as an app window on Windows: msedge --app={url}; Ctrl+C stops the server)")
    if open_browser:
        try:
            import webbrowser
            webbrowser.open(url)
        except Exception:
            pass
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\naccelotl: stopped")
