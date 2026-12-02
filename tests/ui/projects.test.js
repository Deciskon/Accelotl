// Run with tests/ui/run.sh (LAST: it switches the server to other projects). The Projects tab: the list (the open
// project marked Active), an added folder, details, pin / archive / trash / restore, duplicate, rename, search,
// switching projects with unsaved changes (Cancel / Save and Exit / Don't Save and Exit), a STEP file imported as a
// new project (with its measured accuracy), the GDML export and a new project.
const { JSDOM, VirtualConsole } = require("jsdom");
const fs = require("fs"), path = require("path");
const BASE = process.argv[2], UI = process.argv[3];
const WORK = path.join(path.dirname(process.argv[1]), "work");
const errors = [];

async function page() {
  const html = await (await fetch(BASE + "/")).text();
  const vc = new VirtualConsole();
  vc.on("error", e => errors.push("console.error: " + (e && e.stack || e)));
  vc.on("jsdomError", e => { if (!/Not implemented: navigation/.test(String(e && e.message || e))) errors.push("jsdomError: " + (e && e.stack || e)); });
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
  await until(() => $("loading").hidden, 120000, "load", $);
  return { w, $ };
}
const sleep = ms => new Promise(r => setTimeout(r, ms));
async function until(f, ms = 60000, what = "", $) {
  const t = Date.now();
  while (!f()) { if (Date.now() - t > ms) throw new Error("timeout: " + what + ($ ? " toast=" + $("toast").textContent : "")); await sleep(40); }
}
const step = (name, ok, extra = "") => { console.log(`${ok ? "PASS" : "FAIL"}  ${name}${extra ? "  — " + extra : ""}`); if (!ok) errors.push("FAIL " + name); };
const active = async () => (await (await fetch(BASE + "/api/projects")).json()).projects.find(p => p.active).path;

(async () => {
  try {
    let { w, $ } = await page();
    const click = el => el.dispatchEvent(new w.MouseEvent("click", { bubbles: true }));
    const rows = () => [...$("pjTable").querySelectorAll("tr.prow")];
    const rowOf = name => rows().find(r => r.querySelector(".pname").textContent === name);
    const names = () => rows().map(r => r.querySelector(".pname").textContent).sort().join(",");
    const menu = async (name, act) => {
      click(rowOf(name).querySelector('[data-act="menu"]'));
      await until(() => $("pjMenu"), 5000, "menu", $);
      click($("pjMenu").querySelector(`[data-act="${act}"]`));
    };
    const filter = f => click($("pjFilters").querySelector(`[data-f="${f}"]`));

    const tabs = [...w.document.querySelectorAll(".tabs button")].map(b => b.textContent.trim());
    step("tabs: Projects | GUI | Code", tabs.join("|") === "Projects|GUI|Code", tabs.join("|"));
    click(w.document.querySelector('.tabs button[data-tab="projects"]'));
    await until(() => rows().length >= 1, 20000, "list", $);
    const t = rowOf("t");
    step("the open project is listed, marked Active", !!t && t.querySelector(".active-tag").textContent === "Active");
    step("no Open in CAD button; the version lock is called Lock version",
         !/Open in CAD/.test($("tab-projects").textContent) && !!$("impTable").querySelector('button[data-act="pin"]') && $("impTable").querySelector('button[data-act="pin"]').textContent === "Lock version");

    // ---- a folder (its .acc files, subfolders included)
    click($("pjAddFolder"));
    await until(() => !$("browseModal").hidden && $("browsePath").value, 10000, "chooser", $);
    $("browsePath").value = path.join(WORK, "projects"); click($("browseGo"));
    await until(() => /alpha/.test($("browseList").textContent), 10000, "browse", $);
    step("the folder chooser lists the subfolders", /alpha/.test($("browseList").textContent) && /beta/.test($("browseList").textContent));
    click($("browseOk"));
    await until(() => rowOf("alpha") && rowOf("beta"), 10000, "folder projects", $);
    step("an added folder lists its projects", names() === "alpha,beta,t", names());
    step("…and shows up in the sidebar with its count", /projects/.test($("pjFolders").textContent) && $("pjFolders").querySelector(".n").textContent === "2");
    step("the list row shows the file's first comment", /Alpha: two boxes/.test(rowOf("alpha").textContent));

    // ---- details (the arrow on the right)
    click(rowOf("alpha").querySelector('[data-act="details"]'));
    await until(() => /contents/.test(($("pjTable").querySelector("tr.pdetails") || {}).textContent || ""), 10000, "details", $);
    const det = $("pjTable").querySelector("tr.pdetails").textContent.replace(/\s+/g, " ");
    step("details: description, contents, file and run", /2 parts/.test(det) && /0 CAD imports/.test(det) && /alpha\.acc/.test(det) && /not run yet/.test(det), det.slice(0, 160));

    // ---- pin, archive, trash, restore
    click(rowOf("alpha").querySelector('[data-act="pin"]'));
    await until(() => rowOf("alpha").querySelector(".star.on"), 10000, "pin", $);
    filter("pinned");
    step("pinned: a filled star, listed under Pinned", names() === "alpha", names());
    filter("all");
    await menu("beta", "archive");
    await until(() => !rowOf("beta"), 10000, "archive", $);
    filter("archived");
    step("archived: gone from All projects, listed under Archived", names() === "beta", names());
    await menu("beta", "trash");
    await until(() => !rowOf("beta"), 10000, "trash", $);
    filter("trash");
    step("trash: listed under Trash only (the file stays)", names() === "beta" && fs.existsSync(path.join(WORK, "projects", "beta", "beta.acc")), names());
    await menu("beta", "restore");
    await until(() => !rowOf("beta"), 10000, "restore", $);
    filter("archived");
    step("restored from the trash (still archived)", names() === "beta", names());
    await menu("beta", "archive");          // unarchive
    filter("all");
    await until(() => rowOf("beta"), 10000, "unarchive", $);

    // ---- duplicate, rename, search
    await menu("alpha", "duplicate");
    await until(() => rowOf("alpha-copy"), 10000, "duplicate", $);
    step("duplicate: a copy next to the original", fs.existsSync(path.join(WORK, "projects", "alpha", "alpha-copy.acc")));
    await menu("alpha-copy", "rename");
    await until(() => !$("newModal").hidden, 5000, "rename dialog", $);
    $("newName").value = "gamma"; click($("newOk"));
    await until(() => rowOf("gamma"), 10000, "rename", $);
    step("rename: the file is renamed", fs.existsSync(path.join(WORK, "projects", "alpha", "gamma.acc")) && !fs.existsSync(path.join(WORK, "projects", "alpha", "alpha-copy.acc")));
    $("pjSearch").value = "gam"; $("pjSearch").dispatchEvent(new w.Event("input"));
    step("search", names() === "gamma", names());
    $("pjSearch").value = ""; $("pjSearch").dispatchEvent(new w.Event("input"));

    // ---- both sidebars are drag-resizable (double-click: the default), like the GUI panel
    const grid = w.document.querySelector(".projects");
    const dragSplit = (id, x0, x1) => { const sp = $(id); sp.dispatchEvent(new w.MouseEvent("pointerdown", { bubbles: true, clientX: x0 }));
      sp.dispatchEvent(new w.MouseEvent("pointermove", { bubbles: true, clientX: x1 })); sp.dispatchEvent(new w.MouseEvent("pointerup", { bubbles: true, clientX: x1 })); };
    dragSplit("pjSplitL", 210, 290);
    dragSplit("pjSplitR", 900, 850);
    step("the sidebars are drag-resizable", grid.style.getPropertyValue("--pnav-w") === "290px" && grid.style.getPropertyValue("--pside-w") === "380px",
         grid.style.getPropertyValue("--pnav-w") + " " + grid.style.getPropertyValue("--pside-w"));
    $("pjSplitL").dispatchEvent(new w.MouseEvent("dblclick", { bubbles: true }));
    step("double-click: the default width again", grid.style.getPropertyValue("--pnav-w") === "210px");

    // ---- export a project that is not open: click its row, then Export
    click(rowOf("beta").querySelector(".pdir"));
    step("a click selects a project; the Export sidebar names it", rowOf("beta").classList.contains("sel") && /beta\.acc/.test($("pjExpName").textContent) &&
         !$("tab-projects").querySelector("tr.prow.sel .active-tag"), $("pjExpName").textContent);
    click($("expGdml"));
    await until(() => /beta-\d+-\d+\.gdml/.test($("exports").textContent), 30000, "export beta", $);
    const bexp = path.join(WORK, "projects", "beta", "exports");
    const bfile = fs.readdirSync(bexp).find(f => f.endsWith(".gdml"));
    step("exported without opening it, into its own exports/", !!bfile && /<physvol name="b1">/.test(fs.readFileSync(path.join(bexp, bfile), "utf8")) &&
         (await active()) === path.join(WORK, "t.acc"), bfile);
    const href = $("exports").querySelector("a").getAttribute("href");
    step("its download link works", (await fetch(BASE + href)).status === 200 && (await fetch(BASE + href.replace(/p=[^&]+/, "p=%2Fetc%2Fx.acc"))).status === 404, href);
    click(rowOf("t").querySelector(".pdir"));

    // ---- switching with unsaved changes: Cancel, then Save and Exit
    const tAcc = path.join(WORK, "t.acc"), alphaAcc = path.join(WORK, "projects", "alpha", "alpha.acc");
    const D = w.ACCELOTL_DEBUG;
    $("code").value = D.S.text + "# edited by the projects test\n"; $("code").dispatchEvent(new w.Event("input"));
    step("the code has unsaved edits", D.S.dirty);
    click(rowOf("alpha").querySelector(".pname"));
    await until(() => !$("unsavedModal").hidden, 5000, "unsaved dialog", $);
    step("opening another project with unsaved edits asks first", /t\.acc has unsaved changes/.test($("unsavedTitle").textContent) &&
         ["unsavedSave", "unsavedDiscard", "unsavedCancel"].map(id => $(id).textContent).join("|") === "Save and Exit|Don't Save and Exit|Cancel");
    click($("unsavedCancel"));
    await sleep(300);
    step("Cancel: nothing happens", $("unsavedModal").hidden && D.S.dirty && (await active()) === tAcc);
    click(rowOf("alpha").querySelector(".pname"));
    await until(() => !$("unsavedModal").hidden, 5000, "unsaved dialog", $);
    click($("unsavedSave"));
    await until(() => D.S.leaving, 30000, "save and exit", $);
    step("Save and Exit: saved, then the other project is opened", fs.readFileSync(tAcc, "utf8").includes("# edited by the projects test") && (await active()) === alphaAcc);

    // ---- a fresh page on alpha: Don't Save and Exit
    ({ w, $ } = await page());
    const click2 = el => el.dispatchEvent(new w.MouseEvent("click", { bubbles: true }));
    const D2 = w.ACCELOTL_DEBUG;
    step("after opening, the page shows the new project", D2.S.path === alphaAcc && $("filePath").textContent === alphaAcc);
    click2(w.document.querySelector('.tabs button[data-tab="projects"]'));
    await until(() => [...$("pjTable").querySelectorAll("tr.prow")].length >= 3, 20000, "list", $);
    const row2 = n => [...$("pjTable").querySelectorAll("tr.prow")].find(r => r.querySelector(".pname").textContent === n);
    step("alpha is now the Active one", !!row2("alpha").querySelector(".active-tag") && !row2("t").querySelector(".active-tag"));
    const before = fs.readFileSync(alphaAcc, "utf8");
    $("code").value = D2.S.text + "part a3 box size=1,1,1 material=G4_Al position=0,0,50\n"; $("code").dispatchEvent(new w.Event("input"));
    click2(row2("t").querySelector(".pname"));
    await until(() => !$("unsavedModal").hidden, 5000, "unsaved dialog", $);
    click2($("unsavedDiscard"));
    await until(() => D2.S.leaving, 30000, "don't save", $);
    step("Don't Save and Exit: the file is unchanged, the other project is opened", fs.readFileSync(alphaAcc, "utf8") === before && (await active()) === tAcc);

    // ---- import a STEP file as a new project; export GDML
    ({ w, $ } = await page());
    const click3 = el => el.dispatchEvent(new w.MouseEvent("click", { bubbles: true }));
    click3(w.document.querySelector('.tabs button[data-tab="projects"]'));
    await until(() => $("pjTable").querySelectorAll("tr.prow").length >= 3, 20000, "list", $);
    const buf = fs.readFileSync(path.join(WORK, "demo", "demo.step"));
    const file = new w.File([buf], "demo.step");
    if (!file.arrayBuffer) file.arrayBuffer = async () => buf.buffer.slice(buf.byteOffset, buf.byteOffset + buf.length);
    const ev = new w.Event("drop", { bubbles: true, cancelable: true });
    Object.defineProperty(ev, "dataTransfer", { value: { types: ["Files"], files: [file] } });
    $("pjDrop").dispatchEvent(ev);
    step("a dropped STEP file opens the import form", !$("pjImportForm").hidden && $("pjImpName").value === "demo" && !$("pjImpMatRow").hidden && $("pjImpUnitsRow").hidden,
         $("pjImpFile").textContent);
    step("the folder defaults to the added folder", $("pjImpFolder").value === path.join(WORK, "projects"), $("pjImpFolder").value);
    click3($("pjImpGo"));
    await sleep(100);
    step("a STEP import needs a material first", /choose the material/.test($("toast").textContent));
    click3($("pjImpMat"));
    await until(() => !$("picker").hidden, 10000, "picker", $);
    step("the material picker offers NIST materials only (the new project has no others)", !/defined in file/.test($("pickList").textContent));
    $("pickInput").value = "G4_Al"; $("pickInput").dispatchEvent(new w.Event("input"));
    $("pickInput").dispatchEvent(new w.KeyboardEvent("keydown", { key: "Enter" }));
    step("material chosen", $("pjImpMat").textContent === "G4_Al", $("pjImpMat").textContent);
    click3($("pjImpGo"));
    await until(() => !$("pjImpResult").hidden, 120000, "import", $);
    const res = $("pjImpResult").textContent.replace(/\s+/g, " ");
    const demoAcc = path.join(WORK, "projects", "demo", "demo.acc");
    step("import: a new project with the file in cad/ and the measured accuracy", fs.existsSync(demoAcc) && fs.existsSync(path.join(WORK, "projects", "demo", "cad", "demo.step")) &&
         /import cad\/demo\.step name=demo material=G4_Al tol=0\.01/.test(fs.readFileSync(demoAcc, "utf8")) && /worst deviation\s*[\d.]+ mm/.test(res) && /parts\s*\d+/.test(res), res.slice(0, 200));
    await until(() => [...$("pjTable").querySelectorAll("tr.prow")].some(r => r.querySelector(".pname").textContent === "demo"), 10000, "listed", $);
    step("…and it is in the list", true);
    click3($("expGdml"));
    await until(() => /\.gdml/.test($("exports").textContent), 60000, "gdml export", $);
    const gname = $("exports").querySelector("a").textContent;
    const gdml = fs.readFileSync(path.join(WORK, "exports", gname), "utf8");
    step("GDML export: every part with its material", /<physvol name="plate">/.test(gdml) && /<physvol name="pipe">/.test(gdml) && /<material name="Scint"/.test(gdml) &&
         /<materialref ref="G4_Al"\/>/.test(gdml) && /<world ref="World_lv"\/>/.test(gdml), gname);
    step("GDML export: the notes say what GDML does not carry", /not in GDML: fields/.test($("exports").textContent));
    step("GDML export: NIST materials written in full", /<material name="G4_Al" state="solid">/.test(gdml) && /<MEE unit="eV" value="166.0"\/>/.test(gdml) &&
         /NIST material\(s\) written in full/.test($("exports").textContent));

    // ---- GDML for ROOT: the tickbox next to the GDML button
    $("expGdmlRoot").checked = true; $("expGdmlRoot").dispatchEvent(new w.Event("change"));
    click3($("expGdml"));
    await until(() => /-root\.gdml/.test($("exports").textContent), 60000, "root gdml export", $);
    step("GDML with the ROOT tickbox: a ROOT-compatible file", /ROOT-compatible: nothing needed converting/.test($("exports").textContent) &&
         fs.existsSync(path.join(WORK, "exports", $("exports").querySelector("a").textContent)), $("exports").querySelector("a").textContent);
    $("expGdmlRoot").checked = false; $("expGdmlRoot").dispatchEvent(new w.Event("change"));

    // ---- the CAD formats sit in one dropdown, in Export and in Import
    const cadOpts = [...$("expCadFmt").options].map(o => o.value).join(",");
    step("Export: the CAD dropdown lists STEP, IGES, BREP, STL, 3MF, OBJ, PLY", cadOpts === "step,iges,brep,stl,3mf,obj,ply", cadOpts);
    $("expCadFmt").value = "3mf"; $("expCadFmt").dispatchEvent(new w.Event("change"));
    step("…with a line on what the chosen format holds", /one object per part/.test($("expCadWhat").textContent), $("expCadWhat").textContent);
    click3($("expCad"));
    await until(() => /\.3mf/.test($("exports").textContent), 60000, "3mf export", $);
    const m3 = [...$("exports").querySelectorAll("a")].map(a => a.textContent).find(n => n.endsWith(".3mf"));
    step("3MF exported", fs.existsSync(path.join(WORK, "exports", m3)) && fs.statSync(path.join(WORK, "exports", m3)).size > 1000, m3);
    $("expCadFmt").value = "iges"; $("expCadFmt").dispatchEvent(new w.Event("change"));
    click3($("expCad"));
    await until(() => /\.igs/.test($("exports").textContent), 60000, "iges export", $);
    step("IGES exported", true);
    $("pjImpKind").value = "3mf"; $("pjImpKind").dispatchEvent(new w.Event("change"));
    step("Import: the type filters the file chooser", $("pjFile").getAttribute("accept") === ".3mf", $("pjFile").getAttribute("accept"));
    $("pjImpKind").value = "cad"; $("pjImpKind").dispatchEvent(new w.Event("change"));
    step("…CAD: every CAD format", $("pjFile").getAttribute("accept") === ".step,.stp,.igs,.iges,.brep,.brp,.stl,.3mf,.obj,.ply", $("pjFile").getAttribute("accept"));
    $("pjImpKind").value = "all"; $("pjImpKind").dispatchEvent(new w.Event("change"));

    // ---- a G4beamline file from disk (it finds its .tess file) becomes a project; the open project exported as .g4bl
    click3($("pjChooseDisk"));
    await until(() => !$("browseModal").hidden && $("browsePath").value, 10000, "chooser", $);
    $("browsePath").value = path.join(WORK, "g4src"); click3($("browseGo"));
    await until(() => /model\.g4bl/.test($("browseList").textContent), 10000, "browse g4bl", $);
    click3($("browseList").querySelector('[data-file="model.g4bl"]')); click3($("browseOk"));
    step("a .g4bl file from disk: no material asked", !$("pjImportForm").hidden && $("pjImpMatRow").hidden && $("pjImpName").value === "model" &&
         /on disk/.test($("pjImpFile").textContent), $("pjImpFile").textContent);
    click3($("pjImpGo"));
    await until(() => /Converted from G4beamline/.test($("pjImpResult").textContent), 60000, "g4bl import", $);
    const macc = path.join(WORK, "projects", "model", "model.acc");
    const mtext = fs.existsSync(macc) ? fs.readFileSync(macc, "utf8") : "";
    step("converted: parts as .acc statements, the tessellated solid in the GDML file", /^part Pipe tubs rIn=10 rOut=12 length=100 material=G4_Al/m.test(mtext) &&
         /^import model_geometry\.gdml name=g4bl/m.test(mtext) && fs.existsSync(path.join(WORK, "projects", "model", "cad", "model.g4bl")) &&
         /3 parts, 2 as \.acc statements/.test($("pjImpResult").textContent.replace(/\s+/g, " ")), $("pjImpResult").textContent.replace(/\s+/g, " ").slice(0, 200));
    click3($("expG4bl"));
    await until(() => /\.g4bl/.test($("exports").textContent), 60000, "g4bl export", $);
    const g4name = [...$("exports").querySelectorAll("a")].map(a => a.textContent).find(n => n.endsWith(".g4bl"));
    const g4text = fs.readFileSync(path.join(WORK, "exports", g4name), "utf8");
    step("the open project as G4beamline input", /^box plate width=60 height=150 length=0\.05 material=Scint/m.test(g4text) && /^place plate x=0 y=0 z=250 rotation=Y-37\.5 coordinates=global$/m.test(g4text) &&
         /^material Scint density=1\.032 /m.test(g4text), g4name);

    // ---- a new project (created and opened)
    click3($("pjNew"));
    await until(() => !$("newModal").hidden, 5000, "new dialog", $);
    $("newName").value = "delta"; $("newName").dispatchEvent(new w.Event("input"));
    step("the dialog says where the project goes", $("newWhere").textContent === `creates ${path.join(WORK, "projects")}/delta/delta.acc`, $("newWhere").textContent);
    click3($("newOk"));
    const deltaAcc = path.join(WORK, "projects", "delta", "delta.acc");
    await until(() => w.ACCELOTL_DEBUG.S.leaving, 30000, "new and open", $);
    step("new project: created from the template and opened", fs.existsSync(deltaAcc) && /^world material=G4_Galactic$/m.test(fs.readFileSync(deltaAcc, "utf8")) && (await active()) === deltaAcc);
  } catch (e) { errors.push("test: " + e.stack); }
  console.log(errors.length ? "ERRORS:\n" + errors.join("\n") : "no runtime errors");
  process.exit(errors.length ? 1 : 0);
})();
