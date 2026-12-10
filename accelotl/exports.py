"""Exports of the geometry as it will be simulated.

- STEP, IGES, BREP: every enabled part at its simulated placement (STEP: an assembly). CAD parts are
  written with their EXACT B-rep (so the file overlays the original model in the CAD tool and shows any
  placement change made in Accelotl), primitives and GDML solids as exact B-reps, meshed parts as closed polyhedra.
- STL, 3MF, OBJ, PLY: the simulation meshes; exact parts are written tessellated at their tol (with a note).
- GDML: the geometry as Geant4 builds it (the same placements, solids and materials as the runner's
  package), for other Geant4 applications and ROOT. See write_gdml.
"""
import os
import re
import time

from . import cad
from .geom import Transform, decompose_xyz, mT, rotation_matrix


CAD_EXPORTS = {"step": "STEP", "iges": "IGES", "brep": "BREP", "stl": "STL", "3mf": "3MF", "obj": "OBJ", "ply": "PLY"}
EXT = {"iges": "igs"}


def _mesh_items(model, notes):
    """every enabled part as triangles in place: (name, Mesh, Transform, color). Meshed parts as simulated; exact parts
    (Geant4 simulates their exact shape) tessellated within their tol, measured, with a note"""
    items, exact = [], 0
    for p in model.placements:
        s = model.solids[p.solid]
        if not p.enabled:
            continue
        if "_mesh" in s:
            items.append((p.id, s["_mesh"], p.transform, p.color))
            continue
        tol = (p.cad or {}).get("tol", 0.01)
        if p.cad and cad.solid_shape(s) is not None:
            L = Transform(p.cad["local_frame"]["rotation"], p.cad["local_frame"]["position"])
            shape, T = cad.solid_shape(s), p.transform @ L.inverse()
        elif "_g4" in s and cad.ocp_available():
            from . import gdml
            shape, T = gdml.shape(s["_g4"]), p.transform
        else:
            shape, T = (cad.primitive_shape(*_prim(s)) if cad.ocp_available() and _prim(s)[1] else None), p.transform
        if shape is None:
            notes.append(f"{p.id}: exact {p.kind}, not written (use a B-rep format: STEP, IGES or BREP)")
            continue
        mesh, rep, _ = cad.tessellate(shape, tol, 20.0)
        items.append((p.id, mesh, T, p.color))
        exact += 1
    if exact:
        notes.append(f"{exact} exact part(s) written as triangles (measured deviation within each part's tol): "
                     f"Geant4 simulates their exact shapes; the STEP, IGES and BREP exports keep them exact")
    return items


def _brep_items(model, notes):
    """every enabled part as an exact B-rep in place: CAD parts as read, primitives and GDML solids exact, meshed parts
    as closed polyhedra (up to 50,000 triangles)"""
    if not cad.ocp_available():
        raise ValueError("STEP, IGES and BREP exports need OpenCASCADE (pip install cadquery-ocp-novtk)")
    items = []
    for p in model.placements:
        if not p.enabled:
            continue
        s = model.solids[p.solid]
        if p.cad and cad.solid_shape(s) is not None:
            # the B-rep is in its CAD frame: undo the primitive frame used for exact parts
            L = Transform(p.cad["local_frame"]["rotation"], p.cad["local_frame"]["position"])
            items.append({"name": p.id, "shape": cad.solid_shape(s), "transform": p.transform @ L.inverse(), "color": p.color})
        elif "_mesh" in s:
            if s["_mesh"].ntri > 50000:
                notes.append(f"{p.id}: {s['_mesh'].ntri} triangles, too many to write as a B-rep polyhedron (use STL, 3MF, OBJ or PLY)")
                continue
            items.append({"name": p.id, "shape": cad.mesh_shape(s["_mesh"]), "transform": p.transform, "color": p.color})
        else:
            sh = cad.primitive_shape(*_prim(s)) if _prim(s)[1] else None
            if sh is None and "_g4" in s:
                from . import gdml
                sh = gdml.shape(s["_g4"])
            elif sh is None and s["kind"] in ("tubs", "sphere", "polycone"):
                from . import g4bl, gdml
                sh = gdml.shape(g4bl._acc_node(s))
            if sh is None:
                notes.append(f"{p.id}: {s['kind']} not exported yet")
                continue
            items.append({"name": p.id, "shape": sh, "transform": p.transform, "color": p.color})
    return items


def export(model, base_dir, stem, fmt_, root=False, materials=None):
    out_dir = os.path.join(base_dir, "exports")
    os.makedirs(out_dir, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    notes = []
    name = f"{stem}-{stamp}{'-root' if root and fmt_ == 'gdml' else ''}.{EXT.get(fmt_, fmt_)}"
    path = os.path.join(out_dir, name)
    if fmt_ in ("stl", "3mf", "obj", "ply"):
        from . import meshio
        items = _mesh_items(model, notes)
        if fmt_ == "stl":
            n = cad.write_stl(path, [(m, T) for _, m, T, _ in items], stem)
        elif fmt_ == "3mf":
            n = meshio.write_3mf(path, items)
        elif fmt_ == "obj":
            n = meshio.write_obj(path, [(nm, m, T) for nm, m, T, _ in items])
        else:
            n = meshio.write_ply(path, [(nm, m, T) for nm, m, T, _ in items])
            notes.append("PLY holds one mesh: all parts are merged (use 3MF or OBJ to keep the parts apart)")
        if fmt_ == "stl":
            notes.append("STL stores single precision (float32, about 7 digits); 3MF, OBJ and PLY keep every digit")
        return {"file": name, "path": path, "triangles": n, "parts": len(items), "notes": notes}
    if fmt_ in ("step", "iges", "brep"):
        items = _brep_items(model, notes)
        if fmt_ == "step" and materials:      # part id -> {"name", "density" (g/cm^3)}: the CAD file's materials
            for it in items:
                it["material"] = materials.get(it["name"])
            n = sum(1 for it in items if it.get("material"))
            notes.append(f"{n} of {len(items)} parts written with a material name and density")
        {"step": cad.write_step, "iges": cad.write_iges, "brep": cad.write_brep}[fmt_](path, items)
        if fmt_ == "brep":
            notes.append("BREP has no part names: the parts are the solids of one compound, in the order of the model")
        return {"file": name, "path": path, "parts": len(items), "notes": notes}
    if fmt_ == "gdml":
        errs = [d for d in model.diagnostics if d.severity == "error"]
        if errs:
            raise ValueError(f"{len(errs)} error(s) in the .acc file (first: line {errs[0].line}: {errs[0].message}); "
                             "fix them before exporting GDML")
        info = write_gdml(model, path, root=root)
        return dict(info, file=name, path=path)
    if fmt_ == "g4bl":
        errs = [d for d in model.diagnostics if d.severity == "error"]
        if errs:
            raise ValueError(f"{len(errs)} error(s) in the .acc file (first: line {errs[0].line}: {errs[0].message}); "
                             "fix them before exporting")
        from . import g4bl
        info = g4bl.write(model, path)
        return dict(info, file=name, path=path)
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


# --------------------------------------------------------------------------- GDML
# Conventions of Geant4's GDML reader (checked in its source, see accelotl/gdml.py): angles (x, y, z) give
# F = Rz(z) Ry(y) Rx(x); a physvol places its volume with the OBJECT rotation F^-1, so it gets the angles of
# R^T; booleans and multi-union nodes use F itself. Full lengths for box/tube/cone/trd/trap/para.

def _r(x):
    return repr(float(x))


class _Names:
    """unique XML IDs (GDML names are xs:ID: letters, digits, _ . -, not starting with a digit)"""
    def __init__(self):
        self.used = set()

    def __call__(self, base, suffix=""):
        s = re.sub(r"[^A-Za-z0-9_.-]+", "_", base).strip("_") or "x"
        if not re.match(r"[A-Za-z_]", s):
            s = "_" + s
        s += suffix
        n, k = s, 1
        while n in self.used:
            k += 1
            n = f"{s}_{k}"
        self.used.add(n)
        return n


def _angles(F):
    """(x, y, z) in degrees with F = Rz Ry Rx; a rounded value when it gives the same matrix to the last bits
    (Y(30) is written as 30, not 29.999999999999996)"""
    a = decompose_xyz(F)
    r = tuple(float(f"{x:.12g}") + 0.0 for x in a)
    if r != a and max(abs(x - y) for x, y in zip(rotation_matrix([("X", r[0]), ("Y", r[1]), ("Z", r[2])]), F)) <= 4.5e-16:
        return r
    return a


def _pos_rot(out, ind, names, base, pos, F, first=False):
    """<position>/<rotation> children (or first*), skipped when zero"""
    pre = "first" if first else ""
    if any(abs(x) > 0 for x in pos):
        out.append(f'{ind}<{pre}position name="{names(base, "_p")}" unit="mm" x="{_r(pos[0])}" y="{_r(pos[1])}" z="{_r(pos[2])}"/>')
    a = _angles(F)
    if any(abs(x) > 0 for x in a):
        out.append(f'{ind}<{pre}rotation name="{names(base, "_r")}" unit="deg" x="{_r(a[0])}" y="{_r(a[1])}" z="{_r(a[2])}"/>')


# Geant4 solids that ROOT's GDML reader (TGDMLParse, ROOT 6.40) does not know, and what a ROOT-compatible export
# writes instead: the same shape with solids ROOT reads (see _for_root)
ROOT_UNSUPPORTED = {"G4MultiUnion", "G4GenericPolycone", "G4GenericPolyhedra"}


def _for_root(node, counts):
    """the node with ROOT's unsupported solids replaced by the same shape: a multi-union by a chain of unions, a generic
    polycone by polycone(s) (cut into slabs at its corners, checked to 1e-12), anything else by facets of its exact
    B-rep (exact for planar faces; measured). Nested solids are converted too. -> node"""
    t = node["type"]
    nm = node.get("name") or t[2:]
    if t in ("G4UnionSolid", "G4SubtractionSolid", "G4IntersectionSolid"):
        return dict(node, a=_for_root(node["a"], counts), b=_for_root(node["b"], counts))
    if t == "G4DisplacedSolid":
        return dict(node, solid=_for_root(node["solid"], counts))
    if t == "G4MultiUnion":
        ns = node["nodes"]
        acc = {"type": "G4DisplacedSolid", "solid": _for_root(ns[0]["solid"], counts), "rot": ns[0]["rot"], "pos": ns[0]["pos"]}
        for k, x in enumerate(ns[1:], 1):
            acc = {"type": "G4UnionSolid", "name": nm if k == len(ns) - 1 else f"{nm}_u{k}", "a": acc, "b": _for_root(x["solid"], counts),
                   "rot": x["rot"], "pos": x["pos"]}
        if len(ns) == 1:
            acc = dict(acc, name=nm)
        counts["multi-union(s) as chains of unions (exact)"] = counts.get("multi-union(s) as chains of unions (exact)", 0) + 1
        return acc
    if t == "G4GenericPolycone":
        from .g4bl import _rz_to_polycones
        pcs = _rz_to_polycones(node["r"], node["z"])
        if pcs:
            parts = [{"type": "G4Polycone", "name": nm if len(pcs) == 1 else f"{nm}_p{k}", "sphi": node["sphi"], "dphi": node["dphi"],
                      "z": zs, "rmin": a, "rmax": b} for k, (zs, a, b) in enumerate(pcs)]
            acc = parts[0]
            for k, q in enumerate(parts[1:], 1):
                acc = {"type": "G4UnionSolid", "name": nm if k == len(parts) - 1 else f"{nm}_u{k}", "a": acc, "b": q,
                       "rot": [1.0, 0, 0, 0, 1.0, 0, 0, 0, 1.0], "pos": [0.0, 0.0, 0.0]}
            what = "generic polycone(s) as polycones (exact)"
            counts[what] = counts.get(what, 0) + 1
            return acc
    if t in ROOT_UNSUPPORTED:
        from . import gdml
        if not cad.ocp_available():
            raise ValueError(f"{t}: a ROOT-compatible export needs OpenCASCADE to write it as facets")
        mesh, rep, _ = cad.tessellate(gdml.shape(node), 0.001, 10.0)
        v, f = mesh.vertices, mesh.faces
        what = f"{t[2:]} as facets of its exact shape"
        counts[what] = counts.get(what, 0) + 1
        counts["_dev"] = max(counts.get("_dev", 0.0), rep.get("deviation", 0.0))
        return {"type": "G4TessellatedSolid", "name": nm, "facets": [{"v": [list(v[3 * f[i + k]:3 * f[i + k] + 3]) for k in range(3)], "rel": False}
                                                                     for i in range(0, len(f), 3)]}
    return node


def _g4_solid(node, names, solids_out, define_out, done):
    """write the GDML solid of a Geant4 node (and its constituents first) -> its name"""
    from . import gdml
    key = gdml.node_key(node)
    if key in done:
        return done[key]
    t = node["type"]
    if t == "G4DisplacedSolid":
        raise ValueError("a displaced solid outside a boolean cannot be written to GDML")
    nm = names(node.get("name") or t[2:], "_s")
    U = 'lunit="mm" aunit="deg"'
    r = _r
    if t in ("G4UnionSolid", "G4SubtractionSolid", "G4IntersectionSolid"):
        a, b = node["a"], node["b"]
        first_pos, first_F = None, None
        if a["type"] == "G4DisplacedSolid":
            first_pos, first_F, a = a["pos"], a["rot"], a["solid"]
        pos, F = node["pos"], node["rot"]
        if b["type"] == "G4DisplacedSolid":                # (F, pos) after (Fb, pb)
            from .geom import mmul, mvec
            pos = [x + y for x, y in zip(mvec(F, b["pos"]), pos)]
            F, b = mmul(F, b["rot"]), b["solid"]
        an, bn = _g4_solid(a, names, solids_out, define_out, done), _g4_solid(b, names, solids_out, define_out, done)
        tag = {"G4UnionSolid": "union", "G4SubtractionSolid": "subtraction", "G4IntersectionSolid": "intersection"}[t]
        body = [f'  <{tag} name="{nm}">', f'   <first ref="{an}"/>', f'   <second ref="{bn}"/>']
        _pos_rot(body, "   ", names, nm, pos, F)
        if first_pos is not None:
            _pos_rot(body, "   ", names, nm + "_first", first_pos, first_F, first=True)
        solids_out += body + [f"  </{tag}>"]
    elif t == "G4MultiUnion":
        refs = [(_g4_solid(x["solid"], names, solids_out, define_out, done), x) for x in node["nodes"]]
        body = [f'  <multiUnion name="{nm}">']
        for i, (sn, x) in enumerate(refs):
            body += [f'   <multiUnionNode name="{names(nm, f"_n{i}")}">', f'    <solid ref="{sn}"/>']
            _pos_rot(body, "    ", names, f"{nm}_n{i}", x["pos"], x["rot"])
            body.append("   </multiUnionNode>")
        solids_out += body + ["  </multiUnion>"]
    elif t == "G4TessellatedSolid":
        body = [f'  <tessellated name="{nm}" {U}>']
        for i, fc in enumerate(node["facets"]):
            vs = []
            for j, v in enumerate(fc["v"]):
                vn = names(f"{nm}_v{i}_{j}")
                define_out.append(f'  <position name="{vn}" unit="mm" x="{r(v[0])}" y="{r(v[1])}" z="{r(v[2])}"/>')
                vs.append(vn)
            tag = "triangular" if len(vs) == 3 else "quadrangular"
            body.append(f'   <{tag} ' + " ".join(f'vertex{k + 1}="{x}"' for k, x in enumerate(vs)) +
                        f' type="{"RELATIVE" if fc.get("rel") else "ABSOLUTE"}"/>')
        solids_out += body + ["  </tessellated>"]
    else:
        n = node
        simple = {
            "G4Box": lambda: f'<box name="{nm}" {U} x="{r(2 * n["dx"])}" y="{r(2 * n["dy"])}" z="{r(2 * n["dz"])}"/>',
            "G4Tubs": lambda: f'<tube name="{nm}" {U} rmin="{r(n["rmin"])}" rmax="{r(n["rmax"])}" z="{r(2 * n["dz"])}" startphi="{r(n["sphi"])}" deltaphi="{r(n["dphi"])}"/>',
            "G4CutTubs": lambda: (f'<cutTube name="{nm}" {U} rmin="{r(n["rmin"])}" rmax="{r(n["rmax"])}" z="{r(2 * n["dz"])}" startphi="{r(n["sphi"])}" deltaphi="{r(n["dphi"])}" '
                                  f'lowX="{r(n["low"][0])}" lowY="{r(n["low"][1])}" lowZ="{r(n["low"][2])}" highX="{r(n["high"][0])}" highY="{r(n["high"][1])}" highZ="{r(n["high"][2])}"/>'),
            "G4Cons": lambda: (f'<cone name="{nm}" {U} rmin1="{r(n["rmin1"])}" rmax1="{r(n["rmax1"])}" rmin2="{r(n["rmin2"])}" rmax2="{r(n["rmax2"])}" '
                               f'z="{r(2 * n["dz"])}" startphi="{r(n["sphi"])}" deltaphi="{r(n["dphi"])}"/>'),
            "G4Sphere": lambda: (f'<sphere name="{nm}" {U} rmin="{r(n["rmin"])}" rmax="{r(n["rmax"])}" startphi="{r(n["sphi"])}" deltaphi="{r(n["dphi"])}" '
                                 f'starttheta="{r(n["stheta"])}" deltatheta="{r(n["dtheta"])}"/>'),
            "G4Orb": lambda: f'<orb name="{nm}" {U} r="{r(n["r"])}"/>',
            "G4Torus": lambda: f'<torus name="{nm}" {U} rmin="{r(n["rmin"])}" rmax="{r(n["rmax"])}" rtor="{r(n["rtor"])}" startphi="{r(n["sphi"])}" deltaphi="{r(n["dphi"])}"/>',
            "G4Trd": lambda: (f'<trd name="{nm}" {U} x1="{r(2 * n["dx1"])}" x2="{r(2 * n["dx2"])}" y1="{r(2 * n["dy1"])}" y2="{r(2 * n["dy2"])}" z="{r(2 * n["dz"])}"/>'),
            "G4Trap": lambda: (f'<trap name="{nm}" {U} z="{r(2 * n["dz"])}" theta="{r(n["theta"])}" phi="{r(n["phi"])}" y1="{r(2 * n["dy1"])}" x1="{r(2 * n["dx1"])}" '
                               f'x2="{r(2 * n["dx2"])}" alpha1="{r(n["alpha1"])}" y2="{r(2 * n["dy2"])}" x3="{r(2 * n["dx3"])}" x4="{r(2 * n["dx4"])}" alpha2="{r(n["alpha2"])}"/>'),
            "G4Para": lambda: (f'<para name="{nm}" {U} x="{r(2 * n["dx"])}" y="{r(2 * n["dy"])}" z="{r(2 * n["dz"])}" alpha="{r(n["alpha"])}" theta="{r(n["theta"])}" phi="{r(n["phi"])}"/>'),
            "G4EllipticalTube": lambda: f'<eltube name="{nm}" {U} dx="{r(n["dx"])}" dy="{r(n["dy"])}" dz="{r(n["dz"])}"/>',
            "G4Ellipsoid": lambda: f'<ellipsoid name="{nm}" {U} ax="{r(n["ax"])}" by="{r(n["by"])}" cz="{r(n["cz"])}" zcut1="{r(n["zcut1"])}" zcut2="{r(n["zcut2"])}"/>',
        }
        if t in simple:
            solids_out.append("  " + simple[t]())
        elif t in ("G4Polycone", "G4Polyhedra"):
            tag = "polycone" if t == "G4Polycone" else "polyhedra"
            extra = f' numsides="{int(n["nside"])}"' if t == "G4Polyhedra" else ""
            solids_out.append(f'  <{tag} name="{nm}" {U} startphi="{r(n["sphi"])}" deltaphi="{r(n["dphi"])}"{extra}>')
            solids_out += [f'   <zplane z="{r(z)}" rmin="{r(a)}" rmax="{r(b)}"/>' for z, a, b in zip(n["z"], n["rmin"], n["rmax"])]
            solids_out.append(f"  </{tag}>")
        elif t in ("G4GenericPolycone", "G4GenericPolyhedra"):
            tag = "genericPolycone" if t == "G4GenericPolycone" else "genericPolyhedra"
            extra = f' numsides="{int(n["nside"])}"' if t == "G4GenericPolyhedra" else ""
            solids_out.append(f'  <{tag} name="{nm}" {U} startphi="{r(n["sphi"])}" deltaphi="{r(n["dphi"])}"{extra}>')
            solids_out += [f'   <rzpoint r="{r(a)}" z="{r(z)}"/>' for a, z in zip(n["r"], n["z"])]
            solids_out.append(f"  </{tag}>")
        elif t == "G4ExtrudedSolid":
            solids_out.append(f'  <xtru name="{nm}" {U}>')
            solids_out += [f'   <twoDimVertex x="{r(x)}" y="{r(y)}"/>' for x, y in n["polygon"]]
            solids_out += [f'   <section zOrder="{i}" zPosition="{r(z)}" xOffset="{r(xo)}" yOffset="{r(yo)}" scalingFactor="{r(sc)}"/>'
                           for i, (z, xo, yo, sc) in enumerate(n["sections"])]
            solids_out.append("  </xtru>")
        else:
            raise ValueError(f"{t} cannot be written to GDML yet")
    done[key] = nm
    return nm


def _accelotl_solid(s, nm, solids_out, define_out):
    """an Accelotl solid (statement primitive, recognised CAD primitive or simulation mesh)"""
    k = s["kind"]
    U = 'lunit="mm" aunit="deg"'
    sphi = s.get("initialPhi", 0.0)
    dphi = s.get("finalPhi", 360.0) - sphi
    if k == "box":
        solids_out.append(f'  <box name="{nm}" {U} x="{_r(s["width"])}" y="{_r(s["height"])}" z="{_r(s["length"])}"/>')
    elif k == "tubs":
        solids_out.append(f'  <tube name="{nm}" {U} rmin="{_r(s["innerRadius"])}" rmax="{_r(s["outerRadius"])}" z="{_r(s["length"])}" '
                          f'startphi="{_r(sphi)}" deltaphi="{_r(dphi)}"/>')
    elif k == "polycone":
        solids_out.append(f'  <polycone name="{nm}" {U} startphi="{_r(sphi)}" deltaphi="{_r(dphi)}">')
        solids_out += [f'   <zplane z="{_r(z)}" rmin="{_r(a)}" rmax="{_r(b)}"/>' for z, a, b in zip(s["z"], s["innerRadius"], s["outerRadius"])]
        solids_out.append("  </polycone>")
    elif k == "sphere":
        st = s.get("initialTheta", 0.0)
        solids_out.append(f'  <sphere name="{nm}" {U} rmin="{_r(s["innerRadius"])}" rmax="{_r(s["outerRadius"])}" startphi="{_r(sphi)}" '
                          f'deltaphi="{_r(dphi)}" starttheta="{_r(st)}" deltatheta="{_r(s.get("finalTheta", 180.0) - st)}"/>')
    elif k == "tessellated":
        mesh = s["_mesh"]
        v, f = mesh.vertices, mesh.faces
        for i in range(len(v) // 3):
            define_out.append(f'  <position name="{nm}_v{i}" unit="mm" x="{_r(v[3 * i])}" y="{_r(v[3 * i + 1])}" z="{_r(v[3 * i + 2])}"/>')
        solids_out.append(f'  <tessellated name="{nm}" {U}>')
        solids_out += [f'   <triangular vertex1="{nm}_v{f[3 * i]}" vertex2="{nm}_v{f[3 * i + 1]}" vertex3="{nm}_v{f[3 * i + 2]}" type="ABSOLUTE"/>'
                       for i in range(len(f) // 3)]
        solids_out.append("  </tessellated>")
    else:
        raise ValueError(f"solid kind {k} cannot be written to GDML yet")


def write_gdml(model, path, root=False):
    """The geometry exactly as the runner gives it to Geant4: the same enabled placements (one logical volume
    each, daughters of GDML imports inside their mothers), solids (Geant4 classes, exact float64 numbers;
    the SIMULATION meshes for meshed parts) and materials (NIST ones by name, which Geant4's reader takes
    from its NIST database; the others defined from their composition). root=True: ROOT-compatible, i.e. the Geant4
    solids ROOT's GDML reader does not know are written as the same shapes made of solids it does know (_for_root).
    -> {"volumes", "solids", "notes"}"""
    from . import materials as mats
    names = _Names()
    define, solids_out, done, solid_names, root_counts = [], [], {}, {}, {}
    vols = [p for p in model.placements if p.enabled]
    children = {}
    for p in vols:
        children.setdefault(getattr(p, "parent", None), []).append(p)
    # materials first (their names are IDs too), all IN FULL so the file needs no database: the .acc file's own from
    # their composition, Geant4's NIST ones as Geant4 builds them (accelotl/data/nist_compositions.json: elements with
    # their isotopes, density, state, temperature, pressure, mean excitation energy; the G4_ name is kept, under which
    # Geant4 also finds the material's density-effect data). Elements and isotopes are defined once.
    comp = mats.nist_compositions()
    used = set()
    def deps(name):
        if name not in used:
            used.add(name)
            for ref, _ in model.materials.get(name, {}).get("fractions", []):
                deps(ref)
    for nm in {model.world["material"]} | {p.material for p in vols}:
        deps(nm)
    mat_out, iso_out, el_out, written, elements = [], [], [], set(), {}
    def element(sym):
        """the element of that name/symbol (NIST elements are named by their symbol) -> its GDML name"""
        if sym in elements:
            return elements[sym]
        e = comp["elements"].get(sym)
        if e is None:
            raise ValueError(f"element {sym}: not in Geant4's NIST element table")
        n = names(sym)
        isos = []
        for iname, Z, N, A, ab in e["isotopes"]:
            iname_ = names(iname)
            iso_out.append(f'  <isotope name="{iname_}" Z="{int(Z)}" N="{int(N)}"><atom unit="g/mole" value="{_r(A)}"/></isotope>')
            isos.append((iname_, ab))
        el_out.append(f'  <element name="{n}" formula="{e["symbol"]}">' + "".join(f'<fraction n="{_r(ab)}" ref="{i}"/>' for i, ab in isos) + "</element>")
        elements[sym] = n
        return n
    def material(name):
        if name in written:
            return
        written.add(name)
        if name in model.materials:
            md = model.materials[name]
            for ref, _ in md.get("fractions", []):
                if ref in model.materials or ref in comp["materials"]:
                    material(ref)
            state, T, P, mee, D = md.get("state", "solid"), md.get("temperature"), md.get("pressure"), md.get("mee"), md["density"]
            if "elements" in md:
                comps = [("composite", element(sym), str(int(n))) for sym, n in md["elements"]]
            else:
                comps = [("fraction", element(ref) if ref in comp["elements"] and ref not in model.materials and ref not in comp["materials"]
                          else ref, _r(fr)) for ref, fr in md["fractions"]]
        elif name in comp["materials"]:
            c = comp["materials"][name]
            state, T, P, mee, D = c["state"], c["temperature"], c["pressure"], c["mee"], c["density"]
            comps = [("fraction", element(el), _r(fr)) for el, fr in c["fractions"]]
        else:
            raise ValueError(f"material {name}: neither defined in the .acc file nor a Geant4 NIST material")
        if names(name) != name:
            raise ValueError(f"material {name}: the name is not a valid GDML name (or the name of an element)")
        body = [f'  <material name="{name}" state="{state if state in ("solid", "liquid", "gas") else "solid"}">']
        if T is not None:
            body.append(f'   <T unit="K" value="{_r(T)}"/>')
        if P is not None:
            body.append(f'   <P unit="pascal" value="{_r(P)}"/>')
        if mee is not None:
            body.append(f'   <MEE unit="eV" value="{_r(mee)}"/>')
        body.append(f'   <D unit="g/cm3" value="{_r(D)}"/>')
        body += [f'   <{tag} n="{n}" ref="{ref}"/>' for tag, ref, n in comps]
        mat_out.extend(body + ["  </material>"])
    for nm in sorted(used):
        if nm in model.materials or nm in comp["materials"]:
            material(nm)
    nist_used = sorted(n for n in used if n not in model.materials and n in comp["materials"])
    mat_out = iso_out + el_out + mat_out
    for p in vols:
        if p.solid in solid_names:
            continue
        s = model.solids[p.solid]
        if "_g4" in s:
            solid_names[p.solid] = _g4_solid(_for_root(s["_g4"], root_counts) if root else s["_g4"], names, solids_out, define, done)
        else:
            nm = names(p.id, "_s")
            _accelotl_solid(s, nm, solids_out, define)
            solid_names[p.solid] = nm
    # structure: daughters before their mothers (the reader needs every volume defined before it is placed)
    struct, lv = [], {}
    order = []
    def post(p):
        for c in children.get(p.id, []):
            post(c)
        order.append(p)
    for p in children.get(None, []):
        post(p)
    for p in vols:
        lv[p.id] = names(p.id, "_lv")
    def physvol(p, ind):
        out = [f'{ind}<physvol name="{names(p.id)}">', f'{ind} <volumeref ref="{lv[p.id]}"/>']
        T = p.local if getattr(p, "parent", None) is not None else p.transform
        _pos_rot(out, ind + " ", names, lv[p.id], T.t, mT(T.R))
        return out + [f"{ind}</physvol>"]
    world_step = model.world.get("stepmax")
    default_step = (model.physics or {}).get("stepmax")
    def aux(sm):
        if sm is not None and (default_step is None or sm < default_step):
            return [f'   <auxiliary auxtype="StepLimit" auxvalue="{_r(sm)}" auxunit="mm"/>']
        return []
    for p in order:
        body = [f'  <volume name="{lv[p.id]}">', f'   <materialref ref="{p.material}"/>', f'   <solidref ref="{solid_names[p.solid]}"/>']
        for c in children.get(p.id, []):
            body += physvol(c, "   ")
        sens = getattr(p, "sensitive", "none")
        if sens in ("virtual", "edep"):
            body.append(f'   <auxiliary auxtype="SensDet" auxvalue="{"VirtualDetector" if sens == "virtual" else "EnergyDeposit"}"/>')
        body += aux(getattr(p, "stepmax", None))
        struct += body + ["  </volume>"]
    h = model.world["half"]
    wsolid, wlv = names("World", "_s"), names("World", "_lv")
    solids_out.append(f'  <box name="{wsolid}" lunit="mm" x="{_r(2 * h[0])}" y="{_r(2 * h[1])}" z="{_r(2 * h[2])}"/>')
    struct += [f'  <volume name="{wlv}">', f'   <materialref ref="{model.world["material"]}"/>', f'   <solidref ref="{wsolid}"/>']
    for p in children.get(None, []):
        struct += physvol(p, "   ")
    struct += aux(world_step) + ["  </volume>"]
    with open(path, "w", encoding="utf-8") as f:
        f.write('<?xml version="1.0" encoding="UTF-8"?>\n'
                '<!-- written by Accelotl: the geometry as simulated (lengths mm, angles deg, densities g/cm3).\n'
                '     Every material is defined in full; those named G4_* as Geant4 builds its NIST materials.' +
                ('\n     ROOT-compatible: Geant4 solids ROOT does not read are written as the same shapes made of others. -->\n' if root else ' -->\n') +
                '<gdml xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
                'xsi:noNamespaceSchemaLocation="http://service-spi.web.cern.ch/service-spi/app/releases/GDML/schema/gdml.xsd">\n')
        for tag, lines in (("define", define), ("materials", mat_out), ("solids", solids_out), ("structure", struct)):
            f.write(f" <{tag}>\n")
            for ln in lines:
                f.write(ln + "\n")
            f.write(f" </{tag}>\n")
        f.write(f' <setup name="Default" version="1.0">\n  <world ref="{wlv}"/>\n </setup>\n</gdml>\n')
    notes = []
    if nist_used:
        notes.append(f"{len(nist_used)} NIST material(s) written in full as Geant4 builds them ({comp['geant4'].strip('$').replace('Name: ', '')}; "
                     f"{', '.join(nist_used[:4])}{', …' if len(nist_used) > 4 else ''}): composition with isotopes, density, state, "
                     "temperature, pressure, mean excitation energy, so other programs (ROOT) read them too")
    if root:
        dev = root_counts.pop("_dev", None)
        conv = ", ".join(f"{n} {w}" for w, n in sorted(root_counts.items()))
        notes.append("ROOT-compatible: " + (conv if conv else "nothing needed converting") +
                     (f" (largest measured deviation of the facets {dev:.2g} mm)" if dev else "") +
                     "; Geant4 reads this file too, building the same shapes")
    notes.append("not in GDML: fields, beam, triggers, physics list (step limits and sensitive parts are written as "
                 "<auxiliary> tags, which Geant4 does not apply by itself)")
    ntess = sum(1 for p in vols if "_g4" not in model.solids[p.solid] and model.solids[p.solid].get("kind") == "tessellated")
    if ntess:
        notes.append(f"{ntess} meshed part(s) written as their simulation meshes")
    facets = sum(len(model.solids[k]["_mesh"].faces) // 3 for k in solid_names
                 if "_g4" not in model.solids[k] and model.solids[k].get("kind") == "tessellated")
    if facets > 200000:
        notes.append(f"{facets:,} facets ({os.path.getsize(path) / 1e6:.0f} MB): GDML readers (Geant4's uses Xerces-C) need "
                     "several GB of memory for files this large")
    return {"volumes": len(vols), "solids": len(set(solid_names.values())), "notes": notes}
