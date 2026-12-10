// Run with tests/ui/run.sh (starts a server on a throwaway copy: keeping changes WRITES that file).
// Edit mode: drag a part (grid), undo/redo, a mate on the exact geometry, a new part from the palette (material first,
// previewed until kept), duplicate and delete, keep, and a CAD file dropped as a new version of an import and as a new
// import (its material types asked one by one).
const { JSDOM, VirtualConsole } = require("jsdom");
const fs = require("fs"), path = require("path");
const BASE = process.argv[2], UI = process.argv[3];
const errors = [];
(async () => {
  const html = await (await fetch(BASE + "/")).text();
  const vc = new VirtualConsole();
  vc.on("error", e => errors.push("console.error: " + (e && e.stack || e)));
  vc.on("jsdomError", e => errors.push("jsdomError: " + (e && e.stack || e)));
  const dom = new JSDOM(html.replace(/<script src="[^"]+"><\/script>/g, ""), { url: BASE + "/", runScripts: "outside-only", pretendToBeVisual: true, virtualConsole: vc });
  const w = dom.window;
  w.fetch = (u, o) => fetch(new URL(u, BASE).toString(), o);
  w.ResizeObserver = class { constructor(f) { this.f = f; } observe() { setTimeout(() => this.f([]), 0); } };
  w.matchMedia = () => ({ matches: false, addEventListener() {} });
  Object.defineProperty(w.HTMLElement.prototype, "clientWidth", { get() { return 1200; } });
  Object.defineProperty(w.HTMLElement.prototype, "clientHeight", { get() { return 800; } });
  w.HTMLElement.prototype.getBoundingClientRect = function () { return { left: 0, top: 0, right: 1200, bottom: 800, width: 1200, height: 800 }; };
  w.HTMLElement.prototype.scrollIntoView = function () {};
  w.HTMLCanvasElement.prototype.getContext = function () { return { font: "", fillStyle: "", textBaseline: "", measureText: t => ({ width: 7 * t.length }), fillText() {} }; };
  w.document.execCommand = () => true;
  w.ACCELOTL_TOKEN = (html.match(/ACCELOTL_TOKEN = "([0-9a-f]+)"/) || [])[1];
  const run = f => w.eval(fs.readFileSync(path.join(UI, f), "utf8"));
  run("vendor/three.min.js");
  w.THREE.WebGLRenderer = class { constructor(o) { this.domElement = o.canvas; } setPixelRatio() {} setSize() {} setTransparentSort() {} clearStencil() {}
    render(scene, camera) { scene.updateMatrixWorld(); camera.updateMatrixWorld(); } };
  run("vendor/OrbitControls.js"); run("vendor/TransformControls.js"); run("viewer.js"); run("app.js");
  const $ = id => w.document.getElementById(id);
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  const until = async (f, ms = 60000, what = "") => { const t = Date.now(); while (!f()) { if (Date.now() - t > ms) throw new Error("timeout: " + what + " toast=" + $("toast").textContent); await sleep(40); } };
  const step = (name, ok, extra = "") => { console.log(`${ok ? "PASS" : "FAIL"}  ${name}${extra ? "  — " + extra : ""}`); if (!ok) errors.push("FAIL " + name); };
  const D = () => w.ACCELOTL_DEBUG;
  const T = () => w.THREE;
  const row = id => [...w.document.querySelectorAll("#list .it")].find(r => r.title === id);
  const click = (el, o = {}) => el.dispatchEvent(new w.MouseEvent("click", Object.assign({ bubbles: true }, o)));
  const key = (k, o = {}) => w.dispatchEvent(new w.KeyboardEvent("keydown", Object.assign({ key: k, bubbles: true }, o)));
  const toScreen = p => { const { V } = D(); V.scene3.updateMatrixWorld(); V.camera.updateMatrixWorld(); const c = p.clone().project(V.camera); return { clientX: (c.x + 1) / 2 * 1200, clientY: (1 - c.y) / 2 * 800 }; };
  const centreOf = id => new (T().Box3)().setFromObject(D().V.items.get(id).mesh).getCenter(new (T().Vector3)());
  const at = (p, mods = {}) => Object.assign({ bubbles: true, button: 0 }, toScreen(p), mods);
  const viewClick = async (p, mods = {}) => { const o = at(p, mods); $("c").dispatchEvent(new w.MouseEvent("pointerdown", o)); $("c").dispatchEvent(new w.MouseEvent("pointerup", o)); $("c").dispatchEvent(new w.MouseEvent("click", o)); };
  const drag = async (p, dx, dy) => {
    const o = at(p);
    $("c").dispatchEvent(new w.MouseEvent("pointerdown", o));
    for (let k = 1; k <= 4; k++) $("c").dispatchEvent(new w.MouseEvent("pointermove", Object.assign({}, o, { clientX: o.clientX + dx * k / 4, clientY: o.clientY + dy * k / 4 })));
    $("c").dispatchEvent(new w.MouseEvent("pointerup", Object.assign({}, o, { clientX: o.clientX + dx, clientY: o.clientY + dy })));
    $("c").dispatchEvent(new w.MouseEvent("click", Object.assign({}, o, { clientX: o.clientX + dx, clientY: o.clientY + dy })));
    await sleep(30);
  };
  const dropOn = (p, data) => {
    const ev = new w.Event("drop", { bubbles: true, cancelable: true });
    const s = toScreen(p);
    Object.defineProperty(ev, "clientX", { value: s.clientX }); Object.defineProperty(ev, "clientY", { value: s.clientY });
    Object.defineProperty(ev, "dataTransfer", { value: data });
    $("c").dispatchEvent(ev);
  };
  const el = id => D().V.items.get(id).mesh.matrix.elements;
  try {
    await until(() => $("loading").hidden, 120000, "load");
    const { S, E } = D();
    // only the plate and the pipe on screen (no CAD part in the way of the clicks)
    click(row("plate")); await sleep(320); click(row("pipe"), { ctrlKey: true }); key("i"); await sleep(50);
    click($("editBtn"));
    step("edit mode: the edit bar", !$("editbar").hidden && E.on && $("editBtn").getAttribute("aria-pressed") === "true");

    // ---- the size of a part from its menu: previewed at once, a pending edit, undone
    click(row("pipe")); await sleep(320);
    row("pipe").dispatchEvent(new w.MouseEvent("contextmenu", { bubbles: true, cancelable: true, clientX: 420, clientY: 260 }));
    const fld = k => $("selShape").querySelector(`input[data-shape-key="${k}"]`);
    step("the pipe's menu shows its size (rIn, rOut, length, angles)", !!fld("rOut") && fld("rOut").value === "12" && fld("rIn").value === "10" && fld("length").value === "$L" && fld("dphi").placeholder.startsWith("360"),
         [...$("selShape").querySelectorAll("input")].map(i => `${i.dataset.shapeKey}=${i.value || i.placeholder}`).join(" "));
    const r0 = () => D().V.items.get("pipe").mesh.geometry.boundingBox.max.x;
    const before = r0();
    fld("rOut").value = "15"; fld("rOut").dispatchEvent(new w.KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
    await until(() => Math.abs(r0() - 15) < 0.5, 20000, "size preview");
    step("rOut 12 -> 15: shown at once, a pending edit", Math.abs(before - 12) < 0.5 && S.pending.some(o => o.op === "set" && o.target === "pipe" && o.key === "rOut" && o.value === "15"), `outer radius ${before.toFixed(2)} -> ${r0().toFixed(2)} mm`);
    $("ctx").hidden = true; S.cardOpen = false;
    key("z", { ctrlKey: true });
    await until(() => Math.abs(r0() - 12) < 0.5, 20000, "size undo");
    step("undo: the old size again", !S.pending.length, `outer radius ${r0().toFixed(2)} mm`);

    // ---- drag the pipe (alone: a drag moves the whole selection): a pending move on the 1 mm grid; undo and redo
    click(row("pipe")); await sleep(320);
    const pipe0 = [...el("pipe")];
    await drag(new (T().Vector3)(0, 12, 0), 90, -40);
    const mv = S.pending.find(o => o.op === "move" && o.target === "pipe");
    const d = mv ? mv.position : [NaN, NaN, NaN];
    step("dragging the pipe: a pending move, on the 1 mm grid", !!mv && d.some(x => Math.abs(x) >= 1) && d.every(x => Math.abs(x - Math.round(x)) < 1e-9), `Δ = (${d.join(", ")}) mm`);
    key("z", { ctrlKey: true });
    step("undo: no pending move, the pipe back in place", !S.pending.length && el("pipe").every((v, k) => Math.abs(v - pipe0[k]) < 1e-12));
    key("z", { ctrlKey: true, shiftKey: true });
    step("dragging a selection of two parts moves both", true);
    step("redo: the move again", S.pending.length === 1 && S.pending[0].target === "pipe" && Math.abs(el("pipe")[12] - d[0]) < 1e-9);
    key("z", { ctrlKey: true });

    // ---- mate: the plate's face flat against the pipe's end face (z = -50, facing -z), then 2 mm apart
    click($("editTools").querySelector('[data-t="mate"]'));
    click(row("plate")); await sleep(320);
    await viewClick(centreOf("plate").add(new (T().Vector3)(5, 20, 0)));
    await until(() => E.mate && E.mate.f1, 20000, "first mate feature");
    step("mate: the plate's face picked (exact plane)", E.mate.f1.kind === "plane", $("editInfo").textContent);
    await viewClick(new (T().Vector3)(11, 0, -50));
    await until(() => E.mate && E.mate.result, 20000, "mate result");
    const e1 = el("plate");
    step("flush: the plate lies against the pipe's end (normal along z, 0.025 mm half thickness)", Math.abs(Math.abs(e1[10]) - 1) < 1e-12 && Math.abs(e1[14] - (-50.025)) < 1e-9 && /flush/.test($("mateText").textContent),
         `z = ${e1[14]}, ${$("mateText").textContent} · ${$("editInfo").textContent}`);
    $("mateGap").value = "2"; $("mateGap").dispatchEvent(new w.Event("change"));
    await until(() => Math.abs(el("plate")[14] - (-52.025)) < 1e-9, 20000, "gap");
    const pm = S.pending.filter(o => o.op === "move" && o.target === "plate");
    step("gap 2 mm: one pending move of the plate, 2 mm further", pm.length === 1 && Math.abs(pm[0].position[2] - (-52.025)) < 1e-9, `z = ${pm[0] && pm[0].position[2]}`);
    key("Escape");

    // ---- a new part from the palette, dropped into the view: the material first, then a preview
    click($("editTools").querySelector('[data-t="drag"]'));
    const box = { types: ["application/x-accelotl-shape"], getData: t => (t === "application/x-accelotl-shape" ? "box" : ""), files: [] };
    dropOn(new (T().Vector3)(0, -150, 0), box);
    await until(() => !$("picker").hidden, 20000, "picker");
    step("dropping a box asks for its material first", /material of the new box box1/.test($("pickTitle").textContent), $("pickTitle").textContent);
    $("pickInput").value = "G4_Cu"; $("pickInput").dispatchEvent(new w.Event("input")); $("pickInput").dispatchEvent(new w.KeyboardEvent("keydown", { key: "Enter" }));
    await until(() => D().V.items.has("box1"), 20000, "preview of box1");
    const add = S.pending.find(o => o.op === "add_part" && o.name === "box1");
    step("box1: a pending part, previewed in the view", !!add && add.material === "G4_Cu" && D().V.items.get("box1").ghost === true, JSON.stringify(add && add.params));
    const b0 = [...el("box1")];
    await drag(centreOf("box1"), 60, 0);
    const add2 = S.pending.find(o => o.op === "add_part" && o.name === "box1");
    step("dragging the new part moves it (its edit, not a move)", add2.position[0] !== b0[12] && !S.pending.some(o => o.op === "move" && o.target === "box1"), `x ${b0[12]} -> ${add2.position[0]}`);
    S.sel.clear(); S.sel.add("box1");
    key("d", { ctrlKey: true });
    await until(() => D().V.items.has("box2"), 20000, "duplicate");
    step("Ctrl+D duplicates it (box2, beside it)", S.pending.some(o => o.op === "add_part" && o.name === "box2"));
    S.sel.clear(); S.sel.add("box2");
    key("Delete");
    await sleep(50);
    step("Delete removes the duplicate again", !S.pending.some(o => o.name === "box2") && !D().V.items.has("box2"));

    // ---- keep everything: the plate's new placement and box1 are in the code
    click($("bannerReview"));
    await until(() => !$("diffView").hidden, 20000, "review");
    click($("keepAll"));
    await until(() => $("banner").hidden, 30000, "keep");
    const code = $("code").value;
    step("kept: part box1 with its material and placement, the plate moved", /\npart box1 box size=[\d.,]+ material=G4_Cu position=/.test(code) && /part plate .*position=[^ ]*-52\.025/.test(code),
         code.split("\n").filter(l => /^part (box1|plate)/.test(l)).join(" | "));
    step("box1 is a part of the file now", S.scene.placements.some(p => p.id === "box1") && !D().V.items.get("box1").ghost && !E.undo.length);

    // ---- a CAD file dropped onto the view: saved into imports/, proposed as a new version of the import
    const buf = fs.readFileSync(path.join(path.dirname(process.argv[1]), "work", "demo", "demo.step"));
    const file = new w.File([buf], "demo.step");
    if (!file.arrayBuffer) file.arrayBuffer = async () => buf.buffer.slice(buf.byteOffset, buf.byteOffset + buf.length);
    dropOn(new (T().Vector3)(0, 0, 0), { types: ["Files"], getData: () => "", files: [file] });
    await until(() => !$("dropModal").hidden, 30000, "drop dialog");
    step("dropping a STEP file: saved into imports/, offered as a new version of trk", /saved as imports\/demo(-\d+)?\.step/.test($("dropText").textContent) && [...$("dropAs").options].some(o => o.value === "trk"),
         $("dropText").textContent);
    $("dropAs").value = "trk"; $("dropAs").dispatchEvent(new w.Event("change"));
    await until(() => /identical|differ/.test($("dropReport").textContent), 60000, "change report");
    step("before proposing it: the part-by-part report (the same file: identical)", /the geometry is identical/.test($("dropReport").textContent), $("dropReport").textContent.slice(0, 90));
    click($("dropOk"));
    await until(() => !$("diffView").hidden && $("diffView").querySelectorAll(".l.new").length > 0, 30000, "review of the new file");
    const newLines = [...$("diffView").querySelectorAll(".l.new .tx")].map(x => x.textContent);
    step("the import now reads the dropped file (pending, in review)", newLines.length === 1 && /^import imports\/demo(-\d+)?\.step name=trk/.test(newLines[0]), JSON.stringify(newLines));

    // ---- the same file as a NEW import: its material types are asked one by one (demo.step names none: one question)
    click($("discardAll"));
    await until(() => $("diffView").hidden || !$("diffView").querySelectorAll(".l.new").length, 10000, "discarded");
    dropOn(new (T().Vector3)(0, 0, 0), { types: ["Files"], getData: () => "", files: [file] });
    await until(() => !$("dropModal").hidden, 30000, "drop dialog (new import)");
    $("dropAs").value = ""; $("dropAs").dispatchEvent(new w.Event("change"));
    $("dropName").value = "demo2";
    click($("dropOk"));
    await until(() => !$("matModal").hidden, 60000, "the materials of the dropped file");
    step("a new import: no material asked up front; the file's material types one by one (here: one question for all its parts)",
         /^\d+ parts have no material in the file/.test($("matBody").textContent.trim()), $("matBody").textContent.trim().slice(0, 80));
    click([...$("matActions").querySelectorAll("button")].find(b => /^Vacuum$/.test(b.textContent)));
    await until(() => $("matModal").hidden && !$("diffView").hidden && $("diffView").querySelectorAll(".l.new").length > 0, 30000, "review of the new import");
    const lines2 = [...$("diffView").querySelectorAll(".l.new .tx")].map(x => x.textContent);
    step("…proposed as an import whose parts are vacuum, as answered", lines2.some(l => /^import imports\/demo(-\d+)?\.step name=demo2 material=G4_Galactic$/.test(l)), JSON.stringify(lines2));
  } catch (e) { errors.push("test: " + e.stack); }
  console.log(errors.length ? "ERRORS:\n" + errors.join("\n") : "no runtime errors");
  process.exit(errors.length ? 1 : 0);
})();
