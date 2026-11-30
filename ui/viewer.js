// Accelotl viewer geometry library: primitives in the G4beamline/Geant4 conventions, BSP CSG (csg.js's
// algorithm, Evan Wallace, MIT), feature edges, transparency handling, base64 meshes and a geometry
// cache that survives rebuilds.
// G4BL: builds three.js meshes from g4bl_viewer.py's scene JSON. Booleans are evaluated with a
// BSP CSG (csg.js's algorithm, Evan Wallace, MIT). window.G4BL = { build, describe, bounds }.
window.G4BL = (function () {
  const EPS = 1e-5, SEG_MM = 5, MIN_SEG = 24, MAX_SEG = 96, EDGE_DEG = 25;   // edges are drawn where faces meet at more than EDGE_DEG
  // ---- vectors / CSG ----
  function V(x, y, z) { this.x = x; this.y = y; this.z = z; }
  V.prototype = {
    clone() { return new V(this.x, this.y, this.z); }, negated() { return new V(-this.x, -this.y, -this.z); },
    plus(a) { return new V(this.x + a.x, this.y + a.y, this.z + a.z); }, minus(a) { return new V(this.x - a.x, this.y - a.y, this.z - a.z); },
    times(a) { return new V(this.x * a, this.y * a, this.z * a); }, dividedBy(a) { return new V(this.x / a, this.y / a, this.z / a); },
    dot(a) { return this.x * a.x + this.y * a.y + this.z * a.z; }, lerp(a, t) { return this.plus(a.minus(this).times(t)); },
    length() { return Math.sqrt(this.dot(this)); }, unit() { return this.dividedBy(this.length()); },
    cross(a) { return new V(this.y * a.z - this.z * a.y, this.z * a.x - this.x * a.z, this.x * a.y - this.y * a.x); },
  };
  function Vertex(pos, normal) { this.pos = pos; this.normal = normal; }
  Vertex.prototype = {
    clone() { return new Vertex(this.pos.clone(), this.normal.clone()); }, flip() { this.normal = this.normal.negated(); },
    interpolate(o, t) { return new Vertex(this.pos.lerp(o.pos, t), this.normal.lerp(o.normal, t)); },
  };
  function Plane(normal, w) { this.normal = normal; this.w = w; }
  Plane.fromPoints = (a, b, c) => { const n = b.minus(a).cross(c.minus(a)).unit(); return new Plane(n, n.dot(a)); };
  Plane.prototype = {
    clone() { return new Plane(this.normal.clone(), this.w); }, flip() { this.normal = this.normal.negated(); this.w = -this.w; },
    splitPolygon(polygon, coplanarFront, coplanarBack, front, back) {
      const COPLANAR = 0, FRONT = 1, BACK = 2, SPANNING = 3;
      let polygonType = 0; const types = [];
      for (const v of polygon.vertices) { const t = this.normal.dot(v.pos) - this.w, type = t < -EPS ? BACK : t > EPS ? FRONT : COPLANAR; polygonType |= type; types.push(type); }
      switch (polygonType) {
        case COPLANAR: (this.normal.dot(polygon.plane.normal) > 0 ? coplanarFront : coplanarBack).push(polygon); break;
        case FRONT: front.push(polygon); break;
        case BACK: back.push(polygon); break;
        case SPANNING: {
          const f = [], b = [], vs = polygon.vertices, n = vs.length;
          for (let i = 0; i < n; i++) {
            const j = (i + 1) % n, ti = types[i], tj = types[j], vi = vs[i], vj = vs[j];
            if (ti !== BACK) f.push(vi);
            if (ti !== FRONT) b.push(ti !== BACK ? vi.clone() : vi);
            if ((ti | tj) === SPANNING) { const t = (this.w - this.normal.dot(vi.pos)) / this.normal.dot(vj.pos.minus(vi.pos)); const v = vi.interpolate(vj, t); f.push(v); b.push(v.clone()); }
          }
          if (f.length >= 3) front.push(new Polygon(f, polygon.shared));
          if (b.length >= 3) back.push(new Polygon(b, polygon.shared));
        }
      }
    },
  };
  function Polygon(vertices, shared) { this.vertices = vertices; this.shared = shared; this.plane = Plane.fromPoints(vertices[0].pos, vertices[1].pos, vertices[2].pos); }
  Polygon.prototype = {
    clone() { return new Polygon(this.vertices.map(v => v.clone()), this.shared); },
    flip() { this.vertices.reverse().forEach(v => v.flip()); this.plane.flip(); },
  };
  function Node(polygons) { this.plane = null; this.front = null; this.back = null; this.polygons = []; if (polygons) this.build(polygons); }
  Node.prototype = {
    invert() { for (const p of this.polygons) p.flip(); this.plane.flip(); if (this.front) this.front.invert(); if (this.back) this.back.invert(); const t = this.front; this.front = this.back; this.back = t; },
    clipPolygons(polygons) {
      if (!this.plane) return polygons.slice();
      let front = [], back = [];
      for (const p of polygons) this.plane.splitPolygon(p, front, back, front, back);
      if (this.front) front = this.front.clipPolygons(front);
      back = this.back ? this.back.clipPolygons(back) : [];
      return front.concat(back);
    },
    clipTo(bsp) { this.polygons = bsp.clipPolygons(this.polygons); if (this.front) this.front.clipTo(bsp); if (this.back) this.back.clipTo(bsp); },
    allPolygons() { let ps = this.polygons.slice(); if (this.front) ps = ps.concat(this.front.allPolygons()); if (this.back) ps = ps.concat(this.back.allPolygons()); return ps; },
    build(polygons) {
      if (!polygons.length) return;
      if (!this.plane) this.plane = polygons[0].plane.clone();
      const front = [], back = [];
      for (const p of polygons) this.plane.splitPolygon(p, this.polygons, this.polygons, front, back);
      if (front.length) { if (!this.front) this.front = new Node(); this.front.build(front); }
      if (back.length) { if (!this.back) this.back = new Node(); this.back.build(back); }
    },
  };
  function csgUnion(pa, pb) { const a = new Node(pa), b = new Node(pb); a.clipTo(b); b.clipTo(a); b.invert(); b.clipTo(a); b.invert(); a.build(b.allPolygons()); return a.allPolygons(); }
  function csgSubtract(pa, pb) { const a = new Node(pa), b = new Node(pb); a.invert(); a.clipTo(b); b.clipTo(a); b.invert(); b.clipTo(a); b.invert(); a.build(b.allPolygons()); a.invert(); return a.allPolygons(); }
  function csgIntersect(pa, pb) { const a = new Node(pa), b = new Node(pb); a.invert(); b.clipTo(a); b.invert(); a.clipTo(b); b.clipTo(a); a.build(b.allPolygons()); a.invert(); return a.allPolygons(); }

  // ---- primitives (g4bl local frame: axis along z, centred) ----
  const DEG = Math.PI / 180;
  function poly(points) {   // a convex polygon from [x,y,z] points, consecutive duplicates dropped, flat normal
    const pts = [];
    for (const p of points) { const q = pts[pts.length - 1]; if (!q || Math.hypot(p[0] - q[0], p[1] - q[1], p[2] - q[2]) > 1e-9) pts.push(p); }
    while (pts.length > 1 && Math.hypot(pts[0][0] - pts[pts.length - 1][0], pts[0][1] - pts[pts.length - 1][1], pts[0][2] - pts[pts.length - 1][2]) < 1e-9) pts.pop();
    if (pts.length < 3) return null;
    const a = new V(...pts[0]), b = new V(...pts[1]), c = new V(...pts[2]), n = b.minus(a).cross(c.minus(a));
    if (n.length() < 1e-12) return null;
    const normal = n.unit();
    return new Polygon(pts.map(p => new Vertex(new V(...p), normal.clone())), null);
  }
  function push(list, points) { const p = poly(points); if (p) list.push(p); }
  const fullSegments = r => Math.min(MAX_SEG, Math.max(MIN_SEG, Math.round(2 * Math.PI * r / SEG_MM)));
  function segments(r, phi0, phi1) { return Math.max(4, Math.round(fullSegments(r) * (phi1 - phi0) / 360)); }
  // a surface of revolution: rings (z_k, rIn_k, rOut_k) from low to high z, phi0..phi1 (deg)
  function polycone(zs, rIn, rOut, phi0, phi1) {
    const out = [], full = phi1 - phi0 >= 360 - 1e-9, rMax = Math.max(...rOut), n = segments(rMax, phi0, phi1), m = zs.length;
    const ang = i => (phi0 + (phi1 - phi0) * i / n) * DEG;
    const P = (r, a, z) => [r * Math.cos(a), r * Math.sin(a), z];
    for (let k = 0; k + 1 < m; k++) for (let i = 0; i < n; i++) {
      const a0 = ang(i), a1 = ang(i + 1);
      push(out, [P(rOut[k], a0, zs[k]), P(rOut[k], a1, zs[k]), P(rOut[k + 1], a1, zs[k + 1]), P(rOut[k + 1], a0, zs[k + 1])]);
      if (rIn[k] > 0 || rIn[k + 1] > 0) push(out, [P(rIn[k], a1, zs[k]), P(rIn[k], a0, zs[k]), P(rIn[k + 1], a0, zs[k + 1]), P(rIn[k + 1], a1, zs[k + 1])]);
    }
    for (const [k, sign] of [[0, -1], [m - 1, 1]]) {   // the end caps, normal -z at the bottom, +z at the top
      if (rOut[k] <= 0) continue;
      if (rIn[k] > 0) {
        for (let i = 0; i < n; i++) { const a0 = ang(i), a1 = ang(i + 1), q = [P(rIn[k], a0, zs[k]), P(rOut[k], a0, zs[k]), P(rOut[k], a1, zs[k]), P(rIn[k], a1, zs[k])]; push(out, sign > 0 ? q : q.reverse()); }
      } else {
        const ring = []; for (let i = 0; i <= (full ? n - 1 : n); i++) ring.push(P(rOut[k], ang(i), zs[k]));
        const q = full ? ring : [[0, 0, zs[k]]].concat(ring);
        push(out, sign > 0 ? q : q.reverse());
      }
    }
    if (!full) for (const [a, sign] of [[phi0 * DEG, -1], [phi1 * DEG, 1]]) {   // the phi end faces
      for (let k = 0; k + 1 < m; k++) { const q = [P(rIn[k], a, zs[k]), P(rOut[k], a, zs[k]), P(rOut[k + 1], a, zs[k + 1]), P(rIn[k + 1], a, zs[k + 1])]; push(out, sign < 0 ? q : q.reverse()); }
    }
    return out;
  }
  function tubs(s) { return polycone([-s.length / 2, s.length / 2], [s.innerRadius, s.innerRadius], [s.outerRadius, s.outerRadius], s.initialPhi, s.finalPhi); }
  function box(s) {
    const h = [s.width / 2, s.height / 2, s.length / 2], out = [];
    const corner = i => [(i & 1 ? 1 : -1) * h[0], (i & 2 ? 1 : -1) * h[1], (i & 4 ? 1 : -1) * h[2]];
    for (const f of [[0, 4, 6, 2], [1, 3, 7, 5], [0, 1, 5, 4], [2, 6, 7, 3], [0, 2, 3, 1], [4, 5, 7, 6]]) push(out, f.map(corner));
    return out;
  }
  function sphere(s) {
    const out = [], phiFull = s.finalPhi - s.initialPhi >= 360 - 1e-9, thFull = s.initialTheta <= 1e-9 && s.finalTheta >= 180 - 1e-9;
    const n = segments(s.outerRadius, s.initialPhi, s.finalPhi), nt = Math.max(4, Math.round(fullSegments(s.outerRadius) / 2 * (s.finalTheta - s.initialTheta) / 180));
    const U = (th, ph) => [Math.sin(th) * Math.cos(ph), Math.sin(th) * Math.sin(ph), Math.cos(th)];
    const ang = i => (s.initialPhi + (s.finalPhi - s.initialPhi) * i / n) * DEG, tha = j => (s.initialTheta + (s.finalTheta - s.initialTheta) * j / nt) * DEG;
    const P = (r, th, ph) => U(th, ph).map(c => c * r);
    for (let j = 0; j < nt; j++) for (let i = 0; i < n; i++) {
      const t0 = tha(j), t1 = tha(j + 1), p0 = ang(i), p1 = ang(i + 1);
      push(out, [P(s.outerRadius, t0, p0), P(s.outerRadius, t1, p0), P(s.outerRadius, t1, p1), P(s.outerRadius, t0, p1)]);
      if (s.innerRadius > 0) push(out, [P(s.innerRadius, t0, p1), P(s.innerRadius, t1, p1), P(s.innerRadius, t1, p0), P(s.innerRadius, t0, p0)]);
    }
    if (!phiFull) for (const [ph, atStart] of [[s.initialPhi * DEG, true], [s.finalPhi * DEG, false]]) for (let j = 0; j < nt; j++) {
      const q = [P(s.innerRadius, tha(j), ph), P(s.outerRadius, tha(j), ph), P(s.outerRadius, tha(j + 1), ph), P(s.innerRadius, tha(j + 1), ph)]; push(out, atStart ? q.reverse() : q);
    }
    if (!thFull) for (const [th, atStart] of [[s.initialTheta * DEG, true], [s.finalTheta * DEG, false]]) for (let i = 0; i < n; i++) {
      const q = [P(s.innerRadius, th, ang(i)), P(s.outerRadius, th, ang(i)), P(s.outerRadius, th, ang(i + 1)), P(s.innerRadius, th, ang(i + 1))]; push(out, atStart ? q : q.reverse());
    }
    return out;
  }
  // an extrusion (BLCMDextrusion / G4ExtrudedSolid): polygon in xy, from z = -L/2 (scale1) to +L/2 (scale2)
  function earClip(pts) {   // triangles (index triples) of a simple counter-clockwise polygon
    const idx = pts.map((_, i) => i), tris = [];
    const cross = (a, b, c) => (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0]);
    const inside = (p, a, b, c) => cross(a, b, p) >= 0 && cross(b, c, p) >= 0 && cross(c, a, p) >= 0;
    let guard = 0;
    while (idx.length > 3 && guard++ < 10000) {
      let cut = false;
      for (let k = 0; k < idx.length; k++) {
        const i0 = idx[(k + idx.length - 1) % idx.length], i1 = idx[k], i2 = idx[(k + 1) % idx.length];
        const a = pts[i0], b = pts[i1], c = pts[i2];
        if (cross(a, b, c) <= 1e-12) continue;
        if (idx.some(j => j !== i0 && j !== i1 && j !== i2 && inside(pts[j], a, b, c))) continue;
        tris.push([i0, i1, i2]); idx.splice(k, 1); cut = true; break;
      }
      if (!cut) break;
    }
    if (idx.length === 3) tris.push([idx[0], idx[1], idx[2]]);
    return tris;
  }
  function extrusion(s) {
    let v = s.vertices.map(p => [p[0], p[1]]);
    let area = 0; for (let i = 0; i < v.length; i++) { const a = v[i], b = v[(i + 1) % v.length]; area += a[0] * b[1] - b[0] * a[1]; }
    if (area < 0) v = v.reverse();   // counter-clockwise in xy
    const z0 = -s.length / 2, z1 = s.length / 2, out = [];
    const lo = v.map(p => [p[0] * s.scale1, p[1] * s.scale1, z0]), hi = v.map(p => [p[0] * s.scale2, p[1] * s.scale2, z1]);
    for (const [i, j, k] of earClip(v)) { push(out, [hi[i], hi[j], hi[k]]); push(out, [lo[k], lo[j], lo[i]]); }
    for (let i = 0; i < v.length; i++) {
      const j = (i + 1) % v.length;
      push(out, [lo[i], lo[j], hi[j]]); push(out, [lo[i], hi[j], hi[i]]);
    }
    return out;
  }
  // a tessellatedsolid: flat vertex coordinates and flat triangle indices, in the element's frame
  // meshes may come as base64 (Accelotl: float32 vertices, uint32 faces) or as plain arrays (g4bl viewer)
  function b64(str, Type) { const bin = atob(str), u = new Uint8Array(bin.length); for (let i = 0; i < bin.length; i++) u[i] = bin.charCodeAt(i); return new Type(u.buffer); }
  function meshData(s) {
    if (!s._v) { s._v = s.vertices_b64 ? b64(s.vertices_b64, Float32Array) : s.vertices; s._f = s.faces_b64 ? b64(s.faces_b64, Uint32Array) : s.faces; delete s.vertices_b64; delete s.faces_b64; }
    return { v: s._v, f: s._f };
  }
  // the fast path for meshes: an INDEXED BufferGeometry straight from the mesh (no CSG polygons, no normals:
  // the material shades flat from the screen-space derivatives); 4x less GPU memory than one vertex per corner
  function meshGeometry(THREE, s) {
    const { v, f } = meshData(s), n = f.length / 3;
    let vol = 0;
    for (let i = 0; i < n; i++) {
      const a = 3 * f[3 * i], b = 3 * f[3 * i + 1], c = 3 * f[3 * i + 2];
      vol += (v[a] * (v[b + 1] * v[c + 2] - v[b + 2] * v[c + 1]) - v[a + 1] * (v[b] * v[c + 2] - v[b + 2] * v[c]) + v[a + 2] * (v[b] * v[c + 1] - v[b + 1] * v[c])) / 6;
    }
    const g = new THREE.BufferGeometry();
    g.setAttribute("position", new THREE.BufferAttribute(v instanceof Float32Array ? v : new Float32Array(v), 3));
    g.setIndex(new THREE.BufferAttribute(f instanceof Uint32Array ? f : new Uint32Array(f), 1));
    return { geometry: g, volume: vol, faces: n };
  }
  function tessellated(s) {
    const out = [], { v, f } = meshData(s);
    for (let i = 0; i + 2 < f.length; i += 3) push(out, [f[i], f[i + 1], f[i + 2]].map(j => [v[3 * j], v[3 * j + 1], v[3 * j + 2]]));
    return out;
  }
  // its feature edges from the index structure (featureEdges tests every edge against every polygon,
  // too slow for 10^4 facets): an edge is drawn unless its two triangles meet below thresholdDeg.
  // Typed arrays and integer keys only (no objects per vertex): fast enough for 10^6 triangles.
  function meshEdges(THREE, s, thresholdDeg) {
    const cosT = Math.cos(thresholdDeg * DEG), { v, f } = meshData(s), nV = v.length / 3, nT = f.length / 3;
    const N = new Float32Array(3 * nT), first = new Map(), out = [];
    for (let i = 0; i < nT; i++) {
      const a = 3 * f[3 * i], b = 3 * f[3 * i + 1], c = 3 * f[3 * i + 2];
      const ux = v[b] - v[a], uy = v[b + 1] - v[a + 1], uz = v[b + 2] - v[a + 2], wx = v[c] - v[a], wy = v[c + 1] - v[a + 1], wz = v[c + 2] - v[a + 2];
      const nx = uy * wz - uz * wy, ny = uz * wx - ux * wz, nz = ux * wy - uy * wx, L = Math.hypot(nx, ny, nz);
      if (L < 1e-12) { N[3 * i] = NaN; continue; }
      N[3 * i] = nx / L; N[3 * i + 1] = ny / L; N[3 * i + 2] = nz / L;
    }
    const line = (a, b) => out.push(v[3 * a], v[3 * a + 1], v[3 * a + 2], v[3 * b], v[3 * b + 1], v[3 * b + 2]);
    for (let i = 0; i < nT; i++) {
      if (Number.isNaN(N[3 * i])) continue;
      for (let k = 0; k < 3; k++) {
        const a = f[3 * i + k], b = f[3 * i + (k + 1) % 3], key = Math.min(a, b) * nV + Math.max(a, b), other = first.get(key);
        if (other === undefined) first.set(key, i);
        else {
          if (N[3 * other] * N[3 * i] + N[3 * other + 1] * N[3 * i + 1] + N[3 * other + 2] * N[3 * i + 2] < cosT) line(a, b);
          first.delete(key);
        }
      }
    }
    for (const [key, i] of first) { const a = Math.floor(key / nV), b = key - a * nV; line(a, b); }   // unmatched: an open surface's border
    const g = new THREE.BufferGeometry(); g.setAttribute("position", new THREE.Float32BufferAttribute(out, 3));
    return g;
  }
  function transformed(polys, R, t) {   // p' = R p + t (R row-major 3x3)
    const A = (v, w) => new V(R[0] * v.x + R[1] * v.y + R[2] * v.z + (w ? t[0] : 0), R[3] * v.x + R[4] * v.y + R[5] * v.z + (w ? t[1] : 0), R[6] * v.x + R[7] * v.y + R[8] * v.z + (w ? t[2] : 0));
    return polys.map(p => new Polygon(p.vertices.map(v => new Vertex(A(v.pos, true), A(v.normal, false))), p.shared));
  }
  function polygons(solid) {
    switch (solid.kind) {
      case "tubs": return tubs(solid);
      case "box": return box(solid);
      case "sphere": return sphere(solid);
      case "polycone": return polycone(solid.z, solid.innerRadius, solid.outerRadius, solid.initialPhi, solid.finalPhi);
      case "extrusion": return extrusion(solid);
      case "tessellated": return tessellated(solid);
      case "boolean": {
        const a = polygons(solid.a), b = transformed(polygons(solid.b), solid.rotation, solid.offset);
        if (!a.length) return b; if (!b.length) return a;
        return { union: csgUnion, subtraction: csgSubtract, intersection: csgIntersect }[solid.op](a, b);
      }
    }
    return [];
  }
  function geometry(THREE, polys) {   // flat-shaded, fan-triangulated
    const pos = [], nor = [];
    for (const p of polys) {
      const n = p.plane.normal, vs = p.vertices;
      for (let i = 1; i + 1 < vs.length; i++) for (const v of [vs[0], vs[i], vs[i + 1]]) { pos.push(v.pos.x, v.pos.y, v.pos.z); nor.push(n.x, n.y, n.z); }
    }
    const g = new THREE.BufferGeometry();
    g.setAttribute("position", new THREE.Float32BufferAttribute(pos, 3));
    g.setAttribute("normal", new THREE.Float32BufferAttribute(nor, 3));
    return g;
  }
  // Feature edges of a polygon soup: a piece of an edge is drawn unless a neighbouring polygon
  // lies across it at less than thresholdDeg. three.js's EdgesGeometry pairs edges by their end
  // points, so the T-junctions the BSP splits leave (a split face next to an unsplit one) come out
  // as unmatched edges drawn across flat faces. Here each edge is first cut at the vertices other
  // polygons have on it, and each piece is then tested by its midpoint: smooth if some neighbour
  // whose plane holds the edge, at an angle below the threshold, has the midpoint on its boundary.
  function featureEdges(THREE, polys, thresholdDeg) {
    const cosT = Math.cos(thresholdDeg * DEG), tol = 1e-4, out = [], seen = new Set(), nP = polys.length;
    const onBoundary = (p, m) => {
      const vs = p.vertices, n = vs.length;
      for (let i = 0; i < n; i++) {
        const a = vs[i].pos, ab = vs[(i + 1) % n].pos.minus(a), L2 = ab.dot(ab);
        if (L2 < 1e-18) continue;
        const t = Math.max(0, Math.min(1, m.minus(a).dot(ab) / L2));
        if (m.minus(a.plus(ab.times(t))).length() < tol) return true;
      }
      return false;
    };
    const key = (a, b) => { const ka = [a.x, a.y, a.z].map(c => Math.round(c * 1000) + 0).join(","), kb = [b.x, b.y, b.z].map(c => Math.round(c * 1000) + 0).join(","); return ka < kb ? ka + "|" + kb : kb + "|" + ka; };
    for (let k = 0; k < nP; k++) {
      const p = polys[k], vs = p.vertices, n = vs.length;
      for (let i = 0; i < n; i++) {
        const a = vs[i].pos, b = vs[(i + 1) % n].pos, d = b.minus(a), L2 = d.dot(d);
        if (L2 < 1e-18) continue;
        const cands = [];   // polygons whose plane holds the whole edge: coplanar neighbours and faces meeting it
        for (let j = 0; j < nP; j++) {
          if (j === k) continue;
          const q = polys[j].plane;
          if (Math.abs(q.normal.dot(a) - q.w) < tol && Math.abs(q.normal.dot(b) - q.w) < tol) cands.push(j);
        }
        const ts = [0, 1];   // cut the edge where a candidate's vertex lies on it (T-junctions)
        for (const j of cands) for (const v of polys[j].vertices) {
          const t = v.pos.minus(a).dot(d) / L2;
          if (t > 1e-6 && t < 1 - 1e-6 && v.pos.minus(a.plus(d.times(t))).length() < tol) ts.push(t);
        }
        ts.sort((x, y) => x - y);
        for (let s = 0; s + 1 < ts.length; s++) {
          if (ts[s + 1] - ts[s] < 1e-6) continue;
          const m = a.plus(d.times((ts[s] + ts[s + 1]) / 2));
          let smooth = false;
          for (const j of cands) { if (polys[j].plane.normal.dot(p.plane.normal) >= cosT && onBoundary(polys[j], m)) { smooth = true; break; } }
          if (smooth) continue;
          const pa = a.plus(d.times(ts[s])), pb = a.plus(d.times(ts[s + 1])), kk = key(pa, pb);
          if (seen.has(kk)) continue;   // the same piece seen from the face across
          seen.add(kk); out.push(pa.x, pa.y, pa.z, pb.x, pb.y, pb.z);
        }
      }
    }
    const g = new THREE.BufferGeometry(); g.setAttribute("position", new THREE.Float32BufferAttribute(out, 3));
    return g;
  }
  function volume(polys) {   // signed volume by the divergence theorem (checks closedness/orientation)
    let v = 0;
    for (const p of polys) { const vs = p.vertices; for (let i = 1; i + 1 < vs.length; i++) v += vs[0].pos.dot(vs[i].pos.cross(vs[i + 1].pos)) / 6; }
    return v;
  }
  function label(THREE, text, sizeMm, color) {
    const c = document.createElement("canvas"), g = c.getContext("2d"), font = "500 48px 'IBM Plex Mono', ui-monospace, monospace";
    g.font = font; const w = Math.ceil(g.measureText(text).width) + 24;
    c.width = w; c.height = 64; g.font = font; g.textBaseline = "middle"; g.fillStyle = color; g.fillText(text, 12, 34);
    const tex = new THREE.CanvasTexture(c); tex.minFilter = THREE.LinearFilter;
    const s = new THREE.Sprite(new THREE.SpriteMaterial({ map: tex, transparent: true, depthTest: false }));
    s.scale.set(sizeMm * w / 64, sizeMm, 1); s.userData = { text, sizeMm, color }; return s;
  }
  function matrix(THREE, R, t) { return new THREE.Matrix4().set(R[0], R[1], R[2], t[0], R[3], R[4], R[5], t[1], R[6], R[7], R[8], t[2], 0, 0, 0, 1); }

  // build(scene, THREE, { colors: {fg, muted, accent, plane} }) -> { group, items, extras, lights }
  // items: one per placement {p, mesh, edges, geometry, color:[r,g,b,a]}; a placement without a
  // shape or invisible in g4bl gets a marker (axes) instead of a mesh.
  function build(scene, THREE, opts) {
    const colors = opts.colors, group = new THREE.Group(), items = [], cache = opts.cache || {};   // opts.cache: solid key -> geometry, kept across rebuilds
    const lights = [new THREE.HemisphereLight(0xffffff, 0x666666, 0.75), new THREE.DirectionalLight(0xffffff, 0.55)];
    lights[1].position.set(1, 2, -1.5); group.add(...lights);
    const extras = { markers: new THREE.Group(), beams: new THREE.Group(), zplanes: new THREE.Group(), labels: [] };
    group.add(extras.markers, extras.beams, extras.zplanes);
    for (const p of scene.placements) {
      const item = { p, mesh: null, edges: null, color: p.color, marker: null };
      const M = matrix(THREE, p.rotation, p.position);
      if (p.solid && p.color) {
        if (!cache[p.solid]) {
          const solid = scene.solids[p.solid];
          if (solid.kind === "tessellated") { const mg = meshGeometry(THREE, solid); cache[p.solid] = { geometry: mg.geometry, edges: meshEdges(THREE, solid, EDGE_DEG), volume: mg.volume, faces: mg.faces }; }
          else { const polys = polygons(solid); cache[p.solid] = { geometry: geometry(THREE, polys), edges: featureEdges(THREE, polys, EDGE_DEG), volume: volume(polys), faces: polys.length }; }
        }
        const g = cache[p.solid], [r, gg, b, a] = p.color;
        // flat shading from the screen-space derivatives (works without normals, so meshes stay indexed);
        // no specular light: looks like the diffuse (Lambert) shading
        const mat = new THREE.MeshPhongMaterial({ color: new THREE.Color(r, gg, b), side: THREE.DoubleSide, flatShading: true, specular: 0x000000, shininess: 0 });
        item.mesh = new THREE.Mesh(g.geometry, mat); item.mesh.matrixAutoUpdate = false; item.mesh.matrix.copy(M); item.mesh.userData.item = item;
        item.edges = new THREE.LineSegments(g.edges, new THREE.LineBasicMaterial({ color: new THREE.Color(colors.edge), transparent: true, opacity: 0.45, depthWrite: false }));
        item.edges.matrixAutoUpdate = false; item.edges.matrix.copy(M);
        item.volume = g.volume; item.faces = g.faces; setOpacity(THREE, item, a);
        group.add(item.mesh, item.edges);
      } else {
        const axes = new THREE.AxesHelper(scene.marker_mm); axes.matrixAutoUpdate = false; axes.matrix.copy(M);
        const l = label(THREE, p.name, scene.marker_mm / 4, colors.muted); l.position.set(p.position[0], p.position[1] + scene.marker_mm / 3, p.position[2]);
        const pick = new THREE.Mesh(new THREE.SphereGeometry(scene.marker_mm / 3, 8, 6), new THREE.MeshBasicMaterial({ visible: false }));
        pick.position.set(...p.position); pick.userData.item = item;
        item.marker = new THREE.Group(); item.marker.add(axes, l, pick); extras.markers.add(item.marker); extras.labels.push(l);
        item.mesh = pick;
      }
      items.push(item);
    }
    for (const b of scene.beams) {
      const dir = new THREE.Vector3(...b.direction), origin = new THREE.Vector3(...b.position);
      const color = b.kind === "reference" ? colors.accent : colors.beam;
      const arrow = new THREE.ArrowHelper(dir, origin, scene.beam_arrow_mm, new THREE.Color(color), scene.beam_arrow_mm / 5, scene.beam_arrow_mm / 10);
      const l = label(THREE, b.kind + (b.type ? " " + b.type : ""), 8, color); l.position.copy(origin).addScaledVector(dir, scene.beam_arrow_mm).add(new THREE.Vector3(0, 10, 0));
      const pick = new THREE.Mesh(new THREE.CylinderGeometry(6, 6, scene.beam_arrow_mm, 8), new THREE.MeshBasicMaterial({ visible: false }));
      pick.position.copy(origin).addScaledVector(dir, scene.beam_arrow_mm / 2); pick.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), dir.clone().normalize());
      pick.userData.item = { p: { name: b.kind, info: b.info, group: "beams" }, mesh: pick };
      extras.beams.add(arrow, l, pick); extras.labels.push(l);
    }
    const H = scene.zplane_half_mm;
    for (const zn of scene.zplanes) {
      const mat = new THREE.LineBasicMaterial({ color: new THREE.Color(colors.plane), transparent: true, opacity: 0.7 });
      zn.z.forEach((z, i) => {
        const loop = new THREE.LineLoop(new THREE.BufferGeometry().setFromPoints([[-H, -H], [H, -H], [H, H], [-H, H]].map(([x, y]) => new THREE.Vector3(x, y, z))), mat);
        extras.zplanes.add(loop);
        if (i === 0 || i === zn.z.length - 1) { const l = label(THREE, "z = " + +z.toFixed(2) + " mm", 6, colors.muted); l.position.set(0, H + 8, z); extras.zplanes.add(l); extras.labels.push(l); }
      });
      if (zn.z.length) {
        const pick = new THREE.Mesh(new THREE.BoxGeometry(2 * H, 2 * H, Math.max(1, Math.max(...zn.z) - Math.min(...zn.z))), new THREE.MeshBasicMaterial({ visible: false }));
        pick.position.set(0, 0, (Math.max(...zn.z) + Math.min(...zn.z)) / 2); pick.userData.item = { p: { name: zn.name, info: zn.info, group: "zplanes" }, mesh: pick };
        extras.zplanes.add(pick);
      }
    }
    if (scene.tracks) {   // optional trajectories (g4bl_viewer.py --tracks): one line per track, own colour
      extras.tracks = new THREE.Group(); group.add(extras.tracks);
      scene.tracks.forEach((t, i) => {
        const line = new THREE.Line(new THREE.BufferGeometry().setFromPoints(t.points.map(q => new THREE.Vector3(q[0], q[1], q[2]))),
                                    new THREE.LineBasicMaterial({ color: new THREE.Color().setHSL((i * 0.618034) % 1, 0.85, 0.5) }));
        extras.tracks.add(line);
      });
    }
    return { group, items, extras, lights };
  }
  function bounds(THREE, items) {   // the bounding box of the drawn meshes (mm)
    const box = new THREE.Box3();
    for (const it of items) if (it.mesh && it.mesh.visible !== false) { it.mesh.updateMatrixWorld(true); box.expandByObject(it.mesh); }
    return box;
  }
  // Transparency (three.js r128 has no order-independent transparency): a see-through solid
  // writes no depth, so see-through solids never hide each other, and a closed outward-oriented
  // one (positive signed volume) draws its front faces only, since DoubleSide blends its back and
  // front faces in triangle order, which flips with the view; opaque solids stay DoubleSide with
  // depth writes. Use setOpacity for every opacity change.
  function setOpacity(THREE, item, a) {
    const m = item.mesh.material, t = a < 0.999, side = t && item.volume > 0 ? THREE.FrontSide : THREE.DoubleSide;
    m.opacity = a; m.transparent = t; m.depthWrite = !t;
    if (m.side !== side) { m.side = side; m.needsUpdate = true; }
  }
  // renderer.setTransparentSort(G4BL.transparentSort(THREE, camera)): the transparent pass sorted
  // back to front by the view depth of each object's bounding-sphere centre instead of r128's
  // object origin, which every part of a CAD assembly (one common placement) and every solid
  // placed off its centre shares or misplaces. Same order as r128's for centred geometries.
  function transparentSort(THREE, camera) {
    const c = new THREE.Vector3();
    function depth(o) {
      const g = o.geometry, e = camera.matrixWorld.elements;
      if (g && !g.boundingSphere && g.computeBoundingSphere) g.computeBoundingSphere();
      if (g && g.boundingSphere) c.copy(g.boundingSphere.center); else c.set(0, 0, 0);
      c.applyMatrix4(o.matrixWorld);
      return -((c.x - e[12]) * e[8] + (c.y - e[13]) * e[9] + (c.z - e[14]) * e[10]);
    }
    return (a, b) => (a.groupOrder - b.groupOrder) || (a.renderOrder - b.renderOrder) || (depth(b.object) - depth(a.object)) || (a.id - b.id);
  }
  function describe(item) { return (item.p.info || [item.p.name]).join("\n"); }
  return { build, bounds, describe, polygons, volume, featureEdges, label, matrix, setOpacity, transparentSort, meshData };
})();
