# Accelotl

A CAD-aware jacket around Geant4. One text file (`.acc`) describes an experiment: CAD imports (STEP/STL), primitive solids, materials, beam, detectors and run settings. A desktop-style GUI shows the geometry in 3D: select, hide, isolate, section, measure on the exact CAD geometry, move and rotate parts, assign materials. Every GUI change becomes a **reviewed edit of the text**, shown Before/After with the changed lines highlighted and kept as a whole or one change at a time. A generic Geant4 program (`accrun`) then simulates exactly the geometry the GUI shows, so CAD model and simulation cannot silently drift apart.

Status: CAD round trip, reviewed GUI editing and the Geant4 runner work. Electromagnetic field maps and spin tracking are next.

## Install

Accelotl needs:
- **Python ≥ 3.11.** OpenCASCADE is needed for STEP import/export and exact measurements; without it, everything else still works.
- **Geant4 11.x with `geant4-config` on `PATH`,** for the simulation.

```sh
git clone git@github.com:Deciskon/Accelotl.git && cd Accelotl
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt   # OpenCASCADE (~450 MB) and cmake
./acc build                                    # compiles the Geant4 runner against your Geant4
```

The GUI is plain HTML/JS with three.js r128 included in `ui/vendor/`, so it has nothing to install and works offline. Machine-specific settings go into an untracked `acc.local` next to `acc`:

```sh
ACCELOTL_PYTHON=/path/to/venv/bin/python                 # if not ./.venv
ACCELOTL_GEANT4_CONFIG=/path/to/geant4/bin/geant4-config # if geant4-config is not on PATH
ACCELOTL_CAD_COMMAND="freecad {file}"                    # optional: "Open in CAD" in the GUI
```

## Quick start

```sh
./acc example demo                 # a demo project: a synthetic CAD assembly + demo.acc
./acc gui demo/demo.acc            # the GUI: open http://127.0.0.1:8765
./acc run demo/demo.acc            # simulate: demo/results/demo/DetectorOutput.root
./acc run demo/demo.acc --check    # build the geometry in Geant4 and look for overlaps
./acc compile demo/demo.acc --parts
./acc export demo/demo.acc --format step
```

`examples/minimal/minimal.acc` is the smallest complete simulation, with no CAD. The first STEP import meshes every solid. Results are cached in `.accelotl/cache/` next to the `.acc` file, so later compiles take about a second.

## The three tabs

- **Simulation** — the 3D view:
  - **Selection** works like a file explorer:
    - in the list, click selects, **Ctrl+click** adds or removes a part, **Shift+click** selects a range, and the **all** box selects everything (Ctrl+A);
    - in the view, **Shift+click** adds or removes a part, and **Ctrl+click** isolates the part (again, or Esc: everything back);
    - *hide selected*, *show selected* and *isolate* act on the whole selection;
    - the eye icon and double-click hide and show parts (view only).
  - **Material:** Ctrl+Shift+Click opens the picker (Geant4's NIST materials plus your own) for the whole selection.
  - **Move/rotate:** **G**/**R** move the selection as a group (snapping relative to the start), or type values in the panel.
  - **Section view:** right-click.
  - **Measure** (toolbar or **M**): *distance*, *angle*, *face angle* (plane normals, cylinder axes) and *dimensions* (extents, volume, mass).
    - Clicks are resolved on the **exact CAD geometry** by OpenCASCADE, not on the triangles.
    - **Shift+click** snaps to the centre of a circular edge or the axis of a cylinder/cone.
  - **Geant4:**
    - *Run* simulates the saved file and draws the tracks of the first events.
    - *Check geometry* lists every pair of overlapping volumes with its depth. Click one to isolate the pair, with the deepest point marked.
- **Code** — the `.acc` source with live checking. Changes made in the 3D view appear as **Before / After** sub-tabs with the changed lines in magenta, plus *Keep all / Review one by one / Discard all*. Nothing is written to the file before that.
- **CAD** — every import's measured accuracy (deviation, volume difference, watertightness, and the CAD file's own tolerance). It also offers *Open in CAD*, *Pin this version*, detection of CAD files changed on disk with a part-by-part change report, and exports of the geometry as simulated (STEP or STL).

## The runner

`runner/` (C++, built by `./acc build`) is a generic Geant4 program. The compiler writes the geometry package from the same model the GUI shows; the runner reads it and needs no Python, so it runs on clusters. Its output and the `.acc` language are described in [docs/acc-format.md](docs/acc-format.md).

## Tests

```sh
.venv/bin/python -m unittest discover -s tests   # some skip without OpenCASCADE or a built runner
(cd tests/ui && npm install && ./run.sh)         # headless GUI tests (jsdom)
```
