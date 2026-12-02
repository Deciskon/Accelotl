"""Mesh files besides STL: 3MF, OBJ and PLY, read and written in pure Python (standard library).

A mesh file gives one or more parts (MeshPart: path, name, mesh, transform, color):
- 3MF: every build item (components expanded), named after its object, placed with its transform (an object used
  twice shares its mesh); the file's unit is applied (millimetres in Accelotl); base-material colours are read;
- OBJ: every object (`o`), else every group (`g`); polygons are split into triangles (fans); units= like STL;
- PLY: one mesh (ASCII or binary, either byte order); polygons split into triangles; units= like STL.
Written: OBJ (one object per part), 3MF (one object per part, with its colour) and PLY (one mesh; binary,
float64 vertices so no digits are lost, unlike STL's float32), all in millimetres and global coordinates.
"""
import array
import math
import re
import struct
import zipfile
import xml.etree.ElementTree as ET

from .cad import Mesh, _sanitize, weld
from .geom import I3, Transform

NS3MF = "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"
UNIT3MF = {"micron": 1e-3, "millimeter": 1.0, "centimeter": 10.0, "inch": 25.4, "foot": 304.8, "meter": 1000.0}


class MeshPart:
    """one part of a mesh file: its triangles (own frame) and where the file places them"""

    def __init__(self, path, name, mesh, transform, color, shape_key):
        self.path, self.name, self.mesh, self.transform, self.color, self.shape_key = path, name, mesh, transform, color, shape_key
        self.shape = None


def _unique(seen, name):
    n, k = name, 1
    while n in seen:
        k += 1
        n = f"{name}~{k}"
    seen.add(n)
    return n


def read(path, fmt, scale=1.0):
    """-> (parts, warnings)"""
    if fmt == "obj":
        return read_obj(path, scale)
    if fmt == "ply":
        return read_ply(path, scale)
    if fmt == "3mf":
        return read_3mf(path)
    raise ValueError(f"unknown mesh format {fmt}")


# --------------------------------------------------------------------------- OBJ

def read_obj(path, scale=1.0):
    verts, groups, order, warns = [], {}, [], []
    obj = grp = None
    polys = 0
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            s = line.split("#", 1)[0].strip()
            if not s:
                continue
            w = s.split()
            k = w[0]
            if k == "v":
                verts.append((float(w[1]) * scale, float(w[2]) * scale, float(w[3]) * scale))
            elif k == "o":
                obj = " ".join(w[1:]) or "object"
            elif k == "g":
                grp = " ".join(w[1:]) or "default"
            elif k == "f":
                idx = []
                for t in w[1:]:
                    i = int(t.split("/")[0])
                    idx.append(i - 1 if i > 0 else len(verts) + i)
                if len(idx) < 3:
                    continue
                polys += len(idx) > 3
                name = obj or grp or "mesh"
                if name not in groups:
                    groups[name] = []
                    order.append(name)
                groups[name].extend((idx[0], idx[j], idx[j + 1]) for j in range(1, len(idx) - 1))
    if not order:
        raise ValueError(f"{path}: no faces in the OBJ file")
    if polys:
        warns.append(f"{polys} polygons with more than 3 corners were split into triangles (fans from their first corner)")
    parts, seen = [], set()
    for name in order:
        tris = groups[name]
        used = sorted({i for t in tris for i in t})
        remap = {i: k for k, i in enumerate(used)}
        mesh = weld([verts[i] for i in used], [(remap[a], remap[b], remap[c]) for a, b, c in tris])
        path_ = [] if len(order) == 1 else [_unique(seen, _sanitize(name))]
        parts.append(MeshPart(path_, name, mesh, Transform(), None, f"obj#{len(parts)}"))
    return parts, warns


def write_obj(path, parts):
    """parts: [(name, Mesh, Transform)] -> one object per part, global coordinates, mm"""
    n = base = 0
    with open(path, "w", encoding="utf-8") as f:
        f.write("# written by Accelotl: the geometry as simulated, millimetres, global coordinates\n")
        for name, mesh, T in parts:
            oname = re.sub(r"\s+", "_", name)
            f.write(f"o {oname}\n")
            v, fa = mesh.vertices, mesh.faces
            for i in range(len(v) // 3):
                p = T.apply((v[3 * i], v[3 * i + 1], v[3 * i + 2]))
                f.write(f"v {p[0]!r} {p[1]!r} {p[2]!r}\n")
            for i in range(0, len(fa), 3):
                f.write(f"f {fa[i] + 1 + base} {fa[i + 1] + 1 + base} {fa[i + 2] + 1 + base}\n")
            base += len(v) // 3
            n += len(fa) // 3
    return n


# --------------------------------------------------------------------------- PLY

_PLY = {"char": "b", "int8": "b", "uchar": "B", "uint8": "B", "short": "h", "int16": "h", "ushort": "H", "uint16": "H",
        "int": "i", "int32": "i", "uint": "I", "uint32": "I", "float": "f", "float32": "f", "double": "d", "float64": "d"}


def read_ply(path, scale=1.0):
    with open(path, "rb") as f:
        data = f.read()
    end = data.find(b"end_header")
    if not data.startswith(b"ply") or end < 0:
        raise ValueError(f"{path}: not a PLY file")
    body = end + len(b"end_header")
    body += 2 if data[body:body + 2] == b"\r\n" else 1
    fmt, elements = None, []
    for line in data[:end].decode("ascii", errors="replace").splitlines():
        w = line.split()
        if not w:
            continue
        if w[0] == "format":
            fmt = w[1]
        elif w[0] == "element":
            elements.append((w[1], int(w[2]), []))
        elif w[0] == "property":
            if w[1] == "list":
                elements[-1][2].append(("list", _PLY[w[2]], _PLY[w[3]], w[4]))
            else:
                elements[-1][2].append(("scalar", _PLY[w[1]], w[2]))
    if fmt not in ("ascii", "binary_little_endian", "binary_big_endian"):
        raise ValueError(f"{path}: PLY format {fmt!r} is not supported")
    verts, tris, polys = [], [], 0
    if fmt == "ascii":
        tok = data[body:].split()
        pos = 0
        for name, count, props in elements:
            for _ in range(count):
                rec = {}
                for p in props:
                    if p[0] == "scalar":
                        rec[p[2]] = float(tok[pos])
                        pos += 1
                    else:
                        n = int(tok[pos])
                        rec[p[3]] = [int(x) for x in tok[pos + 1:pos + 1 + n]]
                        pos += 1 + n
                if name == "vertex":
                    verts.append((rec["x"] * scale, rec["y"] * scale, rec["z"] * scale))
                elif name == "face":
                    idx = rec.get("vertex_indices", rec.get("vertex_index"))
                    if idx and len(idx) >= 3:
                        polys += len(idx) > 3
                        tris.extend((idx[0], idx[j], idx[j + 1]) for j in range(1, len(idx) - 1))
    else:
        e = "<" if fmt == "binary_little_endian" else ">"
        pos = body
        for name, count, props in elements:
            if all(p[0] == "scalar" for p in props):
                st = struct.Struct(e + "".join(p[1] for p in props))
                names = [p[2] for p in props]
                if name == "vertex":
                    ix, iy, iz = names.index("x"), names.index("y"), names.index("z")
                    for rec in st.iter_unpack(data[pos:pos + st.size * count]):
                        verts.append((rec[ix] * scale, rec[iy] * scale, rec[iz] * scale))
                pos += st.size * count
                continue
            for _ in range(count):
                rec = {}
                for p in props:
                    if p[0] == "scalar":
                        (rec[p[2]],) = struct.unpack_from(e + p[1], data, pos)
                        pos += struct.calcsize(p[1])
                    else:
                        (n,) = struct.unpack_from(e + p[1], data, pos)
                        pos += struct.calcsize(p[1])
                        rec[p[3]] = struct.unpack_from(e + p[2] * n, data, pos)
                        pos += struct.calcsize(p[2]) * n
                if name == "vertex":
                    verts.append((rec["x"] * scale, rec["y"] * scale, rec["z"] * scale))
                elif name == "face":
                    idx = rec.get("vertex_indices", rec.get("vertex_index"))
                    if idx and len(idx) >= 3:
                        polys += len(idx) > 3
                        tris.extend((idx[0], idx[j], idx[j + 1]) for j in range(1, len(idx) - 1))
    if not tris:
        raise ValueError(f"{path}: no faces in the PLY file")
    warns = [f"{polys} polygons with more than 3 corners were split into triangles (fans from their first corner)"] if polys else []
    return [MeshPart([], "mesh", weld(verts, tris), Transform(), None, "ply#0")], warns


def write_ply(path, parts):
    """all parts as ONE mesh (PLY has no parts): binary little endian, float64 vertices, global coordinates, mm"""
    nv = sum(len(m.vertices) // 3 for _, m, _ in parts)
    nf = sum(len(m.faces) // 3 for _, m, _ in parts)
    with open(path, "wb") as f:
        f.write((f"ply\nformat binary_little_endian 1.0\ncomment written by Accelotl: the geometry as simulated, millimetres\n"
                 f"element vertex {nv}\nproperty double x\nproperty double y\nproperty double z\n"
                 f"element face {nf}\nproperty list uchar uint vertex_indices\nend_header\n").encode())
        for _, mesh, T in parts:
            v = mesh.vertices
            out = array.array("d")
            for i in range(len(v) // 3):
                out.extend(T.apply((v[3 * i], v[3 * i + 1], v[3 * i + 2])))
            if out.itemsize == 8 and struct.pack("=d", 1.0) != struct.pack("<d", 1.0):
                out.byteswap()
            f.write(out.tobytes())
        base = 0
        for _, mesh, _ in parts:
            fa = mesh.faces
            buf = bytearray()
            for i in range(0, len(fa), 3):
                buf += struct.pack("<BIII", 3, fa[i] + base, fa[i + 1] + base, fa[i + 2] + base)
            f.write(buf)
            base += len(mesh.vertices) // 3
    return nf


# --------------------------------------------------------------------------- 3MF

def _m3(text, scale):
    """a 3MF transform 'm00 m01 m02 m10 ... m32' (row vectors: p' = p M) -> (R, t, linear part) in Accelotl's form"""
    m = [float(x) for x in text.split()]
    if len(m) != 12:
        raise ValueError(f"3MF transform '{text}' does not have 12 numbers")
    L = (m[0], m[3], m[6], m[1], m[4], m[7], m[2], m[5], m[8])
    return L, (m[9] * scale, m[10] * scale, m[11] * scale)


def _is_rotation(L):
    P = [sum(L[3 * i + k] * L[3 * j + k] for k in range(3)) for i in range(3) for j in range(3)]
    det = (L[0] * (L[4] * L[8] - L[5] * L[7]) - L[1] * (L[3] * L[8] - L[5] * L[6]) + L[2] * (L[3] * L[7] - L[4] * L[6]))
    return all(abs(P[k] - I3[k]) < 1e-9 for k in range(9)) and det > 0


def read_3mf(path):
    warns = []
    with zipfile.ZipFile(path) as z:
        model = "3D/3dmodel.model"
        try:
            rels = ET.fromstring(z.read("_rels/.rels"))
            for r in rels:
                if r.get("Type", "").endswith("/3dmodel"):
                    model = r.get("Target", model).lstrip("/")
        except KeyError:
            pass
        root = ET.fromstring(z.read(model))
    ns = {"m": NS3MF}
    scale = UNIT3MF.get(root.get("unit", "millimeter"))
    if scale is None:
        raise ValueError(f"{path}: unknown 3MF unit {root.get('unit')!r}")
    res = root.find("m:resources", ns)
    if res is None:
        raise ValueError(f"{path}: no <resources> in the 3MF model")
    colors = {}
    for bm in res.findall("m:basematerials", ns):
        colors[bm.get("id")] = [b.get("displaycolor") for b in bm.findall("m:base", ns)]
    objects = {o.get("id"): o for o in res.findall("m:object", ns)}
    meshes = {}

    def color_of(o):
        pid, k = o.get("pid"), o.get("pindex", "0")
        c = (colors.get(pid) or [None])[int(k)] if pid in colors and int(k) < len(colors[pid]) else None
        if c and re.match(r"#[0-9A-Fa-f]{6}", c):
            return tuple(int(c[i:i + 2], 16) / 255 for i in (1, 3, 5))
        return None

    def mesh_of(oid):
        if oid not in meshes:
            me = objects[oid].find("m:mesh", ns)
            vs = me.find("m:vertices", ns)
            v = array.array("d")
            for x in vs:
                v.extend((float(x.get("x")) * scale, float(x.get("y")) * scale, float(x.get("z")) * scale))
            fa = array.array("I")
            for t in me.find("m:triangles", ns):
                fa.extend((int(t.get("v1")), int(t.get("v2")), int(t.get("v3"))))
            meshes[oid] = Mesh(v, fa)
        return meshes[oid]
    out = []                                          # (name, object id, linear L, t)

    def expand(oid, L, t, name, depth=0):
        if depth > 32:
            raise ValueError(f"{path}: components nested too deeply")
        o = objects.get(oid)
        if o is None:
            raise ValueError(f"{path}: object {oid} is not defined")
        nm = o.get("name") or name or f"object{oid}"
        if o.find("m:mesh", ns) is not None:
            out.append((nm, oid, L, t, color_of(o)))
            return
        comps = o.find("m:components", ns)
        for c in (comps if comps is not None else []):
            Lc, tc = _m3(c.get("transform"), scale) if c.get("transform") else (I3, (0.0, 0.0, 0.0))
            # p_world = L (Lc p + tc) + t
            L2 = tuple(sum(L[3 * i + k] * Lc[3 * k + j] for k in range(3)) for i in range(3) for j in range(3))
            t2 = tuple(sum(L[3 * i + k] * tc[k] for k in range(3)) + t[i] for i in range(3))
            expand(c.get("objectid"), L2, t2, nm, depth + 1)
    build = root.find("m:build", ns)
    for item in (build if build is not None else []):
        L, t = _m3(item.get("transform"), scale) if item.get("transform") else (I3, (0.0, 0.0, 0.0))
        expand(item.get("objectid"), L, t, None)
    if not out:
        raise ValueError(f"{path}: the 3MF build has no items")
    parts, seen, baked = [], set(), 0
    for nm, oid, L, t, col in out:
        mesh = mesh_of(oid)
        if _is_rotation(L):
            T, key = Transform(L, t), f"3mf#{oid}"
        else:                                          # scaled or mirrored: the triangles are transformed themselves
            v = mesh.vertices
            nv = array.array("d")
            for i in range(len(v) // 3):
                p = (v[3 * i], v[3 * i + 1], v[3 * i + 2])
                nv.extend(sum(L[3 * a + k] * p[k] for k in range(3)) + t[a] for a in range(3))
            det = (L[0] * (L[4] * L[8] - L[5] * L[7]) - L[1] * (L[3] * L[8] - L[5] * L[6]) + L[2] * (L[3] * L[7] - L[4] * L[6]))
            fa = mesh.faces if det > 0 else array.array("I", [x for i in range(0, len(mesh.faces), 3) for x in (mesh.faces[i], mesh.faces[i + 2], mesh.faces[i + 1])])
            mesh, T, key = Mesh(nv, fa), Transform(), f"3mf#{oid}@{len(parts)}"
            baked += 1
        path_ = [] if len(out) == 1 else [_unique(seen, _sanitize(nm))]
        parts.append(MeshPart(path_, nm, mesh, T, col, key))
    if baked:
        warns.append(f"{baked} item(s) with a scaling or mirroring transform: their triangles were transformed")
    return parts, warns


def write_3mf(path, parts):
    """parts: [(name, Mesh, Transform, color or None)] -> one object per part (global coordinates), millimetres"""
    def esc(s):
        return s.replace("&", "&amp;").replace("<", "&lt;").replace('"', "&quot;")
    body = ['<?xml version="1.0" encoding="UTF-8"?>',
            f'<model unit="millimeter" xml:lang="en-US" xmlns="{NS3MF}">',
            ' <metadata name="Application">Accelotl</metadata>', ' <resources>']
    cols = [c for *_, c in parts]
    if any(cols):
        body.append('  <basematerials id="1">' + "".join(
            f'<base name="m{k}" displaycolor="#{"".join(f"{max(0, min(255, round(x * 255))):02X}" for x in (c or (0.7, 0.7, 0.7))[:3])}"/>'
            for k, c in enumerate(cols)) + "</basematerials>")
    n = 0
    for k, (name, mesh, T, col) in enumerate(parts):
        v, fa = mesh.vertices, mesh.faces
        attrs = f' pid="1" pindex="{k}"' if any(cols) else ""
        body.append(f'  <object id="{k + 2}" type="model" name="{esc(name)}"{attrs}><mesh><vertices>')
        for i in range(len(v) // 3):
            p = T.apply((v[3 * i], v[3 * i + 1], v[3 * i + 2]))
            body.append(f'<vertex x="{p[0]!r}" y="{p[1]!r}" z="{p[2]!r}"/>')
        body.append("</vertices><triangles>")
        body.extend(f'<triangle v1="{fa[i]}" v2="{fa[i + 1]}" v3="{fa[i + 2]}"/>' for i in range(0, len(fa), 3))
        body.append("</triangles></mesh></object>")
        n += len(fa) // 3
    body.append(" </resources>")
    body.append(" <build>" + "".join(f'<item objectid="{k + 2}"/>' for k in range(len(parts))) + "</build>")
    body.append("</model>")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", '<?xml version="1.0" encoding="UTF-8"?>\n<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                   '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                   '<Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/></Types>')
        z.writestr("_rels/.rels", '<?xml version="1.0" encoding="UTF-8"?>\n<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Target="/3D/3dmodel.model" Id="rel0" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/></Relationships>')
        z.writestr("3D/3dmodel.model", "\n".join(body))
    return n
