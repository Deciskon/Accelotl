<p align="center"><img src="docs/accelotl-logo.png" alt="Accelotl logo" width="220"></p>

# Accelotl

A CAD-aware jacket around Geant4 that allows users to edit Geant4 geometry graphically in a CAD-like manner, while also allowing accurate conversion between CAD, GDML etc. One text file (`.acc`) describes an experiment: CAD imports (STEP, IGES, BREP, STL, 3MF, OBJ, PLY), primitive solids, materials, beam, detectors and run settings. A desktop-style GUI shows the geometry in 3D: select, hide, isolate, section, measure on the exact CAD geometry, move and rotate parts, assign materials. Every GUI change becomes a **reviewed edit of the text**, shown Before/After with the changed lines highlighted and kept as a whole or one change at a time. A generic Geant4 program (`accrun`) then simulates exactly the geometry the GUI shows, so CAD model and simulation cannot silently drift apart.

Working today: the CAD round trip, reviewed GUI editing, the Geant4 runner, electromagnetic field maps (3D and radial, B and E, pulsed), per-event triggers (fields switched on by a detector hit, with a veto), spin tracking with an optional EDM term, and mixtures of several beams. Groups moving from an existing Geant4 application can import its geometry as GDML.

**User manual: [Accelotl-Manual.pdf](Accelotl-Manual.pdf)** contains all the details and information on using Accelotl including the complete `.acc` language, the GUI and the command line.

## Install

```sh
git clone https://github.com/Deciskon/Accelotl.git && cd Accelotl
./acc build
```

That is all. `./acc build` sets everything up and tells you what it found:

1. **Python:** it creates the environment `./.venv` (from Python 3.11 or newer) and installs `requirements.txt` into it: OpenCASCADE (about 450 MB, for the exact CAD formats and measurements) and cmake. This needs internet access the first time.
2. **Geant4:** it finds your Geant4 11.x installation: `geant4-config` on `PATH`, `$G4INSTALL`, or the usual places (`/opt`, `/usr/local`, your home folder); the newest if there are several.
3. **The runner:** it compiles `accrun`, the Geant4 program behind Accelotl, against that Geant4 (into `runner/build/`, one build per Geant4 installation).

What you need beforehand: **Python ≥ 3.11** with its `venv` module (on Debian/Ubuntu: `sudo apt install python3-venv`), **Geant4 11.x** with its data sets, and a C++ compiler. Without Geant4, everything except simulating works. The GUI is plain HTML/JS with three.js included (`ui/vendor/`): nothing to install, works offline.

**Optional: `acc.local`.** You don't need this file. If Accelotl picks the wrong Python or Geant4, or you want the project list somewhere else, create `acc.local` next to `acc` (it is not tracked by git) with any of:

```sh
ACCELOTL_PYTHON=/path/to/venv/bin/python                 # instead of ./.venv
ACCELOTL_GEANT4_CONFIG=/path/to/geant4/bin/geant4-config # instead of the Geant4 found
ACCELOTL_HOME=/path/to/a/folder                          # where the project list is kept (default: ~/.config/accelotl;
                                                         # in a container: .accelotl/home in this folder)
```

Settings whose paths don't exist on the current machine are ignored, so one Accelotl folder can be shared by a container and its host.

## Quick start

```sh
./acc gui examples/demo/demo.acc         # the GUI, at http://127.0.0.1:8765 (./acc gui alone: the project opened last)
./acc run examples/demo/demo.acc         # simulate (no GUI): examples/demo/results/demo/DetectorOutput.root
./acc run examples/demo/demo.acc --check # build the geometry in Geant4 and look for overlaps
./acc compile examples/demo/demo.acc --parts
./acc export examples/demo/demo.acc --format step   # or iges, brep, stl, 3mf, obj, ply, gdml (--root), g4bl
./acc convert beamline.g4bl              # a G4beamline input -> beamline.acc (+ beamline_geometry.gdml)
./acc example mydemo                     # a fresh copy of the demo in ./mydemo
```

`examples/demo/demo.acc` imports a small synthetic CAD assembly (`demo.step`) and adds primitives, detectors and a beam; `examples/minimal/minimal.acc` is the smallest complete simulation, with no CAD. The first CAD import meshes every solid; results are cached in `.accelotl/cache/` next to the `.acc` file, so later compiles take about a second.

> **Never import particle tracks from CAD into `.acc`, or the other way round.** Some CAD models carry particle trajectories drawn as solid bodies; they are huge free-form solids, and meshing them can take hours and several GB of memory, so the conversion gets stuck. Delete them in the CAD model before exporting the STEP file. If a file already contains them, leave them out before its first opening: write the `.acc` file by hand with `override NAME/<their names> enabled=0` (the Projects tab's import meshes every part at once). See the manual, "Tutorial 2".

**Opening the GUI.** `./acc gui` prints the address and opens it in **your default browser**: from WSL, Windows' default browser; in a VS Code terminal (also in a dev container), your normal browser through VS Code; on a Linux desktop, the one `xdg-open` uses; on macOS, the default. It never starts a browser that merely happens to be installed (inside WSL or a container that would often be one without working 3D graphics). If no browser opens, or you used `--no-browser`, **open http://127.0.0.1:8765 yourself** in Chrome, Edge or Firefox; the 3D view needs WebGL.

## The three tabs

- **Projects** — every project (`.acc` file) you work with, like the project list of an online editor:
  - **the list** shows the `.acc` files in the folders you add (*Add a folder…*; subfolders included) and every project you have opened. The open one is marked **Active**. Search, sort by name or date, and filter: *All projects*, *Pinned* (☆, favourites), *Archived*, *Trash*. Archive and trash only file a project away in Accelotl's list; no file is moved or deleted. The list is kept in `$ACCELOTL_HOME/projects.json` (default `~/.config/accelotl/`);
  - **the arrow** on the right of a row opens its dropdown:
    - **Fieldmaps** and **Beam input**: tick the fieldmaps to use (any number) and choose the beam input file. **Multi-Beam Mode** (the button next to *Beam input*) uses several beam files (or particle guns) at once: every event comes from one of them, drawn with the shares set on a bar below the list (drag the handles between the sections, or click a percentage and type it). The run seed decides the draw, so runs stay reproducible; `beam_mixture.csv` next to the results says which source every event came from. The `.acc` file changes at once (this is the one place the GUI writes without a review): a switched-off line is commented out and gets `enabled=0`, a switched-on line is uncommented with `enabled=1`, so the code always shows the choice. *+ add a fieldmap…* / *+ add a beam file…* choose a file on disk; it is used **where it is** (a path relative to the `.acc` file, nothing is copied), checked first (a field map Accelotl reads, a BLTrackFile), and switched on. While the open project has unsaved changes, save them (or keep or discard pending edits) first;
    - **Show details**: the file's leading comment, what it contains, its CAD files, the last run (and whether it was made from the current file), its exports and size.

    The **⋯** menu opens (here or **in a new tab**), renames, duplicates (`NAME_1.acc`, `NAME_2.acc`, …), pins, archives or trashes it. A click on a row selects the project for the Export sidebar. Both sidebars can be resized by dragging their edges (double-click: the default width);
  - **opening** another project with unsaved edits asks first: *Save and Exit*, *Don't Save and Exit* or *Cancel*. *Open in a new tab* starts another Accelotl instance for that project (on the next free port; it stops by itself after 30 minutes without a page), so several projects can be open at once. A project that is already open (in this tab or another) is not opened twice, which would mean two editors on one file: Accelotl offers a **duplicate** (`NAME_1.acc`, next to it, with its own fieldmap and beam choice) instead, or shows the open one. *New project* makes `NAME/NAME.acc` in a folder you choose; *Open a file…* opens any `.acc` file;
  - **Import** (sidebar): a CAD file (the *CAD* group of the type list: STEP, IGES, BREP with exact shapes; STL, 3MF, OBJ, PLY with triangles), a GDML or a G4beamline file becomes a new project, `NAME/NAME.acc`, with the file kept in `NAME/cad/` (uploaded, or *chosen on disk*, which reads a large file in place and lets a `.g4bl` file find the `.tess` and beam files next to it). CAD and GDML files are imported as they are: for CAD files Accelotl then asks for the materials **one material type at a time** (each material the STEP file names, e.g. *Steel*, with a proposed Geant4 material applied to all parts of that type, or vacuum; the parts without a material in the file together; a file without materials therefore asks once) and you choose the unit for STL, OBJ and PLY, which carry none, and you see how accurately every part is represented (worst deviation, volume difference, open meshes) before opening it; a GDML project also takes the file's world volume. A `.g4bl` file is converted to `.acc` statements (see [docs/acc-format.md](docs/acc-format.md), "G4beamline"), with a report of everything that could not be converted;
  - **Export** (sidebar) the selected project (the open one, or any other without opening it) as simulated: **CAD** (a format list: **STEP**, **IGES** and **BREP** with every shape exact, to open in a CAD tool; for STEP, Accelotl asks one Geant4 material at a time whether to write it into the file for all its parts, under a CAD name such as *Aluminium*, with its density; **STL**, **3MF**, **OBJ** and **PLY** with the simulation's triangles), **GDML** (the geometry as Geant4 builds it: the same solids, nesting and every material in full; tick *ROOT-compatible* for a file ROOT's `TGeoManager::Import` can read, which writes the two Geant4 solids ROOT does not know, multi-unions and generic polycones, as the same shapes made of unions and polycones) or **.g4bl** (G4beamline input);
  - **the open project's CAD files** with their measured accuracy (deviation, volume difference, watertightness, and the CAD file's own tolerance), **materials in the file** (a STEP file may name a material and a density for each part, if the CAD program wrote them; the same questions as on import, one material type at a time, as reviewed edits: a name and a density do not define a material's composition, so Accelotl proposes one; `./acc materials FILE.acc` on the command line), *Lock version* (records the file's checksum: a changed file is then an error until reviewed), and detection of CAD files changed on disk with a part-by-part change report. With an Onshape link (`cad=`), it can check, **read-only**, whether the Onshape document changed, propose Onshape's materials as Geant4 materials, and compare Onshape's part volumes with the imported geometry (see [docs/acc-format.md](docs/acc-format.md), "Onshape").
- **GUI** — the open project's 3D view:
  - **Selection** works like a file explorer:
    - in the list, click selects, **Ctrl+click** adds or removes a part, **Shift+click** selects a range, and the **all** box selects everything (Ctrl+A);
    - in the view, **Shift+click** adds or removes a part, and **Ctrl+click** isolates the part (again, or Esc: everything back);
    - *hide selected*, *show selected* and *isolate* act on the whole selection;
    - the eye icon and double-click hide and show parts (view only).
  - **Material:** Ctrl+Shift+Click opens the picker (Geant4's NIST materials plus your own, densities in kg/m³) for the whole selection.
  - **Move/rotate:** **G**/**R** move the selection as a group (snapping relative to the start), or type values in the panel.
  - **Edit mode** (**E**, or *edit* in the view):
    - **drag** a part, or the whole selection, in the view plane; hold **X**, **Y** or **Z** to move along one axis; steps on a grid (0.01–10 mm) relative to the start;
    - **mate**, as in CAD, on the exact geometry: click a feature of the part to move, then the feature to put it against. A planar face, a cylinder or cone axis, or with **Shift** a circular edge or a vertex. Plane–plane is *flush* (with a gap; *flip* makes them aligned), axis–axis *concentric* (two circular edges also share their centre), point–point *coincident*, and a point on a plane or an axis. The part moves only as far as the mate requires, computed in double precision; a selected group moves together;
    - **add parts**: drag a box, tube, cone, sphere or virtual detector from the palette onto a face (it sits on the face) or into the view; you choose its material first (no silent vacuum). It is previewed until kept;
    - **Ctrl+D** duplicates parts, **Delete** removes them (CAD parts are excluded from the simulation instead);
    - **drop a CAD file (STEP, IGES, BREP, STL, 3MF, OBJ, PLY) or a GDML file** onto the view. It is saved into `imports/` next to the `.acc` file (never over a file) and becomes a new import or a new version of an existing one. For a new version, the part-by-part change report (moved, changed, added, removed) comes first;
    - **resize** a primitive in its right-click menu (box size, tube and cone radii and length, sphere radii, angles; expressions allowed): shown at once, kept like every edit;
    - **Ctrl+Z** / **Ctrl+Shift+Z** undo and redo.

    Every edit is a pending change, reviewed in the Code tab before it is written.
  - **Right-click a part** (in the view or the list) for its menu: material, colour, placement (position/rotation, or offset/rotate for CAD parts), geometry mode, step limit, include in the simulation, view opacity, move/rotate, hide, isolate. On empty space: the section view.
  - **Colours:** pick one from the palette (Qt's basic colours, as in Geant4's Qt GUI), a spectrum or a hex code. It becomes a reviewed edit (`color="#rrggbb"` on the part or its `override`), so the model reopens in the same colours. Without one, a part has its CAD file's colour, else its material's.
  - **Section view:** right-click on empty space.
  - **The panel** can be resized by dragging its edge.
  - **By material** colours every part by its material (gases faint), to check material assignments at a glance. Colours are display only.
  - **Measure** (toolbar or **M**): *distance*, *angle*, *face angle* (plane normals, cylinder axes) and *dimensions* (extents, volume, mass).
    - Clicks are resolved on the **exact CAD geometry** by OpenCASCADE, not on the triangles.
    - **Shift+click** snaps to the centre of a circular edge or the axis of a cylinder/cone.
  - **Geant4:**
    - *Run* simulates the saved file and draws the trajectories of the first events (`run tracks=N`), in front of the geometry and coloured by charge as in Geant4 (positive blue, negative red, neutral green). The particle list beside them works like the parts list: the eye hides a particle, Ctrl+click shows only it, right-click sets its colour (kept in the code as `trajectories colors=`); one event at a time on request. A later geometry check keeps them.
    - *Replay EventID* re-simulates one event of the last run alone, with all its trajectories: every event has its own seed, so it is exactly the same event (picking an event in the track list fills in its EventID). *Back to the run* shows the run's trajectories again.
    - *Check geometry* lists every pair of overlapping volumes with its depth. Click one to isolate the pair, with the deepest point marked.
  - **Fields:** field maps and field regions are outlined in the view and listed in the panel. The *field* measure mode gives the field at a clicked or typed point and time, and *field along this line* plots it along any measured distance (copyable as CSV). The values come from the runner's own code.
- **Code** — the `.acc` source with live checking. Changes made in the 3D view appear as **Before / After** sub-tabs with the changed lines in magenta, plus *Keep all / Review one by one / Discard all*. Nothing is written to the file before that.

## The runner

`runner/` (C++, built by `./acc build`) is a generic Geant4 program. The compiler writes the geometry package from the same model the GUI shows; the runner reads it and needs no Python, so it runs on clusters. Its output and the `.acc` language are described in [docs/acc-format.md](docs/acc-format.md).

**Large runs go without the GUI**, like a Geant4 batch job, and write ROOT files (`DetectorOutput.root`):

```sh
./acc run model.acc --events 1000000 --threads 32 --tracks 0                    # one big run
./acc run model.acc --seed 42 --events 250000 --event-offset 250000 --output out/job1   # one job of a split run
./acc run model.acc --output out/job1 --event 312345                            # one event again, all its trajectories
```

Every event is seeded from the run seed and its EventID, so results do not depend on the number of threads, jobs with the same seed and consecutive offsets add up to exactly one run, and any event can be replayed. Besides the detector trees, `DecayOutput` records muon decays (or any particle's, `output decays=`).

## Tests

```sh
.venv/bin/python -m unittest discover -s tests   # some skip without OpenCASCADE or a built runner
(cd tests/ui && npm install && ./run.sh)         # headless GUI tests (jsdom)
```

## License

Accelotl is free software under the [MIT License](LICENSE): anyone may download, use, copy and adapt it, keeping the copyright notice. It is provided without warranty. Accelotl uses Geant4, OpenCASCADE (through the OCP bindings) and three.js (included in `ui/vendor/`, with its licence), each under its own licence.
