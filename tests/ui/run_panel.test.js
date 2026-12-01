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
    await until(() => !$("trkBox").hidden, 10000, "tracks");
    step("run: 500 events simulated, metadata shown", $("runInfo").textContent.includes("500 events") && $("runState").textContent === "simulation: done", $("runInfo").textContent.split("\n")[0]);
    step("tracks of the first events are drawn", D.J.tracks.children.length > 0, $("trkCount").textContent);
    // Geant4's default colours by charge (the runner records each particle's charge and name)
    const cats = new Set(D.J.data.map(d => d.cat)), hex = D.J.tracks.children.map(c => c.material.color.getHexString());
    step("tracks coloured by charge, as in Geant4", D.J.data.every(d => d.q !== undefined && d.name) && cats.has("pos") && hex.includes("2060ff"), [...cats].join(",") + " " + [...new Set(hex)].join(","));
    step("tracks in front of the geometry", D.J.tracks.children.every(c => c.material.depthTest === false));
    const nAll = D.J.tracks.children.length, names = [...new Set(D.J.data.map(d => d.name))];
    const prows = () => [...w.document.querySelectorAll("#trkList .it")];
    step("one row per particle, with its colour and count", prows().length === names.length && prows().every(r => r.querySelector("i").style.background), names.join(", "));
    const first = prows()[0].dataset.name, nFirst = D.J.data.filter(d => d.name === first).length, prow = () => prows().find(r => r.dataset.name === first);
    prow().querySelector(".eye").click();
    step("the eye hides a particle", D.J.tracks.children.length === nAll - nFirst && prow().classList.contains("off"), `${first}: ${D.J.tracks.children.length} of ${nAll}`);
    prow().querySelector(".eye").click();
    prow().dispatchEvent(new w.MouseEvent("click", { bubbles: true, ctrlKey: true }));
    step("Ctrl+click: only this particle", D.J.tracks.children.length === nFirst);
    prow().dispatchEvent(new w.MouseEvent("click", { bubbles: true, ctrlKey: true }));
    step("Ctrl+click again: all back", D.J.tracks.children.length === nAll);
    $("trkEvent").value = $("trkEvent").options[1].value; $("trkEvent").dispatchEvent(new w.Event("change"));
    step("one event at a time", D.J.tracks.children.length > 0 && D.J.tracks.children.length < nAll, `event ${$("trkEvent").value}: ${D.J.tracks.children.length}`);
    $("trkEvent").value = "all"; $("trkEvent").dispatchEvent(new w.Event("change"));
    // right-click: the particle's colour, kept in the code (trajectories colors=)
    prow().dispatchEvent(new w.MouseEvent("contextmenu", { bubbles: true, cancelable: true, clientX: 300, clientY: 400 }));
    step("right-click on a particle: the colour popup", !$("colorPop").hidden && $("cpTitle").textContent.includes(first));
    $("cpGrid").querySelector('[data-hex="#ffaa00"]').click();
    await sleep(50);
    const mine = D.J.tracks.children.filter(c => c.material.color.getHexString() === "ffaa00").length;
    step("the particle's tracks take the colour; a pending change", mine === nFirst && $("bannerText").textContent.startsWith("1 change") && prow().querySelector("i").style.background.includes("255, 170, 0"),
         `${mine} of ${nFirst}; ${$("bannerText").textContent}`);
    $("keepAll").click();
    await until(() => $("banner").hidden, 30000, "keep");
    step("kept in the code as trajectories colors=", new RegExp(`trajectories colors="${first.replace(/[+]/g, "\\+")}:#ffaa00"`).test($("code").value),
         ($("code").value.split("\n").find(l => l.startsWith("trajectories")) || "(none)"));
    step("the colour stays after reloading the scene", D.J.tracks.children.filter(c => c.material.color.getHexString() === "ffaa00").length === nFirst);
    $("showTracks").checked = false; $("showTracks").dispatchEvent(new w.Event("change"));
    step("tracks can be hidden", D.J.tracks.visible === false && D.J.trkBtn.getAttribute("aria-pressed") === "false");
    D.J.trkBtn.click();
    step("the tracks button in the show bar toggles them", D.J.tracks.visible === true && $("showTracks").checked);
    // a geometry check after the run keeps the run's trajectories and its metadata (it records itself in check.json)
    const nData = D.J.data.length;
    $("checkBtn").click();
    await until(() => /geometry check: (done|failed)/.test($("runState").textContent), 120000, "check after the run");
    const st2 = await (await w.fetch("/api/job?tracks=1", { headers: { "X-Accelotl-Token": w.ACCELOTL_TOKEN } })).json().catch(() => ({}));
    step("a geometry check keeps the run's tracks", D.J.data.length === nData && nData > 0 && (st2.tracks || []).length > 0, `${D.J.data.length} trajectories, ${(st2.tracks || []).length} on disk`);
    // ---- replay one event of the run: the same event again (same seed), with all its trajectories
    step("the run can replay its events", !$("replayRow").hidden && !$("replayBtn").disabled);
    $("trkEvent").value = $("trkEvent").options[2].value; $("trkEvent").dispatchEvent(new w.Event("change"));
    const evId = +$("replayEvent").value, sig = d => `${d.track} ${d.pdg} ${Array.from(d.geometry.attributes.position.array.slice(0, 30)).join(",")}`;
    const before = D.J.data.filter(d => d.input === evId).map(sig).sort();
    step("picking an event fills in its EventID", $("replayEvent").value !== "" && before.length > 0, `EventID ${evId}: ${before.length} trajectories in the run`);
    $("replayBtn").click();
    await until(() => /replay of EventID \d+: (done|failed)/.test($("runState").textContent), 120000, "replay");
    await until(() => !$("backToRun").hidden, 10000, "replay tracks");
    const after = D.J.data.map(sig).sort();
    step("replay: exactly the same event", $("runState").textContent === `replay of EventID ${evId}: done` && D.J.data.every(d => d.input === evId) && JSON.stringify(after) === JSON.stringify(before),
         `${after.length} trajectories · ${$("runInfo").textContent.split("\n")[0]}`);
    $("backToRun").click();
    await until(() => $("backToRun").hidden, 10000, "back to the run");
    step("back to the run: its trajectories again", D.J.data.length === nData && !$("replayRow").hidden, `${D.J.data.length} trajectories`);
    // ---- fields: list, outlines, probe, profile
    const rowsF = w.document.querySelectorAll("#fieldList .it");
    step("fields listed and outlined", !$("fieldsBox").hidden && rowsF.length === 2 && D.F.group.children.length === 4, [...rowsF].map(r => r.textContent).join(" | "));
    w.document.querySelector('#measureModes button[data-m="field"]').click();
    step("field mode shows the probe bar", !$("probebar").hidden);
    $("probeAt").value = "20,0,100"; $("probeGo").click();
    await until(() => D.MZ.list.length === 1, 20000, "probe");
    const fm = D.MZ.list[0];
    // at (20, 0, 100): the solenoid (1.5 T, |z| <= 150) + the map at local (20, 0, 0): 0.1 + 0.02 = 0.12 T
    step("probe returns the exact field", /\|B\| 1\.62000/.test(fm.summary), fm.summary + " | " + fm.detail.split("\n")[0]);
    // a distance between the blocks, then the field along it
    w.document.querySelector('#measureModes button[data-m="distance"]').click();
    const screenOf = id => {
      const { V } = D, it = V.items.get(id); V.scene3.updateMatrixWorld(); V.camera.updateMatrixWorld();
      const c = new w.THREE.Box3().setFromObject(it.mesh).getCenter(new w.THREE.Vector3()).project(V.camera);
      return { clientX: (c.x + 1) / 2 * 1200, clientY: (1 - c.y) / 2 * 800 };
    };
    for (const id of ["blockA", "blockB"]) {
      const p = screenOf(id), o = { bubbles: true, clientX: p.clientX, clientY: p.clientY, button: 0 };
      const n = D.MZ.pts.length;
      $("c").dispatchEvent(new w.MouseEvent("pointerdown", o)); $("c").dispatchEvent(new w.MouseEvent("click", o));
      await until(() => D.MZ.pts.length === n + 1 || D.MZ.list.length === 2, 20000, "distance point");
    }
    step("a distance between the blocks", D.MZ.list.length === 2 && D.MZ.list[1].line, D.MZ.list[1] && D.MZ.list[1].summary);
    w.document.querySelector("#measureList [data-prof]").click();
    await until(() => D.MZ.list[1].chart, 20000, "profile");
    step("field profile along the line: chart and CSV", /<svg class="chart"/.test(D.MZ.list[1].chart) && D.MZ.list[1].csv.split("\n").length === 202,
      D.MZ.list[1].csv.split("\n").slice(0, 2).join(" / "));
  } catch (e) { errors.push("test: " + e.stack); }
  console.log(errors.length ? "ERRORS:\n" + errors.join("\n") : "no runtime errors");
  process.exit(errors.length ? 1 : 0);
})();
