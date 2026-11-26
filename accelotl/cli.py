"""Command line: acc compile | gui | export  (python -m accelotl ...)"""
import argparse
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
    g = sub.add_parser("gui", help="start the GUI server for a .acc file")
    g.add_argument("file"); g.add_argument("params", nargs="*")
    g.add_argument("--port", type=int, default=8765)
    g.add_argument("--host", default="127.0.0.1", help="interface to listen on (default: this machine only)")
    g.add_argument("--no-browser", action="store_true")
    x = sub.add_parser("example", help="write a demo project (synthetic CAD assembly + .acc) into DIR")
    x.add_argument("dir")
    b = sub.add_parser("build", help="build the Geant4 runner (runner/ -> runner/build/accrun)")
    r = sub.add_parser("run", help="simulate a .acc file with Geant4 (accrun)")
    r.add_argument("file"); r.add_argument("params", nargs="*")
    r.add_argument("--events", type=int, help="override run events=")
    r.add_argument("--threads", type=int, help="override run threads=")
    r.add_argument("--seed", type=int)
    r.add_argument("--overlaps", type=int, default=0, metavar="POINTS", help="check overlaps with POINTS surface points per volume")
    r.add_argument("--overlap-tol", type=float, default=0.001, metavar="MM")
    r.add_argument("--check", action="store_true", help="build and check the geometry only (no events)")
    r.add_argument("--dump", metavar="FILE.json", help="write every placement as Geant4 built it")
    r.add_argument("--gdml", metavar="FILE.gdml", help="export the geometry as GDML (Geant4's writer)")
    e = sub.add_parser("export", help="export the geometry as it will be simulated")
    e.add_argument("file"); e.add_argument("params", nargs="*")
    e.add_argument("--format", choices=("step", "stl"), required=True)
    a = ap.parse_args(argv)

    if a.cmd == "gui":
        from .server import serve
        serve(a.file, a.host, a.port, _params(a.params), not a.no_browser)
        return 0

    if a.cmd == "example":
        from .demo import write_example
        acc, n = write_example(a.dir)
        print(f"wrote {acc} and demo.step ({n} solids); try: ./acc gui {acc}")
        return 0

    if a.cmd == "build":
        from . import runner
        exe = runner.build()
        print(f"built {exe}")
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
        pkg, out = package.write_package(m, path, text, need_beam=not a.check)
        cmd = runner.command(pkg, a.events, a.threads, a.overlaps or (1000 if a.check else 0), a.overlap_tol, a.dump, a.gdml, a.check, a.seed)
        total = a.events if a.events is not None else (m.run or {}).get("events", 1000)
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
    if a.cmd == "export":
        from .exports import export
        out = export(m, os.path.dirname(path), os.path.splitext(os.path.basename(path))[0], a.format)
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
