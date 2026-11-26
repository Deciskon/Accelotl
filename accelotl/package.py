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

PACKAGE_VERSION = 1


def _solid(s, key, meshes, mesh_path):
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


def output_dir(model, acc_path):
    base = os.path.dirname(os.path.abspath(acc_path))
    stem = os.path.splitext(os.path.basename(acc_path))[0]
    d = (model.output or {}).get("dir") or os.path.join("results", stem)
    return os.path.normpath(os.path.join(base, d))


def write_package(model, acc_path, text, need_beam=True):
    """-> (package_dir, output_dir). Refuses models with errors (a geometry check needs no beam)."""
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
        if "elements" in md:
            d["elements"] = [[r, a] for r, a in md["elements"]]
        else:
            d["fractions"] = [[r, a, "element" if r in materials.ELEMENTS and r not in model.materials else "material"] for r, a in md["fractions"]]
        mats.append(d)

    solids, index, volumes = [], {}, []
    with open(os.path.join(pkg, "meshes.bin"), "wb") as meshes:
        for p in model.placements:
            if not p.enabled:
                continue
            if p.solid not in index:
                index[p.solid] = len(solids)
                solids.append(_solid(model.solids[p.solid], p.solid, meshes, "meshes.bin"))
            volumes.append({"id": p.id, "solid": index[p.solid], "material": p.material,
                            "rotation": list(p.transform.R), "position": list(p.transform.t),
                            "role": {"virtual": "virtual", "edep": "edep"}.get(getattr(p, "sensitive", "none"), "passive"),
                            "detector_id": len(volumes)})
    b = model.beams[0] if model.beams else {"type": "none"}
    if b["type"] == "none":
        beam = None
    elif b["type"] == "file":
        beam = {"type": "file", "path": b["path"], "file": b["file"], "scale": b.get("scale", 1.0)}
        if b.get("first") is not None:
            beam["first"] = b["first"]
        if b.get("last") is not None:
            beam["last"] = b["last"]
    else:
        beam = {"type": "gun", "particle": b["particle"], "position": b["position"], "direction": b["direction"]}
        beam["momentum" if b.get("momentum") is not None else "energy"] = b["momentum"] if b.get("momentum") is not None else b["energy"]
    run = dict(events=1000, threads=1, tracks=20, seed=None)
    run.update({k: v for k, v in (model.run or {}).items() if k != "line"})
    if run["seed"] is None:
        del run["seed"]
    physics = {"list": (model.physics or {}).get("list", "FTFP_BERT")}
    if (model.physics or {}).get("stepmax"):
        physics["stepmax"] = model.physics["stepmax"]
    o = model.output or {}
    doc = {
        "format": "accelotl-package", "version": PACKAGE_VERSION, "accelotl": __version__,
        "source": {"acc": os.path.abspath(acc_path), "sha256": hashlib.sha256(text.encode()).hexdigest(),
                   "imports": [{"id": i["id"], "file": i["file"], "sha256": i["sha"], "pinned": i["pinned"]} for i in model.imports]},
        "world": {"material": model.world["material"], "half": model.world["half"]},
        "materials": mats, "solids": solids, "volumes": volumes,
        "beam": beam, "physics": physics, "run": run,
        "output": {"dir": out, "virtual": o.get("virtual", True), "edep": o.get("edep", True)},
    }
    with open(os.path.join(pkg, "geometry.json"), "w") as f:
        json.dump(doc, f, indent=1)
    return pkg, out
