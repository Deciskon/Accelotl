// Run with tests/ui/run.sh. The Geant4 panel end to end: real server, real accrun (must be built).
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
  w.ACCELOTL_TOKEN = (html.match(/ACCELOTL_TOKEN = "([0-9a-f]+)"/) || [])[1];
  const run = f => w.eval(fs.readFileSync(path.join(UI, f), "utf8"));
  run("vendor/three.min.js");
  w.THREE.WebGLRenderer = class { constructor(o) { this.domElement = o.canvas; } setPixelRatio() {} setSize() {} setTransparentSort() {} clearStencil() {}
    render(scene, camera) { scene.updateMatrixWorld(); camera.updateMatrixWorld(); } };
  run("vendor/OrbitControls.js"); run("vendor/TransformControls.js"); run("viewer.js"); run("app.js");
  const $ = id => w.document.getElementById(id);
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  const until = async (f, ms, what) => { const t = Date.now(); while (!f()) { if (Date.now() - t > ms) throw new Error("timeout: " + what + " | state=" + $("runState").textContent + " | info=" + $("runInfo").textContent); await sleep(100); } };
  const step = (name, ok, extra = "") => { console.log(`${ok ? "PASS" : "FAIL"}  ${name}${extra ? "  — " + extra : ""}`); if (!ok) errors.push("FAIL " + name); };
  try {
    await until(() => $("loading").hidden, 60000, "load");
    step("Geant4 panel ready", !$("runBtn").disabled && $("buildBtn").hidden, `events ${$("runEvents").value}, threads ${$("runThreads").value}`);
    $("checkBtn").click();
    await until(() => /geometry check: (done|failed)/.test($("runState").textContent), 120000, "check");
    const D = w.ACCELOTL_DEBUG, ov = D.J.overlaps;
    const deep = ov ? ov.overlaps.filter(o => o.above_tolerance) : [];
    step("check geometry finds the planted 1 mm overlap", deep.length === 1 && Math.abs(deep[0].depth_mm - 1.0) < 0.02 && new Set([deep[0].a, deep[0].b]).has("blockA"),
      `${$("ovTitle").textContent} | ${deep.map(o => o.depth_mm.toFixed(4) + " " + o.a + "/" + o.b).join(", ")}`);
    w.document.querySelector("#ovList [data-i]").dispatchEvent(new w.MouseEvent("click", { bubbles: true }));
    step("clicking an overlap selects and isolates the pair", D.S.sel.size === 2 && D.S.isolated && D.S.isolated.size === 2 && D.J.markGroup.children.length === 2);
    $("isoExit").click();
    $("runEvents").value = "500"; $("runThreads").value = "2";
    $("runBtn").click();
    await until(() => /simulation: (done|failed)/.test($("runState").textContent), 120000, "run");
    await until(() => !$("trkRow").hidden, 10000, "tracks");
    step("run: 500 events simulated, metadata shown", $("runInfo").textContent.includes("500 events") && $("runState").textContent === "simulation: done", $("runInfo").textContent.split("\n")[0]);
    step("tracks of the first events are drawn", D.J.tracks.children.length > 0, $("trkCount").textContent);
    $("showTracks").checked = false; $("showTracks").dispatchEvent(new w.Event("change"));
    step("tracks can be hidden", D.J.tracks.visible === false);
  } catch (e) { errors.push("test: " + e.stack); }
  console.log(errors.length ? "ERRORS:\n" + errors.join("\n") : "no runtime errors");
  process.exit(errors.length ? 1 : 0);
})();
