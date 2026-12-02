"""Multi-Beam Mode: several beams switched on at once, each with percent= (its share of the events).

Event by event, a source is drawn with probability percent/100 (the run seed decides, so a run is reproducible,
independent of the number of threads, and jobs with consecutive --event-offset make up one run); the source's next
particle (a beam-file line, in file order, or the particle gun) becomes that event. The events are written as one
BLTrackFile in global coordinates (each source's position/rotation/scale/polarization applied, lengths in mm,
EventIDs 1, 2, 3, ...), which the runner reads like any beam file; beam_mixture.csv next to the results maps every
EventID back to its source (file and original EventID). This is the default mode of Geant4's General Particle Source.
"""
import math
import random

from .geom import mvec

PDG = {"mu+": -13, "mu-": 13, "e-": 11, "e+": -11, "pi+": 211, "pi-": -211, "kaon+": 321, "kaon-": -321, "proton": 2212,
       "anti_proton": -2212, "neutron": 2112, "gamma": 22, "deuteron": 1000010020, "alpha": 1000020040}
MASS = {"mu+": 105.6583755, "mu-": 105.6583755, "e-": 0.51099895, "e+": 0.51099895, "pi+": 139.57039, "pi-": 139.57039,
        "kaon+": 493.677, "kaon-": 493.677, "proton": 938.27208816, "anti_proton": 938.27208816, "neutron": 939.56542052,
        "gamma": 0.0, "deuteron": 1875.61294257, "alpha": 3727.3794066}


class MixError(ValueError):
    pass


def _file_rows(b):
    """the particles of a beam file, as the runner would read them, in global coordinates:
    (x, y, z, px, py, pz, t, pdg, eventid, track, parent, weight, sx, sy, sz or None)"""
    P = b["placement"]
    scale = b.get("scale", 1.0)
    pol = b.get("polarization")
    unit = 1.0
    first, last = b.get("first"), b.get("last")
    with open(b["path"], errors="replace") as f:
        for n, line in enumerate(f, 1):
            if n <= 3 and line.startswith("#"):          # a unit line: "#cm cm cm MeV/c ..."
                w = line[1:].split()
                if w and w[0] in ("cm", "m"):
                    unit = 10.0 if w[0] == "cm" else 1000.0
                continue
            try:
                v = [float(x) for x in line.split()]
            except ValueError:
                continue
            if len(v) not in (12, 15):
                continue
            ev = int(v[8])
            if (first is not None and ev < first) or (last is not None and ev > last):
                continue
            x = P.apply((v[0] * unit, v[1] * unit, v[2] * unit))
            p = mvec(P.R, (v[3] * scale, v[4] * scale, v[5] * scale))
            s = mvec(P.R, v[12:15]) if len(v) == 15 else (mvec(P.R, pol) if pol else None)
            yield (*x, *p, v[6], int(v[7]), ev, int(v[9]), int(v[10]), v[11], s)


def _gun_rows(b):
    name = b["particle"]
    if name not in PDG:
        raise MixError(f"beam particle={name}: not available in Multi-Beam Mode (one of {', '.join(PDG)})")
    p = b.get("momentum")
    if p is None:
        T, m = b["energy"], MASS[name]
        p = math.sqrt(T * T + 2 * T * m)
    d = b["direction"]
    s = b.get("polarization")
    k = 0
    while True:
        k += 1
        yield (*b["position"], d[0] * p, d[1] * p, d[2] * p, 0.0, PDG[name], k, 1, 0, 1.0, tuple(s) if s else None)


def write(beams, events, seed, path, map_path):
    """events (draws) of the mixture of `beams` (each with "percent") into `path` (BLTrackFile) and `map_path` (CSV).
    -> {"events": written, "counts": per source, "exhausted": index of a source that ran out, or None}"""
    shares = [b.get("percent") for b in beams]
    if any(s is None or s <= 0 for s in shares):
        raise MixError("Multi-Beam Mode: every beam switched on needs percent= > 0")
    total = sum(shares)
    cum, acc = [], 0.0
    for s in shares:
        acc += s / total
        cum.append(acc)
    cum[-1] = 1.0
    rng = random.Random(f"accelotl-beam-mixture-{int(seed)}")
    sources = [_file_rows(b) if b["type"] == "file" else _gun_rows(b) for b in beams]
    spin = any((b["type"] == "file" and _has_spin(b)) or b.get("polarization") for b in beams)
    counts, exhausted, n = [0] * len(beams), None, 0
    labels = [b.get("file") or f"gun {b.get('particle')}" for b in beams]
    with open(path, "w") as out, open(map_path, "w") as mp:
        out.write("#BLTrackFile Accelotl beam mixture (Multi-Beam Mode): global coordinates, mm, MeV/c, ns\n"
                  "#x y z Px Py Pz t PDGid EventID TrackID ParentID Weight" + (" Sx Sy Sz" if spin else "") + "\n")
        mp.write("# Multi-Beam Mode: the source of every event (Source = the beam line's position among the beams switched on)\n")
        for i, (b, s) in enumerate(zip(beams, shares)):
            mp.write(f"# source {i + 1}: {labels[i]} ({100 * s / total:.6g} %)\n")
        mp.write("EventID,Source,File,SourceEventID\n")
        for k in range(1, int(events) + 1):
            u = rng.random()
            i = next(j for j, c in enumerate(cum) if u < c or j == len(cum) - 1)
            try:
                r = next(sources[i])
            except StopIteration:
                exhausted = i
                break
            x, y, z, px, py, pz, t, pdg, ev, trk, par, w, sp = r
            line = f"{x!r} {y!r} {z!r} {px!r} {py!r} {pz!r} {t!r} {pdg} {k} {trk} {par} {w!r}"
            if spin:
                sx, sy, sz = sp if sp else (0.0, 0.0, 0.0)
                line += f" {sx!r} {sy!r} {sz!r}"
            out.write(line + "\n")
            mp.write(f"{k},{i + 1},{labels[i]},{ev}\n")
            counts[i] += 1
            n = k
    return {"events": n, "counts": counts, "exhausted": exhausted, "labels": labels}


def _has_spin(b):
    with open(b["path"], errors="replace") as f:
        for n, line in enumerate(f, 1):
            if line.startswith("#"):
                continue
            w = line.split()
            if len(w) in (12, 15):
                return len(w) == 15
            if n > 50:
                return False
    return False
