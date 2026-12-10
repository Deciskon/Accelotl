// Accelotl GUI. Three tabs:
//   Projects:   every project (.acc file) in the user's folders, with pin, archive, trash and details; import of
//               a STEP/STL/GDML file as a new project, exports of the open project; the open project's CAD files
//               with their measured accuracy, change detection and version locks.
//   GUI:        the open project's 3D view (built by viewer.js from the compiled scene). Selection works like a file
//               explorer (list: Ctrl+click adds, Shift+click selects a range; view: Shift+click adds,
//               Ctrl+click isolates). Moving, rotating, material, geometry mode and exclusion become
//               PENDING changes, previewed in the view. Measurements use the exact CAD geometry (server).
//   Code:       the .acc source; pending changes are shown as Before / After with the changed lines
//               highlighted, and are written to the file only when kept (all, or one by one);
(function () {
  "use strict";
  const TOKEN = window.ACCELOTL_TOKEN;
  const $ = id => document.getElementById(id);
  const css = n => getComputedStyle(document.documentElement).getPropertyValue(n).trim();
  const esc = s => String(s).replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const num = (x, d = 4) => (Math.abs(x) < 10 ** -d / 2 ? 0 : +x.toFixed(d));
  const f4 = x => num(x, 4).toFixed(4);
  // file formats: CAD (exact B-rep or triangles), GDML, G4beamline
  const FORMAT_EXT = { step: [".step", ".stp"], iges: [".igs", ".iges"], brep: [".brep", ".brp"], stl: [".stl"], "3mf": [".3mf"], obj: [".obj"], ply: [".ply"],
                       gdml: [".gdml"], g4bl: [".g4bl"] };
  const CAD_KINDS = ["step", "iges", "brep", "stl", "3mf", "obj", "ply"];
  const MESH_FILE = new Set(["stl", "3mf", "obj", "ply"]);          // triangles as they are (no exact geometry)
  const UNITLESS = new Set(["stl", "obj", "ply"]);                   // files without a unit: units= is asked
  const formatOf = name => { const e = (name.match(/\.[^.]+$/) || [""])[0].toLowerCase(); return Object.keys(FORMAT_EXT).find(k => FORMAT_EXT[k].includes(e)) || null; };

  async function api(path, body) {
    const opt = body === undefined ? {} : { method: "POST", headers: { "Content-Type": "application/json", "X-Accelotl-Token": TOKEN }, body: JSON.stringify(body) };
    const r = await fetch(path, opt);
    let data;
    try { data = await r.json(); } catch (e) {
      if (r.ok) throw new Error(`the browser could not read the server's answer to ${path} (${e && e.message || e})`);
      data = { error: r.statusText };
    }
    if (!r.ok) { const e = new Error(data.error || r.statusText); e.status = r.status; throw e; }
    return data;
  }
  // the project's state; its meshes arrive as one binary block (a large model's meshes as JSON text are more than
  // a browser can read), viewed as typed arrays that go to the GPU as they are
  async function getState() {
    const st = await api("/api/state?bin=1");
    const sc = st.scene;
    if (sc && sc.mesh_blob) {
      // in 2 MB pieces, 6 at a time, each checked for its length and asked again if it arrived short (a large answer
      // can be cut short on its way, e.g. through port forwarding, and a browser may not notice)
      const total = sc.mesh_bytes, PART = 2 << 20, buf = new ArrayBuffer(total), all = new Uint8Array(buf);
      const starts = []; for (let a = 0; a < total; a += PART) starts.push(a);
      let done = 0, next = 0;
      const one = async a => {
        const b = Math.min(total, a + PART);
        for (let tries = 1; ; tries++) {
          let r = null, got = null;
          try { r = await fetch(`/api/meshes?id=${sc.mesh_blob}&start=${a}&end=${b}`); if (r.ok) got = new Uint8Array(await r.arrayBuffer()); } catch (e) { got = null; }
          if (got && got.length === b - a) { all.set(got, a); break; }
          if ((r && r.status === 404) || tries >= 6)
            throw new Error(`the meshes could not be loaded (bytes ${a}–${b}: ${r ? r.status + " " + r.statusText : "no answer"}${got ? `, ${got.length} bytes arrived` : ""}): reload the page`);
        }
        done += b - a;
        if (!$("loading").hidden) $("loadingText").textContent = `loading the meshes… ${Math.round(100 * done / total)} % of ${(total / 1e6).toFixed(0)} MB`;
      };
      await Promise.all([0, 1, 2, 3, 4, 5].map(async () => { while (next < starts.length) await one(starts[next++]); }));
      for (const s of Object.values(sc.solids)) if (s.bin_v !== undefined) {
        s.vertices = new Float32Array(buf, s.bin_v, s.nv * 3); s.faces = new Uint32Array(buf, s.bin_f, s.nf * 3);
        delete s.bin_v; delete s.bin_f;
      }
      delete sc.mesh_blob; delete sc.mesh_bytes;
    }
    return st;
  }
  let toastTimer = null;
  function toast(msg, err) {
    const t = $("toast"); t.textContent = msg; t.className = "toast" + (err ? " err" : ""); t.hidden = false;
    clearTimeout(toastTimer); toastTimer = setTimeout(() => { t.hidden = true; }, err ? 8000 : 3500);
  }
  function store(key, value) { try { if (value === undefined) return localStorage.getItem(key); localStorage.setItem(key, value); } catch (e) { return null; } return null; }

  const S = {
    text: "", saved: "", mtime: null, path: "", config: {}, scene: null, solids: {},
    pending: [], proposal: null, review: null,
    sel: new Set(), primary: null, anchor: null, listOrder: [],          // selection (view state)
    hidden: new Set(), isolated: null, opacity: new Map(), showHidden: false, collapsed: new Set(),
    dirty: false, codeView: "editor", nist: null, compileSeq: 0, importChanged: new Set(), externalWarned: false, tab: "sim",
  };
  const dirtyBlock = () => { if (S.dirty) { toast("Save (Ctrl+S) or undo your code edits first: changes from the 3D view are computed against the saved file.", true); return true; } return false; };

  // ============================================================ tabs
  function setTab(name) {
    for (const b of document.querySelectorAll(".tabs button")) b.setAttribute("aria-selected", b.dataset.tab === name);
    for (const t of ["sim", "code", "projects"]) $("tab-" + t).hidden = t !== name;
    S.tab = name;
    if (name === "sim") V.resize();
    if (name === "code") renderCode();
    if (name === "projects") { renderCad(); loadProjects(); }
  }
  for (const b of document.querySelectorAll(".tabs button")) b.addEventListener("click", () => setTab(b.dataset.tab));

  // ============================================================ 3D view
  const V = { items: new Map(), geomCache: {}, built: null, first: true };
  const FAR = 1e12;
  const section = { active: false, handles: true, drag: null, justDragged: false };
  function initView() {
    const canvas = $("c");
    const renderer = V.renderer = new THREE.WebGLRenderer({ canvas, antialias: true, logarithmicDepthBuffer: true });
    renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
    renderer.localClippingEnabled = true;
    const scene = V.scene3 = new THREE.Scene();
    const camera = V.camera = new THREE.PerspectiveCamera(38, 1, 0.05, 50000);
    const controls = V.controls = new THREE.OrbitControls(camera, canvas); controls.enableDamping = true; controls.dampingFactor = 0.12;
    renderer.setTransparentSort(G4BL.transparentSort(THREE, camera));
    V.resize = () => { const w = canvas.clientWidth, h = canvas.clientHeight; if (!w || !h) return; renderer.setSize(w, h, false); camera.aspect = w / h; camera.updateProjectionMatrix(); };
    new ResizeObserver(V.resize).observe(canvas);
    section.plane = new THREE.Plane(new THREE.Vector3(0, 0, 1), FAR);
    section.pivot = new THREE.Vector3(); section.n = new THREE.Vector3(0, 0, 1); section.u = new THREE.Vector3(1, 0, 0); section.v = new THREE.Vector3(0, 1, 0);
    V.clipPlanes = [section.plane];
    V.capGroup = new THREE.Group(); V.capGroup.visible = false; scene.add(V.capGroup);
    buildSectionGizmo();
    V.proxy = new THREE.Object3D(); scene.add(V.proxy);
    V.tc = new THREE.TransformControls(camera, canvas);
    V.tc.setSpace("world"); V.tc.setSize(0.9);
    V.tc.addEventListener("dragging-changed", e => { controls.enabled = !e.value; });
    V.tc.addEventListener("mouseDown", gizmoDown);
    V.tc.addEventListener("objectChange", gizmoChange);
    V.tc.addEventListener("mouseUp", gizmoUp);
    scene.add(V.tc);
    MZ.group = new THREE.Group(); scene.add(MZ.group);
    MZ.temp = new THREE.Group(); scene.add(MZ.temp);
    applyTheme();
    (function animate(now) {
      requestAnimationFrame(animate); stepFlight(now || 0); controls.update(); sectionFrame(); measureFrame(); renderer.render(scene, camera);
    })();
    bindViewEvents(); bindEditEvents();
  }
  const colors = () => ({ fg: css("--fg"), muted: css("--muted"), accent: css("--accent"), plane: css("--plane"), beam: css("--beam"), edge: css("--edge") });
  function applyTheme() { if (V.scene3) V.scene3.background = new THREE.Color(css("--bg")); }
  matchMedia("(prefers-color-scheme: dark)").addEventListener("change", applyTheme);

  function matrixOf(R, t) { return G4BL.matrix(THREE, R, t); }
  function transformOf(d) { return matrixOf(d.rotation, d.position); }
  function setItemMatrix(it, M) {
    V.sectionStale = true;                         // caps follow moved parts (sectionFrame)
    it.mesh.matrix.copy(M); it.mesh.matrixWorldNeedsUpdate = true;
    if (it.edges) { it.edges.matrix.copy(M); it.edges.matrixWorldNeedsUpdate = true; }
  }
  function matToOp(m) { const e = m.elements; return { rotation: [e[0], e[4], e[8], e[1], e[5], e[9], e[2], e[6], e[10]], position: [e[12], e[13], e[14]] }; }
  const realItem = it => (it && it.p && it.p.id !== undefined && V.items.get(it.p.id) === it && !it.marker ? it : null);

  // the scene from the server: merge solids (content-addressed keys), rebuild the meshes, re-apply previews
  function loadScene(sc) {
    for (const k of Object.keys(sc.solids || {})) S.solids[k] = sc.solids[k];
    const keep = new Set([...(sc.solid_keys || Object.keys(sc.solids || {})),                     // and those pending previews use
                          ...[...E.ghosts.values()].map(g => g.placement.solid), ...[...E.shapes.values()].map(c => c.key)]);
    for (const k of Object.keys(S.solids)) if (!keep.has(k)) {
      delete S.solids[k];
      const g = V.geomCache[k]; if (g) { g.geometry.dispose(); if (g.edges) g.edges.dispose(); delete V.geomCache[k]; }
    }
    S.scene = Object.assign({}, sc, { solids: S.solids });
    for (const p of S.scene.placements) { if (p.ownColor === undefined) p.ownColor = p.color; p.color = dispColor(p); }
    rebuild();
    if (J.data && J.data.length) renderTracks();
    buildFields();
    renderPanelStatic(); renderList(); showSelected(); renderStatus(); updatePendingUI(); updateIso();
    if (S.tab === "projects") renderCad();
    if (S.tab === "code") renderCode();
  }
  function rebuild() {
    if (V.built) {
      V.scene3.remove(V.built.group);
      for (const it of V.built.items) { if (it.mesh && it.mesh.material) it.mesh.material.dispose(); if (it.edges) it.edges.material.dispose(); }
      for (const l of V.built.extras.labels) { l.material.map.dispose(); l.material.dispose(); }
    }
    if (V.tc.object) stopGizmo();
    V.built = G4BL.build(S.scene, THREE, { colors: colors(), cache: V.geomCache });
    V.scene3.add(V.built.group);
    V.items = new Map(V.built.items.filter(it => it.p.id !== undefined).map(it => [it.p.id, it]));
    for (const it of V.built.items) if (it.mesh.geometry && !it.marker && !it.mesh.geometry.boundingBox) it.mesh.geometry.computeBoundingBox();
    for (const op of S.pending) if (op.op === "move" && V.items.has(op.target)) setItemMatrix(V.items.get(op.target), matrixOf(op.rotation, op.position));
    E.built = null; rebuildGhosts(); refreshPreviews(); refreshShapes();
    attachSection();
    for (const id of [...S.sel]) if (!V.items.has(id)) S.sel.delete(id);
    if (S.primary && !V.items.has(S.primary)) S.primary = S.sel.size ? [...S.sel].pop() : null;
    if (S.isolated) { for (const id of [...S.isolated]) if (!V.items.has(id)) S.isolated.delete(id); if (!S.isolated.size) S.isolated = null; }
    applyVisibility();
    if (V.first) { V.first = false; V.camera.position.set(600, 400, -900); V.controls.target.set(0, 0, 0); home(true); }
    paintAll();
    $("loading").hidden = true;
  }

  // ---- visibility (view only): groups, hidden set, isolation
  const GROUPS = { solids: "solids", detectors: "detectors", beams: "beams", fields: "fields" };
  const shown = { solids: true, detectors: true, beams: true, fields: true };
  let edgesOn = true, xray = false, xrayOpacity = 0.25;
  const isVisible = p => {
    const excluded = !effective(p, "enabled");
    if (pendingRemoved(p.id)) return false;
    return (shown[p.group] !== false) && (!S.isolated || S.isolated.has(p.id)) && (S.showHidden || !S.hidden.has(p.id)) && (S.showHidden || !excluded || S.sel.has(p.id));
  };
  function applyVisibility() {
    if (!V.built) return;
    for (const it of V.built.items) {
      const p = it.p;
      if (p.id === undefined) continue;
      const on = isVisible(p);
      if (it.marker) it.marker.visible = on;
      else { it.mesh.visible = on; if (it.edges) it.edges.visible = on && edgesOn; }
      if (it.mesh && it.mesh.material && p.color && !it.marker) {
        const own = S.opacity.has(p.id), a = own ? S.opacity.get(p.id) : p.color[3] * (effective(p, "enabled") ? 1 : 0.35);
        G4BL.setOpacity(THREE, it, xray ? Math.min(a, xrayOpacity) : (section.active && !own ? 1 : a));
      }
    }
    V.built.extras.beams.visible = shown.beams && !S.isolated;
    if (F.group) F.group.visible = shown.fields && !S.isolated;
    sectionSync();
  }
  $("edges").addEventListener("click", () => { edgesOn = !edgesOn; $("edges").setAttribute("aria-pressed", edgesOn); applyVisibility(); });
  // colour by material (display only): the server sends each part's material colour along with its own colour
  S.byMaterial = store("accelotl-bymaterial") === "1";
  $("byMaterial").setAttribute("aria-pressed", S.byMaterial);
  $("byMaterial").addEventListener("click", () => {
    S.byMaterial = !S.byMaterial; store("accelotl-bymaterial", S.byMaterial ? "1" : "0"); $("byMaterial").setAttribute("aria-pressed", S.byMaterial);
    recolor();
  });
  // ---- colours: a pending change, else the part's own (its color=, the CAD file's, else its material's), or all
  // by material (view only)
  const toHex = c => "#" + c.slice(0, 3).map(x => Math.round(255 * Math.min(1, Math.max(0, x))).toString(16).padStart(2, "0")).join("");
  function parseColor(v) {               // "#rrggbb[aa]" or "r,g,b[,a]" -> [r, g, b, a], or null
    v = String(v).trim().replace(/^"|"$/g, "");
    const m = v.match(/^#?([0-9a-f]{6})([0-9a-f]{2})?$/i);
    if (m) return [0, 2, 4].map(i => parseInt(m[1].slice(i, i + 2), 16) / 255).concat(m[2] ? parseInt(m[2], 16) / 255 : 1);
    const n = v.split(",").map(Number);
    return (n.length === 3 || n.length === 4) && n.every(x => isFinite(x) && x >= 0 && x <= 1) ? (n.length === 3 ? n.concat(1) : n) : null;
  }
  function dispColor(p) {
    if (S.byMaterial && p.material_color) return p.material_color;
    const v = pendingValue(p.id, "color");
    if (v === null) return p.default_color || p.ownColor || p.color;
    if (v !== undefined) return parseColor(v) || p.ownColor || p.color;
    return p.ownColor || p.color;
  }
  function recolor() {
    if (!S.scene) return;
    for (const p of S.scene.placements) p.color = dispColor(p);
    if (V.built) for (const it of V.built.items) {
      if (!it.mesh || it.marker || !it.mesh.material || !it.mesh.material.color) continue;
      const c = it.p.color; it.mesh.material.color.setRGB(c[0], c[1], c[2]);
      if (it.section) it.section.cap.material.color.setRGB(0.82 * c[0], 0.82 * c[1], 0.82 * c[2]);
    }
    applyVisibility(); paintAll(); renderList();
  }
  // a colour (#rrggbb, keeping each part's opacity) or null (back to the default) for parts: pending edits of color=
  function setColor(ps, hex) {
    queueOps(ps.map(p => {
      if (hex === null) return p.color_set || pendingValue(p.id, "color") !== undefined ? { op: "unset", target: p.id, key: "color" } : null;
      const a = dispColor(p)[3], v = a < 0.999 ? hex + Math.round(255 * a).toString(16).padStart(2, "0") : hex;
      return { op: "set", target: p.id, key: "color", value: v };
    }).filter(Boolean));
  }
  // the colour popup: Qt's QColorDialog basic colours (the colour dialog of Geant4's Qt GUI), a spectrum, a hex field
  const CP = { onPick: null };
  for (let gg = 0; gg < 4; gg++) for (let r = 0; r < 4; r++) for (let b = 0; b < 3; b++) {
    const hex = "#" + [Math.floor(r * 255 / 3), Math.floor(gg * 255 / 3), Math.floor(b * 255 / 2)].map(x => x.toString(16).padStart(2, "0")).join("");
    const bt = document.createElement("button"); bt.type = "button"; bt.style.background = hex; bt.title = hex; bt.dataset.hex = hex;
    bt.addEventListener("click", () => pickColor(hex)); $("cpGrid").appendChild(bt);
  }
  function openColorPop(x, y, title, current, defLabel, onPick) {
    CP.onPick = onPick;
    $("cpTitle").textContent = title; $("cpHex").value = current || "";
    $("cpNative").value = /^#[0-9a-f]{6}$/i.test(current || "") ? current : "#888888";
    $("cpDefault").textContent = defLabel || "default";
    for (const b of $("cpGrid").children) b.classList.toggle("cur", b.dataset.hex === (current || "").toLowerCase());
    const pop = $("colorPop"); pop.hidden = false;
    pop.style.left = Math.max(4, Math.min(x, window.innerWidth - pop.offsetWidth - 6)) + "px";
    pop.style.top = Math.max(4, Math.min(y, window.innerHeight - pop.offsetHeight - 6)) + "px";
  }
  function pickColor(hex) { const f = CP.onPick; $("colorPop").hidden = true; if (f) f(hex); }
  const hexOk = v => { const m = String(v).trim().match(/^#?([0-9a-f]{6})$/i); return m ? "#" + m[1].toLowerCase() : null; };
  $("cpNative").addEventListener("input", () => { $("cpHex").value = $("cpNative").value; });
  $("cpNative").addEventListener("change", () => pickColor($("cpNative").value.toLowerCase()));
  $("cpApply").addEventListener("click", () => { const h = hexOk($("cpHex").value); if (h) pickColor(h); else toast("a colour is a hex code #rrggbb", true); });
  $("cpHex").addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); $("cpApply").click(); } });
  $("cpDefault").addEventListener("click", () => pickColor(null));
  $("xray").addEventListener("click", () => { xray = !xray; $("xray").setAttribute("aria-pressed", xray); applyVisibility(); });
  $("xrayOpacity").addEventListener("input", () => { xrayOpacity = +$("xrayOpacity").value / 100; $("vXray").textContent = xrayOpacity.toFixed(2); applyVisibility(); });
  $("vXray").textContent = xrayOpacity.toFixed(2);
  $("showHidden").addEventListener("click", () => { S.showHidden = !S.showHidden; $("showHidden").textContent = S.showHidden ? "hide hidden" : "show hidden"; applyVisibility(); renderList(); });
  for (const g in GROUPS) {
    const b = document.createElement("button"); b.type = "button"; b.textContent = GROUPS[g]; b.setAttribute("aria-pressed", "true");
    b.addEventListener("click", () => { shown[g] = !shown[g]; b.setAttribute("aria-pressed", shown[g]); applyVisibility(); });
    $("groups").appendChild(b);
  }
  function setHidden(ids, hide) {
    for (const id of ids) { if (hide) S.hidden.add(id); else S.hidden.delete(id); }
    if (!hide && S.isolated) for (const id of ids) S.isolated.add(id);     // "show" while isolated: add them to the view
    applyVisibility(); renderList(); updateIso();
  }
  function isolate(ids) {
    S.isolated = ids && ids.length ? new Set(ids) : null;
    applyVisibility(); renderList(); updateIso();
    if (S.isolated) flyToItems([...S.isolated].map(id => V.items.get(id)).filter(Boolean));
  }
  function toggleIsolate(id) {   // Ctrl+click: isolate this part; Ctrl+click it again: back to the full view
    if (S.isolated && S.isolated.size === 1 && S.isolated.has(id)) isolate(null); else isolate([id]);
  }
  function updateIso() {
    const n = S.isolated ? S.isolated.size : 0;
    $("isoChip").hidden = !n;
    if (n) $("isoText").textContent = n === 1 ? `isolated: ${shortName(V.items.get([...S.isolated][0]))}` : `isolated: ${n} parts`;
    updateSelBar();
  }
  $("isoExit").addEventListener("click", () => isolate(null));
  const shortName = it => !it ? "" : it.p.cad ? it.p.id.slice(it.p.cad.import.length + 1).split("/").pop() : it.p.id;

  // ---- camera
  function fitDistance(hw, hh) { const t = Math.tan(V.camera.fov / 2 * Math.PI / 180); return Math.max(hh / t, hw / (t * V.camera.aspect)) * 1.15; }
  const flight = { to: null };
  function flyTo(pos, target, instant) {
    if (instant) { V.camera.position.copy(pos); V.controls.target.copy(target); flight.to = null; return; }
    flight.from = { pos: V.camera.position.clone(), target: V.controls.target.clone() }; flight.to = { pos, target }; flight.t0 = performance.now();
  }
  function stepFlight(now) {
    if (!flight.to) return;
    const u = Math.min(1, (now - flight.t0) / 650), s = u * u * (3 - 2 * u);
    V.camera.position.lerpVectors(flight.from.pos, flight.to.pos, s); V.controls.target.lerpVectors(flight.from.target, flight.to.target, s);
    if (u >= 1) flight.to = null;
  }
  function home(instant) {
    V.resize();
    const box = G4BL.bounds(THREE, V.built.items.filter(it => !it.marker && it.mesh.visible));
    if (box.isEmpty()) box.set(new THREE.Vector3(-200, -200, -200), new THREE.Vector3(200, 200, 200));
    const c = box.getCenter(new THREE.Vector3()), s = box.getSize(new THREE.Vector3());
    const d = fitDistance(Math.hypot(s.x, s.z) / 2, s.y / 2), dir = new THREE.Vector3(0.75, 0.5, -1).normalize();
    const far = Math.max(1000, 20 * s.length()); V.camera.far = far; V.camera.near = Math.max(0.01, s.length() / 20000); V.camera.updateProjectionMatrix();
    flyTo(c.clone().addScaledVector(dir, d), c, instant);
  }
  function flyToItems(its) {
    const box = new THREE.Box3();
    for (const it of its) { it.mesh.updateMatrixWorld(true); box.expandByObject(it.mesh); }
    if (box.isEmpty()) return;
    const c = box.getCenter(new THREE.Vector3()), r = Math.max(5, box.getSize(new THREE.Vector3()).length() / 2);
    const dir = V.camera.position.clone().sub(V.controls.target).normalize();
    flyTo(c.clone().addScaledVector(dir, fitDistance(r, r)), c);
  }
  $("home").addEventListener("click", () => home(false));
  // the panel's width: drag its edge like VS Code's side bar; double-click: the default width; kept per browser
  {
    const panel = $("simPanel"), sp = $("splitter"), DEFAULT = 370;
    const setW = w => { panel.style.width = Math.round(Math.max(240, Math.min(w, window.innerWidth * 0.7))) + "px"; if (V.resize) V.resize(); };
    const saved = +store("accelotl-panel-width"); if (saved) setW(saved);
    let drag = null;
    sp.addEventListener("pointerdown", e => { e.preventDefault(); drag = { x: e.clientX, w: panel.getBoundingClientRect().width }; sp.classList.add("drag"); document.body.classList.add("resizing"); sp.setPointerCapture && sp.setPointerCapture(e.pointerId); });
    sp.addEventListener("pointermove", e => { if (drag) setW(drag.w + e.clientX - drag.x); });
    const end = () => { if (!drag) return; drag = null; sp.classList.remove("drag"); document.body.classList.remove("resizing"); store("accelotl-panel-width", String(panel.getBoundingClientRect().width)); };
    sp.addEventListener("pointerup", end); sp.addEventListener("pointercancel", end);
    sp.addEventListener("dblclick", () => { setW(DEFAULT); store("accelotl-panel-width", String(DEFAULT)); });
  }
  $("toggle").addEventListener("click", () => { const c = $("tab-sim").classList.toggle("collapsed"); $("toggle").textContent = c ? "▶ panel" : "◀ panel"; V.resize(); });

  // ============================================================ selection (explorer-like)
  let hovered = null;
  function paint(it) {
    if (!it || !it.mesh.material || !it.mesh.material.emissive) return;
    const id = it.p.id;
    if (S.sel.has(id)) it.mesh.material.emissive.set(css("--sel")).multiplyScalar(id === S.primary ? 0.7 : 0.5);
    else if (it === hovered) it.mesh.material.emissive.set(css("--sel")).multiplyScalar(0.4);
    else if (isPending(id)) it.mesh.material.emissive.set(css("--chg")).multiplyScalar(0.35);
    else it.mesh.material.emissive.setHex(0);
  }
  function paintAll() { if (V.built) for (const it of V.built.items) paint(it); }
  function highlight(it, fromList) {
    const prev = hovered; hovered = it;
    if (prev && prev !== it) { paint(prev); const r = rows.get(prev.p.id); if (r) r.classList.remove("hl"); }
    if (it) { paint(it); const r = rows.get(it.p.id); if (r) { r.classList.add("hl"); if (!fromList) r.scrollIntoView({ block: "nearest" }); } }
    $("c").style.cursor = MZ.mode ? "crosshair" : it && !fromList ? "pointer" : "";
  }
  function setSelection(ids, primary, scroll) {
    const prev = new Set(S.sel);
    S.sel = new Set(ids.filter(id => V.items.has(id)));
    S.primary = primary && S.sel.has(primary) ? primary : (S.sel.size ? [...S.sel].pop() : null);
    if (V.tc.object && !G.items.every(it => S.sel.has(it.p.id))) stopGizmo();
    for (const id of new Set([...prev, ...S.sel])) {
      paint(V.items.get(id));
      const r = rows.get(id);
      if (r) { r.classList.toggle("sel", S.sel.has(id)); const cb = r.querySelector("input"); if (cb) cb.checked = S.sel.has(id); }
    }
    if (S.primary) paint(V.items.get(S.primary));
    if (scroll && S.primary) { const r = rows.get(S.primary); if (r) r.scrollIntoView({ block: "nearest" }); }
    updateSelBar(); showSelected(); applyVisibility();
  }
  function selectOnly(id, scroll) { S.anchor = id; setSelection(id ? [id] : [], id, scroll); }
  function toggleSel(id) {
    const ids = new Set(S.sel);
    if (ids.has(id)) ids.delete(id); else ids.add(id);
    S.anchor = id; setSelection([...ids], ids.has(id) ? id : S.primary);
  }
  function selectRange(id) {
    const order = S.listOrder, a = order.indexOf(S.anchor), b = order.indexOf(id);
    if (a < 0 || b < 0) { selectOnly(id); return; }
    const [i, j] = a < b ? [a, b] : [b, a];
    setSelection(order.slice(i, j + 1), id);       // Explorer: the range replaces the selection, the anchor stays
  }
  function selectAll() { const all = S.scene.placements.map(p => p.id); S.anchor = all[0]; setSelection(all, S.primary || all[0]); }
  function updateSelBar() {
    const n = S.sel.size, total = S.scene ? S.scene.placements.length : 0, cb = $("selAll");
    cb.checked = n > 0 && n === total; cb.indeterminate = n > 0 && n < total;
    $("selCount").textContent = n ? `${n} selected` : "";
    for (const id of ["hideSel", "showSel", "isoSel"]) $(id).disabled = n === 0;
    $("showAll").disabled = !S.hidden.size && !S.isolated;
  }
  $("selAll").addEventListener("change", () => { if ($("selAll").checked) selectAll(); else setSelection([], null); });
  $("hideSel").addEventListener("click", () => setHidden([...S.sel], true));
  $("showSel").addEventListener("click", () => setHidden([...S.sel], false));
  $("isoSel").addEventListener("click", () => isolate([...S.sel]));
  $("showAll").addEventListener("click", () => { S.hidden.clear(); isolate(null); });
  $("selHide2").addEventListener("click", () => setHidden([...S.sel], true));
  $("selIso2").addEventListener("click", () => isolate([...S.sel]));
  $("selFly").addEventListener("click", () => flyToItems(selItems()));
  const DBL = 250; let pendingClick = null;
  function later(f) { cancelLater(); pendingClick = setTimeout(() => { pendingClick = null; f(); }, DBL); }
  function cancelLater() { if (pendingClick) { clearTimeout(pendingClick); pendingClick = null; } }

  const raycaster = new THREE.Raycaster(), pointer = new THREE.Vector2();
  function pick(e, filter) {
    const canvas = $("c"), r = canvas.getBoundingClientRect();
    pointer.set(((e.clientX - r.left) / r.width) * 2 - 1, -((e.clientY - r.top) / r.height) * 2 + 1);
    raycaster.setFromCamera(pointer, V.camera);
    const targets = [];
    for (const grp of [V.built.group, E.built && E.built.group]) if (grp) grp.traverse(o => { if (o.isMesh && o.userData.item && o.visible && (!o.parent || o.parent.visible)) targets.push(o); });
    return raycaster.intersectObjects(targets, false).find(h => h.object.userData.item && !clippedAway(h.point) && (!filter || filter(h)));
  }
  let hoverQueued = null, hoverScheduled = false;   // one raycast per frame at most (CAD meshes are large)
  function bindViewEvents() {
    const canvas = $("c");
    canvas.addEventListener("pointermove", e => {
      if (G.dragging || section.drag) return;
      hoverQueued = e;
      if (hoverScheduled) return;
      hoverScheduled = true;
      requestAnimationFrame(() => {
        hoverScheduled = false;
        const ev = hoverQueued; hoverQueued = null; if (!ev || !V.built) return;
        const hit = pick(ev), it = hit ? hit.object.userData.item : null;
        highlight(realItem(it), false);
        measureHover(hit);
        const info = $("info");
        if (!it || MZ.mode) { info.hidden = true; return; }
        info.textContent = (it.p.info || [it.p.name]).join("\n") + (isPending(it.p.id) ? "\n— has pending changes —" : ""); info.hidden = false;
        const r = canvas.getBoundingClientRect();
        info.style.left = Math.min(ev.clientX - r.left + 14, r.width - info.offsetWidth - 8) + "px";
        info.style.top = Math.min(ev.clientY - r.top + 14, r.height - info.offsetHeight - 8) + "px";
      });
    });
    canvas.addEventListener("pointerleave", () => { $("info").hidden = true; highlight(null, false); measureHover(null); });
    let down = null;
    canvas.addEventListener("pointerdown", e => { down = [e.clientX, e.clientY]; });
    canvas.addEventListener("click", e => {
      if (section.justDragged || G.justDragged || E.justDragged || !down || Math.hypot(e.clientX - down[0], e.clientY - down[1]) > 4) return;
      const hit = pick(e), it = realItem(hit ? hit.object.userData.item : null);
      if (MZ.mode) { measureClick(e, hit, it); return; }
      if (E.on && E.tool === "mate") { cancelLater(); mateClick(e, hit, it); return; }
      if (e.ctrlKey && e.shiftKey) {               // material: of the whole selection if the part is in it
        if (!it) return;
        cancelLater();
        if (!S.sel.has(it.p.id)) selectOnly(it.p.id, true);
        openPicker([...S.sel].map(id => V.items.get(id).p), e.clientX, e.clientY);
        return;
      }
      if (e.ctrlKey || e.metaKey) { cancelLater(); if (it) toggleIsolate(it.p.id); else if (S.isolated) isolate(null); return; }   // on empty space: everything again
      if (e.shiftKey) { if (it) { cancelLater(); toggleSel(it.p.id); } return; }
      later(() => {
        selectOnly(it ? it.p.id : null, true);
        if (!it && section.active && section.handles) { section.handles = false; updateSection(); }
      });
    });
    canvas.addEventListener("dblclick", e => {
      cancelLater();
      if (section.justDragged || G.justDragged || MZ.mode || e.ctrlKey || e.shiftKey || e.metaKey) return;
      const hit = pick(e), it = realItem(hit ? hit.object.userData.item : null);
      if (it) { highlight(null, false); $("info").hidden = true; setHidden([it.p.id], true); }
    });
    bindSectionEvents(canvas);
  }

  // ============================================================ section view (from the reference viewer)
  function clippedAway(point) { return section.active && section.plane.distanceToPoint(point) < 0; }
  let sectionItems = [];
  function attachSection() {
    while (V.capGroup.children.length) V.capGroup.remove(V.capGroup.children[0]);
    sectionItems = V.built.items.filter(it => !it.marker && it.mesh && it.mesh.geometry && it.edges);
    const box = G4BL.bounds(THREE, sectionItems);
    const size = box.isEmpty() ? 4000 : 4 * box.getSize(new THREE.Vector3()).length();
    const capGeom = new THREE.PlaneGeometry(1, 1);          // scaled per part (see sectionCull)
    const base = { depthWrite: false, depthTest: false, colorWrite: false, stencilWrite: true, stencilFunc: THREE.AlwaysStencilFunc, clippingPlanes: V.clipPlanes };
    sectionItems.forEach((it, i) => {
      it.mesh.material.clippingPlanes = V.clipPlanes; it.edges.material.clippingPlanes = V.clipPlanes;
      const inc = THREE.IncrementWrapStencilOp, dec = THREE.DecrementWrapStencilOp;
      const back = new THREE.Mesh(it.mesh.geometry, new THREE.MeshBasicMaterial({ ...base, side: THREE.BackSide, stencilFail: inc, stencilZFail: inc, stencilZPass: inc }));
      const front = new THREE.Mesh(it.mesh.geometry, new THREE.MeshBasicMaterial({ ...base, side: THREE.FrontSide, stencilFail: dec, stencilZFail: dec, stencilZPass: dec }));
      back.renderOrder = front.renderOrder = 10 + 2 * i; back.visible = front.visible = false; it.mesh.add(back, front);
      const rep0 = THREE.ReplaceStencilOp;
      const cap = new THREE.Mesh(capGeom, new THREE.MeshLambertMaterial({ color: it.mesh.material.color.clone().multiplyScalar(0.82), side: THREE.DoubleSide,
        stencilWrite: true, stencilRef: 0, stencilFunc: THREE.NotEqualStencilFunc, stencilFail: rep0, stencilZFail: rep0, stencilZPass: rep0 }));
      cap.renderOrder = 11 + 2 * i; cap.onAfterRender = r => r.clearStencil(); V.capGroup.add(cap);
      it.section = { back, front, cap, box: new THREE.Box3(), sphere: new THREE.Sphere() };
    });
    V.capSize = size;
    updateSection();
  }
  // Only the parts the plane actually cuts get the stencil passes and a cap, and each cap covers just its part
  // (a model-sized cap per part would fill the screen once per part: unusable with ~10^3 parts).
  const _c = new THREE.Vector3(), _q = new THREE.Vector3();
  function sectionCull() {
    if (!V.built) return;
    if (section.active) { V.built.group.updateMatrixWorld(true); V.capGroup.updateMatrixWorld(true); }
    for (const it of sectionItems) {
      const sec = it.section;
      let on = section.active && it.mesh.visible;
      if (on) {
        const g = it.mesh.geometry;
        if (!g.boundingBox) g.computeBoundingBox();
        sec.box.copy(g.boundingBox).applyMatrix4(it.mesh.matrixWorld);
        on = section.plane.intersectsBox(sec.box);
        if (on) {
          sec.box.getBoundingSphere(sec.sphere);
          section.plane.projectPoint(sec.sphere.center, _q);
          V.capGroup.worldToLocal(_c.copy(_q));
          const d = Math.min(2.05 * sec.sphere.radius, V.capSize || 1e9);
          sec.cap.position.set(_c.x, _c.y, 0); sec.cap.scale.set(d, d, 1);
        }
      }
      sec.back.visible = sec.front.visible = sec.cap.visible = on;
    }
  }
  function sectionSync() {
    V.capGroup.visible = section.active;
    sectionCull();
  }
  const AXES = [new THREE.Vector3(1, 0, 0), new THREE.Vector3(0, 1, 0), new THREE.Vector3(0, 0, 1)];
  function nearestAxis(d) { let best = AXES[0], dot = 0; for (const a of AXES) if (Math.abs(a.dot(d)) > Math.abs(dot)) { best = a; dot = a.dot(d); } return best.clone().multiplyScalar(Math.sign(dot) || 1); }
  function setNormal(n) {
    section.n.copy(n).normalize();
    const helper = Math.abs(section.n.x) < 0.9 ? AXES[0] : AXES[2];
    section.u.copy(helper).addScaledVector(section.n, -helper.dot(section.n)).normalize(); section.v.crossVectors(section.n, section.u);
  }
  function updateSection() {
    if (section.active) section.plane.setFromNormalAndCoplanarPoint(section.n, section.pivot); else section.plane.set(new THREE.Vector3(0, 0, 1), FAR);
    V.capGroup.position.copy(section.pivot); V.capGroup.quaternion.setFromUnitVectors(new THREE.Vector3(0, 0, 1), section.n);
    V.sgizmo.position.copy(section.pivot); V.sgizmo.quaternion.setFromRotationMatrix(new THREE.Matrix4().makeBasis(section.u, section.v, section.n));
    V.sgizmo.visible = section.active && section.handles;
    sectionCull();
  }
  function openSection(point) { const view = V.controls.target.clone().sub(V.camera.position).normalize(); setNormal(nearestAxis(view)); section.pivot.copy(point); section.active = true; section.handles = true; updateSection(); applyVisibility(); }
  function closeSection() { section.active = false; section.drag = null; updateSection(); applyVisibility(); }
  const pickables = [], handleMats = {};
  function buildSectionGizmo() {
    const g = V.sgizmo = new THREE.Group(); g.visible = false; g.renderOrder = 1000; V.scene3.add(g);
    const mat = color => new THREE.MeshBasicMaterial({ color: new THREE.Color(color), depthTest: false, depthWrite: false, transparent: true, opacity: 0.95 });
    const PICK = new THREE.MeshBasicMaterial({ visible: false });
    function add(group, handle, color, parts) {
      const m = mat(color); handleMats[handle] = { mat: m, color: new THREE.Color(color) };
      for (const [geom, pg, place] of parts) { const a = new THREE.Mesh(geom, m); a.renderOrder = 1000; place(a); group.add(a); const pk = new THREE.Mesh(pg || geom, PICK); place(pk); pk.userData.handle = handle; group.add(pk); pickables.push(pk); }
    }
    const slide = new THREE.Group(); g.add(slide);
    const sp = [[new THREE.CylinderGeometry(0.022, 0.022, 1.3, 12), new THREE.CylinderGeometry(0.08, 0.08, 1.3, 8), m => { m.rotation.x = Math.PI / 2; }]];
    for (const sg of [1, -1]) sp.push([new THREE.ConeGeometry(0.07, 0.2, 16), new THREE.ConeGeometry(0.13, 0.26, 8), m => { m.position.z = sg * 0.75; m.rotation.x = sg * Math.PI / 2; }]);
    add(slide, "slide", css("--accent") || "#2a6fdb", sp);
    const R = 0.62, ARC = 100 * Math.PI / 180;
    const arc = () => {
      const t = new THREE.TorusGeometry(R, 0.018, 8, 48, ARC); t.rotateZ(-ARC / 2);
      const tp = new THREE.TorusGeometry(R, 0.07, 6, 32, ARC); tp.rotateZ(-ARC / 2);
      const parts = [[t, tp, () => {}]];
      for (const sg of [1, -1]) {
        const th = sg * ARC / 2, tan = new THREE.Vector3(-Math.sin(th), Math.cos(th), 0).multiplyScalar(sg);
        parts.push([new THREE.ConeGeometry(0.06, 0.17, 16), new THREE.ConeGeometry(0.12, 0.24, 8), m => { m.position.set(R * Math.cos(th), R * Math.sin(th), 0); m.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), tan); }]);
      }
      return parts;
    };
    const basis = (X, Y, Z) => new THREE.Quaternion().setFromRotationMatrix(new THREE.Matrix4().makeBasis(new THREE.Vector3(...X), new THREE.Vector3(...Y), new THREE.Vector3(...Z)));
    const rotU = new THREE.Group(); rotU.quaternion.copy(basis([0, 1, 0], [0, 0, 1], [1, 0, 0])); g.add(rotU); add(rotU, "rotU", "#d9534f", arc());
    const rotV = new THREE.Group(); rotV.quaternion.copy(basis([1, 0, 0], [0, 0, -1], [0, 1, 0])); g.add(rotV); add(rotV, "rotV", "#3c9a5f", arc());
  }
  function sectionFrame() {
    if (V.sgizmo.visible) V.sgizmo.scale.setScalar(Math.max(1e-3, V.camera.position.distanceTo(section.pivot) * 0.16));
    if (V.sectionStale) { V.sectionStale = false; if (section.active) sectionCull(); }
  }
  function bindSectionEvents(canvas) {
    const gRay = new THREE.Raycaster(), gPtr = new THREE.Vector2();
    const setRay = e => { const r = canvas.getBoundingClientRect(); gPtr.set(((e.clientX - r.left) / r.width) * 2 - 1, -((e.clientY - r.top) / r.height) * 2 + 1); gRay.setFromCamera(gPtr, V.camera); };
    const handleAt = e => { if (!section.active || !V.sgizmo.visible) return null; setRay(e); const h = gRay.intersectObjects(pickables, false)[0]; return h ? h.object.userData.handle : null; };
    const lineParam = (P, d) => { const O = gRay.ray.origin, w = gRay.ray.direction, w0 = P.clone().sub(O), b = d.dot(w), den = 1 - b * b; if (den < 1e-6) return null; return (b * w.dot(w0) - d.dot(w0)) / den; };
    const ringPoint = (axis, P) => gRay.ray.intersectPlane(new THREE.Plane().setFromNormalAndCoplanarPoint(axis, P), new THREE.Vector3());
    let hoveredHandle = null;
    const paintHandles = a => { for (const [h, { mat, color }] of Object.entries(handleMats)) mat.color.copy(color).lerp(new THREE.Color(0xffffff), h === a ? 0.35 : 0); };
    canvas.parentElement.addEventListener("pointerdown", e => {
      hideMenu(e);
      if (e.button !== 0) return;
      const handle = handleAt(e); if (!handle) return;
      e.stopPropagation(); e.preventDefault(); V.controls.enabled = false;
      const d = { handle, n0: section.n.clone(), u0: section.u.clone(), v0: section.v.clone(), p0: section.pivot.clone() };
      if (handle === "slide") d.t0 = lineParam(d.p0, d.n0); else { d.axis = handle === "rotU" ? d.u0 : d.v0; const q = ringPoint(d.axis, d.p0); d.r0 = q ? q.sub(d.p0) : null; }
      section.drag = d; canvas.style.cursor = "grabbing";
    }, true);
    window.addEventListener("pointermove", e => {
      const d = section.drag;
      if (!d) { const h = e.target === canvas ? handleAt(e) : null; if (h !== hoveredHandle) { hoveredHandle = h; paintHandles(h); } if (h) canvas.style.cursor = "grab"; return; }
      setRay(e);
      if (d.handle === "slide") { const t = lineParam(d.p0, d.n0); if (t === null || d.t0 === null) return; section.pivot.copy(d.p0).addScaledVector(d.n0, t - d.t0); }
      else {
        const q = ringPoint(d.axis, d.p0); if (!q || !d.r0) return;
        const r = q.sub(d.p0), angle = Math.atan2(d.axis.dot(new THREE.Vector3().crossVectors(d.r0, r)), d.r0.dot(r));
        section.n.copy(d.n0).applyAxisAngle(d.axis, angle);
        if (d.handle === "rotU") { section.u.copy(d.u0); section.v.copy(d.v0).applyAxisAngle(d.axis, angle); } else { section.v.copy(d.v0); section.u.copy(d.u0).applyAxisAngle(d.axis, angle); }
      }
      updateSection();
    });
    window.addEventListener("pointerup", () => { if (!section.drag) return; section.drag = null; V.controls.enabled = true; canvas.style.cursor = ""; section.justDragged = true; setTimeout(() => { section.justDragged = false; }, 0); });
    let rightDown = null;
    canvas.addEventListener("pointerdown", e => { if (e.button === 2) rightDown = [e.clientX, e.clientY]; });
    canvas.addEventListener("contextmenu", e => e.preventDefault());
    window.addEventListener("pointerup", e => {
      if (e.button !== 2 || !rightDown) return;
      const moved = Math.hypot(e.clientX - rightDown[0], e.clientY - rightDown[1]); rightDown = null;
      if (moved > 4 || e.target !== canvas) return;
      const hit = pick(e), real = realItem(hit ? hit.object.userData.item : null);
      V.menuPoint = hit ? hit.point.clone() : V.controls.target.clone();
      openMenu(e.clientX, e.clientY, real, true);
    });
  }
  // the right-click menu: a part's properties (material, colour, placement, …) and the actions, or on empty space
  // only the section view; from the 3D view or the parts list
  function openMenu(x, y, item, inView) {
    if (item && item.ghost) { toast(`${item.p.id} is new (pending): drag or mate it now; its properties after you keep it`); item = null; }
    V.menuItem = item; V.menuInView = !!inView;
    if (item && !S.sel.has(item.p.id)) selectOnly(item.p.id, true);
    if (!inView && item) V.menuPoint = new THREE.Box3().setFromObject(item.mesh).getCenter(new THREE.Vector3());
    S.cardOpen = !!item;
    showSelected();
    for (const id of ["ctxIsolate", "ctxHide", "ctxSep0", "ctxSepSel"]) $(id).hidden = !item;
    const many = S.sel.size > 1 ? ` (${S.sel.size} parts)` : "";
    if (item) {
      $("ctxHide").textContent = "hide" + many;
      $("ctxIsolate").textContent = (S.isolated && S.isolated.has(item.p.id) && S.isolated.size === 1 ? "show everything again" : "isolate") + many;
    }
    for (const id of ["ctxFlip", "ctxSnap", "ctxClose"]) $(id).hidden = !section.active;
    $("ctxEdit").hidden = !(section.active && !section.handles);
    $("ctxSection").textContent = section.active ? "move section here" : "section view here";
    const ctx = $("ctx");
    ctx.hidden = false;
    ctx.style.left = Math.max(4, Math.min(x, window.innerWidth - ctx.offsetWidth - 6)) + "px";
    ctx.style.top = Math.max(4, Math.min(y, window.innerHeight - ctx.offsetHeight - 6)) + "px";
    V.menuXY = [x, y];
  }
  function hideMenu(e) {
    const ctx = $("ctx");
    if (ctx.hidden || (e && (ctx.contains(e.target) || $("colorPop").contains(e.target) || $("picker").contains(e.target)))) return;
    closeCtx();
  }
  window.addEventListener("pointerdown", e => {
    hideMenu(e);
    const pk = $("picker"); if (!pk.hidden && !pk.contains(e.target) && e.target !== $("selMaterial")) closePicker();
    const cp = $("colorPop"); if (!cp.hidden && !cp.contains(e.target) && !e.target.closest(".swatch")) cp.hidden = true;
  });
  function closeCtx() { $("ctx").hidden = true; S.cardOpen = false; $("selBox").hidden = true; $("colorPop").hidden = true; }
  $("ctxSection").addEventListener("click", () => { closeCtx(); if (section.active) { section.pivot.copy(V.menuPoint); section.handles = true; updateSection(); } else openSection(V.menuPoint); });
  $("ctxEdit").addEventListener("click", () => { closeCtx(); section.handles = true; updateSection(); });
  $("ctxFlip").addEventListener("click", () => { closeCtx(); section.n.negate(); section.v.negate(); updateSection(); });
  $("ctxSnap").addEventListener("click", () => { closeCtx(); setNormal(nearestAxis(section.n)); updateSection(); });
  $("ctxClose").addEventListener("click", () => { closeCtx(); closeSection(); });
  $("ctxHide").addEventListener("click", () => { closeCtx(); setHidden([...S.sel], true); });
  $("ctxIsolate").addEventListener("click", () => { closeCtx(); if (S.sel.size > 1) isolate([...S.sel]); else if (V.menuItem) toggleIsolate(V.menuItem.p.id); });

  // ============================================================ move / rotate handle (whole selection)
  const G = { items: [], P0: null, M0s: null, dragging: false, justDragged: false, start: null };
  const selItems = () => [...S.sel].map(id => V.items.get(id)).filter(it => it && !it.marker);
  function startGizmo(mode) {
    const its = selItems();
    if (!its.length) { toast("select a part first"); return; }
    if (dirtyBlock()) return;
    if (MZ.mode) setMeasureMode(null);
    G.items = its;
    const box = new THREE.Box3();
    for (const it of its) { it.mesh.updateMatrixWorld(true); box.expandByObject(it.mesh); }
    V.proxy.position.copy(box.getCenter(new THREE.Vector3())); V.proxy.quaternion.identity(); V.proxy.scale.set(1, 1, 1); V.proxy.updateMatrixWorld(true);
    V.tc.attach(V.proxy); V.tc.setMode(mode); applySnap();
    $("gizmobar").hidden = false;
    $("gizmoMode").textContent = (mode === "translate" ? "moving " : "rotating ") + (its.length > 1 ? `${its.length} parts` : shortName(its[0]));
  }
  function stopGizmo() { if (V.tc.object) V.tc.detach(); G.items = []; G.P0 = null; $("gizmobar").hidden = true; }
  function applySnap() {
    const v = +$("snap").value;
    V.tc.setTranslationSnap(null);    // translation is snapped relative to the start (below), not to a world grid
    V.tc.setRotationSnap(v ? THREE.MathUtils.degToRad(v === 0.1 ? 1 : v === 1 ? 5 : 15) : null);
  }
  $("snap").addEventListener("change", applySnap);
  $("gizmoDone").addEventListener("click", stopGizmo);
  function gizmoDown() {
    if (!G.items.length) return;
    G.dragging = true; V.proxy.updateMatrixWorld(true);
    G.P0 = V.proxy.matrixWorld.clone(); G.M0s = G.items.map(it => it.mesh.matrix.clone()); G.start = V.proxy.position.clone();
  }
  function gizmoChange() {
    if (!G.items.length || !G.P0) return;
    const snap = +$("snap").value;
    if (V.tc.getMode() === "translate" && snap) {
      const d = V.proxy.position.clone().sub(G.start);
      d.set(Math.round(d.x / snap) * snap, Math.round(d.y / snap) * snap, Math.round(d.z / snap) * snap);
      V.proxy.position.copy(G.start).add(d);
    }
    V.proxy.updateMatrixWorld(true);
    const D = V.proxy.matrixWorld.clone().multiply(G.P0.clone().invert());
    G.items.forEach((it, k) => setItemMatrix(it, D.clone().multiply(G.M0s[k])));
    const t = V.proxy.position.clone().sub(G.start), who = G.items.length > 1 ? `${G.items.length} parts` : shortName(G.items[0]);
    $("gizmoMode").textContent = V.tc.getMode() === "translate" ? `moving ${who}: Δ (${num(t.x, 3)}, ${num(t.y, 3)}, ${num(t.z, 3)}) mm` : `rotating ${who}`;
  }
  function gizmoUp() {
    if (!G.items.length || !G.P0) return;
    G.dragging = false;
    const ops = [];
    G.items.forEach((it, k) => { if (!it.mesh.matrix.equals(G.M0s[k])) ops.push(moveOpFor(it, it.mesh.matrix)); });
    G.P0 = null;
    G.justDragged = true; setTimeout(() => { G.justDragged = false; }, 0);
    if (ops.length) queueOps(ops);
  }

  // ============================================================ edit mode: drag, mates, new parts, files, undo
  // Every action is a pending edit (reviewed in the Code tab before it is written), so undo/redo work on the list
  // of pending edits. New parts are shown as previews ("ghosts", built by the server from the edit) until kept.
  const E = { on: false, tool: "drag", cand: null, drag: null, mate: null, undo: [], redo: [], ghosts: new Map(), built: null, group: null, justDragged: false, axis: null, drop: null, shapes: new Map() };
  const GHOST_OPS = ["add_part", "duplicate_part"];
  const snapshot = () => JSON.parse(JSON.stringify(S.pending));
  function pushHistory() { E.undo.push(snapshot()); if (E.undo.length > 300) E.undo.shift(); E.redo = []; updateEditButtons(); }
  function clearHistory() { E.undo = []; E.redo = []; updateEditButtons(); }
  function updateEditButtons() { $("editUndo").disabled = !E.undo.length; $("editRedo").disabled = !E.redo.length; }
  function undo() { if (!E.undo.length) { toast("nothing to undo"); return; } E.redo.push(snapshot()); S.pending = E.undo.pop(); afterHistory(); }
  function redo() { if (!E.redo.length) { toast("nothing to redo"); return; } E.undo.push(snapshot()); S.pending = E.redo.pop(); afterHistory(); }
  function afterHistory() { S.proposal = null; refreshPreviews(); syncGhosts(); refreshShapes(); updatePendingUI(); recolor(); applyVisibility(); showSelected(); updateEditButtons(); }
  // every part where its pending edits (or the file) put it
  function refreshPreviews() {
    for (const it of V.items.values()) {
      if (it.ghost || it.marker) continue;
      const op = [...S.pending].reverse().find(o => o.op === "move" && o.target === it.p.id);
      setItemMatrix(it, op ? matrixOf(op.rotation, op.position) : matrixOf(it.p.rotation, it.p.position));
    }
    for (const [name, g] of E.ghosts) { const op = ghostOp(name), it = V.items.get(name); if (op && it && op.position) setItemMatrix(it, matrixOf(op.rotation || g.placement.rotation, op.position)); }
  }
  const ghostOp = name => S.pending.find(o => GHOST_OPS.includes(o.op) && o.name === name);
  // ---- the size of a part statement (its shape's parameters): edits previewed at once with the server's solid
  const SHAPE_FIELDS = {
    box: [["size", "x,y,z (mm)", ""]], tubs: [["rIn", "mm", "0"], ["rOut", "mm", ""], ["length", "mm", ""], ["phi0", "deg", "0"], ["dphi", "deg", "360"]],
    cons: [["rIn1", "mm", "0"], ["rOut1", "mm", ""], ["rIn2", "mm", "0"], ["rOut2", "mm", ""], ["length", "mm", ""], ["phi0", "deg", "0"], ["dphi", "deg", "360"]],
    sphere: [["rIn", "mm", "0"], ["rOut", "mm", ""], ["phi0", "deg", "0"], ["dphi", "deg", "360"], ["theta0", "deg", "0"], ["dtheta", "deg", "180"]],
    polycone: [["z", "mm, one per plane", ""], ["rIn", "mm, one per plane", ""], ["rOut", "mm, one per plane", ""], ["phi0", "deg", "0"], ["dphi", "deg", "360"]],
  };
  const SHAPE_KEYS = new Set(Object.values(SHAPE_FIELDS).flat().map(f => f[0]));
  function renderShapeFields(p) {
    const box = $("selShape"), fields = SHAPE_FIELDS[p.kind];
    if (!fields || !p.source || p.source.type !== "statement") { box.innerHTML = ""; return; }
    const a = p.source.args || {};
    box.innerHTML = fields.map(([k, unit, dflt]) => `<div class="field" style="margin-top:5px"><span>${k}</span><input type="text" data-shape-key="${k}" data-required="${dflt === "" ? 1 : 0}" spellcheck="false"
      placeholder="${dflt === "" ? unit : dflt + " (default)"}" title="${k} (${unit}); Enter applies${dflt === "" ? "" : "; empty: the default"}"></div>`).join("");
    for (const inp of box.querySelectorAll("input")) {
      const v = pendingValue(p.id, inp.dataset.shapeKey);
      inp.value = v === undefined ? (a[inp.dataset.shapeKey] || "") : (v === null ? "" : v);
      inp.classList.toggle("pending", v !== undefined);
    }
  }
  $("selShape").addEventListener("keydown", e => {
    const inp = e.target.closest("input[data-shape-key]"); if (!inp || e.key !== "Enter") return;
    e.preventDefault();
    const it = single(); if (!it || it.ghost) return;
    const k = inp.dataset.shapeKey, v = inp.value.trim();
    if (!v && inp.dataset.required === "1") { toast(`${k} is needed`, true); return; }
    queueOp(v ? { op: "set", target: it.p.id, key: k, value: v, label: `${it.p.id}: ${k} → ${v}` } : { op: "unset", target: it.p.id, key: k, label: `${it.p.id}: ${k} back to its default` });
    refreshShapes();
  });
  const shapeOps = id => S.pending.filter(o => (o.op === "set" || o.op === "unset") && o.target === id && SHAPE_KEYS.has(o.key));
  async function refreshShapes() {
    for (const it of [...V.items.values()]) {
      if (it.ghost || it.marker || !it.p.source || it.p.source.type !== "statement") continue;
      const ops = shapeOps(it.p.id);
      let key = it.p.solid;
      if (ops.length) {
        const sig = JSON.stringify(ops);
        let c = E.shapes.get(it.p.id);
        if (!c || c.sig !== sig) {
          try {
            const r = await api("/api/preview-part", { text: S.saved, ops, name: it.p.id });
            Object.assign(S.solids, r.solids);
            c = { sig, key: r.placement.solid }; E.shapes.set(it.p.id, c);
            if (!V.geomCache[c.key]) {      // the geometry of the new solid (the viewer's cache, by solid key)
              const b = G4BL.build(Object.assign({}, S.scene, { placements: [r.placement], solids: S.solids, beams: [], fields: [] }), THREE, { colors: colors(), cache: V.geomCache });
              for (const x of b.items) { if (x.mesh && x.mesh.material) x.mesh.material.dispose(); if (x.edges) x.edges.material.dispose(); }
            }
          } catch (err) {
            toast(`${it.p.id}: ${err.message}`, true);
            S.pending = S.pending.filter(o => !ops.includes(o)); updatePendingUI(); showSelected();
            continue;
          }
        }
        key = c.key;
      } else E.shapes.delete(it.p.id);
      const g = V.geomCache[key];
      if (g && it.mesh.geometry !== g.geometry) {
        it.mesh.geometry = g.geometry; if (it.edges) it.edges.geometry = g.edges;
        if (!g.geometry.boundingBox) g.geometry.computeBoundingBox();
        V.sectionStale = true;
      }
    }
  }
  const pendingRemoved = id => S.pending.some(o => o.op === "remove_part" && o.target === id);
  // previews of the parts that pending edits add: the server builds each from its edit (exactly as keeping would)
  async function syncGhosts() {
    const want = S.pending.filter(o => GHOST_OPS.includes(o.op));
    let changed = false;
    for (const name of [...E.ghosts.keys()]) if (!want.some(o => o.name === name)) { E.ghosts.delete(name); changed = true; }
    for (const op of want) {
      const g = E.ghosts.get(op.name), key = JSON.stringify(Object.assign({}, op, { position: null, rotation: null }));
      if (g && g.key === key) continue;
      try {
        const r = await api("/api/preview-part", { text: S.saved, op });
        Object.assign(S.solids, r.solids);
        E.ghosts.set(op.name, { key, placement: Object.assign(r.placement, { ghost: true }) });
        changed = true;
      } catch (err) {
        toast(`${op.name}: ${err.message}`, true);
        S.pending = S.pending.filter(o => o !== op); updatePendingUI();
      }
    }
    if (changed) rebuildGhosts();
    refreshPreviews();
  }
  function rebuildGhosts() {
    if (E.built) {
      V.scene3.remove(E.built.group);
      for (const it of E.built.items) { if (V.items.get(it.p.id) === it) V.items.delete(it.p.id); if (it.mesh && it.mesh.material) it.mesh.material.dispose(); if (it.edges) it.edges.material.dispose(); }
      E.built = null;
    }
    if (!E.ghosts.size || !S.scene) return;
    const placements = [...E.ghosts.values()].map(g => g.placement);
    E.built = G4BL.build(Object.assign({}, S.scene, { placements, solids: S.solids, beams: [], fields: [] }), THREE, { colors: colors(), cache: V.geomCache });
    V.scene3.add(E.built.group);
    for (const it of E.built.items) {
      if (it.p.id === undefined || it.marker) continue;
      it.ghost = true; V.items.set(it.p.id, it);
      if (it.mesh.geometry && !it.mesh.geometry.boundingBox) it.mesh.geometry.computeBoundingBox();
      G4BL.setOpacity(THREE, it, 0.7);
    }
  }
  function clearGhosts() { E.ghosts.clear(); rebuildGhosts(); }
  // a move of a part: a "move" edit, or for a new part (ghost) its add/duplicate edit with the new placement
  function moveOpFor(it, M) {
    const t = matToOp(M);
    if (!it.ghost) return Object.assign({ op: "move", target: it.p.id }, t);
    return Object.assign({}, ghostOp(it.p.id), t);
  }
  function setEditMode(on) {
    E.on = on;
    $("editBtn").setAttribute("aria-pressed", on); $("editbar").hidden = !on; $("view").classList.toggle("editing", on);
    if (!on) { cancelDrag(); endMate(); }
    if (on && MZ.mode) setMeasureMode(null);
    updateEditButtons();
  }
  function setEditTool(t) {
    E.tool = t; endMate();
    for (const b of document.querySelectorAll("#editTools button")) b.setAttribute("aria-pressed", b.dataset.t === t);
    $("editInfo").textContent = t === "mate" ? "click a face, axis or (Shift) circular edge of the part to move" : "";
  }
  $("editBtn").addEventListener("click", () => setEditMode(!E.on));
  for (const b of document.querySelectorAll("#editTools button")) b.addEventListener("click", () => setEditTool(b.dataset.t));
  $("editUndo").addEventListener("click", undo); $("editRedo").addEventListener("click", redo);
  const grid = () => +$("editGrid").value;
  const snapTo = (x, g) => g ? Math.round(x / g) * g : x;
  function rayAt(e) {
    const r = $("c").getBoundingClientRect();
    pointer.set(((e.clientX - r.left) / r.width) * 2 - 1, -((e.clientY - r.top) / r.height) * 2 + 1);
    raycaster.setFromCamera(pointer, V.camera); return raycaster.ray.clone();
  }

  // ---- drag (in the view plane through the grabbed point; X/Y/Z held: along that global axis)
  function bindEditEvents() {
    const view = $("view");
    view.addEventListener("pointerdown", e => {              // capture: before the orbit controls see it
      if (!E.on || E.tool !== "drag" || e.button !== 0 || e.ctrlKey || e.metaKey || e.altKey || e.shiftKey || MZ.mode || (V.tc && V.tc.dragging)) return;
      if (e.target !== $("c")) return;
      const hit = pick(e), it = realItem(hit ? hit.object.userData.item : null);
      if (!it) return;
      V.controls.enabled = false;
      E.cand = { it, x: e.clientX, y: e.clientY, point: hit.point.clone() };
    }, true);
    window.addEventListener("pointermove", e => {
      if (!E.cand) return;
      if (!E.drag) {
        if (Math.hypot(e.clientX - E.cand.x, e.clientY - E.cand.y) < 4) return;
        const it = E.cand.it;
        if (!S.sel.has(it.p.id)) selectOnly(it.p.id, true);
        const its = selItems();
        E.drag = { items: its, M0s: its.map(x => x.mesh.matrix.clone()), start: E.cand.point.clone(),
                   plane: new THREE.Plane().setFromNormalAndCoplanarPoint(V.camera.getWorldDirection(new THREE.Vector3()), E.cand.point), d: new THREE.Vector3() };
        $("view").classList.add("dragging"); $("info").hidden = true;
      }
      dragTo(e);
    });
    window.addEventListener("pointerup", () => {
      if (!E.cand) return;
      const d = E.drag; E.cand = null; V.controls.enabled = true; $("view").classList.remove("dragging");
      if (!d) return;
      E.drag = null; E.justDragged = true; setTimeout(() => { E.justDragged = false; }, 0);
      if (d.d.lengthSq() === 0) return;
      queueOps(d.items.map(it => moveOpFor(it, it.mesh.matrix)));
      $("editInfo").textContent = `moved by (${num(d.d.x, 4)}, ${num(d.d.y, 4)}, ${num(d.d.z, 4)}) mm`;
    });
    // palette parts and CAD files dropped onto the view
    view.addEventListener("dragover", e => {
      const types = [...(e.dataTransfer && e.dataTransfer.types || [])];
      if (!types.includes("application/x-accelotl-shape") && !types.includes("Files")) return;
      e.preventDefault(); e.dataTransfer.dropEffect = "copy";
      $("dropzone").hidden = false; $("dropzoneText").textContent = types.includes("Files") ? "a STEP, STL or GDML file to import" : "a new part (onto a face, or into the view)";
    });
    view.addEventListener("dragleave", e => { if (!view.contains(e.relatedTarget)) $("dropzone").hidden = true; });
    view.addEventListener("drop", e => {
      $("dropzone").hidden = true;
      const dt = e.dataTransfer; if (!dt) return;
      const shape = dt.getData && dt.getData("application/x-accelotl-shape");
      if (shape) { e.preventDefault(); addPartAt(shape, e); return; }
      if (dt.files && dt.files.length) { e.preventDefault(); for (const f of dt.files) dropFile(f); }
    });
    for (const b of document.querySelectorAll("#palette button")) b.addEventListener("dragstart", e => { e.dataTransfer.setData("application/x-accelotl-shape", b.dataset.shape); e.dataTransfer.effectAllowed = "copy"; });
  }
  function dragTo(e) {
    const d = E.drag, ray = rayAt(e), g = grid();
    let delta;
    if (E.axis) {
      const a = new THREE.Vector3(E.axis === "x" ? 1 : 0, E.axis === "y" ? 1 : 0, E.axis === "z" ? 1 : 0);
      const w0 = d.start.clone().sub(ray.origin), b = a.dot(ray.direction), den = 1 - b * b;
      if (den < 1e-9) return;
      const s = (b * ray.direction.dot(w0) - a.dot(w0)) / den;
      delta = a.multiplyScalar(snapTo(s, g));
    } else {
      const p = ray.intersectPlane(d.plane, new THREE.Vector3()); if (!p) return;
      delta = p.sub(d.start); delta.set(snapTo(delta.x, g), snapTo(delta.y, g), snapTo(delta.z, g));
    }
    d.d.copy(delta);
    const T = new THREE.Matrix4().makeTranslation(delta.x, delta.y, delta.z);
    d.items.forEach((it, k) => setItemMatrix(it, T.clone().multiply(d.M0s[k])));
    $("editInfo").textContent = `Δ (${num(delta.x, 4)}, ${num(delta.y, 4)}, ${num(delta.z, 4)}) mm` + (E.axis ? ` along ${E.axis.toUpperCase()}` : "");
  }
  function cancelDrag() {
    if (E.drag) E.drag.items.forEach((it, k) => setItemMatrix(it, E.drag.M0s[k]));
    E.drag = null; E.cand = null; if (V.controls) V.controls.enabled = true; $("view").classList.remove("dragging");
  }

  // ---- mates: a feature of the part to move against a feature of another part, on the exact geometry
  async function featureAt(it, hit, snap) {
    const wpp = V.camera.position.distanceTo(hit.point) * 2 * Math.tan(V.camera.fov * Math.PI / 360) / ($("c").clientHeight || 800);
    const body = Object.assign({ what: "feature", text: S.text, part: it.p.id, point: hit.point.toArray(), snap_mm: 12 * wpp, snap }, matToOp(it.mesh.matrix));
    if (it.ghost) body.ops = S.pending.filter(o => GHOST_OPS.includes(o.op));
    const r = await api("/api/measure", body);
    return r.exact ? r.feature : null;
  }
  function markFeature(f) {
    if (!E.group) { E.group = new THREE.Group(); V.scene3.add(E.group); }
    const p = V3(f.point); E.group.add(mDot(p));
    const dir = f.normal || f.dir;
    if (dir) { const box = new THREE.Box3().setFromObject(V.built.group), L = Math.max(5, box.getSize(new THREE.Vector3()).length() / 25); E.group.add(mLine(p, p.clone().add(V3(dir).normalize().multiplyScalar(L)))); }
  }
  function endMate() { E.mate = null; if (E.group) clearGroup(E.group); $("matebar").hidden = true; }
  async function mateClick(e, hit, it) {
    if (!it) return;
    let f;
    try { f = await featureAt(it, hit, e.shiftKey); } catch (err) { toast(err.message, true); return; }
    if (!f) { toast("no exact feature here: click a planar face or a cylinder, or Shift+click a circular edge or a vertex", true); return; }
    const m = E.mate;
    if (!m || m.result) {                                    // the first feature: of the part (or selection) to move
      endMate();
      const its = S.sel.has(it.p.id) ? selItems() : [it];
      if (!S.sel.has(it.p.id)) selectOnly(it.p.id, true);
      E.mate = { moving: it, items: its, M0s: its.map(x => x.mesh.matrix.clone()), f1: f, f2: null, result: null };
      markFeature(f);
      $("editInfo").textContent = `${f.what} of ${shortName(it)}: now click the feature to put it against`;
      return;
    }
    if (m.items.includes(it)) { toast("now click a feature of another part"); return; }
    m.f2 = f; markFeature(f);
    $("mateGap").value = "0"; $("mateFlip").checked = false;
    await solveMate();
  }
  async function solveMate() {
    const m = E.mate; if (!m || !m.f2) return;
    let r;
    try { r = await api("/api/mate", { moving: m.f1, target: m.f2, gap: +$("mateGap").value || 0, flip: $("mateFlip").checked }); }
    catch (err) { toast(err.message, true); return; }
    m.result = r;
    const R = r.rotation, t = r.translation;
    const D = new THREE.Matrix4().set(R[0], R[1], R[2], t[0], R[3], R[4], R[5], t[1], R[6], R[7], R[8], t[2], 0, 0, 0, 1);
    m.items.forEach((it, k) => setItemMatrix(it, D.clone().multiply(m.M0s[k])));
    queueOps(m.items.map(it => moveOpFor(it, it.mesh.matrix)));
    $("matebar").hidden = false;
    $("mateText").textContent = `${r.kind}: ${m.f1.what} of ${shortName(m.moving)} → ${m.f2.what}` + (m.items.length > 1 ? ` (${m.items.length} parts move together)` : "");
    $("editInfo").textContent = `mated (residual ${r.residual.toExponential(1)} mm)`;
  }
  $("mateGap").addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); solveMate(); } });
  $("mateGap").addEventListener("change", solveMate);
  $("mateFlip").addEventListener("change", solveMate);
  $("mateDone").addEventListener("click", endMate);

  // ---- new parts from the palette: placed on the face they are dropped on (or in the view), material chosen first
  const PALETTE = { box: "box", tubs: "tube", cons: "cone", sphere: "sphere", detector: "vd" };
  function niceSize() {
    const box = new THREE.Box3();
    for (const it of V.items.values()) if (!it.marker && it.mesh && it.mesh.visible) box.expandByObject(it.mesh);
    const L = box.isEmpty() ? 100 : box.getSize(new THREE.Vector3()).length() / 20, k = Math.pow(10, Math.floor(Math.log10(L))), f = L / k;
    return Math.max(1, (f < 1.5 ? 1 : f < 3.5 ? 2 : f < 7.5 ? 5 : 10) * k);
  }
  function uniqueName(base) {
    const used = new Set([...(S.scene ? S.scene.placements.map(p => p.id) : []), ...E.ghosts.keys(), ...S.pending.filter(o => o.name).map(o => o.name)]);
    let k = 1; while (used.has(`${base}${k}`)) k++;
    return `${base}${k}`;
  }
  function shapeOf(shape, s) {   // -> [command, Accelotl shape, params, half height along the part's z]
    if (shape === "box") return ["part", "box", { size: [s, s, s] }, s / 2];
    if (shape === "tubs") return ["part", "tubs", { rIn: s / 4, rOut: s / 2, length: s }, s / 2];
    if (shape === "cons") return ["part", "cons", { rOut1: s / 2, rOut2: s / 4, length: s }, s / 2];
    if (shape === "sphere") return ["part", "sphere", { rOut: s / 2 }, s / 2];
    return ["virtualdetector", "box", { size: [2 * s, 2 * s, 0.01] }, 0.005];
  }
  function rotationTo(n) {       // the smallest rotation taking +z onto n (row-major)
    const z = new THREE.Vector3(0, 0, 1), q = new THREE.Quaternion().setFromUnitVectors(z, n.clone().normalize());
    const e = new THREE.Matrix4().makeRotationFromQuaternion(q).elements;
    return [e[0], e[4], e[8], e[1], e[5], e[9], e[2], e[6], e[10]];
  }
  async function addPartAt(shape, e) {
    if (dirtyBlock()) return;
    const s = niceSize(), [command, kind, params, h] = shapeOf(shape, s), name = uniqueName(PALETTE[shape] || shape);
    const hit = pick(e), it = realItem(hit ? hit.object.userData.item : null);
    let point, n = null;
    if (hit && it) {
      point = hit.point.clone();
      try { const f = await featureAt(it, hit, false); if (f && f.kind === "plane") { point = V3(f.point); n = V3(f.normal); } } catch (err) { /* mesh normal below */ }
      if (!n && hit.face) n = hit.face.normal.clone().transformDirection(it.mesh.matrixWorld);
    } else {
      const ray = rayAt(e), plane = new THREE.Plane().setFromNormalAndCoplanarPoint(V.camera.getWorldDirection(new THREE.Vector3()), V.controls.target);
      point = ray.intersectPlane(plane, new THREE.Vector3()) || V.controls.target.clone();
    }
    const g = grid();
    if (!n && g) point.set(snapTo(point.x, g), snapTo(point.y, g), snapTo(point.z, g));   // in empty space: on the grid
    const pos = n ? point.clone().add(n.clone().normalize().multiplyScalar(h)) : point;
    const op = { op: "add_part", name, command, shape: kind, params, position: pos.toArray(), rotation: n ? rotationTo(n) : [1, 0, 0, 0, 1, 0, 0, 0, 1],
                 label: `add ${command === "virtualdetector" ? "virtual detector" : PALETTE[shape]} ${name}` + (it ? ` on ${shortName(it)}` : "") };
    const finish = mat => { if (mat) op.material = mat; queueOps([op]); syncGhosts().then(() => { if (V.items.has(name)) selectOnly(name, true); }); };
    if (command === "virtualdetector") finish(null);
    else openPickerFor(`material of the new ${PALETTE[shape]} ${name}`, e.clientX, e.clientY, finish);
  }

  // ---- duplicate (part statements and new parts) and delete (statements removed, CAD parts excluded)
  function duplicateSel() {
    const its = selItems(); if (!its.length) { toast("select a part first"); return; }
    const ops = [];
    for (const it of its) {
      const w = new THREE.Box3().setFromObject(it.mesh).getSize(new THREE.Vector3()).x, g = grid() || 1;
      const M = new THREE.Matrix4().makeTranslation(Math.ceil((w * 1.1) / g) * g, 0, 0).multiply(it.mesh.matrix), t = matToOp(M);
      if (it.ghost) ops.push(Object.assign({}, ghostOp(it.p.id), { name: uniqueName(it.p.id.replace(/\d+$/, "")) }, t));
      else if (it.p.source && it.p.source.type === "statement") ops.push(Object.assign({ op: "duplicate_part", target: it.p.id, name: uniqueName(it.p.id + "_") }, t));
      else toast(`${shortName(it)} comes from a CAD file: copy it in the CAD tool`, true);
    }
    if (ops.length) { queueOps(ops); syncGhosts(); }
  }
  function deleteSel() {
    const its = selItems(); if (!its.length) { toast("select a part first"); return; }
    const ghosts = its.filter(it => it.ghost).map(it => it.p.id), ops = [];
    for (const it of its) {
      if (it.ghost) continue;
      if (it.p.source && it.p.source.type === "statement") ops.push({ op: "remove_part", target: it.p.id, label: `remove ${it.p.id}` });
      else if (effective(it.p, "enabled")) ops.push({ op: "set", target: it.p.id, key: "enabled", value: "0", label: `${it.p.id}: excluded from the simulation (it comes from a CAD file)` });
    }
    if (!ghosts.length && !ops.length) return;
    pushHistory();
    S.pending = S.pending.filter(o => !(GHOST_OPS.includes(o.op) && ghosts.includes(o.name)));
    if (ops.length) { S.pending.push(...ops); }
    S.sel.clear(); afterHistory(); E.undo.length && updateEditButtons();
  }
  $("editDup").addEventListener("click", duplicateSel);
  $("editDel").addEventListener("click", deleteSel);

  // ---- CAD files dropped onto the view: uploaded into imports/ (never over a file), then a new import or a new version
  async function dropFile(file) {
    const ff = formatOf(file.name);
    if (!ff || ff === "g4bl") { toast(`${file.name}: drop CAD files (STEP, IGES, BREP, STL, 3MF, OBJ, PLY) or GDML; a G4beamline file becomes a project in the Projects tab`, true); return; }
    toast(`uploading ${file.name}…`);
    let r;
    try {
      const body = file.arrayBuffer ? new Uint8Array(await file.arrayBuffer()) : file;
      const resp = await fetch("/api/upload?name=" + encodeURIComponent(file.name), { method: "POST", headers: { "Content-Type": "application/octet-stream", "X-Accelotl-Token": TOKEN }, body });
      r = await resp.json(); if (!resp.ok) throw new Error(r.error || resp.statusText);
    } catch (err) { toast(err.message, true); return; }
    E.drop = { file: r, material: null };
    $("dropTitle").textContent = file.name; $("dropText").textContent = `saved as ${r.path} next to the .acc file (${(r.size / 1e6).toFixed(2)} MB, ${r.format.toUpperCase()})`;
    $("dropAs").innerHTML = `<option value="">a new import</option>` + r.same_format_imports.map(id => `<option value="${esc(id)}">a new version of the import ${esc(id)}</option>`).join("");
    $("dropName").value = r.name; $("dropUnits").value = "mm";
    $("dropUnitsRow").hidden = !UNITLESS.has(r.format);
    $("dropNew").hidden = false; $("dropReport").innerHTML = ""; $("dropModal").hidden = false;
  }
  $("dropAs").addEventListener("change", async () => {
    const target = $("dropAs").value, d = E.drop, rep = $("dropReport");
    $("dropNew").hidden = !!target; rep.innerHTML = "";
    if (!target || !d) return;
    rep.textContent = `comparing with the import ${target} as it is now (parts that are new or changed are meshed first)…`;
    try {
      const r = await api("/api/cad-preview", { import: target, file: d.file.path });
      if (E.drop !== d || $("dropAs").value !== target) return;
      const n = k => r.rows.filter(x => x.change === k).length;
      rep.innerHTML = (r.errors.length ? `<b class="bad">${r.errors.map(esc).join("<br>")}</b><br>` : "") + (r.rows.length
        ? `${r.parts} parts; ${r.rows.length} differ from the version in use: ${n("changed")} changed or moved, ${n("added")} added, ${n("removed")} removed.` +
          `<table><tr><th>part</th><th>change</th><th>moved</th><th>rotated</th><th>volume</th></tr>` + r.rows.slice(0, 300).map(x =>
          `<tr><td>${esc(x.id)}</td><td>${x.change}</td><td class="num">${x.moved_mm !== undefined ? x.moved_mm.toFixed(4) + " mm" : ""}</td><td>${x.rotated ? "yes" : ""}</td><td class="num">${x.dvol_pct !== undefined ? x.dvol_pct.toFixed(4) + " %" : ""}</td></tr>`).join("") + "</table>"
        : `${r.parts} parts: the geometry is identical to the version in use.`);
    } catch (err) { rep.textContent = err.message; }
  });
  $("dropCancel").addEventListener("click", () => { $("dropModal").hidden = true; E.drop = null; });
  $("dropOk").addEventListener("click", async () => {
    const d = E.drop; if (!d) return;
    const target = $("dropAs").value, f = d.file;
    const ops = [];
    if (target) ops.push({ op: "import_file", target, value: f.path, label: `${target}: new CAD file ${f.path}` });
    else {
      const name = ($("dropName").value || f.name).trim();
      if (!/^[A-Za-z_][\w.-]*$/.test(name)) { toast("name: letters, digits, _ . - (starting with a letter)", true); return; }
      const q = /[\s"#]/.test(f.path) ? `"${f.path}"` : f.path;
      const line = `import ${q} name=${name}` + (UNITLESS.has(f.format) && $("dropUnits").value !== "mm" ? ` units=${$("dropUnits").value}` : "");
      if (f.format === "gdml") ops.push({ op: "add_import", name, line, label: `import ${f.path} as ${name}` });   // GDML brings its materials
      else {                              // the file's material types, one by one: part of the one import edit
        let r;
        try { r = await api("/api/cad-file-materials", { file: f.path, name }); } catch (err) { toast(err.message, true); return; }
        $("dropModal").hidden = true;
        const decisions = await walkMaterials(r.groups, "import", `${f.name}: the materials of its parts`);
        if (!decisions) { $("dropModal").hidden = false; return; }
        try { r = await api("/api/cad-materials", { import: name, decisions, new_import: line }); } catch (err) { toast(err.message, true); return; }
        ops.push(...r.ops);
      }
    }
    $("dropModal").hidden = true; E.drop = null;
    queueOps(ops); openReview();
  });

  // ============================================================ pending operations
  const isPending = id => S.pending.some(o => o.target === id);
  function pendingValue(id, key) { for (let i = S.pending.length - 1; i >= 0; i--) { const o = S.pending[i]; if (o.target === id && o.key === key) return o.op === "unset" ? null : o.value; } return undefined; }
  function effective(p, key) {
    const v = pendingValue(p.id, key);
    if (key === "enabled") { if (v === undefined) return p.enabled; return v === null ? true : !(v === "0" || v === "false"); }
    if (key === "material") return v === undefined ? p.material : v;
    return v;
  }
  function queueOps(ops) {
    if (dirtyBlock()) return;
    if (ops.length) pushHistory();
    for (const op of ops) {
      const same = o => o.op === op.op && o.target === op.target && o.key === op.key && o.name === op.name && o.import === op.import && o.cadmaterial === op.cadmaterial;
      S.pending = S.pending.filter(o => !same(o));
      if (op.op === "move") S.pending = S.pending.filter(o => !(o.target === op.target && ["offset", "rotate", "position", "rotation"].includes(o.key)));
      if ((op.op === "set" || op.op === "unset") && ["offset", "rotate", "position", "rotation"].includes(op.key)) S.pending = S.pending.filter(o => !(o.op === "move" && o.target === op.target));
      S.pending.push(op);
    }
    S.proposal = null;
    updatePendingUI(); recolor(); showSelected();
    if (J.data && J.data.length) renderTracks();
  }
  const queueOp = op => queueOps([op]);
  function updatePendingUI() {
    const n = S.pending.length;
    $("banner").hidden = n === 0;
    $("bannerText").textContent = `${n} change${n === 1 ? "" : "s"} made in the 3D view, not yet in the code`;
    $("codeDot").hidden = n === 0;
    $("reviewPrompt").hidden = n === 0;
    $("reviewMsg").textContent = `${n} change${n === 1 ? "" : "s"} from the 3D view, highlighted in the code. Keep them?`;
    for (const b of document.querySelectorAll("#codeViews button")) if (b.dataset.v !== "editor") b.disabled = n === 0;
    $("code").readOnly = n > 0;
    if (n === 0 && S.codeView !== "editor") setCodeView("editor");
  }
  $("bannerReview").addEventListener("click", () => openReview());
  async function ensureProposal() {
    if (S.proposal || !S.pending.length) return S.proposal;
    try { S.proposal = await api("/api/propose", { text: S.saved, ops: S.pending }); }
    catch (e) { toast("could not compute the changes: " + e.message, true); S.proposal = null; }
    return S.proposal;
  }
  async function openReview() { setTab("code"); if (await ensureProposal()) setCodeView("after"); }
  async function acceptChanges(keep) {
    const total = S.pending.length;
    try {
      const res = await api("/api/accept", { text: S.saved, ops: S.pending, keep, base_mtime: S.mtime, have: Object.keys(S.solids) });
      S.text = S.saved = res.text; S.mtime = res.mtime; S.pending = []; S.proposal = null; S.dirty = false; clearHistory(); E.ghosts.clear(); E.shapes.clear(); endMate();
      setCodeView("editor"); $("code").value = S.text;
      loadScene(res.scene); updateSaveBtn();
      toast(keep.length ? `${keep.length} of ${total} change${total === 1 ? "" : "s"} written to the file` : "all changes discarded");
    } catch (e) { toast(e.message, true); }
  }
  function discardAll() { S.pending = []; S.proposal = null; clearHistory(); E.ghosts.clear(); E.shapes.clear(); endMate(); setCodeView("editor"); loadScene(S.scene); toast("changes from the 3D view discarded"); }
  $("keepAll").addEventListener("click", async () => { const p = await ensureProposal(); if (p) acceptChanges(p.changes.map(c => c.id)); });
  $("discardAll").addEventListener("click", discardAll);
  $("reviewOne").addEventListener("click", async () => { const p = await ensureProposal(); if (!p) return; S.review = { i: 0, keep: new Map() }; showReviewStep(); });
  function showReviewStep() {
    const p = S.proposal, r = S.review, c = p.changes[r.i];
    $("reviewModal").hidden = false;
    $("rvTitle").textContent = `change ${r.i + 1} of ${p.changes.length}`;
    $("rvLabel").textContent = c.label;
    $("rvDiff").innerHTML = c.before.map((l, k) => diffLine(c.before_lines[k], l, "old")).join("") + c.after.map((l, k) => diffLine(c.after_lines[k], l, "new")).join("");
    $("rvBack").disabled = r.i === 0;
    $("rvKeep").focus();
  }
  function reviewDecide(keep) {
    const p = S.proposal, r = S.review;
    if (!p || !r) { $("reviewModal").hidden = true; return; }
    r.keep.set(p.changes[r.i].id, keep);
    if (r.i + 1 < p.changes.length) { r.i++; showReviewStep(); return; }
    $("reviewModal").hidden = true;
    const kept = p.changes.filter(c => r.keep.get(c.id)).map(c => c.id);
    S.review = null;
    acceptChanges(kept);
  }
  $("rvKeep").addEventListener("click", () => reviewDecide(true));
  $("rvDrop").addEventListener("click", () => reviewDecide(false));
  $("rvBack").addEventListener("click", () => { if (S.review && S.review.i > 0) { S.review.i--; showReviewStep(); } });
  $("rvCancel").addEventListener("click", () => { $("reviewModal").hidden = true; S.review = null; });

  // ============================================================ panel: list, selection, parameters
  let rows = new Map();
  const EYE = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M1 12s4-7 11-7 11 7 11 7-4 7-11 7S1 12 1 12z"/><circle cx="12" cy="12" r="3"/></svg>';
  const EYE_OFF = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M1 12s4-7 11-7c2.2 0 4.1.7 5.7 1.7M23 12s-4 7-11 7c-2.2 0-4.1-.7-5.7-1.7"/><path d="M3 3l18 18"/></svg>';
  function renderPanelStatic() {
    const sc = S.scene;
    $("title").textContent = sc.title; $("subtitle").textContent = S.path;
    const params = $("params"); params.innerHTML = "";
    for (const name of Object.keys(sc.params).sort()) { const d = document.createElement("div"); d.className = "it"; d.textContent = `${name} = ${sc.params[name]}${name in sc.overrides ? "   (command line)" : ""}`; params.appendChild(d); }
  }
  function badges(p) {
    const b = [];
    if (isPending(p.id)) b.push(["pd", "pending"]);
    const mat = effective(p, "material");
    if (p.material_error || (!mat && effective(p, "enabled"))) b.push(["er", mat ? "material?" : "no material"]);
    if (p.rep.mode === "exact") b.push(["ex", "exact"]); else b.push(["", MESH_FILE.has(p.rep.type) ? p.rep.type : "mesh"]);
    if (p.rep.mode === "mesh" && p.rep.tol_met === false && !MESH_FILE.has(p.rep.type)) b.push(["wa", "tol"]);
    if (p.rep.mode === "mesh" && p.rep.watertight === false) b.push(["wa", "open"]);
    if (p.cad && p.cad.deviates) b.push(["mv", "moved"]);
    if (!effective(p, "enabled")) b.push(["", "excluded"]);
    return b;
  }
  function renderList() {
    if (!S.scene) return;
    const list = $("list"), top = list.scrollTop; list.innerHTML = ""; rows = new Map(); S.listOrder = [];
    const groups = [];
    for (const imp of S.scene.imports) groups.push([`import:${imp.id}`, `${imp.id} · ${imp.file}`, S.scene.placements.filter(p => p.cad && p.cad.import === imp.id)]);
    groups.push(["parts", "parts", S.scene.placements.filter(p => !p.cad && p.group === "solids")]);
    groups.push(["detectors", "virtual detectors", S.scene.placements.filter(p => p.group === "detectors")]);
    for (const [key, title, ps] of groups) {
      if (!ps.length) continue;
      const head = document.createElement("div"); head.className = "g";
      const col = S.collapsed.has(key);
      head.textContent = `${col ? "▸" : "▾"} ${title} · ${ps.length}`;
      head.title = "click: fold · Ctrl+click: select this group";
      head.addEventListener("click", e => {
        if (e.ctrlKey || e.metaKey) { setSelection(ps.map(p => p.id), ps[0].id); return; }
        if (col) S.collapsed.delete(key); else S.collapsed.add(key); renderList();
      });
      list.appendChild(head);
      if (col) continue;
      for (const p of ps) {
        S.listOrder.push(p.id);
        const visible = isVisible(p), hiddenByUser = S.hidden.has(p.id);
        const row = document.createElement("div");
        row.className = "it" + (S.sel.has(p.id) ? " sel" : "") + (!visible || !effective(p, "enabled") ? " off" : "");
        row.title = p.id;
        const cb = document.createElement("input"); cb.type = "checkbox"; cb.checked = S.sel.has(p.id); cb.title = "select";
        cb.addEventListener("click", e => { e.stopPropagation(); toggleSel(p.id); }); cb.addEventListener("dblclick", e => e.stopPropagation());
        const eye = document.createElement("button"); eye.type = "button"; eye.className = "eye" + (hiddenByUser ? " off" : "");
        eye.innerHTML = hiddenByUser ? EYE_OFF : EYE; eye.title = hiddenByUser ? "hidden: click to show" : "click to hide";
        eye.addEventListener("click", e => { e.stopPropagation(); setHidden([p.id], !S.hidden.has(p.id)); }); eye.addEventListener("dblclick", e => e.stopPropagation());
        const sw = document.createElement("i"); sw.style.background = `rgb(${p.color.slice(0, 3).map(c => Math.round(255 * c)).join(",")})`;
        const nm = document.createElement("span"); nm.className = "nm"; nm.textContent = p.cad ? p.id.slice(p.cad.import.length + 1) : p.id;
        const bs = document.createElement("span"); bs.className = "badges";
        for (const [cls, t] of badges(p)) { const s = document.createElement("span"); s.className = "badge " + cls; s.textContent = t; bs.appendChild(s); }
        row.append(cb, eye, sw, nm, bs);
        row.addEventListener("click", e => {
          if (e.ctrlKey && e.shiftKey) {
            if (!S.sel.has(p.id)) selectOnly(p.id);
            openPicker([...S.sel].map(id => V.items.get(id).p), e.clientX, e.clientY); return;
          }
          if (e.ctrlKey || e.metaKey) { toggleSel(p.id); return; }
          if (e.shiftKey) { selectRange(p.id); return; }
          later(() => { selectOnly(p.id); const it = V.items.get(p.id); if (it && isVisible(p)) flyToItems([it]); });
        });
        row.addEventListener("dblclick", e => { if (e.ctrlKey || e.shiftKey || e.metaKey) return; cancelLater(); setHidden([p.id], !S.hidden.has(p.id)); });
        row.addEventListener("contextmenu", e => { e.preventDefault(); cancelLater(); const it = V.items.get(p.id); if (it) openMenu(e.clientX, e.clientY, it, false); });
        row.addEventListener("mouseenter", () => highlight(V.items.get(p.id) || null, true));
        row.addEventListener("mouseleave", () => highlight(null, true));
        list.appendChild(row); rows.set(p.id, row);
      }
    }
    list.scrollTop = top;
    updateSelBar();
  }
  function showSelected() {
    const its = selItems(), box = $("selBox");
    box.hidden = !its.length || !S.cardOpen;          // the part's properties live in its right-click menu
    if (!its.length) { if (S.cardOpen) closeCtx(); return; }
    const cs = its.map(x => toHex(dispColor(x.p))), same = cs.every(c => c === cs[0]);
    $("selColorBtn").style.background = same ? cs[0] : `linear-gradient(135deg, ${cs[0]} 50%, ${cs[cs.length - 1]} 50%)`;
    $("selHex").value = same ? cs[0] : ""; $("selHex").placeholder = same ? "#rrggbb" : "mixed";
    $("selHex").classList.toggle("pending", its.some(x => pendingValue(x.p.id, "color") !== undefined));
    const many = its.length > 1, it = many ? (V.items.get(S.primary) || its[0]) : its[0], p = it.p;
    $("selMulti").hidden = !many;
    $("selPrim").hidden = many || !!p.cad; $("selCad").hidden = many || !p.cad;
    if (many) {
      $("selName").textContent = `${its.length} parts`;
      $("selInfo").textContent = its.slice(0, 6).map(shortName).join("\n") + (its.length > 6 ? `\n… and ${its.length - 6} more` : "");
      const mats = new Set(its.map(x => effective(x.p, "material") || "— none —"));
      const mp = its.some(x => pendingValue(x.p.id, "material") !== undefined);
      $("selMaterial").textContent = (mats.size === 1 ? [...mats][0] : `mixed (${mats.size} materials)`) + (mp ? "   (pending)" : "");
      $("selMaterial").classList.toggle("loud", mp);
      const en = its.map(x => effective(x.p, "enabled"));
      $("selEnabled").checked = en.every(Boolean); $("selEnabled").indeterminate = !en.every(Boolean) && en.some(Boolean);
      showStep(its);
      $("resetCad").hidden = !its.some(x => x.p.cad && (x.p.cad.deviates || S.pending.some(o => o.op === "move" && o.target === x.p.id)));
      const a = its.every(x => S.opacity.has(x.p.id)) ? S.opacity.get(its[0].p.id) : 1;
      $("selOpacity").value = Math.round(a * 100); $("vSelOpacity").textContent = "applies to all";
      return;
    }
    $("selEnabled").indeterminate = false;
    $("selName").textContent = p.id;
    $("selInfo").textContent = (p.info || []).slice(1).join("\n");
    const mat = effective(p, "material"), mp = pendingValue(p.id, "material") !== undefined;
    $("selMaterial").textContent = (mat || "— none: choose one —") + (mp ? "   (pending)" : "");
    $("selMaterial").classList.toggle("loud", mp);
    const val = (key, fallback) => { const v = pendingValue(p.id, key); return v === undefined ? fallback : (v === null ? "" : v); };
    const moveOp = S.pending.find(o => o.op === "move" && o.target === p.id);
    if (!p.cad) {
      const a = p.source.args || {};
      $("selPos").value = moveOp ? moveOp.position.map(x => num(x, 6)).join(",") : val("position", a.position || "0,0,0");
      $("selRot").value = moveOp ? "(pending move)" : val("rotation", a.rotation || "");
      $("selPos").classList.toggle("pending", !!moveOp || pendingValue(p.id, "position") !== undefined);
      $("selRot").classList.toggle("pending", !!moveOp || pendingValue(p.id, "rotation") !== undefined);
    } else {
      $("selOffset").value = moveOp ? "(pending move)" : val("offset", p.cad.offset || "");
      $("selRotate").value = moveOp ? "(pending move)" : val("rotate", p.cad.rotate || "");
      $("selOffset").classList.toggle("pending", !!moveOp || pendingValue(p.id, "offset") !== undefined);
      $("selRotate").classList.toggle("pending", !!moveOp || pendingValue(p.id, "rotate") !== undefined);
      $("selMode").value = val("mode", p.cad.mode);
      $("selTol").value = val("tol", String(p.cad.tol));
      $("selMode").classList.toggle("pending", pendingValue(p.id, "mode") !== undefined);
    }
    $("selEnabled").checked = effective(p, "enabled");
    renderShapeFields(p);
    showStep(its);
    $("resetCad").hidden = !(p.cad && (p.cad.deviates || moveOp));
    const own = S.opacity.has(p.id), a = own ? S.opacity.get(p.id) : p.color[3];
    $("selOpacity").value = Math.round(a * 100); $("vSelOpacity").textContent = a.toFixed(2) + (own ? "" : " (file)");
  }
  const single = () => { const its = selItems(); return its.length === 1 ? its[0] : null; };
  // the step limit of the selected parts: their own stepmax= (pending or in the file); the placeholder says what
  // applies without one (physics stepmax, or none)
  function showStep(its) {
    const own = its.map(x => { const v = pendingValue(x.p.id, "stepmax"); return v === undefined ? (x.p.stepmax == null ? "" : String(x.p.stepmax)) : (v === null ? "" : v); });
    const same = own.every(v => v === own[0]);
    const phys = S.scene && S.scene.physics_stepmax;
    $("selStep").value = same ? own[0] : "";
    $("selStep").placeholder = !same ? "mixed" : phys ? `${phys} mm (physics stepmax)` : "none (mm)";
    $("selStep").classList.toggle("pending", its.some(x => pendingValue(x.p.id, "stepmax") !== undefined));
  }
  function onEnter(id, f) { $(id).addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); f($(id).value.trim()); } }); }
  onEnter("selPos", v => { const it = single(); if (!it || !v) return; queueOp({ op: "set", target: it.p.id, key: "position", value: v }); previewTyped(it, v); });
  onEnter("selRot", v => { const it = single(); if (!it || v === "(pending move)") return; queueOp(v ? { op: "set", target: it.p.id, key: "rotation", value: v } : { op: "unset", target: it.p.id, key: "rotation" }); });
  onEnter("selOffset", v => { const it = single(); if (!it || v === "(pending move)") return; queueOp(v ? { op: "set", target: it.p.id, key: "offset", value: v } : { op: "unset", target: it.p.id, key: "offset" }); });
  onEnter("selRotate", v => { const it = single(); if (!it || v === "(pending move)") return; queueOp(v ? { op: "set", target: it.p.id, key: "rotate", value: v } : { op: "unset", target: it.p.id, key: "rotate" }); });
  onEnter("selStep", v => {
    const ps = selItems().map(it => it.p);
    if (!ps.length) return;
    if (v && /^[-+0-9.eE]+$/.test(v) && !(+v > 0)) { toast("step limit: a length > 0 in mm (empty removes it)", true); return; }
    queueOps(ps.map(p => v ? { op: "set", target: p.id, key: "stepmax", value: v }
                           : (p.stepmax != null || pendingValue(p.id, "stepmax") !== undefined ? { op: "unset", target: p.id, key: "stepmax" } : null)).filter(Boolean));
  });
  onEnter("selTol", v => { const it = single(); if (!it || !v) return; if (!(+v > 0)) { toast("tol must be a positive number (mm)", true); return; } queueOp({ op: "set", target: it.p.id, key: "tol", value: v }); });
  $("selMode").addEventListener("change", () => { const it = single(); if (it) queueOp({ op: "set", target: it.p.id, key: "mode", value: $("selMode").value }); });
  $("selEnabled").addEventListener("change", () => setEnabled(selItems().map(it => it.p), $("selEnabled").checked));
  function setEnabled(ps, on) {
    queueOps(ps.filter(p => effective(p, "enabled") !== on).map(p => on ? { op: "unset", target: p.id, key: "enabled" } : { op: "set", target: p.id, key: "enabled", value: "0" }));
  }
  function previewTyped(it, posText) {   // plain numbers can be previewed; expressions only after keeping
    const v = posText.split(",").map(Number);
    if (v.length !== 3 || v.some(x => !isFinite(x))) return;
    const M = it.mesh.matrix.clone(); M.setPosition(v[0], v[1], v[2]); setItemMatrix(it, M);
  }
  $("resetCad").addEventListener("click", () => {
    const ops = [];
    for (const it of selItems()) {
      if (!it.p.cad) continue;
      S.pending = S.pending.filter(o => !(o.target === it.p.id && (o.op === "move" || o.key === "offset" || o.key === "rotate")));
      const c = it.p.cad;
      setItemMatrix(it, transformOf(c.import_transform).multiply(transformOf(c.cad_transform)).multiply(transformOf(c.local_frame)));
      if (c.deviates) ops.push({ op: "unset", target: it.p.id, key: "offset" }, { op: "unset", target: it.p.id, key: "rotate" });
    }
    if (ops.length) queueOps(ops); else { S.proposal = null; updatePendingUI(); renderList(); showSelected(); paintAll(); }
  });
  $("selOpacity").addEventListener("input", () => { for (const it of selItems()) S.opacity.set(it.p.id, +$("selOpacity").value / 100); applyVisibility(); showSelected(); });
  $("selClear").addEventListener("click", () => { closeCtx(); setSelection([], null); });
  $("selColorBtn").addEventListener("click", e => {
    const its = selItems(); if (!its.length) return;
    const r = $("selColorBtn").getBoundingClientRect();
    openColorPop(r.left, r.bottom + 4, its.length > 1 ? `colour of ${its.length} parts` : `colour of ${shortName(its[0])}`, $("selHex").value,
                 "default (CAD file / material)", hex => setColor(selItems().map(it => it.p), hex));
    e.stopPropagation();
  });
  onEnter("selHex", v => { const h = hexOk(v); if (!h) { toast("a colour is a hex code #rrggbb", true); return; } setColor(selItems().map(it => it.p), h); });
  $("selColorDef").addEventListener("click", () => setColor(selItems().map(it => it.p), null));
  $("moveBtn").addEventListener("click", () => { closeCtx(); startGizmo("translate"); });
  $("rotateBtn").addEventListener("click", () => { closeCtx(); startGizmo("rotate"); });
  $("selMaterial").addEventListener("click", e => { const its = selItems(); if (!its.length) return; const r = $("selMaterial").getBoundingClientRect(); openPicker(its.map(it => it.p), r.left, r.bottom + 4); e.stopPropagation(); });

  // ============================================================ material picker (one part or the selection)
  const COMMON = ["G4_Al", "G4_Cu", "G4_STAINLESS-STEEL", "G4_Fe", "G4_Ti", "G4_W", "G4_Pb", "G4_Si", "G4_KAPTON", "G4_MYLAR",
    "G4_PLASTIC_SC_VINYLTOLUENE", "G4_POLYSTYRENE", "G4_POLYETHYLENE", "G4_TEFLON", "G4_BRASS", "G4_AIR", "G4_Galactic", "G4_WATER"];
  const picker = { ps: [], items: [], act: 0, onPick: null };
  async function openPickerFor(title, x, y, onPick, opts = {}) {   // opts.nistOnly: for a new project (no materials of this file)
    if (!opts.anyState && dirtyBlock()) return;
    try { await loadNist(); } catch (e) { toast(e.message, true); return; }
    picker.ps = []; picker.onPick = onPick; picker.nistOnly = !!opts.nistOnly;
    const pk = $("picker"); pk.hidden = false;
    pk.style.left = Math.max(6, Math.min(x, window.innerWidth - 340)) + "px";
    pk.style.top = Math.max(6, Math.min(y, window.innerHeight - 380)) + "px";
    $("pickTitle").textContent = title;
    $("pickInput").value = ""; renderPicker(); $("pickInput").focus();
  }
  async function loadNist() { if (!S.nist) S.nist = (await api("/api/materials")).nist; return S.nist; }
  async function openPicker(ps, x, y) {
    if (!ps.length || dirtyBlock()) return;
    try { await loadNist(); } catch (e) { toast(e.message, true); return; }
    picker.ps = ps;
    const pk = $("picker"); pk.hidden = false;
    pk.style.left = Math.max(6, Math.min(x, window.innerWidth - 340)) + "px";
    pk.style.top = Math.max(6, Math.min(y, window.innerHeight - 380)) + "px";
    const mats = new Set(ps.map(p => effective(p, "material") || "none"));
    $("pickTitle").textContent = ps.length === 1 ? `material of ${ps[0].id}` + (effective(ps[0], "material") ? ` (now ${effective(ps[0], "material")})` : " (none yet)")
      : `material of ${ps.length} selected parts (now: ${mats.size === 1 ? [...mats][0] : mats.size + " different"})`;
    $("pickInput").value = ""; renderPicker(); $("pickInput").focus();
  }
  function closePicker() { $("picker").hidden = true; picker.ps = []; picker.onPick = null; picker.nistOnly = false; }
  // densities are kept in g/cm3 (as the .acc file's density=) and SHOWN in SI units, kg/m3
  function kgm3(d) {
    if (d === null || d === undefined) return "—";
    const v = d * 1000;
    return (v !== 0 && (Math.abs(v) < 0.01 || Math.abs(v) >= 1e7) ? v.toExponential(3) : String(+v.toPrecision(5))) + " kg/m³";
  }
  function densityOf(name) {
    const u = S.scene && S.scene.materials && S.scene.materials[name];
    if (u) return u.density;
    const n = S.nist && S.nist.find(m => m.name === name);
    return n ? n.density : null;
  }
  function renderPicker() {
    const q = $("pickInput").value.trim().toLowerCase();
    const user = picker.nistOnly ? [] : Object.values(S.scene.materials || {}).map(m => ({ name: m.name, density: m.density, user: true }));
    const byName = new Map(S.nist.map(m => [m.name, m]));
    const ordered = [...user, ...COMMON.filter(n => byName.has(n)).map(n => byName.get(n)), ...S.nist.filter(m => !COMMON.includes(m.name))];
    picker.items = ordered.filter(m => !q || m.name.toLowerCase().includes(q)).slice(0, 200);
    picker.act = 0;
    const cur = picker.ps.length === 1 ? effective(picker.ps[0], "material") : null;   // (none when choosing for a new part)
    $("pickList").innerHTML = picker.items.map((m, i) => `<li data-i="${i}" class="${i === 0 ? "act" : ""} ${m.name === cur ? "cur" : ""}"><span>${esc(m.name)}${m.user ? " · defined in file" : ""}</span><span class="d">${kgm3(m.density)}</span></li>`).join("") || "<li>no match</li>";
  }
  $("pickInput").addEventListener("input", renderPicker);
  $("pickInput").addEventListener("keydown", e => {
    const lis = $("pickList").querySelectorAll("li[data-i]");
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault(); if (!lis.length) return;
      lis[picker.act].classList.remove("act"); picker.act = (picker.act + (e.key === "ArrowDown" ? 1 : lis.length - 1)) % lis.length;
      lis[picker.act].classList.add("act"); lis[picker.act].scrollIntoView({ block: "nearest" });
    } else if (e.key === "Enter") { e.preventDefault(); choose(picker.act); }
    else if (e.key === "Escape") closePicker();
  });
  $("pickList").addEventListener("click", e => { const li = e.target.closest("li[data-i]"); if (li) choose(+li.dataset.i); });
  function choose(i) {
    const m = picker.items[i], ps = picker.ps;
    if (m && picker.onPick) { const f = picker.onPick; closePicker(); f(m.name); return; }
    if (!m || !ps.length) return;
    closePicker();
    const ops = ps.filter(p => effective(p, "material") !== m.name).map(p => ({ op: "set", target: p.id, key: "material", value: m.name }));
    if (!ops.length) return;
    queueOps(ops);
    toast(`material ${m.name} for ${ops.length === 1 ? shortName(V.items.get(ops[0].target)) : ops.length + " parts"} (pending: review it in the Code tab)`);
  }

  // ============================================================ measuring (exact B-rep through the server)
  const MZ = { mode: null, pts: [], group: null, temp: null, list: [], seq: 0, busy: false, hover: null };
  const MODES = {
    distance: { n: 2, hint: "distance: click two points" },
    angle: { n: 3, hint: "angle: click three points (the angle is at the second)" },
    faces: { n: 2, hint: "face angle: click two faces (plane normals, cylinder/cone axes)" },
    size: { n: 1, hint: "dimensions: click a part" },
    field: { n: 1, hint: "field: click a part (the field at that point, exactly as Geant4 evaluates it)" },
  };
  const SNAP_HINT = " · Shift: centre of a circle / axis of a cylinder · Alt: raw mesh point · Esc: stop";
  function setMeasureMode(m) {
    if (m && MZ.mode === m) m = null;
    MZ.mode = m; MZ.pts = []; clearGroup(MZ.temp); MZ.hover = null;
    for (const b of document.querySelectorAll("#measureModes button")) b.setAttribute("aria-pressed", b.dataset.m === m);
    $("mhint").hidden = !m;
    if (m) { stopGizmo(); $("mhint").textContent = MODES[m].hint + (m === "size" || m === "field" ? " · Esc: stop" : SNAP_HINT); $("info").hidden = true; }
    $("probebar").hidden = m !== "field";
    $("c").style.cursor = m ? "crosshair" : "";
  }
  for (const b of document.querySelectorAll("#measureModes button")) b.addEventListener("click", () => setMeasureMode(b.dataset.m));
  function clearGroup(g) { if (!g) return; while (g.children.length) { const c = g.children[0]; g.remove(c); disposeObj(c); } }
  function disposeObj(o) { o.traverse(x => { if (x.geometry) x.geometry.dispose(); if (x.material) { if (x.material.map) x.material.map.dispose(); x.material.dispose(); } }); }
  const mcolor = () => css("--meas") || "#e8590c";
  function mDot(p, hollow) {
    const m = new THREE.Mesh(new THREE.SphereGeometry(1, 14, 10), new THREE.MeshBasicMaterial({ color: new THREE.Color(mcolor()), depthTest: false, depthWrite: false, transparent: true, opacity: hollow ? 0.45 : 1 }));
    m.position.copy(p); m.renderOrder = 3001; m.userData.px = hollow ? 6 : 4.5; return m;
  }
  function mLine(a, b, dashed) {
    const g = new THREE.BufferGeometry().setFromPoints([a, b]);
    const mat = new THREE.LineBasicMaterial({ color: new THREE.Color(mcolor()), depthTest: false, transparent: true, opacity: dashed ? 0.55 : 1 });
    const l = new THREE.Line(g, mat); l.renderOrder = 3000; return l;
  }
  function mTag(text, p) {
    const s = G4BL.label(THREE, text, 1, mcolor()); s.position.copy(p); s.renderOrder = 3002;
    s.center.set(0.5, -0.35); s.userData.px = 15; s.userData.aspect = s.scale.x / s.scale.y; return s;
  }
  const tmpV = new THREE.Vector3();
  function measureFrame() {   // constant on-screen size of dots and labels
    const h = $("c").clientHeight || 800, k = 2 * Math.tan(V.camera.fov * Math.PI / 360) / h;
    for (const g of [MZ.group, MZ.temp, E.group].filter(Boolean)) g.traverse(o => {
      if (!o.userData.px) return;
      const wpp = V.camera.position.distanceTo(o.getWorldPosition(tmpV)) * k, s = o.userData.px * wpp;
      if (o.isSprite) o.scale.set(s * o.userData.aspect, s, 1); else o.scale.setScalar(s);
    });
  }
  function measureHover(hit) {
    if (!MZ.temp) return;
    if (MZ.hover) { MZ.temp.remove(MZ.hover); disposeObj(MZ.hover); MZ.hover = null; }
    if (!MZ.mode || !hit || MZ.mode === "size") return;
    MZ.hover = mDot(hit.point, true); MZ.temp.add(MZ.hover);
  }
  const V3 = a => new THREE.Vector3(a[0], a[1], a[2]);
  const fmtv = v => `(${f4(v.x)}, ${f4(v.y)}, ${f4(v.z)})`;
  async function snapPoint(it, hit, e) {
    const meshN = hit.face ? hit.face.normal.clone().transformDirection(it.mesh.matrixWorld) : null;
    const base = { p: hit.point.clone(), kind: "on the mesh (not snapped)", dir: meshN, dirKind: "mesh normal", part: shortName(it), exact: false };
    if (e.altKey) return base;
    const wpp = V.camera.position.distanceTo(hit.point) * 2 * Math.tan(V.camera.fov * Math.PI / 360) / ($("c").clientHeight || 800);
    let f;
    try { f = await api("/api/measure", Object.assign({ what: "point", text: S.text, part: it.p.id, point: hit.point.toArray(), snap_mm: 12 * wpp }, matToOp(it.mesh.matrix))); }
    catch (err) { toast("exact measurement failed: " + err.message, true); return base; }
    if (!f.exact || !f.surface) return Object.assign(base, { kind: MESH_FILE.has(it.p.rep.type) ? `on the ${it.p.rep.type.toUpperCase()} mesh (no exact geometry)` : base.kind });
    const s = f.surface, sdir = s.normal ? V3(s.normal) : s.axis_dir ? V3(s.axis_dir) : null;
    const out = { part: shortName(it), exact: true, dir: sdir || meshN, dirKind: s.normal ? "normal" : s.axis_dir ? "axis" : "mesh normal", surface: s.type };
    if (e.shiftKey) {
      if (f.edge && f.edge.type === "circle") return Object.assign(out, { p: V3(f.edge.centre), kind: `centre of a circular edge, r ${f4(f.edge.radius)}`, dir: V3(f.edge.axis), dirKind: "axis" });
      if (s.axis_point) return Object.assign(out, { p: V3(s.axis_point), kind: `on the ${s.type.toLowerCase()} axis` + (s.radius ? `, r ${f4(s.radius)}` : "") });
      if (s.centre) return Object.assign(out, { p: V3(s.centre), kind: `centre of the ${s.type.toLowerCase()}` + (s.radius ? `, r ${f4(s.radius)}` : "") });
    }
    if (f.vertex) return Object.assign(out, { p: V3(f.vertex.point), kind: "vertex (exact)" });
    return Object.assign(out, { p: V3(s.point), kind: `on the ${s.type.toLowerCase()} surface (exact; the mesh was ${f4(s.dist)} mm away)` });
  }
  async function measureClick(e, hit, it) {
    if (!it || MZ.busy) return;
    if (MZ.mode === "size") { await addDimensions(it); return; }
    if (MZ.mode === "field") { await probeAt(hit.point.clone(), shortName(it)); return; }
    MZ.busy = true;
    try {
      const sp = await snapPoint(it, hit, e);
      if (!MZ.mode) return;
      MZ.pts.push(sp);
      MZ.temp.add(mDot(sp.p));
      if (MZ.pts.length > 1) MZ.temp.add(mLine(MZ.pts[MZ.pts.length - 2].p, sp.p, true));
      $("mhint").textContent = `${MODES[MZ.mode].hint}: ${MZ.pts.length} of ${MODES[MZ.mode].n} · ${sp.kind}` + SNAP_HINT;
      if (MZ.pts.length === MODES[MZ.mode].n) { finishMeasure(); MZ.pts = []; clearGroup(MZ.temp); MZ.hover = null; $("mhint").textContent = MODES[MZ.mode].hint + SNAP_HINT; }
    } finally { MZ.busy = false; }
  }
  function addMeasure(kind, objs, summary, detail, extra) {
    const g = new THREE.Group(); for (const o of objs) g.add(o); MZ.group.add(g);
    MZ.list.push(Object.assign({ id: ++MZ.seq, kind, g, summary, detail }, extra || {}));
    renderMeasures();
  }
  function finishMeasure() {
    const P = MZ.pts, pl = q => `${q.part}: ${q.kind}`;
    if (MZ.mode === "distance") {
      const a = P[0].p, b = P[1].p, d = b.clone().sub(a), L = d.length();
      addMeasure("distance", [mLine(a, b), mDot(a), mDot(b), mTag(`${f4(L)} mm`, a.clone().add(b).multiplyScalar(0.5))],
        `distance ${f4(L)} mm`, `Δx ${f4(d.x)} · Δy ${f4(d.y)} · Δz ${f4(d.z)} mm\nA ${fmtv(a)}  ${pl(P[0])}\nB ${fmtv(b)}  ${pl(P[1])}`,
        { line: [a.toArray(), b.toArray()] });
    } else if (MZ.mode === "angle") {
      const [a, b, c] = P.map(q => q.p), u = a.clone().sub(b), v = c.clone().sub(b);
      const ang = THREE.MathUtils.radToDeg(u.angleTo(v));
      addMeasure("angle", [mLine(b, a), mLine(b, c), mDot(a), mDot(b), mDot(c), mTag(`${ang.toFixed(4)}°`, b)],
        `angle ${ang.toFixed(4)}°`, `at B ${fmtv(b)}  ${pl(P[1])}\nA ${pl(P[0])}\nC ${pl(P[2])}`);
    } else if (MZ.mode === "faces") {
      const [q1, q2] = P;
      if (!q1.dir || !q2.dir) { toast("no direction at one of the points", true); return; }
      const ang = THREE.MathUtils.radToDeg(q1.dir.angleTo(q2.dir)), axes = q1.dirKind === "axis" || q2.dirKind === "axis";
      const len = Math.max(2, q1.p.distanceTo(q2.p) * 0.25);
      const tag = axes ? `${Math.min(ang, 180 - ang).toFixed(4)}° between axes` : `${ang.toFixed(4)}° between normals`;
      addMeasure("face angle", [mLine(q1.p, q1.p.clone().addScaledVector(q1.dir, len)), mLine(q2.p, q2.p.clone().addScaledVector(q2.dir, len)), mDot(q1.p), mDot(q2.p),
        mTag(tag, q1.p.clone().add(q2.p).multiplyScalar(0.5)), mLine(q1.p, q2.p, true)],
        `face angle ${tag}`, `between the directions: ${ang.toFixed(4)}° (supplement ${(180 - ang).toFixed(4)}°)\n1 ${q1.part}: ${q1.surface || "mesh"} ${q1.dirKind} ${fmtv(q1.dir)}\n2 ${q2.part}: ${q2.surface || "mesh"} ${q2.dirKind} ${fmtv(q2.dir)}`);
    }
  }
  async function addDimensions(it) {
    const p = it.p, b = p.rep.bounds_local;
    MZ.busy = true;
    let world = null, exact = false;
    try { const r = await api("/api/measure", Object.assign({ what: "dims", text: S.text, part: p.id }, matToOp(it.mesh.matrix))); if (r.exact) { world = r.world_bounds; exact = true; } }
    catch (e) { /* fall back to the mesh */ }
    finally { MZ.busy = false; }
    if (!world) { const bx = new THREE.Box3().setFromObject(it.mesh); world = [bx.min.x, bx.min.y, bx.min.z, bx.max.x, bx.max.y, bx.max.z]; }
    const objs = [];
    let ownTxt = "";
    if (b) {
      const M = it.mesh.matrix, c = (x, y, z) => new THREE.Vector3(x, y, z).applyMatrix4(M);
      const [x0, y0, z0, x1, y1, z1] = b, C = [c(x0, y0, z0), c(x1, y0, z0), c(x1, y1, z0), c(x0, y1, z0), c(x0, y0, z1), c(x1, y0, z1), c(x1, y1, z1), c(x0, y1, z1)];
      for (const [i, j] of [[0, 1], [1, 2], [2, 3], [3, 0], [4, 5], [5, 6], [6, 7], [7, 4], [0, 4], [1, 5], [2, 6], [3, 7]]) objs.push(mLine(C[i], C[j], !(i === 0 && (j === 1 || j === 3 || j === 4))));
      objs.push(mTag(`${f4(x1 - x0)}`, C[0].clone().add(C[1]).multiplyScalar(0.5)), mTag(`${f4(y1 - y0)}`, C[0].clone().add(C[3]).multiplyScalar(0.5)), mTag(`${f4(z1 - z0)}`, C[0].clone().add(C[4]).multiplyScalar(0.5)));
      ownTxt = `own frame: ${f4(x1 - x0)} × ${f4(y1 - y0)} × ${f4(z1 - z0)} mm${p.rep.mode === "exact" || p.cad ? " (exact)" : ""}`;
    }
    const w = world, vol = p.rep.volume, mat = effective(p, "material");
    let massTxt = "";
    if (vol && mat) { try { await loadNist(); } catch (e) { /* no densities */ } const rho = densityOf(mat); if (rho) massTxt = `\nmass ${(vol * rho / 1000).toFixed(4)} g (${mat}, ${kgm3(rho)})`; }
    addMeasure("dimensions", objs, `dimensions of ${shortName(it)}`,
      `${ownTxt}\nglobal axes: ${f4(w[3] - w[0])} × ${f4(w[4] - w[1])} × ${f4(w[5] - w[2])} mm ${exact ? "(exact B-rep)" : "(from the mesh)"}\n  x ${f4(w[0])} … ${f4(w[3])}\n  y ${f4(w[1])} … ${f4(w[4])}\n  z ${f4(w[2])} … ${f4(w[5])}` +
      (vol ? `\nvolume ${vol.toFixed(4)} mm³${p.rep.mode === "exact" || p.cad ? " (exact)" : ""}` : "") + massTxt);
  }
  function renderMeasures() {
    $("measureBox").hidden = !MZ.list.length;
    $("measureCount").textContent = MZ.list.length ? String(MZ.list.length) : "";
    const hasFields = S.scene && S.scene.fields && S.scene.fields.length;
    $("measureList").innerHTML = MZ.list.slice().reverse().map(m => `<div class="m"><b>${esc(m.summary)}</b>\n${esc(m.detail)}`
      + (m.chart || "")
      + (m.line && hasFields ? `<div class="acts"><button class="btn sm" type="button" data-prof="${m.id}">field along this line</button>${m.csv ? `<button class="btn sm" type="button" data-csv="${m.id}">copy CSV</button>` : ""}</div>` : "")
      + `<button class="x" type="button" data-id="${m.id}" title="remove">×</button></div>`).join("");
  }
  $("measureList").addEventListener("click", e => {
    const pb = e.target.closest("button[data-prof]");
    if (pb) { fieldProfile(MZ.list.find(m => m.id === +pb.dataset.prof)); return; }
    const cb = e.target.closest("button[data-csv]");
    if (cb) { const m = MZ.list.find(x => x.id === +cb.dataset.csv); navigator.clipboard.writeText(m.csv).then(() => toast("profile copied as CSV"), () => toast("the browser did not allow copying", true)); return; }
    const b = e.target.closest("button[data-id]"); if (!b) return;
    const k = MZ.list.findIndex(m => m.id === +b.dataset.id); if (k < 0) return;
    MZ.group.remove(MZ.list[k].g); disposeObj(MZ.list[k].g); MZ.list.splice(k, 1); renderMeasures();
  });
  $("measureClear").addEventListener("click", () => { clearGroup(MZ.group); MZ.list = []; renderMeasures(); });
  $("measureCopy").addEventListener("click", async () => {
    const txt = MZ.list.map(m => `${m.summary}\n${m.detail}`).join("\n\n");
    try { await navigator.clipboard.writeText(txt); toast("measurements copied"); } catch (e) { toast("the browser did not allow copying", true); }
  });

  // ============================================================ fields: outlines, list, probe, profiles
  const F = { group: null };
  function buildFields() {
    if (!V.scene3) return;
    if (!F.group) { F.group = new THREE.Group(); V.scene3.add(F.group); }
    while (F.group.children.length) { const c = F.group.children[0]; F.group.remove(c); disposeObj(c); }
    const fs = (S.scene && S.scene.fields) || [];
    for (const f of fs) {
      if (!f.bounds_local) continue;
      const [x0, y0, z0, x1, y1, z1] = f.bounds_local, M = matrixOf(f.rotation, f.position);
      const col = new THREE.Color(f.electric ? css("--warn") : css("--accent"));
      const mat = new THREE.LineBasicMaterial({ color: col, transparent: true, opacity: 0.55 });
      const P = (x, y, z) => new THREE.Vector3(x, y, z).applyMatrix4(M);
      const segs = [];
      if (f.radial) {
        const r = x1, n = 64;
        for (const z of [z0, z1]) for (let i = 0; i < n; i++) { const a = 2 * Math.PI * i / n, b = 2 * Math.PI * (i + 1) / n; segs.push(P(r * Math.cos(a), r * Math.sin(a), z), P(r * Math.cos(b), r * Math.sin(b), z)); }
        for (let i = 0; i < 4; i++) { const a = Math.PI / 2 * i; segs.push(P(r * Math.cos(a), r * Math.sin(a), z0), P(r * Math.cos(a), r * Math.sin(a), z1)); }
      } else {
        const C = [P(x0, y0, z0), P(x1, y0, z0), P(x1, y1, z0), P(x0, y1, z0), P(x0, y0, z1), P(x1, y0, z1), P(x1, y1, z1), P(x0, y1, z1)];
        for (const [i, j] of [[0, 1], [1, 2], [2, 3], [3, 0], [4, 5], [5, 6], [6, 7], [7, 4], [0, 4], [1, 5], [2, 6], [3, 7]]) segs.push(C[i], C[j]);
      }
      const ls = new THREE.LineSegments(new THREE.BufferGeometry().setFromPoints(segs), mat);
      ls.userData.field = f.name; F.group.add(ls);
      const lab = G4BL.label(THREE, f.name, 8, f.electric ? css("--warn") : css("--accent")); lab.position.copy(P(x0, y1, z1)); F.group.add(lab);
    }
    F.group.visible = shown.fields && !S.isolated;
    $("fieldsBox").hidden = !fs.length;
    $("fieldList").innerHTML = fs.map((f, i) => `<div class="it" data-i="${i}" title="${esc((f.info || []).join("\n"))}"><i style="background:${f.electric ? "var(--warn)" : "var(--accent)"}"></i><span class="nm">${esc(f.name)} · ${f.kind === "map" ? (f.electric ? "E" : "B") + (f.radial ? " map (r,z)" : " map") : "uniform"}${f.time ? " · pulsed" : ""}</span><span class="v" style="margin-left:auto">×${f.scale}</span></div>`).join("");
  }
  $("fieldList").addEventListener("click", e => {
    const el = e.target.closest("[data-i]"); if (!el) return;
    const f = S.scene.fields[+el.dataset.i];
    if (!f.bounds_local) { toast(`${f.name}: ${(f.info || []).join(" · ")}`); return; }
    const ls = F.group.children.find(c => c.userData.field === f.name); if (!ls) return;
    ls.geometry.computeBoundingBox();
    const box = ls.geometry.boundingBox, c = box.getCenter(new THREE.Vector3()), r = Math.max(5, box.getSize(new THREE.Vector3()).length() / 2);
    const dir = V.camera.position.clone().sub(V.controls.target).normalize();
    flyTo(c.clone().addScaledVector(dir, fitDistance(r, r)), c);
  });
  async function probe(points) {
    const r = await api("/api/field", { text: S.text, points });
    return r.values;
  }
  const fmtB = v => `(${v.map(x => x.toPrecision(6)).join(", ")})`;
  async function probeAt(p, where) {
    const t = +$("probeT").value || 0;
    let v;
    try { [v] = await probe([[p.x, p.y, p.z, t]]); } catch (e) { toast("field probe: " + e.message, true); return; }
    const B = v.slice(0, 3), E = v.slice(3, 6), nB = Math.hypot(...B), nE = Math.hypot(...E);
    addMeasure("field", [mDot(p), mTag(`${nB.toPrecision(5)} T`, p)], `field |B| ${nB.toPrecision(6)} T` + (nE ? ` · |E| ${nE.toPrecision(5)} kV/mm` : ""),
      `B ${fmtB(B)} T\nE ${fmtB(E)} kV/mm\nat ${fmtv(p)} mm, t = ${t} ns${where ? "  (" + where + ")" : ""}`);
  }
  $("probeGo").addEventListener("click", () => {
    const v = $("probeAt").value.split(",").map(Number);
    if (v.length !== 3 || v.some(x => !isFinite(x))) { toast("give the point as x,y,z in mm", true); return; }
    probeAt(new THREE.Vector3(...v), "typed");
  });
  $("probeAt").addEventListener("keydown", e => { if (e.key === "Enter") $("probeGo").click(); });
  async function fieldProfile(m) {
    const [a, b] = m.line.map(q => new THREE.Vector3(...q)), N = 201, t = +$("probeT").value || 0, L = a.distanceTo(b);
    const pts = [];
    for (let i = 0; i < N; i++) { const p = a.clone().lerp(b, i / (N - 1)); pts.push([p.x, p.y, p.z, t]); }
    let vals;
    try { vals = await probe(pts); } catch (e) { toast("field probe: " + e.message, true); return; }
    const s = pts.map((_, i) => L * i / (N - 1));
    const series = [["Bx", vals.map(v => v[0]), "#e8590c"], ["By", vals.map(v => v[1]), "#2b8a3e"], ["Bz", vals.map(v => v[2]), "#1c7ed6"], ["|B|", vals.map(v => Math.hypot(v[0], v[1], v[2])), css("--fg")]];
    const hasE = vals.some(v => v[3] || v[4] || v[5]);
    m.chart = svgChart(s, series, "T") + (hasE ? svgChart(s, [["Ex", vals.map(v => v[3]), "#e8590c"], ["Ey", vals.map(v => v[4]), "#2b8a3e"], ["Ez", vals.map(v => v[5]), "#1c7ed6"]], "kV/mm") : "");
    m.csv = "s_mm,x_mm,y_mm,z_mm,t_ns,Bx_T,By_T,Bz_T,Ex_kV_mm,Ey_kV_mm,Ez_kV_mm\n" + pts.map((p, i) => [s[i], ...p, ...vals[i]].join(",")).join("\n");
    renderMeasures();
  }
  function svgChart(xs, series, unit) {
    const W = 320, H = 130, l = 44, r = 6, t = 8, bt = 20;
    let lo = Infinity, hi = -Infinity;
    for (const [, ys] of series) for (const y of ys) { lo = Math.min(lo, y); hi = Math.max(hi, y); }
    if (hi - lo < 1e-15) { hi += 1e-12; lo -= 1e-12; }
    const X = x => l + (W - l - r) * (x - xs[0]) / ((xs[xs.length - 1] - xs[0]) || 1), Y = y => t + (H - t - bt) * (hi - y) / (hi - lo);
    const lines = series.map(([n, ys, c]) => `<polyline fill="none" stroke="${c}" stroke-width="1.3" points="${ys.map((y, i) => `${X(xs[i]).toFixed(1)},${Y(y).toFixed(1)}`).join(" ")}"/>`).join("");
    const zero = lo < 0 && hi > 0 ? `<line x1="${l}" x2="${W - r}" y1="${Y(0)}" y2="${Y(0)}" stroke="currentColor" stroke-opacity=".2"/>` : "";
    const legend = series.map(([n, , c], i) => `<text x="${l + 4 + i * 44}" y="${t + 9}" style="fill:${c}">${n}</text>`).join("");
    return `<svg class="chart" viewBox="0 0 ${W} ${H}" role="img" aria-label="field profile">${zero}${lines}${legend}`
      + `<text x="2" y="${t + 6}">${hi.toPrecision(4)}</text><text x="2" y="${H - bt}">${lo.toPrecision(4)}</text><text x="2" y="${H / 2}">${unit}</text>`
      + `<text x="${l}" y="${H - 6}">0</text><text x="${W - r - 52}" y="${H - 6}">${xs[xs.length - 1].toFixed(2)} mm</text></svg>`;
  }

  // ============================================================ Geant4 jobs (run / check geometry / build the runner)
  const J = { timer: null, tracks: null, mark: null, overlaps: null, data: [], hiddenKinds: new Set(), only: null, hl: null };
  // Geant4's default trajectory colours (G4TrajectoryDrawByCharge); particles can be given their own (trajectories colors=)
  const CHARGE_COLOR = { pos: "#2060ff", neg: "#ff2a2a", neu: "#1fbf3f" };
  // charge from the PDG code for track files without a charge column (older runs)
  const PDG_CHARGE = { 11: -1, 13: -1, 15: -1, 211: 1, 321: 1, 2212: 1, 3222: 1, 3112: -1, 3312: -1, 3334: -1, 411: 1, 431: 1, 24: 1 };
  const chargeOf = tr => tr.charge != null ? tr.charge : Math.abs(tr.pdg) >= 1000000000 ? 1 : (PDG_CHARGE[Math.abs(tr.pdg)] || 0) * Math.sign(tr.pdg);
  function initRunPanel(job) {
    const r = S.scene.run || {};
    $("runEvents").value = r.events != null ? r.events : 1000;
    $("runThreads").value = r.threads != null ? r.threads : 1;
    J.tracks = new THREE.Group(); V.scene3.add(J.tracks);
    if (!J.trkBtn) {
      const b = document.createElement("button"); b.type = "button"; b.textContent = "tracks"; b.hidden = true; b.title = "show or hide the trajectories of the last run";
      b.setAttribute("aria-pressed", "true");
      b.addEventListener("click", () => { $("showTracks").checked = !$("showTracks").checked; $("showTracks").dispatchEvent(new Event("change")); });
      $("groups").appendChild(b); J.trkBtn = b;
    }
    J.markGroup = new THREE.Group(); V.scene3.add(J.markGroup);
    showJob(job || { state: "idle", accrun: S.config.accrun });
    if (job && ["done", "failed", "stopped"].includes(job.state)) finishJob(job);
    else if (job && job.previous) api("/api/job?tracks=1").then(r => drawTracks(r.tracks || [])).catch(() => {});   // the last run on disk
  }
  async function startJob(kind) {
    if (kind !== "build") {
      if (S.dirty) { toast("save the code first: Geant4 runs the saved file", true); return; }
      if (S.pending.length) { toast("keep or discard the changes from the 3D view first: Geant4 runs the saved file", true); return; }
    }
    const body = { kind };
    if (kind === "run") {
      const ev = +$("runEvents").value, th = +$("runThreads").value;
      if (!(ev >= 1) || !Number.isInteger(ev) || !(th >= 1) || !Number.isInteger(th)) { toast("events and threads must be positive integers", true); return; }
      body.events = ev; body.threads = th;
    } else if (kind === "check") body.threads = 1;
    else if (kind === "replay") {
      const id = $("replayEvent").value.trim();
      if (!/^-?\d+$/.test(id)) { toast("replay: give the EventID of an event of the last run", true); return; }
      body.event = +id;
    }
    try { const st = await api("/api/job", body); showJob(st); pollJob(); if (st.warning) toast(st.warning, true); }
    catch (e) { toast(e.message, true); }
  }
  // a run with per-event seeds can replay any of its events (its record has "seeding")
  function setRunRecord(md) {
    J.run = md && md.seeding ? md : null;
    $("replayRow").hidden = !J.run;
  }
  function pollJob() {
    clearTimeout(J.timer);
    J.timer = setTimeout(async () => {
      let st;
      try { st = await api("/api/job"); } catch (e) { pollJob(); return; }
      showJob(st);
      if (st.state === "running") pollJob(); else finishJob(st);
    }, 600);
  }
  function showJob(st) {
    const running = st.state === "running";
    const what = { run: "simulation", check: "geometry check", build: "building the runner", replay: `replay of EventID ${st.event}` }[st.kind] || "";
    $("runState").textContent = running ? `${what} running…` : st.state === "idle" ? "" : `${what}: ${st.state}`;
    $("runBtn").disabled = $("checkBtn").disabled = $("replayBtn").disabled = running || !st.accrun;
    if ("run" in st) setRunRecord(st.run);
    $("stopBtn").hidden = !running || st.kind === "build";
    $("buildBtn").hidden = !!st.accrun || running;
    $("runBarBox").hidden = !(running && st.kind === "run" && st.total);
    if (st.total) $("runBar").style.width = `${Math.min(100, 100 * st.progress / st.total)}%`;
    const tail = (st.log || []).filter(l => !/^\s*$/.test(l) && !/G4WT\d+ > ###/.test(l)).slice(-4).join("\n");
    let head = "";
    if (!st.accrun && !running) head = "The Geant4 runner is not built yet.";
    else if (running && st.kind === "run") head = `event ${st.progress} of ${st.total}`;
    $("runInfo").textContent = [head, tail].filter(Boolean).join("\n");
  }
  async function finishJob(st) {
    if (st.kind === "build") {
      S.config.accrun = st.state === "done";
      toast(st.state === "done" ? "the Geant4 runner is built" : "building the runner failed (see the log in the panel)", st.state !== "done");
      return;
    }
    const md = st.metadata;
    if (md) {
      const lines = [`${st.kind === "replay" ? `EventID ${md.replay_event} re-simulated · seed ${md.seed} · ${md.physics}`
                      : st.kind === "run" ? `${md.events} events in ${md.run_seconds.toFixed(2)} s · ${md.threads} thread(s) · seed ${md.seed} · ${md.physics}` : "geometry built"} · ${md.volumes} volumes (${md.geometry_seconds.toFixed(1)} s)`];
      if (md.decays_recorded) lines.push(`${md.decays_recorded} decays in DecayOutput`);
      if (md.facets_rejected) lines.push(`WARNING: ${md.facets_rejected} mesh facets rejected by Geant4`);
      if (st.out) lines.push(`output: ${st.out}`);
      $("runInfo").textContent = lines.join("\n") + (st.state !== "done" ? "\n" + (st.log || []).slice(-3).join("\n") : "");
    }
    J.overlaps = st.overlaps;
    renderOverlaps();
    if (st.kind === "run" && st.state === "done" || st.kind === "replay" && st.state === "done" || st.kind === "check" && !J.data.length) {
      try { const r = await api("/api/job?tracks=1"); drawTracks(r.tracks || []); } catch (e) { /* no tracks */ }
    }
    $("backToRun").hidden = !(st.kind === "replay" && st.state === "done");
  }
  function renderOverlaps() {
    const ov = J.overlaps;
    $("ovBox").hidden = !ov;
    if (!ov) return;
    const all = $("ovAll").checked, deep = ov.overlaps.filter(o => o.above_tolerance);
    const list = all ? ov.overlaps : deep;
    $("ovTitle").textContent = deep.length ? `${deep.length} overlapping pair${deep.length === 1 ? "" : "s"} deeper than ${ov.tolerance_mm} mm` : `no overlaps deeper than ${ov.tolerance_mm} mm`;
    const nm = id => { const it = V.items.get(id); return it ? shortName(it) : id; };
    $("ovList").innerHTML = list.slice(0, 300).map((o, i) => `<div class="m ov${o.above_tolerance ? "" : " small"}" data-i="${ov.overlaps.indexOf(o)}"><b>${o.depth_mm.toFixed(4)} mm</b>  ${esc(nm(o.a))}\n  ↔ ${esc(nm(o.b))}</div>`).join("")
      + (list.length > 300 ? `<div class="m">… ${list.length - 300} more</div>` : "")
      + `<div class="v" style="padding:4px 2px">${ov.points_per_volume} surface points per volume, ${ov.seconds.toFixed(1)} s. Depth: how far a surface point of one part lies inside the other.</div>`;
  }
  $("ovAll").addEventListener("change", renderOverlaps);
  $("ovList").addEventListener("click", e => {
    const el = e.target.closest("[data-i]"); if (!el) return;
    const o = J.overlaps.overlaps[+el.dataset.i], ids = [o.a, o.b].filter(id => V.items.has(id));
    setSelection(ids, ids[0]); isolate(ids);
    while (J.markGroup.children.length) { const c = J.markGroup.children[0]; J.markGroup.remove(c); disposeObj(c); }
    const p = new THREE.Vector3(...o.where), d = mDot(p); d.userData.px = 7; J.markGroup.add(d, mTag(`${o.depth_mm.toFixed(4)} mm`, p));
  });
  // the trajectories of the last run (decoded once; redrawn when an option changes)
  const PDG_NAMES = { "-13": "mu+", "13": "mu-", "-11": "e+", "11": "e-", "22": "gamma", "2212": "proton", "2112": "neutron", "211": "pi+",
                      "-211": "pi-", "111": "pi0", "12": "nu_e", "-12": "anti_nu_e", "14": "nu_mu", "-14": "anti_nu_mu", "16": "nu_tau", "-16": "anti_nu_tau" };
  const PRETTY = { "mu+": "μ⁺", "mu-": "μ⁻", "e+": "e⁺", "e-": "e⁻", gamma: "γ", proton: "p", neutron: "n", "pi+": "π⁺", "pi-": "π⁻", pi0: "π⁰",
                   nu_e: "νe", anti_nu_e: "ν̄e", nu_mu: "νμ", anti_nu_mu: "ν̄μ", nu_tau: "ντ", anti_nu_tau: "ν̄τ", alpha: "α", deuteron: "d" };
  function drawTracks(tracks) {
    for (const d of J.data) d.geometry.dispose();
    J.data = [];
    for (const tr of tracks) {
      if (tr.n < 2) continue;
      const bin = atob(tr.xyz), u = new Uint8Array(bin.length);
      for (let i = 0; i < bin.length; i++) u[i] = bin.charCodeAt(i);
      const g = new THREE.BufferGeometry(); g.setAttribute("position", new THREE.BufferAttribute(new Float32Array(u.buffer), 3));
      const q = chargeOf(tr);
      J.data.push({ event: tr.event, input: tr.input_event, track: tr.track, pdg: tr.pdg, name: tr.name || PDG_NAMES[String(tr.pdg)] || `pdg ${tr.pdg}`,
                    q, cat: q > 0 ? "pos" : q < 0 ? "neg" : "neu", geometry: g });
    }
    const evs = [...new Set(J.data.map(d => d.event))].sort((a, b) => a - b), sel = $("trkEvent"), was = sel.value;
    sel.innerHTML = `<option value="all">all ${evs.length}</option>` + evs.map(e => {
      const d = J.data.find(x => x.event === e);
      return `<option value="${e}">${e}${d && d.input !== e ? ` (EventID ${d.input})` : ""}</option>`;
    }).join("");
    sel.value = evs.map(String).includes(was) ? was : "all";
    $("trkBox").hidden = J.data.length === 0;
    if (J.trkBtn) J.trkBtn.hidden = J.data.length === 0;
    renderTracks();
  }
  // the colours chosen for particles: a pending change, else the file's `trajectories colors=`; others by charge
  const parseTrajColors = text => {
    const out = {};
    for (const it of String(text || "").split(",")) { const i = it.lastIndexOf(":"); if (i > 0) out[it.slice(0, i).trim()] = "#" + it.slice(i + 1).trim().replace(/^#/, "").toLowerCase(); }
    return out;
  };
  function trackColors() {
    const op = [...S.pending].reverse().find(o => o.op === "trajectories");
    if (op) return parseTrajColors(op.value);
    const c = ((S.scene && S.scene.trajectories) || {}).colors || {}, out = {};
    for (const k in c) out[k] = toHex(c[k]);
    return out;
  }
  function setTrackColor(name, hex) {
    const c = trackColors();
    if (hex) c[name] = hex; else delete c[name];
    queueOp({ op: "trajectories", value: Object.keys(c).sort().map(k => `${k}:${c[k]}`).join(","), label: `track colour of ${name}: ${hex || "Geant4's default (by charge)"}` });
  }
  const trackShown = name => J.only ? J.only === name : !J.hiddenKinds.has(name);
  function renderTracks() {
    while (J.tracks.children.length) { const c = J.tracks.children[0]; J.tracks.remove(c); if (c.material) c.material.dispose(); }   // geometries are kept in J.data
    const ev = $("trkEvent").value, cols = trackColors(), kinds = new Map();
    let n = 0;
    for (const d of J.data) {
      const k = kinds.get(d.name) || { n: 0, cat: d.cat }; k.n++; kinds.set(d.name, k);
      if ((ev !== "all" && String(d.event) !== ev) || !trackShown(d.name)) continue;
      const hl = J.hl === d.name;
      const mat = new THREE.LineBasicMaterial({ color: new THREE.Color(cols[d.name] || CHARGE_COLOR[d.cat]), depthTest: false, depthWrite: false, transparent: true,
                                               opacity: J.hl && !hl ? 0.2 : d.cat === "neu" ? 0.55 : 0.95 });
      const line = new THREE.Line(d.geometry, mat); line.renderOrder = hl ? 1001 : 1000; J.tracks.add(line); n++;   // in front of the geometry
    }
    J.tracks.visible = $("showTracks").checked;
    if (J.trkBtn) J.trkBtn.setAttribute("aria-pressed", $("showTracks").checked);
    $("trkCount").textContent = `${n} of ${J.data.length} trajectories`;
    renderTrackList(kinds, cols);
  }
  // one row per particle, like the parts: eye (hide), click (highlight), Ctrl+click (only this), double-click (hide),
  // right-click (colour)
  function renderTrackList(kinds, cols) {
    const list = $("trkList"), top = list.scrollTop; list.innerHTML = "";
    for (const [name, k] of [...kinds].sort((a, b) => b[1].n - a[1].n)) {
      const shown = trackShown(name), col = cols[name] || CHARGE_COLOR[k.cat];
      const row = document.createElement("div"); row.className = "it" + (shown ? "" : " off") + (J.hl === name ? " hl" : ""); row.dataset.name = name;
      row.title = `${name}: ${k.n} trajectories · right-click: colour`;
      const eye = document.createElement("button"); eye.type = "button"; eye.className = "eye" + (shown ? "" : " off"); eye.innerHTML = shown ? EYE : EYE_OFF;
      eye.title = shown ? "click to hide" : "hidden: click to show";
      eye.addEventListener("click", e => { e.stopPropagation(); if (J.only) { J.hiddenKinds = new Set([...kinds.keys()].filter(x => x !== J.only)); J.only = null; }
                                           if (J.hiddenKinds.has(name)) J.hiddenKinds.delete(name); else J.hiddenKinds.add(name); renderTracks(); });
      const sw = document.createElement("i"); sw.style.background = col;
      const nm = document.createElement("span"); nm.className = "nm"; nm.textContent = PRETTY[name] ? `${PRETTY[name]}  ${name}` : name;
      const cnt = document.createElement("span"); cnt.className = "badges"; cnt.textContent = String(k.n);
      row.append(eye, sw, nm, cnt);
      row.addEventListener("click", e => {
        if (e.ctrlKey || e.metaKey) { J.only = J.only === name ? null : name; J.hl = null; }
        else J.hl = J.hl === name ? null : name;
        renderTracks();
      });
      row.addEventListener("dblclick", e => { if (e.ctrlKey || e.metaKey) return; J.hl = null; J.only = null; J.hiddenKinds.add(name); renderTracks(); });
      row.addEventListener("contextmenu", e => {
        e.preventDefault();
        openColorPop(e.clientX, e.clientY, `colour of the ${PRETTY[name] || name} tracks (${name})`, col, "Geant4's default (by charge)", hex => setTrackColor(name, hex));
      });
      list.appendChild(row);
    }
    list.scrollTop = top;
  }
  $("trkEvent").addEventListener("change", () => {
    renderTracks();
    const d = J.data.find(x => String(x.event) === $("trkEvent").value);   // replaying starts from the event on view
    if (d && $("backToRun").hidden) $("replayEvent").value = d.input;
  });
  $("replayBtn").addEventListener("click", () => startJob("replay"));
  $("replayEvent").addEventListener("keydown", e => { if (e.key === "Enter") startJob("replay"); });
  $("backToRun").addEventListener("click", async () => {
    try {
      const r = await api("/api/job?tracks=run");
      drawTracks(r.tracks || []); $("backToRun").hidden = true;
      $("runInfo").textContent = r.metadata ? `the run: ${r.metadata.events} events · seed ${r.metadata.seed}${r.out ? `\noutput: ${r.out}` : ""}` : "";
    } catch (e) { toast(e.message, true); }
  });
  $("trkShowAll").addEventListener("click", () => { J.hiddenKinds.clear(); J.only = null; J.hl = null; renderTracks(); });
  $("showTracks").addEventListener("change", () => { J.tracks.visible = $("showTracks").checked; if (J.trkBtn) J.trkBtn.setAttribute("aria-pressed", $("showTracks").checked); });
  $("runBtn").addEventListener("click", () => startJob("run"));
  $("checkBtn").addEventListener("click", () => startJob("check"));
  $("buildBtn").addEventListener("click", () => startJob("build"));
  $("stopBtn").addEventListener("click", async () => { try { showJob(await api("/api/job-stop", {})); } catch (e) { toast(e.message, true); } });

  // ============================================================ code tab
  function lineSeverity() {
    const m = new Map();
    for (const d of (S.scene ? S.scene.diagnostics : [])) { const cur = m.get(d.line); if (cur !== "error") m.set(d.line, d.severity === "error" ? "error" : (cur || d.severity)); }
    return m;
  }
  function hlValue(v) {
    if (v.startsWith('"')) return `<span class="s">${esc(v)}</span>`;
    return esc(v).replace(/(\$\{?[A-Za-z_][A-Za-z0-9_]*\}?)|((?<![A-Za-z_$])[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?)/g, (m0, par, n) => par ? `<span class="p">${par}</span>` : `<span class="n">${n}</span>`);
  }
  function hlLine(line) {
    let q = false, cut = line.length;
    for (let i = 0; i < line.length; i++) { const c = line[i]; if (c === '"') q = !q; else if (c === "#" && !q) { cut = i; break; } }
    const code = line.slice(0, cut), comment = line.slice(cut);
    let out = "", first = true;
    const re = /(\s+)|([^\s]+)/g; let m;
    while ((m = re.exec(code))) {
      if (m[1]) { out += m[1]; continue; }
      const tok = m[2];
      if (first) { out += `<span class="k">${esc(tok)}</span>`; first = false; continue; }
      const eq = tok.indexOf("=");
      if (eq > 0 && /^[A-Za-z_][A-Za-z0-9_]*$/.test(tok.slice(0, eq))) out += `<span class="a">${esc(tok.slice(0, eq))}</span>=` + hlValue(tok.slice(eq + 1));
      else out += hlValue(tok);
    }
    return out + (comment ? `<span class="c">${esc(comment)}</span>` : "");
  }
  function paintEditor() {
    const ta = $("code"), lines = ta.value.split("\n"), sev = lineSeverity();
    $("hl").innerHTML = lines.map((l, i) => { const s = sev.get(i + 1); return s === "error" ? `<span class="ln-e">${hlLine(l) || " "}</span>` : s === "warning" ? `<span class="ln-w">${hlLine(l) || " "}</span>` : hlLine(l); }).join("\n") + "\n";
    $("gutter").innerHTML = lines.map((_, i) => { const s = sev.get(i + 1); return s === "error" ? `<span class="e">● ${i + 1}</span>` : s === "warning" ? `<span class="w">● ${i + 1}</span>` : String(i + 1); }).join("\n");
  }
  function diffLine(no, text, cls) { return `<div class="l ${cls}"><span class="no">${no + 1}</span><span class="tx">${hlLine(text) || " "}</span></div>`; }
  function renderDiagnostics() {
    const ds = S.scene ? S.scene.diagnostics : [];
    $("diags").innerHTML = ds.map((d, i) => `<div class="${d.severity}" data-i="${i}"><b>${d.severity}</b> line ${d.line}: ${esc(d.message)}</div>`).join("") || `<div class="info"><b>ok</b> no problems found</div>`;
  }
  $("diags").addEventListener("click", e => { const el = e.target.closest("[data-i]"); if (!el) return; const d = S.scene.diagnostics[+el.dataset.i]; gotoLine(d.line); });
  function gotoLine(line) {
    setTab("code"); setCodeView("editor");
    const ta = $("code"), lines = ta.value.split("\n"); let pos = 0;
    for (let i = 0; i < line - 1 && i < lines.length; i++) pos += lines[i].length + 1;
    ta.focus(); ta.setSelectionRange(pos, pos + (lines[line - 1] || "").length);
    $("codewrap").scrollTop = Math.max(0, (line - 6) * 20);
  }
  async function setCodeView(v) {
    if (v !== "editor" && !S.pending.length) v = "editor";
    S.codeView = v;
    for (const b of document.querySelectorAll("#codeViews button")) b.setAttribute("aria-pressed", b.dataset.v === v);
    $("editor").hidden = v !== "editor"; $("diffView").hidden = v === "editor";
    if (v === "editor") { renderCode(); return; }
    const p = await ensureProposal(); if (!p) return;
    const text = v === "before" ? p.before : p.after, changed = new Set(v === "before" ? p.before_changed : p.after_changed), cls = v === "before" ? "old" : "new";
    $("diffView").innerHTML = text.split("\n").map((l, i) => diffLine(i, l, changed.has(i) ? cls : "")).join("");
    $("codeInfo").textContent = v === "before" ? "the file as it is now; lines the changes touch are marked" : `the file with all ${p.changes.length} change${p.changes.length === 1 ? "" : "s"}; changed lines are highlighted`;
    const firstEl = $("diffView").querySelector(".l." + cls); if (firstEl) firstEl.scrollIntoView({ block: "center" });
  }
  for (const b of document.querySelectorAll("#codeViews button")) b.addEventListener("click", () => setCodeView(b.dataset.v));
  function renderCode() {
    const ta = $("code");
    if (ta.value !== S.text) ta.value = S.text;
    paintEditor(); renderDiagnostics();
    if (S.codeView === "editor") $("codeInfo").textContent = S.pending.length ? "read-only while changes from the 3D view are pending" : (S.dirty ? "unsaved changes (Ctrl+S saves)" : "saved");
  }
  let compileTimer = null;
  $("code").addEventListener("input", () => {
    S.text = $("code").value; S.dirty = S.text !== S.saved; paintEditor(); updateSaveBtn();
    clearTimeout(compileTimer); compileTimer = setTimeout(compileNow, 350);
  });
  $("code").addEventListener("keydown", e => {
    if (e.key === "Tab" && !$("code").readOnly) { e.preventDefault(); document.execCommand("insertText", false, "  "); }
  });
  async function compileNow() {
    const seq = ++S.compileSeq;
    try {
      const res = await api("/api/compile", { text: S.text, have: Object.keys(S.solids) });
      if (seq !== S.compileSeq) return;
      loadScene(res.scene);
    } catch (e) { if (seq === S.compileSeq) toast("compile failed: " + e.message, true); }
  }
  function updateSaveBtn() { $("saveBtn").hidden = !S.dirty; renderStatus(); if (S.codeView === "editor") $("codeInfo").textContent = S.dirty ? "unsaved changes (Ctrl+S saves)" : "saved"; }
  async function save() {
    if (!S.dirty) return;
    try {
      const res = await api("/api/save", { text: S.text, base_mtime: S.mtime, have: Object.keys(S.solids) });
      S.saved = S.text; S.mtime = res.mtime; S.dirty = false; updateSaveBtn(); loadScene(res.scene); toast("saved");
    } catch (e) { toast(e.message, true); }
  }
  $("saveBtn").addEventListener("click", save);
  function renderStatus() {
    if (!S.scene) return;
    const ds = S.scene.diagnostics, e = ds.filter(d => d.severity === "error").length, w = ds.filter(d => d.severity === "warning").length;
    $("status").innerHTML = `${S.scene.placements.length} parts · <span class="${e ? "e" : ""}">${e} error${e === 1 ? "" : "s"}</span> · <span class="${w ? "w" : ""}">${w} warning${w === 1 ? "" : "s"}</span>${S.dirty ? " · unsaved" : ""}`;
  }
  $("status").addEventListener("click", () => { setTab("code"); setCodeView("editor"); });

  // ============================================================ Projects tab: the open project's CAD files
  function renderCad() {
    if (!S.scene) return;
    const imps = S.scene.imports, t = $("impTable");
    if (!imps.length) { t.innerHTML = "<tr><td>No CAD imports in this file. Add one with <code>import path/to/file.step name=… material=…</code>.</td></tr>"; }
    else {
      t.innerHTML = `<tr><th>import</th><th>file</th><th>parts</th><th>exact</th><th>triangles</th><th>worst deviation</th><th>over tol</th><th>open meshes</th><th>max |ΔV|</th><th>CAD file tolerance</th><th>checksum</th><th></th></tr>` +
        imps.map(i => {
          const changed = S.importChanged.has(i.id);
          const pin = i.pinned ? (i.pin_ok ? `locked ${esc(i.pinned)}` : `<span class="changed">locked ${esc(i.pinned)} ≠ file</span>`) : "not locked";
          return `<tr><td><b>${esc(i.id)}</b><br><span class="v">line ${i.line} · tol ${i.tol} mm · mode ${esc(i.mode)}</span></td>
            <td>${esc(i.file)}<br><span class="v">${i.format.toUpperCase()} · ${(i.size / 1e6).toFixed(2)} MB</span>${changed ? '<br><span class="changed">changed on disk</span>' : ""}</td>
            <td class="num">${i.parts}</td><td class="num">${i.exact}</td><td class="num">${i.ntri.toLocaleString()}</td>
            <td class="num ${i.worst_deviation > i.tol * (1 + 1e-9) ? "bad" : "good"}">${MESH_FILE.has(i.format) ? "—" : i.worst_deviation.toFixed(4) + " mm"}</td>
            <td class="num ${i.tol_misses ? "bad" : ""}">${i.tol_misses}</td><td class="num ${i.not_watertight ? "bad" : ""}">${i.not_watertight}</td>
            <td class="num">${MESH_FILE.has(i.format) ? "—" : i.max_dvol_pct.toFixed(4) + " %"}</td>
            <td class="num ${i.max_brep_tolerance > i.tol ? "bad" : ""}" title="largest edge/vertex tolerance stored in the STEP file: its own accuracy">${MESH_FILE.has(i.format) || i.max_brep_tolerance === undefined ? "—" : i.max_brep_tolerance.toFixed(4) + " mm"}</td>
            <td><span class="v">${esc(i.sha.slice(0, 12))}</span><br>${pin}</td>
            <td><div class="actions">
              ${i.pinned && i.pinned === i.sha.slice(0, 12) ? "" : `<button class="btn" data-act="pin" data-id="${esc(i.id)}" type="button" title="record this file's checksum (sha=) in the import line: a changed file is then an error until you review it">Lock version</button>`}
              ${changed ? `<button class="btn loud" data-act="compare" data-id="${esc(i.id)}" type="button">Compare with the file on disk</button>` : ""}
              ${i.file_materials ? `<button class="btn" data-act="file-materials" data-id="${esc(i.id)}" type="button" title="the file names materials for ${i.file_materials} part${i.file_materials === 1 ? "" : "s"}: proposed as Geant4 materials (you review every change)">materials in the file (${i.file_materials})</button>` : ""}
              ${ONSHAPE.test(i.cad || "") ? `<span class="v" style="width:100%">Onshape (read-only):</span>
                <button class="btn sm" data-act="os-status" data-id="${esc(i.id)}" type="button" title="has the Onshape document changed since this STEP? (reads only)">changed?</button>
                <button class="btn sm" data-act="os-materials" data-id="${esc(i.id)}" type="button" title="Onshape's materials, proposed as Geant4 materials (reads only; you review every change)">materials</button>
                <button class="btn sm" data-act="os-volumes" data-id="${esc(i.id)}" type="button" title="Onshape's volume of every part against the imported geometry (reads only)">volumes</button>` : ""}
            </div></td></tr>`;
        }).join("");
    }
    $("pjOpenName").textContent = S.path ? "· " + S.path.split("/").pop() : "";
  }
  // ---- the READ-ONLY Onshape link (cad=https://*.onshape.com/documents/...): status, materials, volumes
  const ONSHAPE = /^https:\/\/[A-Za-z0-9.-]+\.onshape\.com\/documents\//;
  const fmtRel = x => x === null || x === undefined ? "—" : (x >= 0 ? "+" : "") + x.toExponential(1);
  async function onshapeCheck(imp, what) {
    const box = $("onshapeBox"), acts = $("onshapeActions");
    box.hidden = false; acts.innerHTML = ""; $("onshapeTable").innerHTML = "";
    $("onshapeTitle").textContent = `Onshape · ${imp.id}`;
    $("onshapeText").textContent = "asking Onshape (read-only)…";
    let r;
    try { r = await api("/api/onshape", { import: imp.id, what }); }
    catch (err) { $("onshapeText").textContent = err.message; return; }
    if (what === "status") {
      $("onshapeText").textContent = r.changed === true ? `The document CHANGED in Onshape since the state this STEP was exported from (${r.recorded} → ${r.microversion}). Export it again from Onshape, then use "Compare with the file on disk".`
        : r.changed === false ? "Unchanged in Onshape since the state this STEP was exported from."
        : `Onshape's current state is ${r.microversion || "a version"}. This import does not say which state its STEP was exported from (cadv=).`;
      $("onshapeTable").innerHTML = r.versions.length ? "<tr><th>Onshape version</th><th>created</th></tr>" + r.versions.map(v => `<tr><td>${esc(v.name || v.id)}</td><td>${esc(v.created)}</td></tr>`).join("") : "";
      if (r.microversion && r.microversion !== r.recorded) {
        const b = document.createElement("button"); b.className = "btn"; b.type = "button";
        b.textContent = "This STEP was just exported from Onshape's current state";
        b.title = "records cadv= in the import line (a reviewed edit), so later checks can tell whether Onshape changed";
        b.addEventListener("click", () => { queueOp({ op: "set_import", target: imp.id, key: "cadv", value: r.microversion, label: `${imp.id}: exported from Onshape state ${r.microversion}` }); openReview(); });
        acts.appendChild(b);
      }
    } else if (what === "materials") {
      const s = r.summary;
      $("onshapeText").textContent = `${s.found} of ${s.parts} parts found in the Onshape document; ${s.proposals} material change${s.proposals === 1 ? "" : "s"} proposed. Nothing changes until you keep them in the Code tab.`;
      $("onshapeTable").innerHTML = "<tr><th>part</th><th>in Onshape</th><th>material</th><th>density</th><th>now</th><th>proposed</th><th></th></tr>" + r.rows.map(x =>
        `<tr><td>${esc(x.id)}</td><td>${esc(x.onshape || "—")}</td><td>${esc(x.material || "—")}</td><td class="num">${x.density ? kgm3(x.density) : "—"}</td>
         <td>${esc(x.current || "—")}</td><td class="${x.proposal && x.proposal !== x.current ? "changed" : ""}">${esc(x.proposal || "—")}</td><td><span class="v">${esc(x.note || "")}</span></td></tr>`).join("");
      if (r.ops.length) {
        const b = document.createElement("button"); b.className = "btn loud"; b.type = "button";
        b.textContent = `Propose these ${s.proposals} material${s.proposals === 1 ? "" : "s"} for review`;
        b.addEventListener("click", () => { queueOps(r.ops); openReview(); });
        acts.appendChild(b);
      }
    } else {
      const s = r.summary;
      $("onshapeText").textContent = (s.warning ? s.warning + " " : "") + `${s.compared} of ${s.parts} parts compared with Onshape's own volumes (its geometry kernel): ` +
        (s.compared ? `B-rep largest |ΔV|/V ${s.max_abs_brep_rel.toExponential(1)}, typical ${s.median_abs_brep_rel.toExponential(1)}.` : "none found.");
      $("onshapeTable").innerHTML = "<tr><th>part</th><th>in Onshape</th><th>Onshape volume</th><th>exact B-rep ΔV/V</th><th>simulation mesh ΔV/V</th></tr>" + r.rows.map(x =>
        `<tr><td>${esc(x.id)}</td><td>${esc(x.onshape || "not found")}</td><td class="num">${x.onshape_mm3 ? x.onshape_mm3.toFixed(4) + " mm³" : "—"}</td>
         <td class="num ${x.brep_rel !== null && Math.abs(x.brep_rel) > 1e-4 ? "bad" : ""}">${fmtRel(x.brep_rel)}</td><td class="num">${fmtRel(x.mesh_rel)}</td></tr>`).join("");
    }
  }
  // ---- material types, one at a time (the user's design): import = the CAD file's materials -> Geant4 materials, each
  // applied to ALL parts of that material (No: vacuum); export = Geant4 materials -> CAD names (No: no material in the
  // file). Resolves with the decisions, or null if cancelled.
  const VACUUM = "G4_Galactic";
  function walkMaterials(groups, mode, title, pickerOpts = {}) {
    return new Promise(resolve => {
      const box = $("matModal"), out = [];
      let k = 0;
      const finish = v => { box.hidden = true; document.removeEventListener("keydown", onKey, true); resolve(v); };
      const onKey = e => { if (e.key === "Escape" && !box.hidden && $("picker").hidden) { e.preventDefault(); e.stopPropagation(); finish(null); } };
      document.addEventListener("keydown", onKey, true);
      const btn = (text, cls, f) => { const b = document.createElement("button"); b.type = "button"; b.className = "btn " + (cls || ""); b.textContent = text; b.addEventListener("click", f); return b; };
      const partsList = g => g.parts.length ? `<div class="mparts">${g.parts.slice(0, 12).map(esc).join("<br>")}${g.parts.length > 12 ? `<br>… and ${g.parts.length - 12} more` : ""}</div>` : "";
      const n = g => g.count === null || g.count === undefined ? "all parts" : `${g.count} part${g.count === 1 ? "" : "s"}`;
      const next = () => {
        if (k >= groups.length) { finish(out); return; }
        const g = groups[k], acts = $("matActions");
        $("matTitle").textContent = title;
        $("matStep").textContent = `material ${k + 1} of ${groups.length}`;
        acts.innerHTML = "";
        const decide = d => { out.push(d); k++; next(); };
        const choose = e => openPickerFor(g.name === null ? "material of the parts without one" : `material of all parts made of ${g.name}`,
          e.clientX - 160, e.clientY - 300, m => decide({ name: g.name, material: m, define: null }), Object.assign({ anyState: true }, pickerOpts));
        if (mode === "export") {
          $("matBody").innerHTML = `<div class="mgroup"><span class="big">${esc(g.material)}</span> · ${kgm3(g.density)} · ${n(g)}</div>${partsList(g)}
            <div class="mprop">In the STEP file, give these parts the material<input class="mname" id="matName" value="${esc(g.cad_name)}" spellcheck="false">with the density ${kgm3(g.density)}?</div>`;
          acts.append(btn("Cancel", "", () => finish(null)),
            btn("No: no material in the file", "", () => decide({ material: g.material, name: "" })),
            btn(`Yes, for all ${n(g)}`, "primary", () => decide({ material: g.material, name: ($("matName").value || "").trim() || g.cad_name })));
          return;
        }
        if (g.name === null) {
          $("matBody").innerHTML = `<div class="mgroup"><span class="big">${n(g)}</span> ${g.count === 1 ? "has" : "have"} no material in the file.</div>${partsList(g)}
            <div class="mprop">Choose the Geant4 material for ${g.count === 1 ? "it" : "them"}, or vacuum (${VACUUM}).</div>`;
          acts.append(btn("Cancel", "", () => finish(null)), btn(`Vacuum`, "", () => decide({ name: null, material: VACUUM, define: null })),
            btn(`Choose a material…`, "primary", choose));
          return;
        }
        const prop = g.proposal
          ? `Proposed: <b>${esc(g.proposal)}</b> (${kgm3(g.proposal_density_kg_m3 / 1000)})${g.define ? `, a new material: <code>${esc(g.define)}</code>` : ""}<br><span class="v">${esc(g.note)}</span>`
          : `<span class="v">${esc(g.note)}</span>`;
        $("matBody").innerHTML = `<div class="mgroup"><span class="big">${esc(g.name)}</span> · ${g.density_kg_m3 !== null ? kgm3(g.density_kg_m3 / 1000) : "no density in the file"} · ${n(g)}</div>${partsList(g)}
          <div class="mprop">${prop}</div>`;
        acts.append(btn("Cancel", "", () => finish(null)), btn(`No: vacuum (${VACUUM})`, "", () => decide({ name: g.name, material: VACUUM, define: null })),
          btn(g.proposal ? "Choose another…" : "Choose a material…", g.proposal ? "" : "primary", choose));
        if (g.proposal) acts.append(btn(`Use ${g.proposal} for all ${n(g)}`, "primary", () => decide({ name: g.name, material: g.proposal, define: g.define || null })));
      };
      box.hidden = false; next();
    });
  }
  // the material types of an import of the open project (CAD files table): the choices become reviewed edits
  async function fileMaterials(imp) {
    let r;
    try { r = await api("/api/cad-materials", { import: imp.id }); } catch (err) { toast(err.message, true); return; }
    const groups = r.groups.filter(g => g.name !== null || g.current.length === 0);   // the rest have the import's material=
    if (!groups.length) { toast(`${imp.file} names no materials`); return; }
    const decisions = await walkMaterials(groups, "import", `${imp.file}: materials named in the file`);
    if (!decisions || !decisions.length) return;
    try { r = await api("/api/cad-materials", { import: imp.id, decisions }); } catch (err) { toast(err.message, true); return; }
    queueOps(r.ops); openReview();
  }
  $("impTable").addEventListener("click", async e => {
    const b = e.target.closest("button[data-act]"); if (!b) return;
    const imp = S.scene.imports.find(i => i.id === b.dataset.id); if (!imp) return;
    if (b.dataset.act.startsWith("os-")) { onshapeCheck(imp, b.dataset.act.slice(3)); return; }
    if (b.dataset.act === "file-materials") { fileMaterials(imp); return; }
    if (b.dataset.act === "pin") {
      queueOp({ op: "set_import", target: imp.id, key: "sha", value: imp.sha.slice(0, 12), label: `lock ${imp.file} to its current version (sha ${imp.sha.slice(0, 12)})` });
      openReview();
    } else if (b.dataset.act === "compare") {
      try {
        const r = await api("/api/cad-report", { import: imp.id, have: Object.keys(S.solids) });
        S.cadReport = r;
        $("cadChange").hidden = false;
        $("cadChangeTitle").textContent = `${imp.file} changed on disk`;
        $("cadChangeText").textContent = r.rows.length ? `${r.rows.length} part${r.rows.length === 1 ? "" : "s"} differ from the version the simulation used:` : "The geometry is identical (only the file changed).";
        $("cadChangeTable").innerHTML = r.rows.length ? `<tr><th>part</th><th>change</th><th>moved</th><th>rotated</th><th>volume</th></tr>` + r.rows.map(x =>
          `<tr><td>${esc(x.id)}</td><td>${x.change}</td><td class="num">${x.moved_mm !== undefined ? x.moved_mm.toFixed(4) + " mm" : ""}</td><td>${x.rotated ? "yes" : ""}</td><td class="num">${x.dvol_pct !== undefined ? x.dvol_pct.toFixed(4) + " %" : ""}</td></tr>`).join("") : "";
      } catch (err) { toast(err.message, true); }
    }
  });
  $("cadUseNew").addEventListener("click", async () => {
    const r = S.cadReport; if (!r) return;
    try {
      await api("/api/cad-accept", {});
      S.importChanged.delete(r.import.id); $("projDot").hidden = S.importChanged.size === 0;
      $("cadChange").hidden = true; loadScene(r.scene);
      if (r.import.pinned && r.import.pinned !== r.import.sha.slice(0, 12)) {
        queueOp({ op: "set_import", target: r.import.id, key: "sha", value: r.import.sha.slice(0, 12), label: `lock ${r.import.file} to the new version (sha ${r.import.sha.slice(0, 12)})` });
        openReview();
      } else toast("now using the new CAD version");
    } catch (err) { toast(err.message, true); }
  });
  async function doExport(fmt, opts = {}) {
    const path = (typeof selPath === "function" && selPath()) || S.path, open = path === S.path;
    if (open && S.dirty) { toast("save first: the export uses the saved file", true); return; }
    try {
      toast(`exporting ${baseName(path)} as ${fmt.toUpperCase()}…${open ? "" : " (compiling it first)"}`);
      let materials;
      if (fmt === "step") {             // the Geant4 materials, one by one, as CAD material names and densities
        const g = await api("/api/export-materials", open ? {} : { path });
        if (g.groups.length) {
          const decisions = await walkMaterials(g.groups, "export", `${baseName(path)} → STEP: the materials of its parts`);
          if (!decisions) return;
          materials = Object.fromEntries(decisions.map(d => [d.material, d.name]));
        }
      }
      const r = await api("/api/export", Object.assign(open ? { format: fmt, text: S.saved } : { format: fmt, path }, opts.root ? { root: true } : {},
                                                        materials ? { materials } : {}));
      const div = document.createElement("div");
      div.innerHTML = `<a href="/api/download?f=${encodeURIComponent(r.file)}&p=${encodeURIComponent(path)}">${esc(r.file)}</a> <span class="v">${esc(r.path)}</span>` + (r.notes.length ? `<br><span class="v">${r.notes.map(esc).join("<br>")}</span>` : "");
      div.style.marginTop = "8px";
      $("exports").prepend(div);
    } catch (e) { toast(e.message, true); }
  }
  const CAD_EXPORT_WHAT = {
    step: "every part at its simulated placement, as an assembly; CAD parts, primitives and GDML solids with their exact shape (open it in your CAD tool)",
    iges: "as STEP, in the older IGES format (solids as B-reps, with names), for CAD tools without STEP",
    brep: "OpenCASCADE's own format (FreeCAD, CadQuery): every shape exact, in one compound without part names",
    stl: "the simulation's triangles as one mesh (exact parts tessellated within their tol; single precision)",
    "3mf": "the simulation's triangles, one object per part with its name and colour, millimetres, every digit kept",
    obj: "the simulation's triangles, one object per part with its name, every digit kept",
    ply: "the simulation's triangles as one mesh, binary, double precision" };
  const expFmt = $("expCadFmt");
  { const saved = store("accelotl-exp-cad"); if (saved && CAD_EXPORT_WHAT[saved]) expFmt.value = saved; }
  const showExpWhat = () => { $("expCadWhat").textContent = CAD_EXPORT_WHAT[expFmt.value]; };
  expFmt.addEventListener("change", () => { store("accelotl-exp-cad", expFmt.value); showExpWhat(); });
  showExpWhat();
  $("expCad").addEventListener("click", () => doExport(expFmt.value));
  $("expGdml").addEventListener("click", () => doExport("gdml", { root: $("expGdmlRoot").checked }));
  $("expGdmlRoot").checked = store("accelotl-gdml-root") === "1";
  $("expGdmlRoot").addEventListener("change", () => store("accelotl-gdml-root", $("expGdmlRoot").checked ? "1" : "0"));
  $("expG4bl").addEventListener("click", () => doExport("g4bl"));

  // ============================================================ Projects: the list, opening, import
  // The list comes from the server (GET /api/projects): the .acc files in the folders the user added, plus every
  // project opened in the GUI. Pin, archive and trash are flags in Accelotl's own list; no file is moved or deleted.
  const PJ = { list: null, filter: "all", folder: null, search: "", sort: store("accelotl-pj-sort") || "modified",
               open: new Set(), details: new Map(), imp: null, browse: null, dialog: null, sel: null, more: new Set(), sw: null, dup: null };
  // the two sidebars: drag their edges (double-click: the default width), kept per browser like the GUI panel
  for (const [id, cssVar, key, DEFAULT, sign] of [["pjSplitL", "--pnav-w", "accelotl-pnav-width", 210, 1], ["pjSplitR", "--pside-w", "accelotl-pside-width", 330, -1]]) {
    const sp = $(id), grid = sp.parentElement;
    const cur = () => parseFloat(grid.style.getPropertyValue(cssVar)) || DEFAULT;
    const setW = w => grid.style.setProperty(cssVar, Math.round(Math.max(150, Math.min(w, window.innerWidth * 0.45))) + "px");
    const saved = +store(key); if (saved) setW(saved);
    let drag = null;
    sp.addEventListener("pointerdown", e => { e.preventDefault(); drag = { x: e.clientX, w: cur() }; sp.classList.add("drag"); document.body.classList.add("resizing"); sp.setPointerCapture && sp.setPointerCapture(e.pointerId); });
    sp.addEventListener("pointermove", e => { if (drag) setW(drag.w + sign * (e.clientX - drag.x)); });
    const end = () => { if (!drag) return; drag = null; sp.classList.remove("drag"); document.body.classList.remove("resizing"); store(key, String(cur())); };
    sp.addEventListener("pointerup", end); sp.addEventListener("pointercancel", end);
    sp.addEventListener("dblclick", () => { setW(DEFAULT); store(key, String(DEFAULT)); });
  }
  const baseName = p => p.split("/").pop();
  const fmtWhen = t => {
    if (!t) return "—";
    const d = new Date(t * 1000), now = new Date();
    if (d.toDateString() === now.toDateString()) return "today " + d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    return d.toLocaleDateString([], { year: "numeric", month: "short", day: "numeric" });
  };
  const fmtBytes = b => b === null || b === undefined ? "—" : b < 1e3 ? b + " B" : b < 1e6 ? (b / 1e3).toFixed(1) + " kB" : b < 1e9 ? (b / 1e6).toFixed(1) + " MB" : (b / 1e9).toFixed(2) + " GB";
  async function loadProjects() {
    try { PJ.list = await api("/api/projects"); } catch (e) { toast("could not list the projects: " + e.message, true); return; }
    renderProjects();
  }
  function inFilter(p, f) {
    if (f === "trash") return p.trashed;
    if (p.trashed) return false;
    if (f === "pinned") return p.pinned;
    if (f === "archived") return p.archived;
    return !p.archived;
  }
  function shownDir(p) {     // the project's folder, relative to the chosen folder it was found in
    if (p.folder) { const rel = p.dir.slice(p.folder.length); return baseName(p.folder) + rel; }
    return p.dir;
  }
  function renderProjects() {
    const L = PJ.list; if (!L) return;
    for (const b of $("pjFilters").querySelectorAll("button")) {
      b.setAttribute("aria-pressed", b.dataset.f === PJ.filter);
      b.querySelector(".n").textContent = L.projects.filter(p => inFilter(p, b.dataset.f)).length || "";
    }
    $("pjTitle").textContent = { all: "All projects", pinned: "Pinned", archived: "Archived", trash: "Trash" }[PJ.filter] +
      (PJ.folder ? " · " + baseName(PJ.folder) : "");
    $("pjFolders").innerHTML = L.folders.map(f => `<div data-folder="${esc(f.path)}" aria-pressed="${PJ.folder === f.path}" title="${esc(f.path)}${f.exists ? "" : " (not found)"}">
        <span class="fn">${esc(f.path)}</span><span class="n">${f.exists ? f.projects : "!"}</span>
        <button class="x" type="button" data-remove="${esc(f.path)}" title="remove from the list (the folder and its files stay)">✕</button></div>`).join("")
      || `<p class="v" style="margin:0;font-size:12px">No folders yet: add the folders that hold your .acc files.</p>`;
    $("pjRegistry").textContent = `list kept in ${L.registry}`;
    const q = PJ.search.toLowerCase();
    let rows = L.projects.filter(p => inFilter(p, PJ.filter) && (!PJ.folder || p.folder === PJ.folder) &&
      (!q || (p.name + " " + p.title + " " + p.path).toLowerCase().includes(q)));
    const key = { name: p => p.name.toLowerCase(), modified: p => -(p.modified || 0), opened: p => -(p.opened || 0) }[PJ.sort];
    rows.sort((a, b) => (key(a) < key(b) ? -1 : key(a) > key(b) ? 1 : a.path < b.path ? -1 : 1));
    const arrow = k => PJ.sort === k ? (k === "name" ? " ↑" : " ↓") : "";
    $("pjTable").innerHTML = `<tr><th></th><th data-sort="name">name${arrow("name")}</th><th>folder</th><th data-sort="modified">last modified${arrow("modified")}</th><th data-sort="opened">last opened${arrow("opened")}</th><th></th></tr>` +
      rows.map(p => {
        const open = PJ.open.has(p.path);
        return `<tr class="prow${open ? " open" : ""}${p.missing ? " missing" : ""}${p.path === selPath() ? " sel" : ""}" data-path="${esc(p.path)}" aria-selected="${p.path === selPath()}">
          <td style="width:1%"><button class="star${p.pinned ? " on" : ""}" type="button" data-act="pin" title="${p.pinned ? "unpin" : "pin (favourite)"}" aria-label="pin">${p.pinned ? "★" : "☆"}</button></td>
          <td><span class="pname" data-act="open" title="${p.active ? "show it in the GUI tab" : "open this project"}">${esc(p.name)}</span>${p.active ? '<span class="active-tag">Active</span>' : ""}${(p.open_in || []).length ? `<span class="tag" title="open in another tab: ${esc(p.open_in.map(o => o.url).join(", "))}">open in another tab</span>` : ""}${p.missing ? '<span class="tag">missing</span>' : ""}${p.archived && PJ.filter !== "archived" ? '<span class="tag">archived</span>' : ""}
            <div class="ptitle">${esc(p.title || "")}</div></td>
          <td><div class="pdir" title="${esc(p.dir)}">${esc(shownDir(p))}</div></td>
          <td class="when">${fmtWhen(p.modified)}</td><td class="when">${fmtWhen(p.opened)}</td>
          <td class="pact"><button class="btn sm" type="button" data-act="menu" title="actions" aria-label="actions">⋯</button>
            <button class="btn sm" type="button" data-act="details" title="details" aria-expanded="${open}" aria-label="details"><span class="arrow">▾</span></button></td></tr>` +
          (open ? `<tr class="pdetails" data-path="${esc(p.path)}"><td colspan="6">${detailsHtml(p)}</td></tr>` : "");
      }).join("");
    const none = !rows.length;
    $("pjEmpty").hidden = !none;
    $("pjEmpty").textContent = none ? (q ? "No project matches the search." : PJ.filter === "trash" ? "The trash is empty." :
      PJ.filter === "archived" ? "No archived projects." : PJ.filter === "pinned" ? "No pinned projects: click a ☆ to pin one." : "No projects here yet.") : "";
    renderExportTarget();
  }
  // the project the Export sidebar works on: the one clicked in the list (else the open one)
  function selPath() { return PJ.sel || S.path; }
  function renderExportTarget() {
    const p = (PJ.list && PJ.list.projects.find(x => x.path === selPath())) || { path: S.path, name: baseName(S.path || "").replace(/\.acc$/, ""), active: true };
    $("pjExpName").textContent = p.path ? "· " + baseName(p.path) : "";
    $("pjExpName").title = p.path || "";
    const bad = p.missing || !p.path;
    for (const id of ["expCad", "expGdml", "expG4bl"]) if ($(id)) $(id).disabled = bad;
    $("pjExpWhat").textContent = p.active ? "The open project's geometry as simulated (its saved file). Click another project in the list to export that one."
      : `${baseName(p.path)} as simulated (its saved file; it is compiled here without opening it).`;
  }
  function detailsHtml(p) {
    const d = PJ.details.get(p.path);
    if (!d) return `<span class="v">loading…</span>`;
    if (d.error) return `<span class="v">${esc(d.error)}</span>`;
    const parts = [`${d.parts} part${d.parts === 1 ? "" : "s"}`, d.detectors && `${d.detectors} virtual detector${d.detectors === 1 ? "" : "s"}`,
      `${d.imports.length} CAD import${d.imports.length === 1 ? "" : "s"}`, d.materials && `${d.materials} material${d.materials === 1 ? "" : "s"} defined`,
      d.fields && `${d.fields} field${d.fields === 1 ? "" : "s"}`, d.triggers && `${d.triggers} trigger${d.triggers === 1 ? "" : "s"}`, d.beam ? "beam" : "no beam yet"].filter(Boolean).join(" · ");
    const imps = d.imports.map(i => `<code>${esc(i.file)}</code> <span class="v">${i.format.toUpperCase()}${i.exists ? " · " + fmtBytes(i.size) : ""}</span>${i.exists ? "" : ' <span class="tag">missing</span>'}`).join("<br>") || '<span class="v">none</span>';
    const run = d.run ? `${d.run.events ?? "?"} events · ${d.run.threads ?? "?"} thread${d.run.threads === 1 ? "" : "s"}${d.run.seconds !== undefined && d.run.seconds !== null ? " · " + d.run.seconds.toFixed(1) + " s" : ""} · ${fmtWhen(d.run.when)}
        <span class="v">${d.run.current ? "(from the current file)" : "(from an earlier version of the file)"}</span><br><code>${esc(d.run.dir)}</code>` : '<span class="v">not run yet</span>';
    const acts = p.trashed ? [["restore", "Restore"], ["forget", "Remove from the list"]] :
      [["open", p.active ? "Show in the GUI" : "Open"], ["open-new", "Open in a new tab"], ["rename", "Rename…"], ["duplicate", "Duplicate"], ["archive", p.archived ? "Unarchive" : "Archive"], ["trash", "Move to trash"]];
    const argText = a => Object.entries(a).map(([k, v]) => `${k} ${v}`).join(" · ");
    const multi = multiBeam(p, d);
    const swRow = (s, beam) => `<label class="pswrow${s.on ? " on" : ""}" title="${esc(s.text)}">
        <input type="${beam && !multi ? "radio" : "checkbox"}" ${beam && !multi ? `name="beam:${esc(p.path)}"` : ""} data-sw="${s.line}" ${beam && multi ? 'data-multi="1"' : ""} ${s.on ? "checked" : ""} ${p.trashed ? "disabled" : ""}>
        ${s.name ? `<b>${esc(s.name)}</b>` : ""}${s.kind === "field" ? ' <span class="v">uniform</span>' : s.file ? ` <code>${esc(s.file)}</code>` : ' <span class="v">particle gun</span>'}${s.exists === false ? ' <span class="tag badtag">file missing</span>' : ""}
        <span class="v">${esc(argText(s.args))}</span><span class="v pswline">line ${s.line}</span></label>`;
    const more = PJ.more.has(p.path);
    return `${d.description.length ? `<p class="pdesc">${esc(d.description.join("\n"))}</p>` : ""}
      <div class="psw">
        <div class="pswh"><b>Fieldmaps</b><span class="v">tick to use · unticked ones are commented out (enabled=0)</span><button class="btn sm" data-act="add-field" type="button">+ add a fieldmap…</button></div>
        ${d.switch_fields.map(x => swRow(x, false)).join("") || '<p class="v pswnone">none yet</p>'}
        <div class="pswh"><b>Beam input</b><button class="btn sm pmulti" data-act="multibeam" type="button" aria-pressed="${multi}"
            title="Multi-Beam Mode: several beam files (or guns) at once; every event comes from one of them, drawn with the shares on the bar below">Multi-Beam Mode</button>
          <button class="btn sm" data-act="add-beam" type="button">+ add a beam file…</button></div>
        ${d.switch_beams.map(x => swRow(x, true)).join("") || '<p class="v pswnone">none yet</p>'}
        ${multi && d.switch_beams.some(b => b.on) ? mixSlider(d.switch_beams.filter(b => b.on)) : ""}
      </div>
      <button class="btn sm" type="button" data-act="more" aria-expanded="${more}">${more ? "Hide details ▴" : "Show details ▾"}</button>
      ${more ? `<div class="pdgrid"><span>file</span><span><code>${esc(d.path)}</code> <button class="btn sm" type="button" data-act="copy">copy path</button></span>
        <span>contents</span><span>${parts}</span><span>CAD files</span><span>${imps}</span><span>last run</span><span>${run}</span>
        <span>exports</span><span>${d.nexports ? `${d.nexports} file${d.nexports === 1 ? "" : "s"} in exports/ (latest: <code>${esc(d.exports[d.exports.length - 1])}</code>)` : '<span class="v">none</span>'}</span>
        <span>size</span><span>${d.lines} lines · ${fmtBytes(d.size)} · modified ${new Date(d.modified * 1000).toLocaleString()}</span></div>` : ""}
      <div class="actions">${acts.map(([a, t]) => `<button class="btn sm" type="button" data-act="${a}">${t}</button>`).join("")}</div>`;
  }
  async function toggleDetails(p) {
    if (PJ.open.has(p.path)) { PJ.open.delete(p.path); renderProjects(); return; }
    PJ.open.add(p.path); renderProjects();
    try { PJ.details.set(p.path, await api("/api/projects", { action: "details", path: p.path })); }
    catch (e) { PJ.details.set(p.path, { error: e.message }); }
    renderProjects();
  }
  async function projectAction(act, p, ev) {
    const call = async (body, msg) => {
      try { const r = await api("/api/projects", Object.assign({ path: p.path }, body)); if (msg) toast(msg); PJ.details.delete(p.path); await loadProjects(); return r; }
      catch (e) { toast(e.message, true); return null; }
    };
    if (act === "open") return openProject(p.path);
    if (act === "open-new") return openInNewTab(p.path);
    if (act === "more") { if (PJ.more.has(p.path)) PJ.more.delete(p.path); else PJ.more.add(p.path); renderProjects(); return; }
    if (act === "add-field" || act === "add-beam") return addSwitch(p, act === "add-field" ? "fieldmap" : "beam");
    if (act === "multibeam") return toggleMultiBeam(p);
    if (act === "details") return toggleDetails(p);
    if (act === "menu") return projectMenu(p, ev);
    if (act === "pin") return call({ action: "pin", value: !p.pinned });
    if (act === "archive") return call({ action: "archive", value: !p.archived }, p.archived ? `${p.name} is back in All projects` : `${p.name} archived`);
    if (act === "trash") return call({ action: "trash", value: true }, `${p.name} moved to the trash (the file stays on disk)`);
    if (act === "restore") return call({ action: "trash", value: false }, `${p.name} restored`);
    if (act === "forget") return call({ action: "forget" }, `${p.name} removed from the list (the file stays on disk)`);
    if (act === "duplicate") { const r = await call({ action: "duplicate" }); if (r) toast("duplicated as " + baseName(r.path)); return; }
    if (act === "rename") return openNameDialog("rename", p);
    if (act === "copy") { try { await navigator.clipboard.writeText(p.path); toast("path copied"); } catch (e) { toast(p.path); } }
  }
  function projectMenu(p, ev) {
    closeProjectMenu();
    const m = document.createElement("div"); m.className = "pmenu"; m.id = "pjMenu";
    const items = p.trashed ? [["restore", "Restore"], ["forget", "Remove from the list", "danger"]] :
      [["open", p.active ? "Show in the GUI" : "Open"], ["open-new", "Open in a new tab"], ["rename", "Rename…"], ["duplicate", "Duplicate"], ["pin", p.pinned ? "Unpin" : "Pin"],
       ["archive", p.archived ? "Unarchive" : "Archive"], ["copy", "Copy the path"], ["trash", "Move to trash", "danger"]].concat(
        !p.in_folder && !p.active ? [["forget", "Remove from the list"]] : []);
    m.innerHTML = items.map(([a, t, c]) => `<button type="button" data-act="${a}" class="${c || ""}">${t}</button>`).join("");
    document.body.appendChild(m);
    const r = (ev && ev.target.getBoundingClientRect) ? ev.target.getBoundingClientRect() : { left: 100, bottom: 100 };
    m.style.left = Math.max(6, Math.min(r.left - 120, window.innerWidth - 200)) + "px";
    m.style.top = Math.min(r.bottom + 4, window.innerHeight - 260) + "px";
    m.addEventListener("click", e => { const b = e.target.closest("button[data-act]"); if (!b) return; closeProjectMenu(); projectAction(b.dataset.act, p, e); });
    setTimeout(() => document.addEventListener("pointerdown", outsideMenu, true), 0);
  }
  function outsideMenu(e) { if (!e.target.closest("#pjMenu")) closeProjectMenu(); }
  function closeProjectMenu() { const m = $("pjMenu"); if (m) m.remove(); document.removeEventListener("pointerdown", outsideMenu, true); }
  $("pjTable").addEventListener("click", e => {
    const th = e.target.closest("th[data-sort]");
    if (th) { PJ.sort = th.dataset.sort; store("accelotl-pj-sort", PJ.sort); renderProjects(); return; }
    const b = e.target.closest("[data-act]"), tr = e.target.closest("tr[data-path]");
    if (!tr || !PJ.list) return;
    const p = PJ.list.projects.find(x => x.path === tr.dataset.path); if (!p) return;
    if (b) projectAction(b.dataset.act, p, e);
    else if (tr.classList.contains("prow")) { PJ.sel = p.path; renderProjects(); }
  });
  $("pjFilters").addEventListener("click", e => { const b = e.target.closest("button[data-f]"); if (b) { PJ.filter = b.dataset.f; renderProjects(); } });
  $("pjFolders").addEventListener("click", async e => {
    const x = e.target.closest("button[data-remove]");
    if (x) {
      try { await api("/api/projects", { action: "remove-folder", folder: x.dataset.remove }); if (PJ.folder === x.dataset.remove) PJ.folder = null; toast("folder removed from the list (its files stay)"); loadProjects(); }
      catch (err) { toast(err.message, true); }
      return;
    }
    const d = e.target.closest("div[data-folder]"); if (!d) return;
    PJ.folder = PJ.folder === d.dataset.folder ? null : d.dataset.folder; renderProjects();
  });
  $("pjSearch").addEventListener("input", () => { PJ.search = $("pjSearch").value.trim(); renderProjects(); });

  // ---- switching projects: unsaved changes first (Save and Exit / Don't Save and Exit / Cancel)
  function hasUnsaved() { return S.dirty || S.pending.length > 0; }
  function confirmLeave(then) {
    if (!hasUnsaved()) { then(); return; }
    const n = S.pending.length;
    $("unsavedTitle").textContent = `${baseName(S.path)} has unsaved changes`;
    $("unsavedText").textContent = S.dirty ? "Your edits in the code are not saved." :
      `${n} change${n === 1 ? "" : "s"} from the 3D view ${n === 1 ? "is" : "are"} not kept in the file yet. Save and Exit keeps ${n === 1 ? "it" : "all of them"}.`;
    $("unsavedModal").hidden = false;
    PJ.leave = then;
    $("unsavedSave").focus();
  }
  $("unsavedCancel").addEventListener("click", () => { $("unsavedModal").hidden = true; PJ.leave = null; });
  $("unsavedDiscard").addEventListener("click", () => { $("unsavedModal").hidden = true; const f = PJ.leave; PJ.leave = null; if (f) f(); });
  $("unsavedSave").addEventListener("click", async () => {
    const f = PJ.leave;
    if (S.dirty) await save();
    else if (S.pending.length) { const p = await ensureProposal(); if (p) await acceptChanges(p.changes.map(c => c.id)); }
    if (hasUnsaved()) return;          // saving failed (the message is shown): stay
    $("unsavedModal").hidden = true; PJ.leave = null;
    if (f) f();
  });
  window.addEventListener("beforeunload", e => { if (!S.leaving && hasUnsaved()) { e.preventDefault(); e.returnValue = ""; } });
  // a project can be open in several tabs, each its own instance of Accelotl; the SAME project twice would mean two
  // writers on one file, so opening it again offers a duplicate (NAME_1.acc, NAME_2.acc, ...) instead
  const projOf = path => PJ.list && PJ.list.projects.find(x => x.path === path);
  function openProject(path) {
    if (path === S.path) { setTab("sim"); return; }
    const p = projOf(path);
    if (p && (p.open_in || []).length) return askDuplicate(path, p.open_in, "here");
    openHere(path);
  }
  function openHere(path) {
    confirmLeave(async () => {
      toast(`opening ${baseName(path)}… (a large CAD import takes a while the first time)`);
      let r;
      try { r = await api("/api/projects", { action: "open", path }); }
      catch (e) { toast(e.message, true); loadProjects(); return; }
      if (r.already_open) { askDuplicate(path, r.already_open, "here"); return; }
      S.leaving = true;
      location.reload();
    });
  }
  function openInNewTab(path) {
    const p = projOf(path);
    const where = ((p && p.open_in) || []).concat(path === S.path ? [{ port: null, url: null }] : []);
    if (where.length) return askDuplicate(path, where, "tab");
    spawnTab(path, window.open("", "_blank"));
  }
  async function spawnTab(path, tab) {
    try {
      const r = await api("/api/projects", { action: "open-new", path });
      if (r.already_open) { if (tab) tab.close(); askDuplicate(path, r.already_open, "tab"); return; }
      if (tab) tab.location.href = r.url; else window.open(r.url, "_blank");
      toast(`${baseName(path)} opened in a new tab (${r.url})`);
      setTimeout(loadProjects, 1500);
    } catch (e) { if (tab) tab.close(); toast(e.message, true); }
  }
  function askDuplicate(path, where, mode) {
    PJ.dup = { path, where, mode };
    const here = where.some(w => !w.url);
    $("dupTitle").textContent = `${baseName(path)} is already open` + (here ? " (in this tab)" : " in another tab");
    $("dupText").textContent = "One project open twice would mean two editors on one file. Create a duplicate instead: " +
      `${baseName(path).replace(/\.acc$/, "")}_1.acc (or the next free number), next to it, which you can then change independently` +
      (mode === "tab" ? ", opened in a new tab." : ", opened here.");
    $("dupShow").textContent = here ? "Show it" : "Go to that tab";
    $("dupModal").hidden = false;
    $("dupYes").focus();
  }
  $("dupCancel").addEventListener("click", () => { $("dupModal").hidden = true; PJ.dup = null; });
  $("dupShow").addEventListener("click", () => {
    const d = PJ.dup; $("dupModal").hidden = true; PJ.dup = null;
    if (!d) return;
    const other = d.where.find(w => w.url);
    if (other) window.open(other.url, "_blank"); else setTab("sim");
  });
  $("dupYes").addEventListener("click", async () => {
    const d = PJ.dup; $("dupModal").hidden = true; PJ.dup = null;
    if (!d) return;
    const tab = d.mode === "tab" ? window.open("", "_blank") : null;     // now, while it is a click (popup blockers)
    let r;
    try { r = await api("/api/projects", { action: "duplicate", path: d.path }); }
    catch (e) { if (tab) tab.close(); toast(e.message, true); return; }
    toast(`duplicated as ${baseName(r.path)}`);
    await loadProjects();
    if (d.mode === "tab") spawnTab(r.path, tab); else openHere(r.path);
  });

  // ---- fieldmaps and beam files: tick to use (written into the file at once), add new ones (used where they are)
  $("pjTable").addEventListener("change", async e => {
    const inp = e.target.closest("input[data-sw]"); if (!inp) return;
    const tr = e.target.closest("tr[data-path]"), p = tr && projOf(tr.dataset.path), d = p && PJ.details.get(p.path);
    if (!p || !d) return;
    if (p.active && hasUnsaved()) { toast("save (Ctrl+S) or keep/discard your pending changes first: switching writes the file", true); renderProjects(); return; }
    const line = +inp.dataset.sw, s = d.switch_fields.concat(d.switch_beams).find(x => x.line === line);
    if (inp.dataset.multi) {                        // Multi-Beam Mode: the new beam gets an equal share, the others keep their ratios
      const on = d.switch_beams.filter(b => b.on);
      let lines = on.map(b => b.line), pct = sharesOf(on);
      if (inp.checked && !lines.includes(line)) {
        const share = 100 / (lines.length + 1);
        pct = pct.map(x => x * (1 - share / 100)); lines.push(line); pct.push(share);
      } else if (!inp.checked) {
        const i = lines.indexOf(line); lines.splice(i, 1); pct.splice(i, 1);
        const sum = pct.reduce((a, b) => a + b, 0);
        pct = pct.map(x => sum > 0 ? x * 100 / sum : 100 / pct.length);
      }
      return writeMix(p, lines, pct);
    }
    try {
      const r = await api("/api/projects", { action: "switch", path: p.path, line, on: inp.checked, seen: s && s.text });
      PJ.details.set(p.path, r.details);
      renderProjects();
      if (p.active) await reload();
      toast(`${s && (s.name || s.file) || "line " + line}: ${inp.checked ? "on" : "off (commented out)"}`);
    } catch (err) { toast(err.message, true); PJ.details.delete(p.path); toggleDetails(p); toggleDetails(p); }
  });
  // ---- Multi-Beam Mode: shares of the beams switched on (percent=), a bar with a handle between neighbours
  const MIX_MIN = 0.1, MIX_COLORS = ["#4c78a8", "#f58518", "#54a24b", "#e45756", "#72b7b2", "#b279a2", "#eeca3b", "#9d755d"];
  function multiBeam(p, d) {
    return d.switch_beams.filter(b => b.on).length > 1 || store("accelotl-multibeam:" + p.path) === "1";
  }
  function sharesOf(on) {
    const v = on.map(b => parseFloat(b.args.percent));
    if (v.some(x => !(x > 0))) return on.map(() => 100 / on.length);
    const sum = v.reduce((a, b) => a + b, 0);
    return v.map(x => x * 100 / sum);
  }
  function rounded(pct) {                         // 2 decimals, adding up to exactly 100
    const r = pct.map(x => Math.round(x * 100) / 100);
    if (r.length) r[r.length - 1] = Math.round((100 - r.slice(0, -1).reduce((a, b) => a + b, 0)) * 100) / 100;
    return r;
  }
  const pctText = x => (Math.round(x * 100) / 100).toFixed(2).replace(/\.?0+$/, "") + " %";
  function mixSlider(on) {
    const pct = sharesOf(on);
    let cum = 0;
    const segs = pct.map((x, i) => { const left = cum; cum += x; return { left, x, b: on[i] }; });
    const label = b => baseName(b.file || ("gun " + (b.args.particle || "")));
    return `<div class="pmix" data-lines="${on.map(b => b.line).join(",")}" data-pct="${pct.join(",")}">
      <div class="pmixbar">${segs.map((s, i) => `<div class="pmixseg" data-i="${i}" style="left:${s.left}%;width:${s.x}%;background:${MIX_COLORS[i % MIX_COLORS.length]}" title="${esc(label(s.b))}"><span>${esc(label(s.b))}</span></div>`).join("")}
        ${segs.slice(1).map((s, i) => `<div class="pmixtack" data-i="${i}" style="left:${s.left}%" role="slider" aria-label="share between ${esc(label(segs[i].b))} and ${esc(label(s.b))}" title="drag: the share of the beams on either side"></div>`).join("")}</div>
      <div class="pmixlabels">${segs.map((s, i) => `<span class="pmixpct" data-i="${i}" style="left:${s.left + s.x / 2}%" title="click to type the share of ${esc(label(s.b))}">${pctText(s.x)}</span>`).join("")}</div>
      <p class="v pmixnote">Every event comes from one of these, drawn with these probabilities (the run seed decides: reproducible). Results: beam_mixture.csv says where each event came from.</p></div>`;
  }
  async function writeMix(p, lines, pct) {
    const d = PJ.details.get(p.path); if (!d) return;
    if (p.active && hasUnsaved()) { toast("save (Ctrl+S) or keep/discard your pending changes first: this writes the file", true); renderProjects(); return; }
    const r = rounded(pct);
    const beams = d.switch_beams.map(b => { const i = lines.indexOf(b.line); return { line: b.line, on: i >= 0, percent: i >= 0 && lines.length > 1 ? r[i] : (i >= 0 ? 100 : null) }; });
    const seen = Object.fromEntries(d.switch_beams.map(b => [b.line, b.text]));
    try {
      const res = await api("/api/projects", { action: "beam-mix", path: p.path, beams, seen });
      PJ.details.set(p.path, res.details); renderProjects();
      if (p.active) await reload();
    } catch (e) { toast(e.message, true); PJ.details.delete(p.path); toggleDetails(p); toggleDetails(p); }
  }
  function toggleMultiBeam(p) {
    const d = PJ.details.get(p.path); if (!d) return;
    const on = d.switch_beams.filter(b => b.on), multi = multiBeam(p, d);
    store("accelotl-multibeam:" + p.path, multi ? "0" : "1");
    if (multi && on.length > 1) {                // back to one beam: the one with the largest share stays on
      const pct = sharesOf(on), k = pct.indexOf(Math.max(...pct));
      toast(`Multi-Beam Mode off: ${baseName(on[k].file || "the gun")} stays on, the others are switched off`);
      return writeMix(p, [on[k].line], [100]);
    }
    renderProjects();
  }
  let mixDrag = null;
  $("pjTable").addEventListener("pointerdown", e => {
    const t = e.target.closest(".pmixtack"); if (!t) return;
    e.preventDefault();
    const box = t.closest(".pmix"), tr = t.closest("tr[data-path]");
    mixDrag = { p: projOf(tr.dataset.path), box, i: +t.dataset.i, rect: box.querySelector(".pmixbar").getBoundingClientRect(),
                lines: box.dataset.lines.split(",").map(Number), pct: box.dataset.pct.split(",").map(Number), moved: false };
    if (t.setPointerCapture) try { t.setPointerCapture(e.pointerId); } catch (err) { /* jsdom */ }
    document.body.classList.add("resizing");
  });
  document.addEventListener("pointermove", e => {
    if (!mixDrag) return;
    const m = mixDrag, i = m.i, start = m.pct.slice(0, i).reduce((a, b) => a + b, 0), pair = m.pct[i] + m.pct[i + 1];
    const x = (e.clientX - m.rect.left) / m.rect.width * 100;
    const c = Math.max(start + MIX_MIN, Math.min(start + pair - MIX_MIN, x));
    m.pct[i] = c - start; m.pct[i + 1] = pair - m.pct[i]; m.moved = true;
    let cum = 0;
    m.pct.forEach((v, k) => {
      const seg = m.box.querySelector(`.pmixseg[data-i="${k}"]`), lab = m.box.querySelector(`.pmixpct[data-i="${k}"]`), tack = m.box.querySelector(`.pmixtack[data-i="${k - 1}"]`);
      if (seg) { seg.style.left = cum + "%"; seg.style.width = v + "%"; }
      if (lab) { lab.style.left = (cum + v / 2) + "%"; lab.textContent = pctText(v); }
      if (tack) tack.style.left = cum + "%";
      cum += v;
    });
  });
  document.addEventListener("pointerup", () => {
    if (!mixDrag) return;
    const m = mixDrag; mixDrag = null; document.body.classList.remove("resizing");
    if (m.moved) writeMix(m.p, m.lines, m.pct);
  });
  $("pjTable").addEventListener("click", e => {          // a share: click it and type
    const lab = e.target.closest(".pmixpct"); if (!lab || lab.querySelector("input")) return;
    const box = lab.closest(".pmix"), tr = lab.closest("tr[data-path]"), p = projOf(tr.dataset.path), i = +lab.dataset.i;
    const lines = box.dataset.lines.split(",").map(Number), pct = box.dataset.pct.split(",").map(Number);
    lab.innerHTML = `<input class="pmixin" type="text" value="${(Math.round(pct[i] * 100) / 100)}" aria-label="share in percent">`;
    const inp = lab.querySelector("input");
    inp.focus(); inp.select();
    let done = false;
    const commit = () => {
      if (done) return; done = true;
      const v = parseFloat(inp.value.replace(",", ".").replace("%", ""));
      if (!(v > 0) || (lines.length > 1 && v >= 100)) { toast("a share between 0 and 100 %", true); renderProjects(); return; }
      const nv = Math.max(MIX_MIN, Math.min(100 - MIX_MIN * (lines.length - 1), v));
      const rest = pct.reduce((a, b, k) => a + (k === i ? 0 : b), 0);
      const out = pct.map((x, k) => k === i ? nv : (rest > 0 ? x * (100 - nv) / rest : (100 - nv) / (lines.length - 1)));
      writeMix(p, lines, out);
    };
    inp.addEventListener("keydown", ev => { if (ev.key === "Enter") { ev.preventDefault(); commit(); } else if (ev.key === "Escape") { done = true; renderProjects(); } });
    inp.addEventListener("blur", commit);
  });
  function addSwitch(p, kind) {
    if (p.active && hasUnsaved()) { toast("save (Ctrl+S) or keep/discard your pending changes first: adding writes the file", true); return; }
    openBrowser("file", kind === "fieldmap" ? "add a fieldmap (used where it is)" : "add a beam input file (used where it is)", "Choose", p.dir, file => {
      PJ.sw = { p, kind, file };
      $("swTitle").textContent = kind === "fieldmap" ? `add a fieldmap to ${p.name}` : `add a beam input file to ${p.name}`;
      $("swFile").textContent = file;
      $("swFieldRows").hidden = kind !== "fieldmap"; $("swBeamRows").hidden = kind !== "beam";
      $("swName").value = baseName(file).replace(/\.[^.]+$/, "").replace(/\W+/g, "_").replace(/^_+|_+$/g, "");
      for (const id of ["swScale", "swScale2", "swPos", "swRot", "swFirst", "swLast"]) $(id).value = "";
      $("swInterp").value = "";
      $("swNote").textContent = kind === "beam" ? "It is switched on, and the beam in use now is switched off (commented out): only one beam at a time." :
        "It is switched on. The file stays where it is: the .acc file refers to it by its path.";
      $("swModal").hidden = false;
    }, ["*"]);
  }
  $("swCancel").addEventListener("click", () => { $("swModal").hidden = true; PJ.sw = null; });
  $("swOk").addEventListener("click", async () => {
    const w = PJ.sw; if (!w) return;
    const body = { action: "add", path: w.p.path, kind: w.kind, file: w.file, position: $("swPos").value.trim(), rotation: $("swRot").value.trim() };
    if (w.kind === "fieldmap") Object.assign(body, { name: $("swName").value.trim(), scale: $("swScale").value.trim(), interpolation: $("swInterp").value });
    else Object.assign(body, { first: $("swFirst").value.trim(), last: $("swLast").value.trim(), scale: $("swScale2").value.trim() });
    try {
      const r = await api("/api/projects", body);
      $("swModal").hidden = true; PJ.sw = null;
      PJ.details.set(w.p.path, r.details); PJ.open.add(w.p.path);
      renderProjects();
      if (w.p.active) await reload();
      toast(`added on line ${r.line} and switched on`);
    } catch (e) { toast(e.message, true); }
  });

  // ---- folders: the chooser (a small file browser on the server's file system)
  async function browseTo(dir) {
    const b = PJ.browse; if (!b) return;
    const seq = b.seq = (b.seq || 0) + 1;
    let r;
    try { r = await api("/api/projects", { action: "browse", dir, exts: b.exts }); } catch (e) { toast(e.message, true); return; }
    if (PJ.browse !== b || b.seq !== seq) return;          // closed meanwhile, or a newer listing was asked for
    PJ.browse.dir = r.path; PJ.browse.sel = null; PJ.browse.parent = r.parent;
    $("browsePath").value = r.path;
    const files = PJ.browse.mode === "file" ? r.acc : [];
    $("browseList").innerHTML = r.dirs.map(d => `<div data-dir="${esc(d)}">📁 ${esc(d)}</div>`).join("") +
      (PJ.browse.mode === "folder" && r.acc.length ? `<div class="none">${r.acc.length} .acc file${r.acc.length === 1 ? "" : "s"} here</div>` : "") +
      files.map(f => `<div class="acc" data-file="${esc(f)}">${esc(f)}</div>`).join("") ||
      `<div class="none">${PJ.browse.mode === "file" ? `no folders or ${PJ.browse.exts.join(" ")} files here` : "no subfolders"}</div>`;
    $("browseOk").disabled = PJ.browse.mode === "file" && !PJ.browse.sel;
  }
  function openBrowser(mode, title, ok, start, then, exts) {
    PJ.browse = { mode, then, dir: null, sel: null, exts: exts || [".acc"] };
    $("browseList").innerHTML = ""; $("browsePath").value = ""; $("browseOk").disabled = mode === "file";
    $("browseTitle").textContent = title; $("browseOk").textContent = ok;
    $("browseModal").hidden = false;
    browseTo(start || (S.path ? S.path.split("/").slice(0, -2).join("/") || "/" : null));
  }
  $("browseList").addEventListener("click", e => {
    const d = e.target.closest("[data-dir]"), f = e.target.closest("[data-file]");
    if (d) browseTo(PJ.browse.dir.replace(/\/$/, "") + "/" + d.dataset.dir);
    if (f) { for (const x of $("browseList").querySelectorAll(".sel")) x.classList.remove("sel"); f.classList.add("sel"); PJ.browse.sel = f.dataset.file; $("browseOk").disabled = false; }
  });
  $("browseList").addEventListener("dblclick", e => { const f = e.target.closest("[data-file]"); if (f) { PJ.browse.sel = f.dataset.file; $("browseOk").click(); } });
  $("browseUp").addEventListener("click", () => { if (PJ.browse.parent) browseTo(PJ.browse.parent); });
  $("browseGo").addEventListener("click", () => browseTo($("browsePath").value.trim()));
  $("browsePath").addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); browseTo($("browsePath").value.trim()); } });
  $("browseCancel").addEventListener("click", () => { $("browseModal").hidden = true; PJ.browse = null; });
  $("browseOk").addEventListener("click", () => {
    const b = PJ.browse; if (!b) return;
    const picked = b.mode === "file" ? (b.sel ? b.dir.replace(/\/$/, "") + "/" + b.sel : null) : b.dir;
    if (!picked) return;
    $("browseModal").hidden = true; PJ.browse = null;
    b.then(picked);
  });
  $("pjAddFolder").addEventListener("click", () => openBrowser("folder", "add a folder: its .acc files (and those in its subfolders) are listed", "Add this folder", null, async dir => {
    try { await api("/api/projects", { action: "add-folder", folder: dir }); toast("folder added"); PJ.folder = null; loadProjects(); }
    catch (e) { toast(e.message, true); }
  }));
  $("pjOpenFile").addEventListener("click", () => openBrowser("file", "open an .acc file", "Open", null, path => openProject(path)));

  // ---- new project / rename (one small dialog)
  function folderChoices(sel, preferred) {
    const L = PJ.list || { folders: [] };
    const opts = L.folders.filter(f => f.exists).map(f => f.path);
    const here = S.path ? S.path.split("/").slice(0, -2).join("/") || "/" : null;   // next to the open project's folder
    if (here && !opts.includes(here)) opts.push(here);
    if (preferred && !opts.includes(preferred)) opts.unshift(preferred);
    sel.innerHTML = opts.map(o => `<option value="${esc(o)}">${esc(o)}</option>`).join("") + `<option value="__browse">another folder…</option>`;
    sel.value = preferred || opts[0] || "__browse";
    sel.dataset.last = sel.value;
  }
  function watchFolderSelect(sel, after) {
    sel.addEventListener("change", () => {
      if (sel.value !== "__browse") { sel.dataset.last = sel.value; if (after) after(); return; }
      const back = sel.dataset.last; sel.value = back;
      openBrowser("folder", "choose the folder", "Use this folder", back, dir => { folderChoices(sel, dir); if (after) after(); });
    });
  }
  const newWhere = () => { const n = $("newName").value.trim() || "NAME"; $("newWhere").textContent = PJ.dialog && PJ.dialog.mode === "new" ? `creates ${$("newFolder").value}/${n}/${n}.acc` : ""; };
  watchFolderSelect($("newFolder"), newWhere);
  $("newName").addEventListener("input", newWhere);
  function openNameDialog(mode, p) {
    PJ.dialog = { mode, p };
    $("newTitle").textContent = mode === "new" ? "new project" : `rename ${p.name}`;
    $("newFolder").parentElement.hidden = mode !== "new";
    $("newName").value = mode === "new" ? "" : p.name;
    $("newOk").textContent = mode === "new" ? "Create and open" : "Rename";
    if (mode === "new") folderChoices($("newFolder"));
    $("newWhere").textContent = mode === "rename" ? "Renames the .acc file only (its folder, CAD files and earlier results stay where they are)." : "";
    newWhere();
    $("newModal").hidden = false; $("newName").focus(); $("newName").select();
  }
  $("pjNew").addEventListener("click", () => openNameDialog("new"));
  $("newCancel").addEventListener("click", () => { $("newModal").hidden = true; PJ.dialog = null; });
  $("newName").addEventListener("keydown", e => { if (e.key === "Enter") { e.preventDefault(); $("newOk").click(); } });
  $("newOk").addEventListener("click", async () => {
    const dlg = PJ.dialog; if (!dlg) return;
    const name = $("newName").value.trim();
    try {
      if (dlg.mode === "new") {
        const r = await api("/api/projects", { action: "new", folder: $("newFolder").value, name });
        $("newModal").hidden = true; PJ.dialog = null;
        await loadProjects();
        openProject(r.path);
      } else {
        const r = await api("/api/projects", { action: "rename", path: dlg.p.path, name });
        $("newModal").hidden = true; PJ.dialog = null;
        if (dlg.p.active) { S.path = r.path; $("filePath").textContent = r.path; }
        PJ.open.delete(dlg.p.path); PJ.details.delete(dlg.p.path);
        toast(`renamed to ${baseName(r.path)}`); loadProjects();
      }
    } catch (e) { toast(e.message, true); }
  });

  // ---- import: a CAD file -> a new project (with the measured accuracy of every part)
  // the type chosen above the drop zone filters what upload…/choose on disk… offer (a dropped file can be any)
  const kindExts = k => k === "all" ? [].concat(...Object.values(FORMAT_EXT)) : k === "cad" ? [].concat(...CAD_KINDS.map(c => FORMAT_EXT[c])) : FORMAT_EXT[k];
  const impKind = $("pjImpKind");
  { const saved = store("accelotl-imp-kind"); if (saved && [...impKind.options].some(o => o.value === saved)) impKind.value = saved; }
  const setAccept = () => { $("pjFile").setAttribute("accept", kindExts(impKind.value).join(",")); };
  impKind.addEventListener("change", () => { store("accelotl-imp-kind", impKind.value); setAccept(); });
  setAccept();
  const FMT_LABEL = { step: "STEP", iges: "IGES", brep: "BREP", stl: "STL", "3mf": "3MF", obj: "OBJ", ply: "PLY", gdml: "GDML", g4bl: "G4beamline" };
  // file: an uploaded File, or {name, path} for a file on disk (read in place)
  function chooseImport(file) {
    if (!file) return;
    const fmt = formatOf(file.name);
    if (!fmt) { toast("import a CAD file (STEP, IGES, BREP, STL, 3MF, OBJ, PLY), GDML or G4beamline (.g4bl)", true); return; }
    PJ.imp = { file, fmt, material: null };
    $("pjImportForm").hidden = false; $("pjImpResult").hidden = true; $("pjImpState").textContent = "";
    $("pjImpFile").textContent = file.path ? `${file.path} · ${FMT_LABEL[fmt]} · on disk`
      : `${file.name} · ${FMT_LABEL[fmt]} · ${fmtBytes(file.size)}` +
        (fmt === "g4bl" ? " · uploaded alone: .tess, beam and include files next to it are not found (use choose on disk…)" : "");
    let n = file.name.replace(/\.[^.]+$/, "").replace(/[^A-Za-z0-9_.+-]+/g, "_").replace(/^[^A-Za-z0-9_]+/, "").slice(0, 100) || "project";
    $("pjImpName").value = n;
    folderChoices($("pjImpFolder"));
    $("pjImpUnitsRow").hidden = !UNITLESS.has(fmt); $("pjImpUnits").value = "mm";
    $("pjImpTolRow").hidden = MESH_FILE.has(fmt) || fmt === "g4bl";
  }
  $("pjChooseDisk").addEventListener("click", () => openBrowser("file", "import a file from disk (STEP, STL, GDML, G4beamline)", "Choose", null,
    p => chooseImport({ name: baseName(p), path: p }), kindExts(impKind.value)));
  watchFolderSelect($("pjImpFolder"));
  $("pjChoose").addEventListener("click", () => $("pjFile").click());
  $("pjFile").addEventListener("change", () => { chooseImport($("pjFile").files[0]); $("pjFile").value = ""; });
  // a file dropped anywhere on the Projects tab is imported (the drop zone lights up)
  const pjDrop = $("pjDrop"), pjTab = $("tab-projects");
  pjTab.addEventListener("dragover", e => { if (!e.dataTransfer || ![...(e.dataTransfer.types || [])].includes("Files")) return; e.preventDefault(); pjDrop.classList.add("over"); });
  pjTab.addEventListener("dragleave", e => { if (!pjTab.contains(e.relatedTarget)) pjDrop.classList.remove("over"); });
  pjTab.addEventListener("drop", e => { if (!e.dataTransfer || !e.dataTransfer.files.length) return; e.preventDefault(); pjDrop.classList.remove("over"); chooseImport(e.dataTransfer.files[0]); });
  $("pjImpCancel").addEventListener("click", () => { PJ.imp = null; $("pjImportForm").hidden = true; $("pjImpState").textContent = ""; });
  $("pjImpGo").addEventListener("click", async () => {
    const im = PJ.imp; if (!im || im.busy) return;
    const q = new URLSearchParams({ folder: $("pjImpFolder").value, name: $("pjImpName").value.trim(), file: im.file.name });
    if (UNITLESS.has(im.fmt)) q.set("units", $("pjImpUnits").value);
    else if (!MESH_FILE.has(im.fmt) && $("pjImpTol").value.trim()) q.set("tol", $("pjImpTol").value.trim());
    im.busy = true; $("pjImpGo").disabled = true;
    $("pjImpState").textContent = (im.file.path ? "reading" : `uploading ${fmtBytes(im.file.size)} and reading`) +
      (im.fmt === "g4bl" ? " and converting the G4beamline file…" : " every part (meshing a large STEP file takes minutes the first time)…");
    try {
      let r;
      if (im.file.path) r = await api("/api/projects", Object.assign({ action: "import", source: im.file.path }, Object.fromEntries(q.entries())));
      else {
        const body = im.file.arrayBuffer ? new Uint8Array(await im.file.arrayBuffer()) : im.file;
        const resp = await fetch("/api/projects/import?" + q.toString(), { method: "POST", headers: { "Content-Type": "application/octet-stream", "X-Accelotl-Token": TOKEN }, body });
        r = await resp.json().catch(() => ({ error: resp.statusText }));
        if (!resp.ok) throw new Error(r.error || resp.statusText);
      }
      PJ.imp = null; $("pjImportForm").hidden = true; $("pjImpState").textContent = "";
      if (r.material_groups && r.material_groups.length) {     // the file's material types, one by one
        const decisions = await walkMaterials(r.material_groups, "import", `${baseName(r.cad)}: the materials of its parts`, { nistOnly: true });
        if (decisions && decisions.length) r = await api("/api/projects", { action: "assign-materials", path: r.path, decisions });
      }
      showImportResult(r);
      loadProjects();
    } catch (e) { $("pjImpState").textContent = ""; toast(e.message, true); }
    finally { im.busy = false; $("pjImpGo").disabled = false; }
  });
  function showImportResult(r) {
    const i = r.import || {}, box = $("pjImpResult");
    const dev = MESH_FILE.has(i.format) ? "— (a mesh)" : (i.worst_deviation ?? 0).toFixed(4) + " mm";
    const rows = [["parts", i.parts], ["exact parts", i.exact], ["triangles", (i.ntri || 0).toLocaleString()],
      ["worst deviation", dev, !MESH_FILE.has(i.format) && i.worst_deviation > i.tol * (1 + 1e-9) ? "bad" : "good"],
      ["over tol", i.tol_misses, i.tol_misses ? "bad" : ""], ["open meshes", i.not_watertight, i.not_watertight ? "bad" : ""],
      ["max |ΔV|", MESH_FILE.has(i.format) ? "—" : (i.max_dvol_pct ?? 0).toFixed(4) + " %"],
      ["CAD file tolerance", MESH_FILE.has(i.format) || i.max_brep_tolerance === undefined ? "—" : i.max_brep_tolerance.toFixed(4) + " mm", i.max_brep_tolerance > i.tol ? "bad" : ""]];
    box.className = "pres"; box.hidden = false;
    const cv = r.conversion;
    const conv = cv ? `<p style="margin:6px 0 2px">Converted from G4beamline: <b>${cv.parts}</b> parts, ${cv.statements} as <code>.acc</code> statements` +
        (cv.gdml ? `, ${cv.parts - cv.statements - cv.skipped} as Geant4 solids in <code>${esc(cv.gdml)}</code>` : "") +
        `${cv.skipped ? `, <span style="color:var(--err)">${cv.skipped} not converted</span>` : ""}; ${cv.commented} command${cv.commented === 1 ? "" : "s"} kept as comments.</p>` +
        (cv.notes.length ? `<div class="v" style="max-height:24vh;overflow:auto;font-size:11.5px;margin-bottom:6px">${cv.notes.map(esc).join("<br>")}</div>` : "") : "";
    box.innerHTML = `<p style="margin:10px 0 2px"><b>${esc(baseName(r.path))}</b> created</p><code style="word-break:break-all">${esc(r.path)}</code>${conv}
      ${r.import && r.import.parts !== undefined ? `<table>${rows.map(([k, v, c]) => `<tr><td>${k}</td><td class="num ${c || ""}">${v ?? "—"}</td></tr>`).join("")}</table>` : ""}
      ${r.errors.length ? `<p style="color:var(--err)">${r.errors.map(esc).join("<br>")}</p>` : ""}
      ${r.warnings.length ? `<p class="v">${r.warnings.map(esc).join("<br>")}</p>` : ""}
      <div class="actions"><button class="btn primary" type="button" id="pjImpOpen">Open the project</button></div>`;
    $("pjImpOpen").addEventListener("click", () => openProject(r.path));
  }

  // ============================================================ polling (external edits, CAD files)
  async function poll() {
    let r;
    try { r = await api("/api/poll"); } catch (e) { return; }
    if (S.mtime !== null && Math.abs(r.mtime - S.mtime) > 1e-6) {
      if (!S.dirty && !S.pending.length) { await reload(); toast("the file was changed outside Accelotl and has been reloaded"); }
      else if (!S.externalWarned) { S.externalWarned = true; toast("the file was changed outside Accelotl; saving now would be refused — reload the page to get the new version", true); }
    }
    let any = false;
    for (const i of r.imports) if (i.changed && !S.importChanged.has(i.id)) { S.importChanged.add(i.id); any = true; }
    $("projDot").hidden = S.importChanged.size === 0;
    if (any) { toast("an imported CAD file changed on disk — see the Projects tab"); if (S.tab === "projects") renderCad(); }
  }
  async function reload() {
    const st = await getState();
    S.text = S.saved = st.text; S.mtime = st.mtime; S.dirty = false; S.externalWarned = false;
    loadScene(st.scene); updateSaveBtn(); renderCode();
  }

  // ============================================================ keyboard, theme, start
  window.addEventListener("keydown", e => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "s") { e.preventDefault(); save(); return; }
    if (e.key === "Escape") {
      if (!$("colorPop").hidden) { $("colorPop").hidden = true; return; }
      if (!$("picker").hidden) { closePicker(); return; }
      if (!$("ctx").hidden) { closeCtx(); return; }
      if ($("pjMenu")) { closeProjectMenu(); return; }
      if (!$("browseModal").hidden) { $("browseCancel").click(); return; }
      if (!$("swModal").hidden) { $("swCancel").click(); return; }
      if (!$("dupModal").hidden) { $("dupCancel").click(); return; }
      if (!$("newModal").hidden) { $("newCancel").click(); return; }
      if (!$("unsavedModal").hidden) { $("unsavedCancel").click(); return; }
      if (!$("reviewModal").hidden) { $("reviewModal").hidden = true; S.review = null; return; }
      if (!$("ctx").hidden) { $("ctx").hidden = true; return; }
      if (V.tc && V.tc.object) { stopGizmo(); return; }
      if (E.drag) { cancelDrag(); return; }
      if (E.mate) { endMate(); $("editInfo").textContent = ""; return; }
      if (!$("dropModal").hidden) { $("dropModal").hidden = true; E.drop = null; return; }
      if (MZ.mode) { if (MZ.pts.length) { MZ.pts = []; clearGroup(MZ.temp); MZ.hover = null; $("mhint").textContent = MODES[MZ.mode].hint + SNAP_HINT; } else setMeasureMode(null); return; }
      if (section.active) { closeSection(); return; }
      if (S.isolated) { isolate(null); return; }
      return;
    }
    const tag = (e.target && e.target.tagName) || "";
    if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || S.tab !== "sim") return;
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "a") { e.preventDefault(); selectAll(); return; }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "z") { e.preventDefault(); if (e.shiftKey) redo(); else undo(); return; }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "y") { e.preventDefault(); redo(); return; }
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "d" && E.on) { e.preventDefault(); duplicateSel(); return; }
    if (E.drag && ["x", "y", "z"].includes(e.key.toLowerCase())) { E.axis = e.key.toLowerCase(); return; }
    if (E.on && (e.key === "Delete" || e.key === "Backspace")) { e.preventDefault(); deleteSel(); return; }
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    if (e.key === "e" || e.key === "E") { setEditMode(!E.on); return; }
    const its = selItems();
    if (e.key === "g" || e.key === "G") startGizmo("translate");
    else if (e.key === "r" || e.key === "R") startGizmo("rotate");
    else if ((e.key === "f" || e.key === "F") && its.length) flyToItems(its);
    else if (e.key === "h" && its.length) setHidden(its.map(it => it.p.id), true);
    else if (e.key === "H") { S.hidden.clear(); isolate(null); }
    else if ((e.key === "i" || e.key === "I") && its.length) { if (S.isolated && its.every(it => S.isolated.has(it.p.id)) && S.isolated.size === its.length) isolate(null); else isolate(its.map(it => it.p.id)); }
    else if (e.key === "m" || e.key === "M") setMeasureMode("distance");
  });
  window.addEventListener("keyup", e => { if (E.axis && e.key.toLowerCase() === E.axis) E.axis = null; });
  const THEMES = ["auto", "light", "dark"];
  function setTheme(t) { if (t === "auto") document.documentElement.removeAttribute("data-theme"); else document.documentElement.setAttribute("data-theme", t); store("accelotl-theme", t); applyTheme(); }
  $("themeBtn").addEventListener("click", () => { const cur = document.documentElement.getAttribute("data-theme") || "auto"; setTheme(THEMES[(THEMES.indexOf(cur) + 1) % 3]); });
  const savedTheme = store("accelotl-theme"); if (savedTheme && savedTheme !== "auto") document.documentElement.setAttribute("data-theme", savedTheme);

  window.ACCELOTL_DEBUG = { S, V, MZ, J, F, E };      // for tests and the browser console
  async function start() {
    try {
      $("loadingText").textContent = "loading the model…";
      const st = await getState();
      S.path = st.path; S.config = st.config || {}; S.text = S.saved = st.text; S.mtime = st.mtime;
      $("filePath").textContent = st.path; document.title = `${st.scene.title} · Accelotl`;
      $("loadingText").textContent = `building ${st.scene.placements.length} parts…`;
      await new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));
      initView();
      loadScene(st.scene);
      renderCode();
      initRunPanel(st.job);
      if (st.job && st.job.state === "running") pollJob();
      setInterval(poll, 2500);
    } catch (err) {
      const box = $("loading"); box.classList.add("err"); box.hidden = false;
      $("loadingText").textContent = "could not start:\n" + (err && err.message || err);
      console.error(err);
    }
  }
  start();
})();
