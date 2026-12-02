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
    // colour by material (display only): the (red) aluminium pipe turns aluminium-grey, and back
    { const D = w.ACCELOTL_DEBUG, it = () => D.V.items.get("pipe"), own = it().mesh.material.color.getHexString();
      $("byMaterial").click();
      const c = it().mesh.material.color, al = Math.abs(c.r - 0.78) < 0.01 && Math.abs(c.g - 0.80) < 0.01 && Math.abs(c.b - 0.84) < 0.01;
      $("byMaterial").click();
      step("colour by material toggles", al && it().mesh.material.color.getHexString() === own, `${own} -> ${c.getHexString()} -> ${it().mesh.material.color.getHexString()}`); }
    // select the plate from the list (single click is delayed by the double-click window)
    const plateRow = [...rows].find(r => r.title === "plate");
    plateRow.dispatchEvent(new w.MouseEvent("click", { bubbles: true }));
    await sleep(400);
    const Dd = w.ACCELOTL_DEBUG;
    step("select from the list (the panel shows no properties)", Dd.S.sel.has("plate") && Dd.S.sel.size === 1 && $("selBox").hidden);
    // its properties come with its right-click menu
    plateRow.dispatchEvent(new w.MouseEvent("contextmenu", { bubbles: true, cancelable: true, clientX: 420, clientY: 260 }));
    step("right-click: the part's menu with its properties", !$("ctx").hidden && !$("selBox").hidden && $("selName").textContent === "plate" && $("selHex").value.startsWith("#"),
         `material ${$("selMaterial").textContent} · colour ${$("selHex").value}`);
    // Ctrl+Shift+Click on the list row opens the material picker
    plateRow.dispatchEvent(new w.MouseEvent("click", { bubbles: true, ctrlKey: true, shiftKey: true, clientX: 300, clientY: 300 }));
    await until(() => !$("picker").hidden);
    $("pickInput").value = "STAINLESS"; $("pickInput").dispatchEvent(new w.Event("input"));
    step("material picker filters", $("pickList").textContent.includes("G4_STAINLESS-STEEL"), $("pickList").querySelectorAll("li").length + " matches");
    $("pickInput").dispatchEvent(new w.KeyboardEvent("keydown", { key: "Enter" }));
    await sleep(50);
    step("material change is pending, banner shown", !$("banner").hidden && $("bannerText").textContent.startsWith("1 change"), $("bannerText").textContent);
    // move via the position field (Enter)
    // colour by hex code: shown at once, a pending change of the code
    $("selHex").value = "#ff8800"; $("selHex").dispatchEvent(new w.KeyboardEvent("keydown", { key: "Enter" }));
    await sleep(50);
    step("colour by hex: shown and pending", Dd.V.items.get("plate").mesh.material.color.getHexString() === "ff8800" && $("bannerText").textContent.startsWith("2 changes"), $("bannerText").textContent);
    // and from the palette (Qt's basic colours), which replaces it
    $("selColorBtn").click();
    step("the colour popup: 48 basic colours, spectrum, hex", !$("colorPop").hidden && $("cpGrid").children.length === 48 && $("cpNative").type === "color");
    $("cpGrid").querySelector('[data-hex="#00aaff"]').click();
    await sleep(50);
    step("palette colour replaces the hex one", Dd.V.items.get("plate").mesh.material.color.getHexString() === "00aaff" && $("colorPop").hidden && $("bannerText").textContent.startsWith("2 changes"));
    $("selPos").value = "0,5,250"; $("selPos").dispatchEvent(new w.KeyboardEvent("keydown", { key: "Enter" }));
    await sleep(50);
    step("third pending change", $("bannerText").textContent.startsWith("3 changes"));
    // review: code tab, after view, highlighted lines
    $("bannerReview").click();
    await until(() => !$("diffView").hidden && $("diffView").querySelectorAll(".l.new").length > 0);
    const newLines = [...$("diffView").querySelectorAll(".l.new .tx")].map(e => e.textContent);
    step("After view highlights the changed lines", newLines.length === 1, JSON.stringify(newLines));
    w.document.querySelector('#codeViews button[data-v="before"]').click();
    await until(() => $("diffView").querySelectorAll(".l.old").length > 0);
    step("Before view marks the old lines", true, JSON.stringify([...$("diffView").querySelectorAll(".l.old .tx")].map(e => e.textContent)));
    step("editor is read-only while changes are pending", $("code").readOnly === true && !$("reviewPrompt").hidden);
    // one by one: keep the material and the colour, drop the position
    $("reviewOne").click();
    await until(() => !$("reviewModal").hidden);
    step("review modal step 1", $("rvTitle").textContent === "change 1 of 3", $("rvLabel").textContent);
    $("rvKeep").click(); await sleep(20);
    step("review modal step 2", $("rvTitle").textContent === "change 2 of 3", $("rvLabel").textContent);
    $("rvKeep").click(); await sleep(20);
    $("rvDrop").click();
    await until(() => $("banner").hidden, 30000);
    const text = $("code").value;
    step("only the kept changes were written, the colour in the code", /part plate .*material=G4_STAINLESS-STEEL/.test(text) && /part plate .*color="#00aaff"/.test(text) && /position=0,0,\$L\*2\.5/.test(text),
         text.split("\n").find(l => l.startsWith("part plate")));
    await sleep(300);
    step("the kept colour shows after reloading the scene", Dd.V.items.get("plate").mesh.material.color.getHexString() === "00aaff");
    // code edit -> live compile -> diagnostics
    $("code").value = text.replace("part plate box", "part plate boxx"); $("code").dispatchEvent(new w.Event("input"));
    await until(() => $("diags").textContent.includes("unknown shape"), 20000);
    step("typing compiles live and shows diagnostics", true, $("diags").textContent.slice(0, 90));
    step("Save button appears for unsaved edits", !$("saveBtn").hidden);
    $("code").value = text; $("code").dispatchEvent(new w.Event("input"));
    await until(() => !$("diags").textContent.includes("unknown shape"), 20000);
    step("reverting the edit clears the error and the dirty state", $("saveBtn").hidden);
    // the Projects tab shows the CAD files
    w.document.querySelector('.tabs button[data-tab="projects"]').click();
    await sleep(50);
    step("Projects tab: the CAD files table", $("impTable").querySelectorAll("tr").length === 2, $("impTable").querySelectorAll("tr")[1].textContent.replace(/\s+/g, " ").slice(0, 160));
    // step limit from the part's menu: a pending stepmax= edit, kept in the code, shown in the part's info
    w.document.querySelector('.tabs button[data-tab="sim"]').click();
    await sleep(50);
    const plateRow2 = [...w.document.querySelectorAll("#list .it")].find(r => r.title === "plate");
    plateRow2.dispatchEvent(new w.MouseEvent("contextmenu", { bubbles: true, cancelable: true, clientX: 420, clientY: 260 }));
    step("the menu shows the step limit (none set)", !$("ctx").hidden && $("selStep").value === "" && /none/.test($("selStep").placeholder), $("selStep").placeholder);
    $("selStep").value = "-1"; $("selStep").dispatchEvent(new w.KeyboardEvent("keydown", { key: "Enter" }));
    await sleep(50);
    step("a step limit <= 0 is refused", $("banner").hidden && /step limit/.test($("toast").textContent), $("toast").textContent);
    $("selStep").value = "0.05"; $("selStep").dispatchEvent(new w.KeyboardEvent("keydown", { key: "Enter" }));
    await sleep(50);
    step("step limit: a pending change", !$("banner").hidden && $("bannerText").textContent.startsWith("1 change") && $("selStep").classList.contains("pending"), $("bannerText").textContent);
    $("bannerReview").click();
    await until(() => !$("diffView").hidden);
    $("keepAll").click();
    await until(() => $("banner").hidden, 30000);
    await sleep(300);
    const pl = Dd.S.scene.placements.find(p => p.id === "plate");
    // the read-only Onshape link: buttons on an import with an Onshape cad= link; without keys it says so
    w.document.querySelector('.tabs button[data-tab="projects"]').click();
    await sleep(50);
    const osBtn = $("impTable").querySelector('button[data-act="os-status"]');
    step("Onshape buttons on an import with an Onshape link", !!osBtn && !!$("impTable").querySelector('button[data-act="os-materials"]') && !!$("impTable").querySelector('button[data-act="os-volumes"]'));
    osBtn.click();
    await until(() => !$("onshapeBox").hidden && !/asking Onshape/.test($("onshapeText").textContent), 20000, "onshape");
    step("without API keys: the Onshape card says how to set them", /no Onshape API keys/.test($("onshapeText").textContent), $("onshapeText").textContent.slice(0, 80));
    step("kept as stepmax= on the part; its info shows the limit", /part plate .*stepmax=0\.05/.test($("code").value) && pl.stepmax === 0.05 && pl.info.includes("step limit 0.05 mm (its own)"),
         $("code").value.split("\n").find(l => l.startsWith("part plate")));
  } catch (e) { errors.push("test: " + e.stack); }
  console.log(errors.length ? "ERRORS:\n" + errors.join("\n") : "no runtime errors");
  process.exit(errors.length ? 1 : 0);
})();
