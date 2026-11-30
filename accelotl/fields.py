"""Field maps on the Python side: header reading (for checking, the GUI outline and the package)
and the field probe, which asks the runner (`accrun --probe`) so that probed values are exactly
what Geant4 uses. The data lines are read and checked by the runner itself (runner/src/Fields.cc)."""
import os
import re
import subprocess
import threading

from .geom import I3, Transform, rotation_matrix

_UNIT = {"mm": 1.0, "cm": 10.0, "m": 1000.0, "um": 1e-3}


class FieldMapError(ValueError):
    pass


def _brackets(line, key):
    i = line.find(key)
    if i < 0:
        return None
    a, b = line.find("[", i), line.find("]", i)
    if a < 0 or b < 0:
        raise FieldMapError(f"expected [...] after '{key}'")
    vals = []
    for num, unit in re.findall(r"([-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)\s*([a-zA-Z]*)", line[a + 1:b]):
        if unit and unit not in _UNIT:
            raise FieldMapError(f"unknown length unit '{unit}' in the grid line")
        vals.append(float(num) * _UNIT.get(unit or "mm"))
    return vals


def read_header(path):
    """-> dict(electric, radial, lo, hi, step (mm, map frame), transform (map frame -> parent), files)."""
    files = [path]
    if os.path.isdir(path):
        files = sorted(os.path.join(path, f) for f in os.listdir(path) if not f.startswith(".") and os.path.isfile(os.path.join(path, f)))
        if not files:
            raise FieldMapError("empty field-map folder")
    heads = []
    for f in files:
        with open(f, errors="replace") as fh:
            l1, l2 = fh.readline(), fh.readline()
        if "Grid Output Min:" not in l1:
            raise FieldMapError(f"{os.path.basename(f)}: not a grid field map (no 'Grid Output Min:')")
        lo, hi = _brackets(l1, "Min:"), _brackets(l1, "Max:")
        step = _brackets(l1, "Grid Size:") or _brackets(l1, "Step:")
        if step is None:
            raise FieldMapError(f"{os.path.basename(f)}: no 'Grid Size:' or 'Step:'")
        electric = "E_Vector" in l2
        if not electric and "B_Vector" not in l2:
            raise FieldMapError(f"{os.path.basename(f)}: neither B_Vector nor E_Vector in line 2")
        radial = bool(re.search(r"Radial:\s*[Tt]rue", l2))
        dim = 2 if radial else 3
        if not (len(lo) == len(hi) == len(step) == dim):
            raise FieldMapError(f"{os.path.basename(f)}: the grid line needs {dim} values per bracket" + ("" if radial else " (2D needs 'Radial: True')"))
        T = Transform()
        m = re.search(r"Rotation:\s*x\s+(\S+)\s+y\s+(\S+)\s+z\s+(\S+)\s*(deg|rad)?", l2)
        R = I3
        if m:
            f_ = 1.0 if (m.group(4) or "deg") == "deg" else 180 / 3.141592653589793
            R = rotation_matrix([("X", float(m.group(1)) * f_), ("Y", float(m.group(2)) * f_), ("Z", float(m.group(3)) * f_)])
        t = re.search(r"Translation:\s*x\s+(\S+)\s+y\s+(\S+)\s+z\s+(\S+)\s*(mm|cm|m)?", l2)
        tr = [float(t.group(i)) * _UNIT[t.group(4) or "mm"] for i in (1, 2, 3)] if t else [0.0, 0.0, 0.0]
        heads.append({"electric": electric, "radial": radial, "lo": lo, "hi": hi, "step": step, "transform": Transform(R, tr)})
    h0 = heads[0]
    if any(h["electric"] != h0["electric"] or h["radial"] != h0["radial"] for h in heads):
        raise FieldMapError("the files of a folder map must all be B or all E, and all radial or all 3D")
    if h0["radial"]:
        r = max(h["hi"][0] for h in heads)
        lo = [-r, -r, min(h["lo"][1] for h in heads)]
        hi = [r, r, max(h["hi"][1] for h in heads)]
    else:
        lo = [min(h["lo"][i] for h in heads) for i in range(3)]
        hi = [max(h["hi"][i] for h in heads) for i in range(3)]
    return {"electric": h0["electric"], "radial": h0["radial"], "lo": lo, "hi": hi, "step": h0["step"],
            "transform": h0["transform"], "files": len(files)}


class Prober:
    """A running `accrun PKG --probe` (maps loaded once), restarted when the package changes."""

    def __init__(self):
        self.proc, self.key, self.lock = None, None, threading.Lock()

    def probe(self, pkg_dir, key, points):
        from . import runner
        with self.lock:
            if self.proc is None or self.proc.poll() is not None or key != self.key:
                self.close()
                cmd = [runner.accrun_path() or "accrun", pkg_dir, "--probe"]
                self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                             text=True, env=runner.geant4_env(), bufsize=1)
                self.key = key
                log = []
                while True:
                    line = self.proc.stdout.readline()
                    if not line:
                        raise RuntimeError("the field probe stopped: " + " ".join(log[-3:]))
                    if line.startswith("accrun: probe ready"):
                        break
                    log.append(line.strip())
            out = []
            for p in points:
                t = p[3] if len(p) > 3 else 0.0
                self.proc.stdin.write(f"{p[0]!r} {p[1]!r} {p[2]!r} {t!r}\n")
            self.proc.stdin.flush()
            for _ in points:
                line = self.proc.stdout.readline()
                if not line:
                    raise RuntimeError("the field probe stopped")
                out.append([float(x) for x in line.split()])
            return out

    def close(self):
        if self.proc:
            if self.proc.poll() is None:
                try:
                    self.proc.stdin.write("quit\n"); self.proc.stdin.flush()
                    self.proc.wait(timeout=2)
                except Exception:
                    self.proc.kill()
            for s in (self.proc.stdin, self.proc.stdout):
                try:
                    s.close()
                except Exception:
                    pass
        self.proc = None
