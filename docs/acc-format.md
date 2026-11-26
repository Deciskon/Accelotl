# The `.acc` language (Accelotl input files)

One statement per line: `command [positional ...] [key=value ...]`.

- `#` starts a comment (outside double quotes); a trailing `\` continues a statement on the next line.
- Values with spaces are double-quoted (`import "my parts/a.step"`). Parentheses may hold commas (`rotation=Y(-30),Z(1)`), but no spaces outside quotes.
- **Units:** lengths in mm, angles in degrees, energies in MeV, times in ns, fields in tesla.
- **Parameters:** `$name` or `${name}` is replaced by the parameter's text before evaluation, as in G4beamline.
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
| `world material=G4_Galactic [size=x,y,z] [margin=50]` | the world volume (default `G4_Galactic`, sized from the geometry) |
| `material NAME density=g/cm3 elements=C:9,H:10` | a material by atom counts |
| `material NAME density=g/cm3 fractions=G4_Al:0.95,Si:0.05` | a material by mass fractions (NIST materials or elements; must sum to 1) |
| `part NAME SHAPE ... material= [position=] [rotation=] [color=] [enabled=0] [sensitive=edep]` | a primitive solid placed in the world; `sensitive=edep` records energy deposits (`DetectorOutput`) |
| `virtualdetector NAME SHAPE ...` | a virtual detector (material defaults to the world's); every crossing goes to `VirtualOutput` |
| `import FILE [name=] [tol=0.01] [angtol=20] [mode=auto\|exact\|mesh] [material=] [color=] [position=] [rotation=] [units=mm] [sha=] [cad=URL]` | a STEP (`.step`/`.stp`) or STL file |
| `override PATTERN key=value ...` | settings for imported parts: `material color mode tol angtol offset rotate enabled sensitive` |
| `fieldmap NAME file= [scale=] [position=] [rotation=]` | a field map (milestone 3: read by the runner) |
| `beam file= [first=] [last=] [scale=1]` | primaries from a G4beamline BLTrackFile: `x y z Px Py Pz t PDGid EventID TrackID ParentID Weight [Sx Sy Sz]`, mm (or a `#cm`/`#m` unit line) and MeV/c; `first`/`last` select EventIDs; `scale` multiplies the momenta |
| `beam particle=mu+ momentum=28 \| energy=… [position=] [direction=]` | or a particle gun (momentum in MeV/c, or kinetic energy in MeV) |
| `physics LIST [stepmax=mm]` | a Geant4 reference physics list by name (default `FTFP_BERT`); `stepmax` limits the step in every volume |
| `run [events=1000] [threads=1] [seed=] [tracks=20]` | `tracks`: trajectories of the first N events are kept for the GUI; without `seed` a random one is used and recorded |
| `output [dir=results/<file>] [virtual=1] [edep=1]` | where `DetectorOutput.root` (trees `VirtualOutput`, `DetectorOutput`), `metadata.json`, `overlaps.json` and `tracks/` go |

An unknown command or attribute is an **error**, never silently ignored.

### Shapes for `part` / `virtualdetector`

| shape | keys (full lengths, as in G4beamline) |
|---|---|
| `box` | `size=x,y,z` |
| `tubs` | `rOut= length= [rIn=0] [phi0=0] [dphi=360]` |
| `cons` | `rOut1= rOut2= length= [rIn1=0] [rIn2=0] [phi0] [dphi]` |
| `sphere` | `rOut= [rIn=0] [phi0] [dphi] [theta0=0] [dtheta=180]` |
| `polycone` | `z=z1,z2,... rOut=r1,r2,... [rIn=...] [phi0] [dphi]` |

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
- **`sha=`** pins the file. If the file changes (for example after a re-export from CAD), the compile fails until the change has been reviewed (CAD tab → Compare → Use the new version → review the new `sha=`).
- **`units=`** is for STL files only (STL carries no unit). STEP units are converted to mm automatically.

## Output (accrun)

`DetectorOutput.root` holds two trees:

- `VirtualOutput`: one row per crossing of a virtual detector, recorded when a step ends on a boundary:
  - `EventID, DetName, TrackID, ParticleID, DetectorID`;
  - `Ekin,MeV` (pre-step), `Time,us`, `pos_*,mm`, `mom_*,MeV/c`, `s_*` (spin), all post-step.
- `DetectorOutput`: energy deposits in `sensitive=edep` volumes. Consecutive steps of the same track and particle in the same volume within 1 ns and 1 mm are merged:
  - `EventID, DetName, TrackID, ParticleID, DetectorID`;
  - `Edep` (keV), `Time` (µs), `pos_*` (mm), `mom_*` (MeV/c).
- `DetName` is the Accelotl part name. `DetectorID` is its index.
- `EventID` is the beam file's EventID (with a gun: the Geant4 event number).

`metadata.json` records the Geant4 version, physics list, threads, seed, events, timings, the `.acc` file and its checksum, and how many mesh facets Geant4 rejected (should be 0).
