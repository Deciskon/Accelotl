// Run with tests/ui/run.sh (starts a server on a throwaway copy; the review flow WRITES that file).
// Headless test of selection, isolation, list tools and the measure tool (WebGL stubbed; picking is real three.js math).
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
  const row = id => [...w.document.querySelectorAll("#list .it")].find(r => r.title === id);
  const click = (el, o = {}) => el.dispatchEvent(new w.MouseEvent("click", Object.assign({ bubbles: true }, o)));
  // a screen point on a part: project the centre of its bounding box
  const screenOf = (id, opts = {}) => {
    const { V } = D(), it = V.items.get(id); V.scene3.updateMatrixWorld(); V.camera.updateMatrixWorld();
    let c = new w.THREE.Box3().setFromObject(it.mesh).getCenter(new w.THREE.Vector3());
    if (opts.surface) {   // the centroid of a triangle: a point on the part itself (a ring's box centre is in its hole)
      const pos = it.mesh.geometry.attributes.position, v = k => new w.THREE.Vector3().fromBufferAttribute(pos, k).applyMatrix4(it.mesh.matrixWorld);
      c = v(0).add(v(1)).add(v(2)).multiplyScalar(1 / 3);
    }
    c = c.project(V.camera);
    return { clientX: (c.x + 1) / 2 * 1200, clientY: (1 - c.y) / 2 * 800 };
  };
  const viewClick = async (id, mods = {}, offset = [0, 0], opts = {}) => {
    const p = screenOf(id, opts), o = Object.assign({ bubbles: true, clientX: p.clientX + offset[0], clientY: p.clientY + offset[1], button: 0 }, mods);
    $("c").dispatchEvent(new w.MouseEvent("pointerdown", o)); $("c").dispatchEvent(new w.MouseEvent("click", o));
  };
  try {
    await until(() => $("loading").hidden, 120000, "load");
    const S = D().S;
    const order = [...w.document.querySelectorAll("#list .it")].map(r => r.title);
    // ---- explorer selection in the list
    click(row(order[2])); await sleep(320);
    click(row(order[5]), { ctrlKey: true });
    step("click + Ctrl+click selects two", S.sel.size === 2 && S.sel.has(order[2]) && S.sel.has(order[5]), [...S.sel].join(", ").slice(0, 120));
    click(row(order[9]), { shiftKey: true });
    step("Shift+click selects the range from the anchor", S.sel.size === 5 && order.slice(5, 10).every(id => S.sel.has(id)), `${S.sel.size} selected: rows 5..9`);
    click(row(order[7]), { ctrlKey: true });
    step("Ctrl+click toggles one off", S.sel.size === 4 && !S.sel.has(order[7]));
    step("the panel no longer shows the properties", $("selBox").hidden && $("ctx").hidden);
    row(order[5]).dispatchEvent(new w.MouseEvent("contextmenu", { bubbles: true, cancelable: true, clientX: 400, clientY: 300 }));
    step("right-click on a selected row: the menu shows the multi-selection", !$("ctx").hidden && !$("selBox").hidden && $("selName").textContent === "4 parts" && !$("selMulti").hidden && S.sel.size === 4,
         $("selMaterial").textContent);
    w.document.dispatchEvent(new w.KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
    step("Esc closes the menu", $("ctx").hidden && S.sel.size === 4);
    // ---- select all, hide/show selected
    $("selAll").checked = true; $("selAll").dispatchEvent(new w.Event("change"));
    step("select-all box selects every part", S.sel.size === order.length && $("selCount").textContent === `${order.length} selected`);
    $("hideSel").click();
    step("hide selected", S.hidden.size === order.length && [...D().V.items.values()].every(it => !it.mesh.visible));
    $("showSel").click();
    step("show selected", S.hidden.size === 0 && D().V.items.get("plate").mesh.visible);
    $("selAll").checked = false; $("selAll").dispatchEvent(new w.Event("change"));
    step("unchecking the box clears the selection", S.sel.size === 0 && $("selBox").hidden);
    // ---- Ctrl+click in the view isolates, again restores
    await viewClick("plate", { ctrlKey: true }); await sleep(50);
    const visibleCount = () => [...D().V.items.values()].filter(it => it.mesh.visible).length;
    const isoId = S.isolated && [...S.isolated][0];
    step("Ctrl+click on a part isolates the part under the cursor", S.isolated && S.isolated.size === 1 && visibleCount() === 1 && D().V.items.get(isoId).mesh.visible && !$("isoChip").hidden, $("isoText").textContent);
    await sleep(800);   // the camera flies to it
    await viewClick(isoId, { ctrlKey: true }, [0, 0], { surface: true }); await sleep(50);
    step("Ctrl+click on it again shows everything", !S.isolated && visibleCount() === order.length && $("isoChip").hidden);
    await viewClick(isoId, { ctrlKey: true }, [0, 0], { surface: true }); await sleep(50);
    const isolatedAgain = S.isolated && S.isolated.size === 1;
    const ev = { bubbles: true, clientX: 3, clientY: 3, button: 0, ctrlKey: true };   // a corner: empty space
    $("c").dispatchEvent(new w.MouseEvent("pointerdown", ev)); $("c").dispatchEvent(new w.MouseEvent("click", ev)); await sleep(50);
    step("Ctrl+click on empty space also shows everything", isolatedAgain && !S.isolated && visibleCount() === order.length);
    // ---- Shift+click in the view adds to the selection
    click(row("plate")); await sleep(320);
    click(row("pipe"), { ctrlKey: true });
    $("isoSel").click(); await sleep(800);
    step("isolate selected (plate + pipe)", S.isolated.size === 2 && visibleCount() === 2);
    click(row("plate")); await sleep(320);
    await viewClick("pipe", { shiftKey: true }, [0, -18]); await sleep(30);
    step("Shift+click in the view adds a part", S.sel.size === 2 && S.sel.has("pipe"), [...S.sel].join(","));
    // ---- Ctrl+Shift+click: material for the whole selection
    await viewClick("plate", { ctrlKey: true, shiftKey: true }); await until(() => !$("picker").hidden, 5000, "picker");
    step("Ctrl+Shift+click opens the picker for the selection", $("pickTitle").textContent.includes("2 selected parts"), $("pickTitle").textContent);
    $("pickInput").value = "G4_Cu"; $("pickInput").dispatchEvent(new w.Event("input")); $("pickInput").dispatchEvent(new w.KeyboardEvent("keydown", { key: "Enter" }));
    step("one material for both parts (2 pending)", S.pending.length === 2 && S.pending.every(o => o.value === "G4_Cu"), $("bannerText").textContent);
    $("discardAll").click(); await sleep(100);
    // ---- measure: distance between the plate and the pipe (exact)
    const MZ = D().MZ;
    w.document.querySelector('#measureModes button[data-m="distance"]').click();
    step("measure mode on", MZ.mode === "distance" && !$("mhint").hidden);
    await viewClick("plate"); await until(() => MZ.pts.length === 1, 10000, "first point");
    await viewClick("pipe", {}, [0, -18]); await until(() => MZ.list.length === 1, 10000, "distance");
    const d1 = MZ.list[0];
    step("distance measured on the exact geometry", /distance \d+\.\d{4} mm/.test(d1.summary) && d1.detail.includes("(exact"), d1.summary + " | " + d1.detail.split("\n").slice(1).join(" | ").slice(0, 200));
    // Shift: snap to the pipe axis
    await viewClick("pipe", { shiftKey: true }, [0, -18]); await until(() => MZ.pts.length === 1, 10000, "axis point");
    await viewClick("pipe", { shiftKey: true }, [0, 18]); await until(() => MZ.list.length === 2, 10000, "axis distance");
    step("Shift snaps to the cylinder axis", MZ.list[1].detail.includes("on the cylinder axis, r 12.0000") || MZ.list[1].detail.includes("on the cylinder axis, r 10.0000"), MZ.list[1].summary + " | " + MZ.list[1].detail.split("\n")[1]);
    // face angle: plate normal vs pipe axis = 37.5 deg
    w.document.querySelector('#measureModes button[data-m="faces"]').click();
    await viewClick("plate"); await until(() => MZ.pts.length === 1, 10000, "face 1");
    await viewClick("pipe", {}, [0, -18]); await until(() => MZ.list.length === 3, 10000, "face angle");
    step("face angle: plate normal vs pipe axis = 37.5°", /37\.500\d°/.test(MZ.list[2].summary), MZ.list[2].summary);
    // angle with three points
    w.document.querySelector('#measureModes button[data-m="angle"]').click();
    for (const [id, off] of [["plate", [0, 0]], ["pipe", [0, -18]], ["plate", [8, 30]]]) { const n = MZ.pts.length; await viewClick(id, {}, off); await until(() => MZ.pts.length === n + 1 || MZ.list.length === 4, 10000, "angle point"); }
    step("three-point angle", /angle \d+\.\d{4}°/.test(MZ.list[3].summary), MZ.list[3].summary);
    // dimensions with volume and mass
    w.document.querySelector('#measureModes button[data-m="size"]').click();
    await viewClick("plate"); await until(() => MZ.list.length === 5, 10000, "dimensions");
    const dm = MZ.list[4].detail;
    step("dimensions: own frame, exact global box, volume, mass", dm.includes("own frame: 60.0000 × 150.0000 × 0.0500 mm") && dm.includes("(exact B-rep)") && dm.includes("volume 450.0000 mm³") && dm.includes("mass 0.4644 g"), dm.replace(/\n/g, " | "));
    step("measurement list in the panel", !$("measureBox").hidden && $("measureList").querySelectorAll(".m").length === 5);
    w.dispatchEvent(new w.KeyboardEvent("keydown", { key: "Escape" }));
    step("Esc leaves measure mode", MZ.mode === null);
    $("measureClear").click();
    step("clear removes the measurements", MZ.list.length === 0 && MZ.group.children.length === 0);
    // keyboard: Ctrl+A, I, H
    w.dispatchEvent(new w.KeyboardEvent("keydown", { key: "a", ctrlKey: true }));
    step("Ctrl+A selects all", S.sel.size === order.length);
  } catch (e) { errors.push("test: " + e.stack); }
  console.log(errors.length ? "ERRORS:\n" + errors.join("\n") : "no runtime errors");
  process.exit(errors.length ? 1 : 0);
})();
