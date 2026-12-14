"""Command line: acc compile | gui | export  (python -m accelotl ...)"""
import argparse
import hashlib
import os
import sys
import time


def _params(items):
    out = {}
    for it in items or []:
        if "=" not in it:
            sys.exit(f"parameter '{it}' should be name=value")
        k, v = it.split("=", 1)
        out[k] = v
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(prog="acc", description="Accelotl: CAD-aware Geant4 jacket")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("compile", help="check a .acc file and report every part (exit code 1 on errors)")
    c.add_argument("file"); c.add_argument("params", nargs="*", help="name=value parameter overrides")
    c.add_argument("--scene", help="also write the GUI scene JSON here")
    c.add_argument("--parts", action="store_true", help="list every part with its representation report")
    g = sub.add_parser("gui", help="start the GUI server for a .acc file (without one: the project opened last)")
    g.add_argument("file", nargs="?"); g.add_argument("params", nargs="*")
    g.add_argument("--port", type=int, default=8765)
    g.add_argument("--host", default="127.0.0.1", help="interface to listen on (default: this machine only)")
    g.add_argument("--no-browser", action="store_true")
    g.add_argument("--idle-exit", type=float, metavar="SECONDS", help=argparse.SUPPRESS)   # instances started by the GUI
    x = sub.add_parser("example", help="write a demo project (synthetic CAD assembly + .acc) into DIR")
    x.add_argument("dir")
    sub.add_parser("build", help="set everything up: the Python environment (./acc does it), Geant4 (found), the runner")
    r = sub.add_parser("run", help="simulate a .acc file with Geant4 (accrun)")
    r.add_argument("file"); r.add_argument("params", nargs="*")
    r.add_argument("--events", type=int, help="override run events=")
    r.add_argument("--threads", type=int, help="override run threads=")
    r.add_argument("--seed", type=int, help="override run seed= (every event is seeded from it and its EventID)")
    r.add_argument("--tracks", type=int, metavar="N", help="trajectories of the first N events for the GUI (override run tracks=; 0: none)")
    r.add_argument("--output", metavar="DIR", help="write the results here instead of output dir= (e.g. one directory per job)")
    r.add_argument("--event-offset", type=int, default=0, metavar="N",
                   help="start at the N-th event (gun: EventID N; beam file: its N-th particle). Jobs with the same --seed "
                        "and consecutive offsets add up to one run, independent of the number of threads")
    r.add_argument("--event", type=int, metavar="ID", help="re-simulate the event with this EventID alone, with all its trajectories, "
                   "into <run>/replay_ID (the seed comes from the run's metadata.json unless --seed is given)")
    r.add_argument("--overlaps", type=int, default=0, metavar="POINTS", help="check overlaps with POINTS surface points per volume")
    r.add_argument("--overlap-tol", type=float, default=0.001, metavar="MM")
    r.add_argument("--check", action="store_true", help="build and check the geometry only (no events)")
    r.add_argument("--dump", metavar="FILE.json", help="write every placement as Geant4 built it")
    r.add_argument("--gdml", metavar="FILE.gdml", help="export the geometry as GDML (Geant4's writer)")
    o = sub.add_parser("onshape", help="READ-ONLY checks against the Onshape document an import links to (cad=URL)")
    o.add_argument("what", choices=("status", "materials", "volumes"))
    o.add_argument("file"); o.add_argument("params", nargs="*")
    o.add_argument("--import", dest="imp", metavar="NAME", help="the import to check (default: the first with an Onshape link)")
    mt = sub.add_parser("materials", help="the materials a STEP file names for its parts, proposed as Geant4 materials")
    mt.add_argument("file"); mt.add_argument("params", nargs="*")
    mt.add_argument("--import", dest="imp", metavar="NAME", help="the import to show (default: every import that names materials)")
    e = sub.add_parser("export", help="export the geometry as it will be simulated")
    e.add_argument("file"); e.add_argument("params", nargs="*")
    e.add_argument("--format", choices=("step", "iges", "brep", "stl", "3mf", "obj", "ply", "gdml", "g4bl"), required=True)
    e.add_argument("--no-materials", action="store_true", help="STEP: no material names and densities in the file "
                   "(by default every Geant4 material is written under a CAD name: Aluminium for G4_Al, ...)")
    e.add_argument("--root", action="store_true", help="GDML: ROOT-compatible (Geant4 solids ROOT cannot read written as the same shapes made of others)")
    v = sub.add_parser("convert", help="convert a G4beamline input (.g4bl) to an .acc project")
    v.add_argument("file"); v.add_argument("--out", help="the folder to write NAME.acc into (default: next to the .g4bl file)")
    v.add_argument("--name", help="the project name (default: the file's)")
    v.add_argument("params", nargs="*", help="name=value: G4beamline parameters, as on its command line")
    a = ap.parse_args(argv)

    if a.cmd == "gui":
        from .server import serve
        f = a.file
        if f is None:
            from . import projects
            f = projects.Registry().recent()
            if f is None:
                print("acc gui: no project opened yet; start with a file: acc gui path/to/model.acc (or acc example DIR)")
                return 2
            print(f"accelotl: opening the project opened last, {f}")
        serve(f, a.host, a.port, _params(a.params), not a.no_browser, idle_exit=a.idle_exit)
        return 0

    if a.cmd == "convert":
        from . import g4bl
        out = a.out or os.path.dirname(os.path.abspath(a.file))
        os.makedirs(out, exist_ok=True)
        name = a.name or os.path.splitext(os.path.basename(a.file))[0]
        if os.path.exists(os.path.join(out, name + ".acc")):
            print(f"acc convert: {os.path.join(out, name + '.acc')} exists; choose --name or --out")
            return 2
        r = g4bl.convert(a.file, out, name, _params(a.params))
        print(f"wrote {r['acc']}" + (f" and {r['gdml']}" if r["gdml"] else "") +
              f": {r['parts']} parts ({r['native']} as .acc statements), {r['skipped']} skipped, {r['commented']} commands kept as comments")
        for n in r["notes"]:
            print("  note:", n)
        return 0

    if a.cmd == "example":
        from .demo import write_example
        acc, n = write_example(a.dir)
        print(f"wrote {acc} and demo.step ({n} solids); try: ./acc gui {acc}")
        return 0

    if a.cmd == "build":
        from . import cad, projects, runner
        print(f"acc build: Python {sys.version.split()[0]} ({sys.executable})" +
              ("" if cad.ocp_available() else "; OpenCASCADE missing: STEP, IGES, BREP and exact measurements are off"))
        found = runner.find_geant4()
        if not found:
            print("acc build: Geant4 not found (no geant4-config on PATH, in $G4INSTALL, /opt, /usr/local or your home folder).\n"
                  "  Install Geant4 11.x (with its data sets), or put its location into acc.local:\n"
                  "    ACCELOTL_GEANT4_CONFIG=/path/to/geant4/bin/geant4-config\n"
                  "  Everything but simulating works without it: ./acc gui examples/demo/demo.acc")
            return 1
        cfg = runner.geant4_config()
        others = [c for v, c in found if os.path.realpath(c) != os.path.realpath(cfg)]
        print(f"acc build: Geant4 {'.'.join(map(str, runner._g4_version(cfg) or ()))} ({cfg})" +
              (f"; also found: {', '.join(others)} (choose with ACCELOTL_GEANT4_CONFIG in acc.local)" if others else ""))
        print("acc build: compiling the runner (a minute the first time)...", flush=True)
        exe = runner.build()
        print(f"acc build: built {exe}")
        print(f"acc build: the project list is kept in {projects.home()}")
        print("acc build: ready. Try:  ./acc gui examples/demo/demo.acc   (the GUI opens at http://127.0.0.1:8765)")
        return 0

    from . import compiler
    path = os.path.abspath(a.file)
    cache = compiler.CadCache(os.path.join(os.path.dirname(path), ".accelotl", "cache"))
    t = time.time()
    m, text = compiler.compile_file(path, _params(a.params), cache)
    if a.cmd == "run":
        from . import package, runner
        for d in m.diagnostics:
            if d.severity == "error":
                print(f"{a.file}:{d.line}:{d.col}: error: {d.message}")
        if a.event is not None and (a.check or a.event_offset):
            sys.exit("--event re-simulates one event: not with --check or --event-offset")
        out = os.path.abspath(a.output) if a.output else package.output_dir(m, path)
        seed, dest = a.seed, (out if a.output else None)
        if a.event is not None:
            try:
                run_seed, dest, md = runner.replay_source(out, a.event)
            except ValueError as e:
                if a.seed is None:
                    sys.exit(f"--event: {e}")
                run_seed, dest, md = a.seed, os.path.join(out, f"replay_{a.event}"), {}
            if md.get("source_sha256") and md["source_sha256"] != hashlib.sha256(text.encode()).hexdigest():
                print("WARNING: the .acc file changed since that run: the replay simulates the CURRENT model")
            seed = a.seed if a.seed is not None else run_seed
        # Multi-Beam Mode draws the events of the run (all of them up to this job's last one, or up to the replayed one)
        need = a.event if a.event is not None else ((a.events if a.events is not None else (m.run or {}).get("events", 1000)) + a.event_offset)
        try:
            pkg, _ = package.write_package(m, path, text, need_beam=not a.check, events=need, seed=seed)
        except ValueError as e:                  # errors in the file (listed above) or no beam: nothing to run
            sys.exit(f"acc: {e}; nothing was run")
        if len(m.beams) > 1 and not a.check:
            mix = package.copy_mixture_map(pkg, dest or out)
            print(f"Multi-Beam Mode: {len(m.beams)} beams; the source of every event: {mix}")
        if dest:
            os.makedirs(dest, exist_ok=True)
        cmd = runner.command(pkg, a.events, a.threads, a.overlaps or (1000 if a.check else 0), a.overlap_tol, a.dump, a.gdml, a.check, seed,
                             output=dest, tracks=a.tracks, event_offset=a.event_offset, event=a.event)
        out = dest or out
        total = 1 if a.event is not None else a.events if a.events is not None else (m.run or {}).get("events", 1000)
        def prog(n):
            print(f"\r  event {n} / {total}", end="", flush=True)
        rc = runner.run(cmd, on_line=lambda l: print(("\n" if l.startswith("accrun: done") else "") + l), on_progress=prog)
        if rc:
            print(f"accrun failed (exit code {rc})")
            return rc
        ov = runner.read_json(os.path.join(out, "overlaps.json"))
        if ov:
            deep = [o for o in ov["overlaps"] if o["above_tolerance"]]
            print(f"overlaps: {len(deep)} pairs deeper than {ov['tolerance_mm']} mm" + "".join(
                f"\n  {o['depth_mm']:.4f} mm  {o['a']}  <->  {o['b']}" for o in deep[:15]))
        print(f"output: {out}")
        return 0
    if a.cmd == "onshape":
        import json as _json
        from . import materials, onshape
        from .server import App
        cfg = App.config(None)
        imp = a.imp or next((i["id"] for i in m.imports if onshape.parse_link(i.get("cad"))), None)
        if imp is None:
            sys.exit("no import with an Onshape link (cad=https://cad.onshape.com/documents/...)")
        try:
            _, link = onshape.link_of(m, imp)
            client = onshape.Client(link["base"], onshape.credentials(cfg))
            if a.what == "status":
                r = onshape.status_report(m, imp, client)
                print(f"{imp}: Onshape microversion {r['microversion']}, recorded cadv={r['recorded']}: "
                      + {True: "CHANGED in Onshape since", False: "unchanged", None: "no recorded state (set cadv=)"}[r["changed"]])
                for v in r["versions"]:
                    print(f"  version {v['name']} ({v['created']})")
            elif a.what == "materials":
                r = onshape.materials_report(m, imp, client, materials.nist())
                for row in r["rows"]:
                    print(f"  {row['id']:60s} {row['material'] or '—':28s} -> {row['proposal'] or '—':24s} {row['note']}")
                print(f"{r['summary']['found']} of {r['summary']['parts']} parts found in Onshape; {r['summary']['proposals']} material changes proposed "
                      f"(apply them from the GUI's Projects tab, as reviewed edits)")
            else:
                r = onshape.volume_report(m, imp, client)
                for row in r["rows"]:
                    if row["onshape_mm3"]:
                        print(f"  {row['id']:60s} Onshape {row['onshape_mm3']:14.4f} mm3  B-rep {row['brep_rel']:+.2e}  mesh {row['mesh_rel']:+.2e}")
                    else:
                        print(f"  {row['id']:60s} not found in Onshape")
                print(_json.dumps(r["summary"]))
        except onshape.OnshapeError as e:
            sys.exit(f"onshape: {e}")
        return 0
    if a.cmd == "materials":
        from . import cadmaterials, materials, syntax as _syntax
        imps = [a.imp] if a.imp else [i["id"] for i in m.imports if i.get("file_materials")]
        if not imps:
            print("no import names materials in its file (STEP files may give a part a material name and density; these do not)")
            return 0
        nist = materials.nist()
        for imp in imps:
            try:
                gs = cadmaterials.import_groups(m, imp, nist)
            except ValueError as e:
                sys.exit(f"materials: {e}")
            named = [g for g in gs if g["name"] is not None]
            print(f"import {imp}: {len(named)} material type{'' if len(named) == 1 else 's'} named in the file "
                  f"({sum(g['count'] for g in gs)} parts)")
            rows = [(g["name"] or "(none)", f"{g['density_kg_m3']:.6g}" if g["density_kg_m3"] else "—", str(g["count"]),
                     g["proposal"] or "—", g["note"]) for g in gs]
            w = [max(len(r[k]) for r in rows + [("in the file", "kg/m³", "parts", "proposed", "")]) for k in range(4)]
            print(f"  {'in the file':{w[0]}s}  {'kg/m³':>{w[1]}s}  {'parts':>{w[2]}s}  {'proposed':{w[3]}s}  note")
            for r in rows:
                print(f"  {r[0]:{w[0]}s}  {r[1]:>{w[1]}s}  {r[2]:>{w[2]}s}  {r[3]:{w[3]}s}  {r[4]}")
            defines, lines = [], []
            for g in named:
                if g["proposal"]:
                    if g["define"] and g["define"] not in defines:
                        defines.append(g["define"])
                    lines.append(f"override {imp}/* cadmaterial={_syntax.quote(g['name'])} material={g['proposal']}")
            if lines:
                print("  as .acc lines, every proposal accepted (the GUI asks type by type):")
                print("\n".join("    " + ln for ln in defines + lines))
        return 0
    if a.cmd == "export":
        from .exports import export
        mats = None
        if a.format == "step" and not a.no_materials:     # every Geant4 material under its proposed CAD name
            from . import cadmaterials, materials
            nist = materials.nist()
            mats = cadmaterials.export_materials(m, nist)
            for g in cadmaterials.export_groups(m, nist):
                d = f"{g['density_kg_m3']:.6g} kg/m³" if g["density_kg_m3"] is not None else "no density"
                print(f"  {g['material']:28s} -> {g['cad_name']:28s} {d:>16s}  {g['count']} part{'' if g['count'] == 1 else 's'}")
        out = export(m, os.path.dirname(path), os.path.splitext(os.path.basename(path))[0], a.format, root=a.root, materials=mats)
        print(f"wrote {out['path']}")
        for n in out["notes"]:
            print("  note:", n)
        return 0
    for d in m.diagnostics:
        print(f"{a.file}:{d.line}:{d.col}: {d.severity}: {d.message}")
    for imp in m.imports:
        print(f"import {imp['id']} ({imp['file']}, sha {imp['sha'][:12]}): {imp['parts']} parts, {imp['exact']} exact, "
              f"{imp['ntri']} triangles, worst measured deviation {imp['worst_deviation']:.4f} mm (tol {imp['tol']:g}), "
              f"{imp['tol_misses']} over tol, {imp['not_watertight']} not watertight, max |dV| {imp['max_dvol_pct']:.4f} %")
    if a.parts:
        for p in m.placements:
            r = p.rep
            desc = f"exact {r['type']}" if r["mode"] == "exact" else f"mesh {r.get('ntri')} tri, dev {r.get('deviation', 0):.4f} mm"
            print(f"  {p.id:70s} {desc:34s} {p.material or '-- no material --'}")
    if a.scene:
        import json
        sc = compiler.scene(m, os.path.basename(path), path)
        with open(a.scene, "w") as f:
            json.dump(sc, f)
    errs = sum(d.severity == "error" for d in m.diagnostics)
    print(f"{len(m.placements)} placements, {errs} errors, {sum(d.severity == 'warning' for d in m.diagnostics)} warnings ({time.time() - t:.1f}s)")
    return 1 if errs else 0
