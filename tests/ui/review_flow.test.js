// Run with tests/ui/run.sh (starts a server on a throwaway copy; the review flow WRITES that file).
// Headless smoke test of the Accelotl GUI: real app.js/viewer.js/three.js in jsdom, WebGL stubbed,
// API calls go to a running server (a throwaway .acc file!).
const { JSDOM, VirtualConsole } = require("jsdom");
const fs = require("fs"), path = require("path");
const BASE = process.argv[2], UI = process.argv[3];
const errors = [], logs = [];
(async () => {
  const html = await (await fetch(BASE + "/")).text();
  const vc = new VirtualConsole();
  vc.on("error", e => errors.push("console.error: " + (e && e.stack || e)));
  vc.on("jsdomError", e => errors.push("jsdomError: " + (e && e.stack || e)));
  vc.on("log", m => logs.push(String(m)));
  const dom = new JSDOM(html.replace(/<script src="[^"]+"><\/script>/g, ""), { url: BASE + "/", runScripts: "outside-only", pretendToBeVisual: true, virtualConsole: vc });
  const w = dom.window;
  // stubs: fetch (to the real server), layout sizes, canvas 2D, ResizeObserver, matchMedia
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
  // WebGL is not available here: a renderer that does nothing (everything else is real three.js)
  w.THREE.WebGLRenderer = class { constructor(o) { this.domElement = o.canvas; } setPixelRatio() {} setSize() {} render() {} setTransparentSort() {} clearStencil() {} };
  run("vendor/OrbitControls.js"); run("vendor/TransformControls.js"); run("viewer.js"); run("app.js");
  const $ = id => w.document.getElementById(id);
  const sleep = ms => new Promise(r => setTimeout(r, ms));
  const until = async (f, ms = 60000) => { const t = Date.now(); while (!f()) { if (Date.now() - t > ms) throw new Error("timeout waiting; toast=" + $("toast").textContent + " hidden=" + $("toast").hidden + " diffHidden=" + $("diffView").hidden + " editorHidden=" + $("editor").hidden + " tabCode=" + !$("tab-code").hidden + " views=" + [...w.document.querySelectorAll("#codeViews button")].map(b => b.dataset.v + ":" + b.getAttribute("aria-pressed") + ":" + b.disabled).join(",")); await sleep(50); } };
  const step = (name, ok, extra = "") => console.log(`${ok ? "PASS" : "FAIL"}  ${name}${extra ? "  — " + extra : ""}`);
  try {
    await until(() => $("loading").hidden, 120000);
    const rows = w.document.querySelectorAll("#list .it");
    step("scene loaded and built", rows.length > 0, `${rows.length} list rows; status: ${$("status").textContent}`);
    // select the plate from the list (single click is delayed by the double-click window)
    const plateRow = [...rows].find(r => r.title === "plate");
    plateRow.dispatchEvent(new w.MouseEvent("click", { bubbles: true }));
    await sleep(400);
    step("select from the list", !$("selBox").hidden && $("selName").textContent === "plate", `material button: ${$("selMaterial").textContent}`);
    // Ctrl+Shift+Click on the list row opens the material picker
    plateRow.dispatchEvent(new w.MouseEvent("click", { bubbles: true, ctrlKey: true, shiftKey: true, clientX: 300, clientY: 300 }));
    await until(() => !$("picker").hidden);
    $("pickInput").value = "STAINLESS"; $("pickInput").dispatchEvent(new w.Event("input"));
    step("material picker filters", $("pickList").textContent.includes("G4_STAINLESS-STEEL"), $("pickList").querySelectorAll("li").length + " matches");
    $("pickInput").dispatchEvent(new w.KeyboardEvent("keydown", { key: "Enter" }));
    await sleep(50);
    step("material change is pending, banner shown", !$("banner").hidden && $("bannerText").textContent.startsWith("1 change"), $("bannerText").textContent);
    // move via the position field (Enter)
    $("selPos").value = "0,5,250"; $("selPos").dispatchEvent(new w.KeyboardEvent("keydown", { key: "Enter" }));
    await sleep(50);
    step("second pending change", $("bannerText").textContent.startsWith("2 changes"));
    // review: code tab, after view, highlighted lines
    $("bannerReview").click();
    await until(() => !$("diffView").hidden && $("diffView").querySelectorAll(".l.new").length > 0);
    const newLines = [...$("diffView").querySelectorAll(".l.new .tx")].map(e => e.textContent);
    step("After view highlights the changed lines", newLines.length === 1, JSON.stringify(newLines));
    w.document.querySelector('#codeViews button[data-v="before"]').click();
    await until(() => $("diffView").querySelectorAll(".l.old").length > 0);
    step("Before view marks the old lines", true, JSON.stringify([...$("diffView").querySelectorAll(".l.old .tx")].map(e => e.textContent)));
    step("editor is read-only while changes are pending", $("code").readOnly === true && !$("reviewPrompt").hidden);
    // one by one: keep the first (material), drop the second (position)
    $("reviewOne").click();
    await until(() => !$("reviewModal").hidden);
    step("review modal step 1", $("rvTitle").textContent === "change 1 of 2", $("rvLabel").textContent);
    $("rvKeep").click(); await sleep(20);
    step("review modal step 2", $("rvTitle").textContent === "change 2 of 2", $("rvLabel").textContent);
    $("rvDrop").click();
    await until(() => $("banner").hidden, 30000);
    const text = $("code").value;
    step("only the kept change was written", /part plate .*material=G4_STAINLESS-STEEL/.test(text) && /position=0,0,\$L\*2\.5/.test(text), text.split("\n").find(l => l.startsWith("part plate")));
    // code edit -> live compile -> diagnostics
    $("code").value = text.replace("part plate box", "part plate boxx"); $("code").dispatchEvent(new w.Event("input"));
    await until(() => $("diags").textContent.includes("unknown shape"), 20000);
    step("typing compiles live and shows diagnostics", true, $("diags").textContent.slice(0, 90));
    step("Save button appears for unsaved edits", !$("saveBtn").hidden);
    $("code").value = text; $("code").dispatchEvent(new w.Event("input"));
    await until(() => !$("diags").textContent.includes("unknown shape"), 20000);
    step("reverting the edit clears the error and the dirty state", $("saveBtn").hidden);
    // CAD tab renders
    w.document.querySelector('.tabs button[data-tab="cad"]').click();
    await sleep(50);
    step("CAD tab table", $("impTable").querySelectorAll("tr").length === 2, $("impTable").querySelectorAll("tr")[1].textContent.replace(/\s+/g, " ").slice(0, 160));
  } catch (e) { errors.push("test: " + e.stack); }
  console.log(errors.length ? "ERRORS:\n" + errors.join("\n") : "no runtime errors");
  process.exit(errors.length ? 1 : 0);
})();
