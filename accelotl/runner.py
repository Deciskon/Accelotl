"""Building and driving `accrun` (runner/), the Geant4 program behind Accelotl."""
import array
import base64
import glob
import json
import os
import re
import shutil
import subprocess

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RUNNER_SRC = os.path.join(ROOT, "runner")
RUNNER_BUILD = os.path.join(RUNNER_SRC, "build")


# where Geant4 installations usually are (geant4-config is in their bin/); searched when it is not on PATH
GEANT4_GLOBS = ["/opt/*/bin", "/opt/*/*/bin", "/opt/*/*/*/bin", "/usr/local/bin", "/usr/local/*/bin", "/usr/local/*/*/bin",
                "/usr/bin", "~/*/bin", "~/*/*/bin", "~/*/*/*/bin", "~/*/*/*/*/bin", "/cvmfs/geant4.cern.ch/geant4/*/*/bin"]


def _g4_version(cfg):
    try:
        out = subprocess.run([cfg, "--version"], capture_output=True, text=True, timeout=10).stdout.strip()
        return tuple(int(x) for x in re.findall(r"\d+", out)[:3]) or (0,)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def find_geant4():
    """every Geant4 installation found (geant4-config files), newest first: $ACCELOTL_GEANT4_CONFIG, then PATH,
    $G4INSTALL / $Geant4_DIR, then the usual places (/opt, /usr/local, the home folder up to four levels)"""
    cands = [os.environ.get("ACCELOTL_GEANT4_CONFIG"), shutil.which("geant4-config")]
    if os.environ.get("G4INSTALL"):
        cands.append(os.path.join(os.environ["G4INSTALL"], "bin", "geant4-config"))
    if os.environ.get("Geant4_DIR"):                      # <prefix>/lib/cmake/Geant4
        cands.append(os.path.join(os.environ["Geant4_DIR"], "..", "..", "..", "bin", "geant4-config"))
    for g in GEANT4_GLOBS:
        cands += sorted(glob.glob(os.path.join(os.path.expanduser(g), "geant4-config")))
    seen, out = set(), []
    for c in cands:
        if not c or not os.path.isfile(c) or not os.access(c, os.X_OK):
            continue
        r = os.path.realpath(c)
        if r in seen:
            continue
        seen.add(r)
        v = _g4_version(c)
        if v is not None:
            out.append((v, os.path.abspath(c)))
    first = [x for x in out if x[1] == os.path.abspath(os.environ.get("ACCELOTL_GEANT4_CONFIG") or "-")]
    rest = sorted((x for x in out if x not in first), key=lambda x: x[0], reverse=True)
    return first + rest


def _cache_file():
    from .projects import home
    return os.path.join(home(), "geant4-config")


def geant4_config(search=True):
    """the geant4-config to use: $ACCELOTL_GEANT4_CONFIG (if it exists on this machine), PATH, the one found before
    (cached in Accelotl's home folder), else the newest one found by searching (cached)"""
    for c in (os.environ.get("ACCELOTL_GEANT4_CONFIG"), shutil.which("geant4-config")):
        if c and os.path.exists(c):
            return c
    try:
        with open(_cache_file()) as f:
            c = f.read().strip()
        if c and os.path.exists(c):
            return c
    except OSError:
        pass
    if not search:
        return None
    found = find_geant4()
    if not found:
        return None
    try:
        os.makedirs(os.path.dirname(_cache_file()), exist_ok=True)
        with open(_cache_file(), "w") as f:
            f.write(found[0][1] + "\n")
    except OSError:
        pass
    return found[0][1]


def geant4_prefix(cfg=None):
    cfg = cfg or geant4_config()
    return os.path.dirname(os.path.dirname(os.path.realpath(cfg))) if cfg else None


def build_dir(cfg=None):
    """runner/build/<Geant4 installation>: one build per Geant4, so a folder shared by two machines (a container and
    its host) keeps a working runner for each"""
    prefix = geant4_prefix(cfg)
    if prefix is None:
        return RUNNER_BUILD
    return os.path.join(RUNNER_BUILD, re.sub(r"[^A-Za-z0-9]+", "_", prefix).strip("_") or "geant4")


def geant4_env():
    """The environment accrun needs: Geant4's data sets (as geant4.sh would set them) and libraries."""
    env = dict(os.environ)
    cfg = geant4_config()
    if not cfg:
        return env
    prefix = os.path.dirname(os.path.dirname(os.path.realpath(cfg)))
    out = subprocess.run([cfg, "--datasets"], capture_output=True, text=True).stdout
    for line in out.splitlines():
        w = line.split()
        if len(w) == 3 and w[1] not in env:
            env[w[1]] = w[2]
    lib = os.path.join(prefix, "lib")
    env["LD_LIBRARY_PATH"] = lib + (":" + env["LD_LIBRARY_PATH"] if env.get("LD_LIBRARY_PATH") else "")
    return env


def accrun_path():
    """$ACCELOTL_ACCRUN, else the runner built for this machine's Geant4 (runner/build/<installation>/accrun), else one
    built before builds were kept per installation (runner/build/accrun)"""
    if os.environ.get("ACCELOTL_ACCRUN"):
        p = os.environ["ACCELOTL_ACCRUN"]
        return p if os.path.exists(p) else None
    for p in (os.path.join(build_dir(), "accrun"), os.path.join(RUNNER_BUILD, "accrun")):
        if os.path.exists(p):
            return p
    return None


def build(jobs=None, log=print):
    """Configure and build runner/ with CMake (the venv's cmake if there is one)."""
    import sys
    venv_cmake = os.path.join(os.path.dirname(sys.executable), "cmake")
    cmake = venv_cmake if os.path.exists(venv_cmake) else shutil.which("cmake")
    if not cmake:
        raise RuntimeError("cmake not found (pip install cmake)")
    cfg = geant4_config()
    if not cfg:
        raise RuntimeError("Geant4 not found: no geant4-config on PATH, in $G4INSTALL or in the usual places (/opt, /usr/local, "
                           "your home folder). Install Geant4 11.x, or set ACCELOTL_GEANT4_CONFIG=/path/to/bin/geant4-config in acc.local")
    bdir = build_dir(cfg)
    cache = os.path.join(bdir, "CMakeCache.txt")
    if os.path.exists(cache):                     # made for this source folder? (a folder shared with another machine)
        with open(cache, errors="replace") as f:
            home = next((l.split("=", 1)[1].strip() for l in f if l.startswith("CMAKE_HOME_DIRECTORY")), RUNNER_SRC)
        if os.path.realpath(home) != os.path.realpath(RUNNER_SRC):
            shutil.rmtree(bdir, ignore_errors=True)
    args = [cmake, "-S", RUNNER_SRC, "-B", bdir, f"-DGeant4_DIR={geant4_prefix(cfg)}/lib/cmake/Geant4"]
    for cmd in (args, [cmake, "--build", bdir, "-j", str(jobs or os.cpu_count() or 4)]):
        p = subprocess.run(cmd, capture_output=True, text=True)
        block = False                              # a CMake message: its indented lines belong to it
        for line in (p.stdout + p.stderr).splitlines():
            if block and line.startswith("  ") and line.strip():
                log(line)
                continue
            block = bool(re.match(r"CMake (Warning|Error)", line))
            if block or re.search(r"warning|error|accrun:|Built target", line, re.I):
                log(line)
        if p.returncode:
            raise RuntimeError(f"{' '.join(cmd[:2])} failed")
    return accrun_path()


def command(pkg_dir, events=None, threads=None, overlaps=0, overlap_tol=None, dump=None, gdml=None, no_run=False, seed=None,
            output=None, tracks=None, event_offset=None, event=None):
    exe = accrun_path()
    if not exe:
        raise RuntimeError("accrun is not built yet: run `./acc build` (or the Build button in the GUI)")
    cmd = [exe, pkg_dir]
    if events is not None:
        cmd += ["--events", str(int(events))]
    if threads is not None:
        cmd += ["--threads", str(int(threads))]
    if seed is not None:
        cmd += ["--seed", str(int(seed))]
    if output:
        cmd += ["--output", output]
    if tracks is not None:
        cmd += ["--tracks", str(int(tracks))]
    if event_offset:
        cmd += ["--event-offset", str(int(event_offset))]
    if event is not None:
        cmd += ["--event", str(int(event))]
    if overlaps:
        cmd += ["--overlaps", str(int(overlaps))]
    if overlap_tol is not None:
        cmd += ["--overlap-tol", repr(float(overlap_tol))]
    if dump:
        cmd += ["--dump", dump]
    if gdml:
        cmd += ["--gdml", gdml]
    if no_run:
        cmd.append("--no-run")
    return cmd


def replay_source(run_dir, event):
    """-> (seed, replay_dir, warning) for re-simulating EventID `event` of the run in run_dir (its metadata.json).
    The replay goes to run_dir/replay_<event>, never over the run."""
    md = read_json(os.path.join(run_dir, "metadata.json"))
    if not md or md.get("seed") is None:
        raise ValueError(f"no run in {run_dir} (metadata.json with its seed): give --seed")
    if "seeding" not in md:
        raise ValueError(f"the run in {run_dir} was made before per-event seeds: its events cannot be replayed")
    return int(md["seed"]), os.path.join(run_dir, f"replay_{int(event)}"), md


PROGRESS = re.compile(r"--> Event (\d+) starts")


def run(cmd, on_line=None, on_progress=None, popen_hook=None):
    """Run accrun, streaming its output; -> return code."""
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=geant4_env(), bufsize=1)
    if popen_hook:
        popen_hook(p)
    done = 0
    for line in p.stdout:
        line = line.rstrip("\n")
        m = PROGRESS.search(line)
        if m:
            done = max(done, int(m.group(1)))
            if on_progress:
                on_progress(done)
            continue
        if on_line:
            on_line(line)
    p.stdout.close()
    return p.wait()


def read_json(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def read_tracks(out_dir, max_tracks=500):
    """Trajectories written by accrun (tracks/thread_*.txt) -> GUI tracks (float32 xyz, base64)."""
    tracks = []
    for f in sorted(glob.glob(os.path.join(out_dir, "tracks", "thread_*.txt"))):
        with open(f) as fh:
            head = fh.readline()
            while head:
                w = head.split()
                n = int(w[5])
                pts = array.array("f")
                for _ in range(n):
                    pts.extend(float(x) for x in fh.readline().split())
                tracks.append({"event": int(w[1]), "input_event": int(w[2]), "track": int(w[3]), "pdg": int(w[4]), "n": n,
                               "charge": float(w[6]) if len(w) > 6 else None,      # e; older files have none
                               "name": w[7] if len(w) > 7 else None,               # the Geant4 particle name
                               "xyz": base64.b64encode(pts.tobytes()).decode()})
                head = fh.readline()
    tracks.sort(key=lambda t: (t["event"], t["track"]))
    return tracks[:max_tracks]
