"""Accelotl: a CAD-aware jacket around Geant4.

One `.acc` file describes an experiment (geometry, CAD imports, materials, beam,
detectors). `accelotl.compiler` turns it into the scene the GUI draws and, through
`accelotl.package`, into the geometry package the Geant4 runner (runner/) simulates,
so the viewer and the simulation always use the same geometry.
"""
__version__ = "0.1.0"


def _load_local_settings():
    """KEY=VALUE lines of ./acc.local (machine-specific, untracked; see README), as defaults
    for os.environ, so `./acc` and plain `python -m accelotl` / the tests behave the same."""
    import os
    import shlex
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "acc.local")
    try:
        with open(path) as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, value = line.partition("=")
                key = key.strip().removeprefix("export ").strip()
                if key.isidentifier():
                    os.environ.setdefault(key, " ".join(shlex.split(value, comments=True)))
    except OSError:
        pass


_load_local_settings()
