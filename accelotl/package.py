"""The geometry package for the Geant4 runner: geometry.json + meshes.bin.

Written from the SAME model the GUI shows (simulation meshes, not display meshes), so viewer and
simulation cannot disagree. JSON numbers are written with repr (exact float64 round trip) and
meshes as raw float64 / uint32, so no precision is lost on the way to Geant4.
Format: runner/include/Package.hh.
"""
import array
import hashlib
import json
import os

from . import __version__, materials
from .geom import mvec

PACKAGE_VERSION = 1
DEFAULT_DECAYS = ["mu+", "mu-"]       # DecayOutput: the decays of these particles (output decays=)


def _solid(s, key, meshes, mesh_path):
    if "_g4" in s:                            # a GDML solid: Geant4's own class and parameters, named by its geometry
        from . import gdml                    # alone (the scene key also carries the display tolerance)
        return {"key": "gdml:" + gdml.node_key(s["_g4"]), "kind": "g4", "node": s["_g4"]}
    k = s["kind"]
    if k == "box":
        return {"key": key, "kind": "box", "half": [s["width"] / 2, s["height"] / 2, s["length"] / 2]}
    if k == "tubs":
        return {"key": key, "kind": "tubs", "rmin": s["innerRadius"], "rmax": s["outerRadius"], "dz": s["length"] / 2,
                "sphi": s.get("initialPhi", 0.0), "dphi": s.get("finalPhi", 360.0) - s.get("initialPhi", 0.0)}
    if k == "polycone":
        return {"key": key, "kind": "polycone", "z": list(s["z"]), "rmin": list(s["innerRadius"]), "rmax": list(s["outerRadius"]),
                "sphi": s.get("initialPhi", 0.0), "dphi": s.get("finalPhi", 360.0) - s.get("initialPhi", 0.0)}
    if k == "sphere":
        return {"key": key, "kind": "sphere", "rmin": s["innerRadius"], "rmax": s["outerRadius"],
                "sphi": s.get("initialPhi", 0.0), "dphi": s.get("finalPhi", 360.0) - s.get("initialPhi", 0.0),
                "stheta": s.get("initialTheta", 0.0), "dtheta": s.get("finalTheta", 180.0) - s.get("initialTheta", 0.0)}
    if k == "tessellated":
        mesh = s["_mesh"]                     # the simulation mesh
        v_off = meshes.tell()
        array.array("d", mesh.vertices).tofile(meshes)
        f_off = meshes.tell()
        array.array("I", mesh.faces).tofile(meshes)
        return {"key": key, "kind": "tessellated", "mesh_file": mesh_path, "v_offset": v_off, "nv": len(mesh.vertices) // 3,
                "f_offset": f_off, "nf": len(mesh.faces) // 3}
    raise ValueError(f"solid kind {k} cannot be simulated yet")


def fields_json(model):
    out = []
    for f in model.fields:
        d = {"name": f["name"], "kind": f["kind"], "rotation": list(f["transform"].R), "position": list(f["transform"].t),
             "scale": f["scale"], "t0": f["t0"]}
        if f.get("time"):
            d["time"] = f["time"]
        if f.get("trigger_index") is not None:
            d["trigger"] = f["trigger_index"]
        if f["kind"] == "map":
            d.update(path=f["path"], interpolation=f["interpolation"])
        else:
            d.update(B=f["B"], E=f["E"])
            if f.get("half"):
                d["half"] = f["half"]
        out.append(d)
    return out


def spin_json(model):
    if not model.spin:
        return None
    return {k: v for k, v in model.spin.items() if k != "line"}


def write_probe_package(model, acc_path):
    """Only the fields, for `accrun --probe` (no meshes to write). -> (dir, key)"""
    base = os.path.dirname(os.path.abspath(acc_path))
    stem = os.path.splitext(os.path.basename(acc_path))[0]
    d = os.path.join(base, ".accelotl", "probe", stem)
    os.makedirs(d, exist_ok=True)
    doc = {"format": "accelotl-package", "version": PACKAGE_VERSION, "fields": fields_json(model)}
    text = json.dumps(doc, indent=1)
    with open(os.path.join(d, "geometry.json"), "w") as f:
        f.write(text)
    return d, hashlib.sha256(text.encode()).hexdigest()


def output_dir(model, acc_path):
    base = os.path.dirname(os.path.abspath(acc_path))
    stem = os.path.splitext(os.path.basename(acc_path))[0]
    d = (model.output or {}).get("dir") or os.path.join("results", stem)
    return os.path.normpath(os.path.join(base, d))


def write_package(model, acc_path, text, need_beam=True, events=None, seed=None):
    """-> (package_dir, output_dir). Refuses models with errors (a geometry check needs no beam).
    Multi-Beam Mode (several beams switched on): `events` events are drawn (with `seed`; a random one is chosen and
    written into the package when there is none) into <package>/beam_mixture.txt, which the runner reads as its beam;
    <package>/beam_mixture.csv says where each event came from (copy_mixture_map puts it next to the results)."""
    errs = [d for d in model.diagnostics if d.severity == "error"]
    if errs:
        raise ValueError(f"{len(errs)} error(s) in the .acc file, first: line {errs[0].line}: {errs[0].message}")
    if need_beam and not model.beams:
        raise ValueError("no beam: add `beam file=...` or `beam particle=mu+ momentum=28 position=... direction=...`")
    base = os.path.dirname(os.path.abspath(acc_path))
    stem = os.path.splitext(os.path.basename(acc_path))[0]
    pkg = os.path.join(base, ".accelotl", "run", stem)
    os.makedirs(pkg, exist_ok=True)
    out = output_dir(model, acc_path)
    os.makedirs(out, exist_ok=True)

    mats = []
    for name, md in model.materials.items():
        d = {"name": name, "density": md["density"], "state": md.get("state", "solid")}
        for k in ("temperature", "pressure", "mee"):          # K, Pa, eV (optional)
            if md.get(k) is not None:
                d[k] = md[k]
        if "elements" in md:
            d["elements"] = [[r, a] for r, a in md["elements"]]
        else:
            d["fractions"] = [[r, a, "element" if r in materials.ELEMENTS and r not in model.materials else "material"] for r, a in md["fractions"]]
        mats.append(d)

    solids, index, volumes, vindex = [], {}, [], {}
    default_step = (model.physics or {}).get("stepmax")
    with open(os.path.join(pkg, "meshes.bin"), "wb") as meshes:
        for p in model.placements:
            if not p.enabled:
                continue
            if p.solid not in index:
                index[p.solid] = len(solids)
                solids.append(_solid(model.solids[p.solid], p.solid, meshes, "meshes.bin"))
            v = {"id": p.id, "solid": index[p.solid], "material": p.material,
                 "rotation": list(p.transform.R), "position": list(p.transform.t),
                 "role": {"virtual": "virtual", "edep": "edep"}.get(getattr(p, "sensitive", "none"), "passive"),
                 "detector_id": len(volumes)}
            sm = getattr(p, "stepmax", None)
            if sm is not None and (default_step is None or sm < default_step):
                v["stepmax"] = sm                     # finer than physics stepmax (else that one applies)
            parent = getattr(p, "parent", None)
            if parent is not None:                    # a daughter (GDML): placed in its mother, relative to it
                v.update(parent=vindex[parent], rotation=list(p.local.R), position=list(p.local.t))
            vindex[p.id] = len(volumes)
            volumes.append(v)
    b = model.beams[0] if model.beams else {"type": "none"}
    mixture = None
    for f in ("beam_mixture.txt", "beam_mixture.csv"):         # never a mixture of an earlier run
        if os.path.exists(os.path.join(pkg, f)):
            os.remove(os.path.join(pkg, f))
    run = dict(events=1000, threads=1, tracks=20, seed=None)
    run.update({k: v for k, v in (model.run or {}).items() if k != "line"})
    if len(model.beams) > 1:
        if not need_beam:
            b = {"type": "none"}                      # a geometry check: no beam needed
        else:
            from . import beammix
            if seed is None:
                seed = run["seed"] if run.get("seed") is not None else int.from_bytes(os.urandom(4), "little") & 0x7FFFFFFF
            run["seed"] = seed                        # the mixture and the per-event seeds come from the same seed
            n = int(events if events is not None else run["events"])
            mixture = beammix.write(model.beams, n, seed, os.path.join(pkg, "beam_mixture.txt"), os.path.join(pkg, "beam_mixture.csv"))
            if mixture["events"] == 0:
                raise ValueError("Multi-Beam Mode: no events (a source file without particles?)")
            b = {"type": "file", "path": os.path.join(pkg, "beam_mixture.txt"), "file": "beam_mixture.txt", "scale": 1.0,
                 "placement": None, "polarization": None}
    if b["type"] == "none":
        beam = None
    elif b["type"] == "file":
        beam = {"type": "file", "path": b["path"], "file": b["file"], "scale": b.get("scale", 1.0)}
        if b.get("first") is not None:
            beam["first"] = b["first"]
        if b.get("last") is not None:
            beam["last"] = b["last"]
        if b["placement"] is not None and not b["placement"].is_identity(0):  # the file's frame -> global (positions, momenta, spins)
            beam.update(rotation=list(b["placement"].R), position=list(b["placement"].t))
    else:
        beam = {"type": "gun", "particle": b["particle"], "position": b["position"], "direction": b["direction"]}
        beam["momentum" if b.get("momentum") is not None else "energy"] = b["momentum"] if b.get("momentum") is not None else b["energy"]
    if run["seed"] is None:
        del run["seed"]
    if mixture:
        beam["mixture"] = {"events": mixture["events"], "counts": mixture["counts"], "sources": mixture["labels"],
                           "percent": [x["percent"] for x in model.beams]}
        if mixture["exhausted"] is not None:
            beam["mixture"]["exhausted"] = mixture["labels"][mixture["exhausted"]]
    physics = {"list": (model.physics or {}).get("list", "FTFP_BERT")}
    if (model.physics or {}).get("stepmax"):
        physics["stepmax"] = model.physics["stepmax"]
    o = model.output or {}
    if beam is not None and b.get("polarization") and not mixture:
        # for a beam file, polarization= is in the file's frame (like the spin columns) and placed with it
        beam["polarization"] = list(mvec(b["placement"].R, b["polarization"])) if b["type"] == "file" else b["polarization"]
    doc = {
        "format": "accelotl-package", "version": PACKAGE_VERSION, "accelotl": __version__,
        "source": {"acc": os.path.abspath(acc_path), "sha256": hashlib.sha256(text.encode()).hexdigest(),
                   "imports": [{"id": i["id"], "file": i["file"], "sha256": i["sha"], "pinned": i["pinned"]} for i in model.imports]},
        "world": dict({"material": model.world["material"], "half": model.world["half"]},
                      **({"stepmax": model.world["stepmax"]} if model.world.get("stepmax") is not None
                         and (default_step is None or model.world["stepmax"] < default_step) else {})),
        "materials": mats, "solids": solids, "volumes": volumes,
        "beam": beam, "physics": physics, "run": run,
        "output": {"dir": out, "virtual": o.get("virtual", True), "edep": o.get("edep", True), "trigger": o.get("trigger", True),
                   "decays": o.get("decays", DEFAULT_DECAYS), "seeds": o.get("seeds", False), "format": o.get("format", "root")},
        "fields": fields_json(model), "spin": spin_json(model), "tracking": dict(model.tracking or {}),
        "triggers": [{"name": t["name"], "start": t.get("start", []), "veto": t.get("veto", []), "window": t["window"],
                      "particle": t["particle"], "vetoParticle": t["vetoParticle"]} for t in model.triggers],
    }
    with open(os.path.join(pkg, "geometry.json"), "w") as f:
        json.dump(doc, f, indent=1)
    return pkg, out


def copy_mixture_map(pkg, results_dir):
    """Multi-Beam Mode: beam_mixture.csv (the source of every EventID) next to the results"""
    src = os.path.join(pkg, "beam_mixture.csv")
    if os.path.exists(src) and results_dir:
        import shutil
        os.makedirs(results_dir, exist_ok=True)
        shutil.copyfile(src, os.path.join(results_dir, "beam_mixture.csv"))
        return os.path.join(results_dir, "beam_mixture.csv")
    return None
