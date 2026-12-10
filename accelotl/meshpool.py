"""Meshing several CAD parts at once, in worker processes forked from the compile.

Forked rather than started afresh, so that every worker has the very shapes the compile read: a B-rep saved to a
file and read back is not bit-identical (OCCT re-normalises axis directions, which changes some meshes). Each
worker takes the next job nobody has claimed (an exclusive claim file per job), meshes the part with the compile's
own functions (cad.mesh_result / display_result) and saves the result into the mesh cache (cad.save_result), where
the compile then finds it. OCCT's own threads are off in the workers: a forked process has none of the parent's
pool threads, and the meshes are the same either way.

Only a speed-up: Linux only (fork); and whatever a worker does not deliver (it failed, was stopped because it
seemed stuck or memory ran low) the compile meshes itself, one part after another, as without workers."""
import gc
import os
import shutil
import signal
import sys
import tempfile
import time
import warnings

STALL_S = 120          # a worker that used no CPU for this long is taken as stuck and stopped
LOW_MEMORY_GB = 0.3    # below this much available memory the largest worker is stopped
CGROUP_CPU_MAX = "/sys/fs/cgroup/cpu.max"
WORKER_GB = 1.0        # memory assumed per worker when choosing how many to start (measured: 0.5-0.7 GB each, more for big parts)


def available():
    return sys.platform.startswith("linux") and hasattr(os, "fork")


def _meminfo_gb():
    try:
        with open("/proc/meminfo") as f:
            for ln in f:
                if ln.startswith("MemAvailable:"):
                    return int(ln.split()[1]) / 1e6
    except (OSError, ValueError):
        pass
    return None


def max_workers():
    """at most half of the machine's processor cores (64 cores: 32), fewer only when fewer cores are available to
    this process (CPU affinity, e.g. a cluster job's allocation, or a container's CPU quota)"""
    total = os.cpu_count() or 1
    try:
        usable = len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        usable = total
    try:
        with open(CGROUP_CPU_MAX) as f:                         # a container's quota (cgroup v2): "max 100000" or "200000 100000"
            quota, period = f.read().split()[:2]
        if quota != "max":
            usable = min(usable, max(1, -(-int(quota) // int(period))))
    except (OSError, ValueError):
        pass
    return max(1, min(total // 2, usable))


def workers_for(njobs):
    """how many workers for njobs parts: max_workers(), and no more than the free memory allows (WORKER_GB each, so a
    machine short of memory is not driven into killing processes); ACCELOTL_MESH_WORKERS=N asks for N (1 = none),
    within the same limits"""
    n = max_workers()
    env = os.environ.get("ACCELOTL_MESH_WORKERS", "").strip()
    if env:
        try:
            n = min(n, int(env))
        except ValueError:
            n = 1
    mem = _meminfo_gb()
    if mem is not None:
        n = min(n, int((mem - 0.5) / WORKER_GB))
    return max(1, min(n, njobs))


def run(jobs, cache_dir):
    """jobs: [(cache key, shape, tol, angtol, display only)], the largest first. -> the number of workers used
    (0: none; the compile meshes everything itself)"""
    n = workers_for(len(jobs))
    if n < 2 or not available():
        return 0
    claims = tempfile.mkdtemp(prefix="accelotl-mesh-")
    pids = []
    sys.stdout.flush()
    sys.stderr.flush()
    gc.collect()
    gc.freeze()                    # the workers' garbage collector leaves the shared objects alone (copy-on-write)
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", DeprecationWarning)      # "fork() in a multi-threaded process"
            for _ in range(n):
                pid = os.fork()
                if pid == 0:
                    _work(jobs, cache_dir, claims)                   # never returns
                pids.append(pid)
    finally:
        gc.unfreeze()
    try:
        _wait(pids)
    finally:
        shutil.rmtree(claims, ignore_errors=True)
    return n


def _work(jobs, cache_dir, claims):
    code = 1
    try:
        from . import cad
        cad.OCCT_THREADS = False
        for i, (key, shape, tol, angtol, display) in enumerate(jobs):
            try:
                fd = os.open(os.path.join(claims, str(i)), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
            except FileExistsError:
                continue                                    # another worker has it
            os.close(fd)
            try:
                result = (cad.display_result if display else cad.mesh_result)(shape, tol, angtol)
                cad.save_result(cache_dir, key, *result)
            except Exception as e:                          # the compile meshes this one itself
                print(f"accelotl mesh worker: {key}: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
        code = 0
    finally:
        os._exit(code)                                      # no cleanup of the parent's state in a fork


def _proc(pid, name):
    try:
        if name == "cpu":
            with open(f"/proc/{pid}/stat") as f:
                fields = f.read().rsplit(")", 1)[1].split()
            return int(fields[11]) + int(fields[12])           # utime + stime (clock ticks)
        with open(f"/proc/{pid}/status") as f:
            for ln in f:
                if ln.startswith("VmRSS:"):
                    return int(ln.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return None


def _wait(pids):
    alive = set(pids)
    seen = {p: (_proc(p, "cpu"), time.time()) for p in pids}
    while alive:
        for p in list(alive):
            done, _ = os.waitpid(p, os.WNOHANG)
            if done:
                alive.discard(p)
        if not alive:
            break
        now = time.time()
        for p in list(alive):
            c = _proc(p, "cpu")
            if c is None or c != seen[p][0]:
                seen[p] = (c, now)
            elif now - seen[p][1] > STALL_S:
                _stop(p)
        mem = _meminfo_gb()
        if mem is not None and mem < LOW_MEMORY_GB:
            _stop(max(alive, key=lambda p: _proc(p, "rss") or 0))
        time.sleep(0.2)


def _stop(pid):
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass
