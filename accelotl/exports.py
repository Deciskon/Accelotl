"""Exports of the geometry as it will be simulated.

- STEP: every enabled part at its simulated placement, as an assembly. CAD parts are
  written with their EXACT B-rep (so the file overlays the original model in the CAD
  tool and shows any placement change made in Accelotl), primitives as exact B-reps,
  STL parts as closed polyhedra.
- STL: the simulation meshes (and tessellated primitives are skipped: STL is for meshes).
"""
import os
import time

from . import cad
from .geom import Transform


def export(model, base_dir, stem, fmt_):
    out_dir = os.path.join(base_dir, "exports")
    os.makedirs(out_dir, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    notes = []
    if fmt_ == "stl":
        items, exact = [], 0
        for p in model.placements:
            s = model.solids[p.solid]
            if not p.enabled:
                continue
            if "_mesh" in s:
                items.append((s["_mesh"], p.transform))
                continue
            # an exact part (Geant4 simulates the exact shape): STL holds triangles only, so write it tessellated
            tol = (p.cad or {}).get("tol", 0.01)
            if p.cad and cad.solid_shape(s) is not None:
                L = Transform(p.cad["local_frame"]["rotation"], p.cad["local_frame"]["position"])
                shape, T = cad.solid_shape(s), p.transform @ L.inverse()
            else:
                shape, T = (cad.primitive_shape(*_prim(s)) if cad.ocp_available() else None), p.transform
            if shape is None:
                notes.append(f"{p.id}: exact {p.kind}, not written (use the STEP export)")
                continue
            mesh, rep, _ = cad.tessellate(shape, tol, 20.0)
            items.append((mesh, T))
            exact += 1
        if exact:
            notes.append(f"{exact} exact part(s) written as triangles (measured deviation within each part's tol): "
                         f"Geant4 simulates their exact shapes; the STEP export keeps them exact")
        name = f"{stem}-{stamp}.stl"
        n = cad.write_stl(os.path.join(out_dir, name), items, stem)
        return {"file": name, "path": os.path.join(out_dir, name), "triangles": n, "notes": notes}
    if fmt_ == "step":
        if not cad.ocp_available():
            raise ValueError("STEP export needs OpenCASCADE (pip install cadquery-ocp-novtk)")
        items = []
        for p in model.placements:
            if not p.enabled:
                continue
            s = model.solids[p.solid]
            if p.cad and cad.solid_shape(s) is not None:
                # the B-rep is in its CAD frame: undo the primitive frame used for exact parts
                L = Transform(p.cad["local_frame"]["rotation"], p.cad["local_frame"]["position"])
                items.append({"name": p.id, "shape": s["_shape"], "transform": p.transform @ L.inverse(), "color": p.color})
            elif "_mesh" in s:
                if s["_mesh"].ntri > 50000:
                    notes.append(f"{p.id}: {s['_mesh'].ntri} triangles, too many to write as a STEP polyhedron (use the STL export)")
                    continue
                items.append({"name": p.id, "shape": cad.mesh_shape(s["_mesh"]), "transform": p.transform, "color": p.color})
            else:
                sh = cad.primitive_shape(*_prim(s))
                if sh is None:
                    notes.append(f"{p.id}: {s['kind']} not exported yet")
                    continue
                items.append({"name": p.id, "shape": sh, "transform": p.transform, "color": p.color})
        name = f"{stem}-{stamp}.step"
        cad.write_step(os.path.join(out_dir, name), items)
        return {"file": name, "path": os.path.join(out_dir, name), "parts": len(items), "notes": notes}
    raise ValueError(f"unknown export format '{fmt_}'")


def _prim(s):
    k = s["kind"]
    if k == "box":
        return "box", {"size": [s["width"], s["height"], s["length"]]}
    if k == "tubs" and s.get("finalPhi", 360) - s.get("initialPhi", 0) >= 360 - 1e-9:
        return "tubs", {"rIn": s["innerRadius"], "rOut": s["outerRadius"], "length": s["length"]}
    if k == "polycone" and s.get("cons") and s.get("finalPhi", 360) - s.get("initialPhi", 0) >= 360 - 1e-9:
        L = s["z"][1] - s["z"][0]
        return "cons", {"rIn1": s["innerRadius"][0], "rIn2": s["innerRadius"][1], "rOut1": s["outerRadius"][0], "rOut2": s["outerRadius"][1], "length": L}
    if k == "sphere" and s.get("finalPhi", 360) - s.get("initialPhi", 0) >= 360 - 1e-9 and s.get("finalTheta", 180) - s.get("initialTheta", 0) >= 180 - 1e-9:
        return "sphere", {"rIn": s["innerRadius"], "rOut": s["outerRadius"]}
    return k, None
