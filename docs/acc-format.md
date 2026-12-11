# The `.acc` language (Accelotl input files)

One statement per line: `command [positional ...] [key=value ...]`.

- `#` starts a comment (outside double quotes); a trailing `\` continues a statement on the next line.
- Values with spaces are double-quoted (`import "my parts/a.step"`). Parentheses may hold commas (`rotation=Y(-30),Z(1)`), but no spaces outside quotes.
- **Units:** lengths in mm, angles in degrees, energies in MeV, times in ns, fields in tesla.
- **Parameters:** `$name` or `${name}` is replaced by the parameter's text before evaluation, as in G4beamline. This works in every value: numbers, rotations, file names and names such as `material=$mat`, `particle=$p` or `units=$u` (also in `import` files, `physics` lists and `override` patterns); only the names given to parts, materials, fields and triggers are taken as written. A parameter that is a single name (`param u=cm`) stays a name, and still counts as a number where one is expected (`length=$u` is 10).
- **Expressions** may use `+ - * / ^ (or **) %`, parentheses, and the following functions and constants:
  - `sqrt exp log log10 abs min max floor ceil round hypot`;
  - `sin cos tan asin acos atan atan2` (radians) and `sind cosd tand asind acosd atand atan2d` (degrees);
  - the constants `pi`, `e` and the unit factors `nm um mm cm m km inch eV keV MeV GeV ps ns us ms s T tesla gauss`.
- There are deliberately **no `deg`/`rad` constants**: angles in attributes are plain degrees.

## Rotations

`rotation=X(a),Y(b),Z(c)` rotates the object by `a` about x, then by `b` about y, then by `c` about z, all about the **fixed parent axes** (G4beamline's convention). The matrix is `R = Rz(c)·Ry(b)·Rx(a)`, with standard right-handed active rotations. A placement maps local to global as `p' = R·p + position`.

## Commands

| command | purpose |
|---|---|
| `param name=value ...` | parameters (command-line values given as `name=value` override them) |
| `world material=G4_Galactic [size=x,y,z] [margin=50] [stepmax=mm]` | the world volume (default `G4_Galactic`, sized from the geometry); `stepmax`: see "Step limits" |
| `material NAME density=g/cm3 elements=C:9,H:10` | a material by atom counts |
| `material NAME density=g/cm3 fractions=G4_Al:0.95,Si:0.05` | a material by mass fractions (NIST materials or elements; must sum to 1) |
| `part NAME SHAPE ... material= [position=] [rotation=] [color=] [enabled=0] [sensitive=edep\|virtual] [stepmax=mm]` | a primitive solid placed in the world; `sensitive=edep` records energy deposits (`DetectorOutput`), `sensitive=virtual` every crossing (`VirtualOutput`, as for a `virtualdetector`) |
| `virtualdetector NAME SHAPE ...` | a virtual detector (material defaults to the world's); every crossing goes to `VirtualOutput` |
| `import FILE [name=] [tol=0.01] [angtol=20] [mode=auto\|exact\|mesh] [material=] [color=] [position=] [rotation=] [units=mm] [sha=] [cad=URL] [stepmax=mm]` | a CAD file (exact: STEP `.step`/`.stp`, IGES `.igs`/`.iges`, BREP `.brep`; triangles: STL, 3MF, OBJ, PLY), or the geometry of a Geant4 application as GDML (`.gdml`, see "GDML import") |
| `override PATTERN key=value ...` | settings for imported parts: `material color mode tol angtol offset rotate enabled sensitive stepmax`; `cadmaterial="NAME"` narrows it to the parts the CAD file says are made of that material |
| `fieldmap NAME file= [scale=] [position=] [rotation=] [interpolation=spline\|centripetal\|linear] [time=] [t0=] [trigger=] [enabled=1]` | a B or E field map (see "Fields"); a folder is a map in z slices; `enabled=0` switches it off |
| `field NAME uniform B=bx,by,bz E=ex,ey,ez [size=x,y,z] [position=] [rotation=] [scale=] [time=] [t0=] [trigger=] [enabled=1]` | a uniform field (B in tesla, E in kV/mm), everywhere or inside a box |
| `trigger NAME start=PARTS [veto=PARTS window=ns] [particle=mu+] [vetoParticle=]` | a per-event trigger that switches fields on (see "Triggers") |
| `spin [edm=e·cm \| eta=] [particle=mu+] [decay=1] [anomaly=]` | spin tracking (BMT precession) and spin-dependent muon decay; with `edm`/`eta` also the EDM term |
| `tracking [stepper=dp745\|rk4] [deltaChord=] [deltaOneStep=] [deltaIntersection=] [epsMin=] [epsMax=] [minStep=] [maxStep=]` | accuracy of tracking in fields (lengths in mm); defaults: Dormand–Prince 7/4/5, deltaChord 0.01, deltaOneStep 0.001, deltaIntersection 0.0001, epsMin 1e-9, epsMax 1e-7, minStep 0.001 |
| `beam file= [first=] [last=] [scale=1] [position=] [rotation=] [enabled=1]` | primaries from a G4beamline BLTrackFile: `x y z Px Py Pz t PDGid EventID TrackID ParentID Weight [Sx Sy Sz]`, mm (or a `#cm`/`#m` unit line) and MeV/c; `first`/`last` select EventIDs; `scale` multiplies the momenta; `position`/`rotation` place the file's frame (positions `R·x + position`, momenta and spins `R·p`) |
| `beam particle=mu+ momentum=28 \| energy=… [position=] [direction=]` | or a particle gun (momentum in MeV/c, or kinetic energy in MeV) |
| `beam … polarization=sx,sy,sz` | the initial spin (gun, or a beam file without spin columns; for a file it is in the file's frame, like its spin columns) |
| `beam … percent=P` | Multi-Beam Mode: with several beams switched on, each needs `percent=` (its share of the events; shares that do not add up to 100 are used as relative shares, with a warning). Event by event one beam is drawn (the run seed decides: reproducible, independent of the threads; jobs with `--event-offset` make up one run), and that beam's next particle (in file order) or its gun particle is the event. The events are numbered 1, 2, 3, …; `beam_mixture.csv` next to the results maps every EventID to its source (the beam's position among those switched on, its file, its EventID there). Particle guns in a mixture: mu±, e±, pi±, kaon±, proton, anti_proton, neutron, gamma, deuteron, alpha |
| `… enabled=0` on `fieldmap`, `field`, `beam` | switched off: the statement is ignored. Several `beam` lines may be in a file; more than one switched on is Multi-Beam Mode (`percent=`). The Projects tab switches these lines for you: off = commented out (`# `) **and** `enabled=0`, on = uncommented with `enabled=1`; a comment is taken for a switched-off statement only when it has `enabled=0`, so ordinary comments are never touched |
| `physics LIST [stepmax=mm]` | a Geant4 reference physics list by name (default `FTFP_BERT`); `stepmax` limits the step in every volume (see "Step limits") |
| `trajectories colors="mu+:#f08c00,e-:#ff2a2a"` | display colours of the run's tracks in the GUI, by Geant4 particle name (others: positive blue, negative red, neutral green, as in Geant4). Set by right-clicking a particle in the GUI |
| `run [events=1000] [threads=1] [seed=] [tracks=20]` | `tracks`: trajectories of the first N events are kept for the GUI; without `seed` a random one is used and recorded. Every event is seeded from `seed` and its EventID (see "Seeds") |
| `output [dir=results/<file>] [virtual=1] [edep=1] [trigger=1] [decays=mu+,mu-] [seeds=0] [format=root\|csv]` | where `DetectorOutput.root` (trees `VirtualOutput`, `DetectorOutput`, `TriggerOutput`, `DecayOutput`, `SeedOutput`), `metadata.json`, `overlaps.json` and `tracks/` go; `decays`: the particles whose decays `DecayOutput` records (names, `charged`, `any`; `0`: no `DecayOutput`); `seeds=1` adds `SeedOutput`; `csv` writes one CSV file per tree instead (no ROOT needed to read it; with several threads, one file per tree and thread: `…_t0.csv`, `…_t1.csv`, …). **Geant4's CSV writer prints 6 significant digits** (e.g. 0.01 mm at 1 m): use ROOT for precise analyses |

An unknown command or attribute is an **error**, never silently ignored.

**Colours** (`color=` of parts, imports and overrides) are display only: `r,g,b[,a]` (0–1) or a hex code `"#rrggbb"` / `"#rrggbbaa"` (quoted, since `#` starts a comment). Without one, a part has its CAD file's colour, else its material's.

### Shapes for `part` / `virtualdetector`

| shape | keys (full lengths, as in G4beamline) |
|---|---|
| `box` | `size=x,y,z` |
| `tubs` | `rOut= length= [rIn=0] [phi0=0] [dphi=360]` |
| `cons` | `rOut1= rOut2= length= [rIn1=0] [rIn2=0] [phi0] [dphi]` |
| `sphere` | `rOut= [rIn=0] [phi0] [dphi] [theta0=0] [dtheta=180]` |
| `polycone` | `z=z1,z2,... rOut=r1,r2,... [rIn=...] [phi0] [dphi]` |

### Step limits

A step limit is the longest step Geant4 takes in a volume (charged particles). Shorter steps sample energy loss,
scattering and boundary crossings in more detail: in a thin scintillator, for example, the energy-deposit spectrum
changes at the per-cent level between 0.7 mm and 0.07 mm steps.

- `physics stepmax=` applies to every volume, the world included.
- `stepmax=` on `world`, a `part`/`virtualdetector`, an `import` (all its parts) or an `override` (the matching parts;
  wildcards allowed) applies to those volumes only. An override's value replaces its import's.
- The finer limit always wins: a volume's own `stepmax` can only make steps shorter than `physics stepmax`, never
  longer (a coarser one has no effect and is reported as a warning). So no setting loses detail by accident.
- A limit belongs to its volume only, not to the parts placed inside it (as in Geant4).
- In the GUI, the step limit is in a part's right-click menu (for all selected parts at once).

Example: steps of at most 0.707 mm in the vacuum, 0.0707 mm in a thin trigger scintillator, none elsewhere:

```
world material=G4_Galactic stepmax=0.707
part gate box size=40,40,0.1 material=G4_PLASTIC_SC_VINYLTOLUENE stepmax=0.0707
```

## CAD imports

```
import cad/assembly.step name=asm tol=0.01 mode=auto material=G4_Al sha=0123456789ab cad=https://cad.onshape.com/documents/...
  override asm/ISO_* material=G4_STAINLESS-STEEL
  override asm/Frame:1_1/Ring_1:1__Body1 offset=0.5,0,0 rotate=Z(2)
```

- **Part names.** Every solid of the file becomes the part `IMPORT/assembly/path/part`, built from the instance names in the STEP file (sanitised). `override` patterns match these names exactly or with `*` and `?`. Later overrides win.
- **`mode`:**
  - `auto` (the default) uses an exact Geant4 primitive when the solid is recognised, and a mesh otherwise. A solid counts as recognised only if it is a box or a (hollow) tube **and** the primitive reproduces the B-rep's volume to 1e-9.
  - `exact` reports an error when the solid isn't recognised.
  - `mesh` always triangulates.
- **`tol` (mm)** is the tessellation tolerance, and is **measured**, not trusted. Points on every triangle of every curved face are projected onto the exact CAD surface. The largest distance is reported per part, and the mesh is refined until it is within `tol`. If OCCT can't get there (seen on tori), the part is flagged.
- **The CAD file's own accuracy** (the largest edge/vertex tolerance in its B-rep) is reported too. STEP exports can carry 0.01 mm or more, and meshing more finely than that doesn't make the geometry more accurate.
- **`offset=dx,dy,dz` and `rotate=X()...`** move a part **relative to its CAD placement**: the rotation is about the part's centre, then the translation is applied, both in the import frame. Such parts are marked "moved from CAD" everywhere. Moving a part back removes the override again.
- **Materials in STEP files, type by type.** A STEP file (AP214, AP242) may name a material and a density for each part, if the CAD program wrote them (many files have none; IGES, BREP, STL, 3MF, OBJ and PLY files give none Accelotl uses). Accelotl reads them from the file's text, both as the recommended "material property" and as the older `MATERIAL_DESIGNATION`; an assembly's material applies to its parts without one of their own. Densities are converted from the unit the file states (SI prefixes, derived and conversion-based units such as lb/in³; shown in kg/m³); a density in a unit not understood is reported as missing, never guessed. Materials are assigned **one material type at a time**, never part by part: on import (Projects tab, or a file dropped onto the view) Accelotl asks about each type the file names, in file order, proposing a Geant4 material (an exact name: an `.acc` material, a NIST name, or the name Accelotl writes on export; else a NIST material by keyword; within 2 % of the file's density, else that composition at the file's density, or a known formula: PEEK, ABS), and applies the answer to all parts of that type (No: vacuum, `G4_Galactic`); the parts without a material in the file are asked once together. Each answer is one line, right after the import: `override NAME/* cadmaterial="Steel" material=G4_Fe` (a single part's own override, written after it, still wins). Later: Projects tab → CAD files → *materials in the file* asks the same, as reviewed edits; `./acc materials FILE.acc` prints the types, proposals and lines. **Export to STEP** goes the other way: each Geant4 material once, written for all its parts under a proposed CAD name (*Aluminium* for G4_Al, *Stainless steel*, ...; editable) with its density in standard units, or no material in the file (`./acc export --format step` writes all; `--no-materials` none).
- **`sha=`** locks the file to one version (*Lock version* in the Projects tab). If the file changes (for example after a re-export from CAD), the compile fails until the change has been reviewed (Projects tab → Compare → Use the new version → review the new `sha=`).
- **File formats.** STEP, IGES and BREP give exact shapes (B-reps, through OpenCASCADE): every solid is a part, meshed or recognised as described above. STEP and IGES keep part names, colours and the assembly tree (`NAME/<instance path>`); BREP has no names (`NAME/solid1`, `solid2`, …). IGES files often hold surfaces rather than solids: surfaces that belong to no solid are sewn into closed solids (gaps up to 0.001 mm), which the import reports. In a STEP file, a body that is only surfaces (a PCB print, a cosmetic thread surface, a vendor part drawn as an open surface model) has no volume and is left out; one warning per file lists them, grouped by part name. Only those whose surfaces stand for real matter need fixing, in the CAD model (for example with the vendor's solid model). STL, 3MF, OBJ and PLY give triangles, used as they are: a 3MF file gives one part per build item (named after its object, placed with its transform; an object used twice shares its triangles), an OBJ file one part per object (`o`) or else group (`g`), STL and PLY one part (`NAME`). Polygons are split into triangles.
- **`units=`** is for STL, OBJ and PLY files (they carry no unit). STEP, IGES and 3MF units are converted to mm automatically; BREP is millimetres.
- **`cad=URL`** links the import to its CAD source (an Onshape document: see below). **`cadv=`** records which Onshape state the STEP was exported from (set in the Projects tab, see below).
- **Revisions are cheap:** meshes are cached per solid, keyed by the solid's own exact geometry, so a revised CAD file re-meshes only the parts that changed (a part that only moved keeps its mesh). The results of the per-part checks (box/tube recognition, exact bounds, the file's own tolerance) are cached with them, so reopening a project only reads the CAD file again.
- **Large files.** The parts that need a mesh are meshed several at a time, in worker processes (Linux; at most half of the processor cores, e.g. 32 of 64, fewer only when fewer cores are available to Accelotl (a cluster job's allocation, a container's CPU limit) or the free memory does not allow so many (about 1 GB each); `ACCELOTL_MESH_WORKERS=N` asks for fewer, `1` = none), with exactly the results of meshing them one by one. On free-form faces (B-spline, Bezier, offset, swept surfaces) the deviation is measured without projecting every sample point: each sample first gets a cheap upper bound of its distance (the distance to a point of the surface found from the mesh's own surface parameters), and only samples whose bound can still beat the worst distance found are projected. The worst distance is the one projecting every sample gives, except where OpenCASCADE's projection misses the nearest surface point and overstates a distance: there the reported worst is lower, and never below the true one.
- **A part excluded with `enabled=0`** (an `override`) is not meshed for the simulation: it is only shown, with OpenCASCADE's mesh at `tol` or 0.1 mm, whichever is coarser, not measured, and it is not counted in the import's accuracy figures. Switched on again, it is meshed and measured like every other part. Use it for bodies a CAD model carries that are not matter (construction or helper bodies): they then cost almost nothing. **Never import particle tracks drawn in CAD** (or export them into CAD): they are huge free-form solids, and meshing them can take hours and several GB of memory, so the conversion gets stuck; delete them in the CAD model before exporting the STEP file.

### Onshape (read-only)

An import with `cad=https://cad.onshape.com/documents/<document>/w/<workspace>/e/<element>` can be checked against the
Onshape document, in the Projects tab or with `./acc onshape status|materials|volumes FILE.acc [--import NAME]`:

- **changed?** — has the document changed since the state recorded in `cadv=` (the STEP was exported from)? The Projects
  tab records `cadv=` for you, as a reviewed edit, right after you export a new STEP.
- **materials** — Onshape's material of every part, proposed as Geant4 materials: a NIST material when its density is
  within 2 % of Onshape's, else that composition at Onshape's density (`material X density= fractions=G4_Y:1`), or a
  defined compound (PEEK, ABS). Every change is a reviewed edit; unknown materials are listed, not guessed.
- **volumes** — Onshape's own volume of every part (its geometry kernel) against Accelotl's exact B-rep and simulation
  mesh: an independent check of the CAD transfer.

Accelotl only **reads** from Onshape: its client can only send GET requests, and only to a fixed list of read
endpoints (current state, versions, parts and their materials, mass properties). It never creates, changes or deletes
anything in Onshape, so the STEP file is exported from Onshape by hand, as before. API keys (from Onshape's developer
portal) are read from `ACCELOTL_ONSHAPE_ACCESS_KEY` and `ACCELOTL_ONSHAPE_SECRET_KEY`, or from
`{"onshape": {"access_key": ..., "secret_key": ...}}` in `~/.config/accelotl/config.json`; they are only sent, as request
signatures, to `https://*.onshape.com`.

## GDML import (optional)

Accelotl models are built from CAD and in the GUI. For a group that already has a Geant4 application, importing its geometry as GDML is a quick way to start without first rebuilding the model in CAD:

```
import my_app_geometry.gdml name=app
  override app/Calorimeter_PV/* sensitive=edep
  override app/Target_PV material=G4_W
```

- **The file:** as written by Geant4's `G4GDMLParser::Write` (or any GDML following its conventions). The address suffixes Geant4 appends to names (`Target_PV0x55d0…`) are removed.
- **Parts:** every placed volume below the file's world volume becomes a part `NAME/<physvol path>`, e.g. `app/Detector_PV/Layer_PV:3`; a name used more than once in the same mother gets `:2`, `:3`, …. Volumes stay inside their mother volumes, as in Geant4 (so daughters are not overlaps).
- **Exactly the source geometry:** the runner builds each solid with Geant4's own class and parameters, without meshing: box, tube, cut tube, cone, polycone, generic polycone, polyhedra, sphere, orb, torus, trd, trap, para, elliptical tube, ellipsoid, extruded solid, tessellated solid, union, subtraction, intersection and multi-union. Anything else (e.g. reflections, replicas, assemblies, twisted solids) is an error naming it.
- **In the GUI** each solid is also built as an exact B-rep, used for the section view, exact measurements and the STEP export (so a Geant4 geometry can be opened in CAD). Its display mesh is measured against the B-rep like a CAD import (`tol`, `angtol`); tessellated solids are shown and measured as their facets.
- **Materials** come from the file: Geant4's NIST materials (`G4_…`) by name, also when the file only refers to them without defining them (Geant4's reader then builds them from its NIST database; an undefined element is likewise the NIST element of that symbol); the others are defined from their composition, with the elements as Geant4's natural isotope mixtures (by Z), and with the file's density, state, temperature, pressure and mean excitation energy. A name that collides with a material of the `.acc` file gets the import's name as a prefix.
- **Not used:** the file's world volume (the `.acc` file's `world` applies; the import reports the file's world size and material), optical properties and surfaces.
- **Overrides** work as for CAD imports (`material color tol angtol offset rotate enabled sensitive`). Moving or disabling a mother moves or disables its daughters with it.
- **Units and rotations** follow Geant4's GDML reader: lengths default to mm and angles to rad; a placement's rotation angles (x, y, z) give R = Rz·Ry·Rx, and the volume is placed with R⁻¹; a boolean's second solid with R itself.

## GDML export

`./acc export FILE.acc --format gdml` (or *Export → GDML* in the Projects tab) writes the geometry as the runner gives it to Geant4, for other Geant4 applications:

- the same enabled parts, each its own logical volume; parts of a GDML import stay inside their mothers;
- the same solids with exact numbers (Python's shortest round-trip float format): Geant4's own solids for GDML imports, box/tube/sphere/polycone (a `cons` is a two-plane polycone, as simulated) for statement and recognised CAD primitives, and the **simulation meshes** as tessellated solids for meshed parts;
- materials: every one IN FULL, so the file needs no database and ROOT's `TGeoManager::Import` reads them too. Geant4's NIST materials are written as Geant4 11.4.2 builds them: elements with their isotopes, mass fractions, density, state, temperature, pressure and mean excitation energy, under their `G4_…` names, by which Geant4 also finds their density-effect data. The table is `accelotl/data/nist_compositions.json`, written by `accrun --nist-dump FILE.json`. The `.acc` file's own materials are written from their composition, with the same elements;
- placements in Geant4's GDML convention (rotation angles of R⁻¹ for a physvol); a rotation is written with short angles (`30`, not `29.999999999999996`) only when they give the same matrix to the last bits;
- sensitive parts as `<auxiliary auxtype="SensDet">` (the convention of Geant4's writer) and own step limits as `<auxiliary auxtype="StepLimit" auxunit="mm">`. Geant4 applies neither by itself.

**ROOT-compatible** (`--root`, or the tickbox next to *Export → GDML*): ROOT's GDML reader (`TGeoManager::Import`, checked with ROOT 6.40) does not know two Geant4 solids, `multiUnion` and `genericPolycone`. This variant writes them as the same shapes made of solids ROOT reads: a multi-union as a chain of unions, a generic polycone as one polycone or a union of polycones (cut into slabs at its corners; area and revolved volume checked to 1e-12); a generic polyhedra would be written as facets of its exact (planar) faces. Geant4 reads the file too and builds the same shapes with these classes. A 1300-volume model with 29 multi-unions and 138 generic polycones: ROOT reads all volumes with every material, places them where Accelotl does (4.5e-10 mm, rotations 6e-16), and Accelotl reads the file back with the same volume (2e-11) and centre of mass (1.2e-10 mm) for every part.

Not in GDML: fields, beam, triggers and the physics list. Checked by reading the file back with the GDML import (every solid type, nesting, materials; a model with 1300 volumes came back identical, transforms to 2e-13 mm). Meshed models make large files (1.9 million facets: 560 MB), which GDML readers need several GB of memory to parse.

## G4beamline

`./acc convert FILE.g4bl` (or *Import* in the Projects tab) turns a G4beamline input into an Accelotl project; `./acc export FILE.acc --format g4bl` (or *Export → .g4bl*) writes one.

**Reading** follows G4beamline 3: `param` (with `-unset`; `name=value` arguments of `acc convert` act as command-line parameters), `$name`/`$(name)`/`${name}`, expressions, `if`/`elseif`/`else`/`endif` and the one-line `if COND "cmd" "cmd"`, `do VAR FIRST LAST [STEP]`/`enddo`, `include`, `group`/`endgroup`, `start`/`corner` (centerline coordinates are converted to global ones), and `place` with `x y z rotation rename (#: copy number) copies front parent coordinates` and per-place element arguments.

| G4beamline | Accelotl |
|---|---|
| `box`, `tubs`, `sphere`, `polycone` placed in the world | `part` (numbers and the rotation string as written; enclosing groups and the centerline frame are appended to the string, which composes exactly) |
| `virtualdetector` (`radius`/`innerRadius` or `width`/`height`, `length`) | `virtualdetector` (a disk or box; material: the enclosing volume's) |
| `detector solid=…` | that solid with `sensitive=edep` |
| `boolean`, `extrusion`, `tessellatedsolid` (`file=`: ASCII STL, `v`/`f` lines or `vertexes`/`facets` sections; or `vertexes=`/`facets=`), `torus`; anything placed inside another volume (`parent=`, a `group` with its own `material` and size) | Geant4 solids in `NAME_geometry.gdml`, imported by the `.acc` file (`import … name=g4bl`), nested as in G4beamline; colours, step limits and detectors become `override` lines |
| `material NAME density= El=fraction …` or `Z=` | `material NAME density= fractions=…` |
| material names | NIST names, with or without `G4_` (`Al` → `G4_Al`); G4beamline's own: `Vacuum` → `G4_Galactic`, `Air` → `G4_AIR`, `Scintillator` → `G4_PLASTIC_SC_VINYLTOLUENE`, `Stainless304/316` → `G4_STAINLESS-STEEL` (each guess is reported) |
| `beam ascii file= beamX/Y/Z rotation firstEvent lastEvent` | `beam file= position= rotation= first= last=` |
| `beam gaussian …` | the particle gun at the mean values (spreads are reported, not converted) |
| `physics`, `nEvents`, `maxStep` | `physics`, `run events=`, `stepmax=` |

Not converted, listed in the report and kept as comments: fields and field elements (`fieldmap` uses G4beamline's map format; `genericbend`, `solenoid`, …), `kill=1` (simulated as ordinary matter), `trackcuts` and filters, output commands.

**Conventions:** `rotation=X90,Y30` turns an element about the fixed axes in order, R = R_Y(30)·R_X(90), as `.acc` rotation strings; a boolean's `rotation` is the frame rotation of its second element, which is turned by Rᵀ. Both were verified on the 187 placements of a G4beamline 3.08 model. **Assumptions** that could not be checked against G4beamline itself (it was not available): a `place` without `z=` follows the previous element (each one is reported); a `virtualdetector` without `length=` is 1 mm thick; `boolean` takes its two element names after its own; `material` components are mass fractions.

**Writing** gives every enabled part one element and one `place` (with `coordinates=global`; daughters of GDML imports with `parent=`), the materials (atom counts as mass fractions with standard atomic weights), the beam, `physics` and `randomseed`. Geant4 solids without a G4beamline element are written exactly where possible: a cut tube as a tube intersected with two boxes on its cut planes, a generic polycone as one polycone or a union of polycones (cut into slabs at its corners; area and revolved volume checked to 1e-12), a cone as a two-plane polycone, a multi-union as unions, planar solids (trap, trd, para, polyhedra) as tessellated solids (exact). Others (ellipsoid, elliptical tube) are tessellated within 0.01 mm, with the measured deviation in the notes. Tessellated solids go to `NAME_tess/*.tess`. Fields, triggers and spin settings are listed as comments. Written and read back, a 1300-volume model gives every part the same volume and centre of mass. The output was not run in G4beamline.

## Fields

```
fieldmap solenoid file=maps/solenoid.fld                              # radial (r, z) or 3D, B or E
fieldmap channel file=maps/channel.fld position=0,0,-300 rotation=Y(-30) scale=1.02
fieldmap pulsed file=maps/coil/ scale=250 time=maps/pulse.txt t0=100      # a pulsed field (map for 1 A, 250 A)
field drift uniform E=0.5,0,0 size=40,40,200                          # kV/mm, inside a box
spin edm=1e-19                                                        # e*cm, for mu+ (or eta=)
```

- **Field-map files** use the grid export format of Ansys Maxwell: two header lines, then one data line per grid node, with z running fastest (radial maps: r, then z):

  ```
  Grid Output Min: [-50mm -100mm -500mm] Max: [50mm 100mm 100mm] Grid Size: [2mm 2mm 2mm]
  Vector data "Smooth(B_Vector)" # Field: tesla # Length: mm
  -50 -100 -500 -0.0010157 -0.0000801 0.0002680
  ```

  - **Line 2 options:**
    - `B_Vector` or `E_Vector`;
    - `Field:`: T, tesla, mT, gauss for B; V/m, kV/m, MV/m, V/mm, kV/mm, kV/cm for E;
    - `Length:`: mm, cm or m;
    - `Radial: True`: the grid is (r, z) and the data lines are `r z Fr Fz`;
    - `Rotation: x a y b z c [deg|rad]` and `Translation: x a y b z c [mm|cm|m]`: the map's own placement, applied before the `.acc` file's `position=`/`rotation=`.
  - **`Step:`** is accepted for `Grid Size:`.
- **Strict reading:** without `Length:`, the length unit is the one that puts the data on the grid nodes (mm, cm or m). Every data line must sit on its node, and the node count must match. Any inconsistency is an error naming the file and line, never a guess.
- **Field values** are stored in single precision.
- **Interpolation:**
  - `spline` (the default) is a uniform Catmull–Rom spline through the four nearest nodes per axis. It is exact for fields up to quadratic.
  - `centripetal` is a centripetal Catmull–Rom spline. Along each axis, the knots are spaced by √|ΔF|, the distance between neighbouring field vectors, and the curve is evaluated with the Barry–Goldman pyramid. The axes are interpolated one after the other: x (or r) first, then y, then z. It overshoots less than `spline` where a map changes abruptly. However, it is exact only for linear fields, and its knots couple the field components. Where two neighbouring vectors are equal (for example in a field-free region), the knot interval is zero, and that cell is interpolated linearly.
  - `linear` is trilinear.
  - At a map's border, both splines use ghost nodes extrapolated quadratically from the three nearest nodes, so `spline` stays exact for quadratic fields up to the border. On the axis of a radial map that starts at r = 0, the ghost node at −r is set by symmetry (Br odd, Bz even). An axis with only two nodes is interpolated linearly.
- **Outside a map the field is zero.** All maps and uniform fields add up.
- **Time profiles** (`time=`): a first line `t_min t_max t_step` (ns), then lines `t I`. The field is multiplied by `I(t − t0)`, linearly interpolated, and is zero outside the profile.
- **Spin:** `spin` switches on spin tracking: the BMT equation, with each particle's anomaly taken from its magnetic moment. With `decay=1` (the default), muons decay with their spin.
- **EDM:**
  - `edm=` is the electric dipole moment d in e·cm, converted to Geant4's η (d = η·eħ/(4mc)) with the mass of `particle=`; `eta=` gives η directly.
  - With an EDM the anomaly is a fixed value, the muon's by default (change it with `anomaly=`).
  - In a magnetic field the spin then precesses about an axis tilted by δ, with tan δ = ηβ/(2a).
- **Field probe:** the GUI evaluates fields with the runner's own code (`accrun PACKAGE --probe`), so probed values are exactly what Geant4 uses. For a triggered field, the probe time counts from the trigger.

## Triggers

A trigger switches fields on in each event, at a delay after a particle hits a part, unless a veto part is hit first: for example a pulsed deflector that fires after a particle passes an entrance counter, unless a veto counter sees it.

```
trigger fire start=Entrance veto=Veto window=20 particle=mu+
fieldmap deflector file=maps/deflector/ scale=250 time=maps/pulse.txt t0=150 trigger=fire
```

- **`start=` and `veto=`** are part names or patterns (as in `override`), comma-separated. Any part works; it does not need to be `sensitive`.
- **`particle=`** (default `mu+`) arms the trigger, and **`vetoParticle=`** (default: the same as `particle=`) vetoes it. Both take Geant4 particle names (comma-separated), `charged` or `any`.
- **In each event:**
  1. **Arm:** the first step of an arming particle that starts inside a start part sets the trigger time: the moment the particle hits the part.
  2. **Veto:** a step of a veto particle that starts inside a veto part, at a time between the trigger time and the trigger time + `window` (ns).
  3. **Decide:** at the trigger time + `window`, the trigger fires unless it was vetoed. It decides once per event; a later crossing does not re-arm it.
- **Fields with `trigger=NAME`** are off unless the trigger fired. Their `t0` is the delay after the trigger time: with `time=`, the field is multiplied by `I(t − trigger time − t0)`; without it, the field is on from the trigger time + `t0`. Several fields can share a trigger. Fields without `trigger=` are not affected.
- **A field cannot start before the decision:** the compiler rejects a field that could be non-zero before the end of its trigger's window (`t0` plus the first time with non-zero current in `time=`). Real electronics have the same constraint.
- **Causality.** Geant4 tracks particles one after the other, not in time order: a secondary is tracked after its parent has finished. So that a veto by a secondary (for example a decay positron) still counts, every particle that reaches the decision time is held back until all particles before that time have been tracked; then the trigger decides and the held particles continue. Arming should come from the primary (or a particle tracked before the field matters), which is the case for one beam particle per event.
- **A field switched on instantly** (no `time=`) is a jump in time; the integration step across it is accurate to about 1e-4 mm. Pulses from a time profile are continuous.
- **Output:** the `TriggerOutput` tree (see "Output") and, per trigger, the numbers of armed, fired and vetoed events in the run log and `metadata.json`.

## Output (accrun)

`DetectorOutput.root` holds these trees:

- `VirtualOutput`: one row per crossing of a virtual detector, recorded when a step ends on a boundary:
  - `EventID, DetName, TrackID, ParticleID, DetectorID`;
  - `Ekin,MeV` (pre-step), `Time,us`, `pos_*,mm`, `mom_*,MeV/c`, `s_*` (spin), all post-step.
- `DetectorOutput`: energy deposits in `sensitive=edep` volumes. Consecutive steps of the same track and particle in the same volume within 1 ns and 1 mm are merged:
  - `EventID, DetName, TrackID, ParticleID, DetectorID`;
  - `Edep` (keV), `Time` (µs), `pos_*` (mm), `mom_*` (MeV/c).
- `TriggerOutput` (when the file has triggers): one row per event and armed trigger:
  - `EventID, Trigger, Fired, Vetoed`;
  - `StartTime,us`, `StartPart`, `StartTrackID`, `StartParticleID`: when, where and by which particle it was armed;
  - `VetoTime,us` (−1 without a veto), `VetoPart`, `VetoTrackID`, `VetoParticleID`.
- `DecayOutput` (`output decays=`, default `mu+,mu-`): one row per decay of those particles, in flight or at rest (the step that a decay process ends):
  - `EventID, TrackID, ParticleID`, `DetName` (the part it decayed in), `AtRest` (1: it had stopped);
  - `Time,us`, `pos_*,mm`, and just before the decay `mom_*,MeV/c` and `s_*` (spin);
  - `DaughterID` (PDG code of the most energetic charged daughter, e.g. the e+ of a mu+; 0 if none), its `dmom_*,MeV/c` and `dEkin,MeV`.
- `SeedOutput` (`output seeds=1`): `EventID, Seed1, Seed2`, the seeds each event was simulated with (see "Seeds").
- `DetName` is the Accelotl part name. `DetectorID` is its index.
- `EventID` is the beam file's EventID (with a gun: the event number, counted from `--event-offset`).

### Seeds

Every event is seeded on its own, from the run seed and its EventID: `Seed1, Seed2` = the lowest 31 bits (made odd) of `a = SplitMix64(SplitMix64(seed) + EventID)` and of `SplitMix64(a)`, set with `G4Random::setTheSeeds` before the event's primaries. When a beam file repeats an EventID (one line is one event), its n-th repeat uses `SplitMix64(a + n)` instead of `a`. So an event depends only on the run seed and its EventID:

- the same `seed` gives the same events with any number of threads;
- a large run can be split into jobs (`--event-offset`, same `--seed`) that together give exactly the events of one run;
- any event can be re-simulated alone, with all its trajectories (`--event ID`, same `--seed`).

### Running without the GUI

`./acc run FILE.acc` simulates without the GUI (the GUI is only for building and checking the model). For large runs:

```sh
./acc run model.acc --events 1000000 --threads 32 --tracks 0     # no trajectories for the GUI
# the same run as 4 jobs (e.g. on a cluster): same seed, consecutive offsets, one directory each
./acc run model.acc --seed 42 --events 250000 --event-offset 0      --output out/job0
./acc run model.acc --seed 42 --events 250000 --event-offset 250000 --output out/job1   # ...
# one event again, with all its trajectories (seed from the run's metadata.json), into <run>/replay_ID
./acc run model.acc --output out/job1 --event 312345
```

On a machine without Python, run the runner on the package directly (`.accelotl/run/<file>/`, written by `./acc run` or the GUI): `accrun PACKAGE [--events N] [--threads N] [--seed N] [--output DIR] [--tracks N] [--event-offset N | --event ID]`. With a beam file, `--event-offset N` starts at its N-th particle.

`metadata.json` records the Geant4 version, physics list, threads, seed and seeding, events, event offset (and the replayed EventID, for a replay), timings, the `.acc` file and its checksum, how many mesh facets Geant4 rejected (should be 0), the trigger counts, the number of decays recorded, and how many stuck tracks were killed (should be 0). A geometry check (no events) writes the same record to `check.json` instead, and leaves the last run's `metadata.json` and trajectories alone.

`tracks/thread_N.txt` holds the trajectories of the first `run tracks=N` events, for the GUI: a line `T event EventID TrackID PDG points charge name` (charge in e, the Geant4 particle name), then one `x y z` line (mm) per step point.

**Stuck tracks.** A track that takes 10,000 consecutive steps shorter than 1 nm (less than 10 µm in all) is killed, and reported in the run log (the first 20, with event, particle, place and process) and in `metadata.json` (`stuck_tracks_killed`). This happens, for example, to a ~0 eV electron in matter with a strong E field: it gains from the field what it loses by ionisation, creeps on by picometres per step, and would otherwise never finish. Normal tracks never come close to this.
