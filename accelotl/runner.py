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


def geant4_config():
    for c in (os.environ.get("ACCELOTL_GEANT4_CONFIG"), shutil.which("geant4-config")):
        if c and os.path.exists(c):
            return c
    return None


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
    p = os.environ.get("ACCELOTL_ACCRUN") or os.path.join(RUNNER_BUILD, "accrun")
    return p if os.path.exists(p) else None


def build(jobs=None, log=print):
    """Configure and build runner/ with CMake (the venv's cmake if there is one)."""
    import sys
    venv_cmake = os.path.join(os.path.dirname(sys.executable), "cmake")
    cmake = venv_cmake if os.path.exists(venv_cmake) else shutil.which("cmake")
    if not cmake:
        raise RuntimeError("cmake not found (pip install cmake)")
    args = [cmake, "-S", RUNNER_SRC, "-B", RUNNER_BUILD]
    cfg = geant4_config()
    if cfg:
        args.append(f"-DGeant4_DIR={os.path.dirname(os.path.dirname(os.path.realpath(cfg)))}/lib/cmake/Geant4")
    for cmd in (args, [cmake, "--build", RUNNER_BUILD, "-j", str(jobs or os.cpu_count() or 4)]):
        p = subprocess.run(cmd, capture_output=True, text=True)
        for line in (p.stdout + p.stderr).splitlines():
            if re.search(r"warning|error|accrun:|Built target", line, re.I):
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
