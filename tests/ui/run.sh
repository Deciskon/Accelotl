#!/bin/sh
# Headless GUI tests: the real ui/ code in jsdom (WebGL stubbed; picking is real three.js math),
# against a server on a THROWAWAY .acc (the review-flow test writes to it).
#   cd tests/ui && npm install && ./run.sh
set -e
here=$(cd "$(dirname "$0")" && pwd); root=$(cd "$here/../.." && pwd)
work="$here/work"; mkdir -p "$work"          # kept between runs: its .accelotl/cache saves the CAD meshing
port=${ACCELOTL_TEST_PORT:-8799}
write_fixture() {
rm -rf "$work/imports"            # files dropped by the edit-mode test
cat > "$work/t.acc" <<ACC
# throwaway test file (rewritten before every test)
param L=100
world material=G4_Galactic
material Scint density=1.032 elements=C:9,H:10
part plate box size=60,150,0.05 material=Scint position=0,0,\$L*2.5 rotation=Y(-37.5)
part pipe tubs rIn=10 rOut=12 length=\$L material=G4_Al color=0.9,0.2,0.2
import "$work/demo/demo.step" name=trk material=G4_Al cad=https://cad.onshape.com/documents/D1/w/W1/e/E1
ACC
}
[ -f "$work/demo/demo.step" ] || "$root/acc" example "$work/demo" > /dev/null     # the CAD fixture
write_fixture
# no Onshape keys and a private HOME: the Onshape buttons can only report that (never a real request)
# a private HOME and project list (ACCELOTL_HOME: inside a container the default list is next to the repository)
export ACCELOTL_HOME="$work/home/.config/accelotl"
mkdir -p "$work/home"; rm -f "$ACCELOTL_HOME/projects.json"       # a fresh project list
env -u ACCELOTL_ONSHAPE_ACCESS_KEY -u ACCELOTL_ONSHAPE_SECRET_KEY HOME="$work/home" "$root/acc" gui "$work/t.acc" --no-browser --port "$port" > "$work/server.log" 2>&1 &
server=$!
trap 'kill $server 2>/dev/null || true' EXIT     # the server may have stopped already (set -e would make that a failure)
i=0; until curl -s -o /dev/null "http://127.0.0.1:$port/"; do i=$((i+1)); [ $i -gt 300 ] && { echo "server did not start"; cat "$work/server.log"; exit 1; }; sleep 1; done
status=0
# the projects test (last: it switches the server to other projects): a folder with two projects
write_projects() {
rm -rf "$work/projects"
mkdir -p "$work/projects/alpha" "$work/projects/beta"
printf '# Alpha: two boxes for the projects test\nworld material=G4_Galactic\npart a1 box size=10,10,10 material=G4_Al\npart a2 box size=10,10,10 material=G4_Al position=0,0,20\n' > "$work/projects/alpha/alpha.acc"
printf '# Beta\nworld material=G4_Galactic\npart b1 tubs rOut=5 length=10 material=G4_Cu\n' > "$work/projects/beta/beta.acc"
mkdir -p "$work/projects/inputs"                             # a field map and two beam files to add to a project
{ echo "Grid Output Min: [-50mm -50mm -50mm] Max: [50mm 50mm 50mm] Grid Size: [50mm 50mm 50mm]"
  echo 'Vector data "Smooth(B_Vector)" # Field: tesla # Length: mm'
  for x in -50 0 50; do for y in -50 0 50; do for z in -50 0 50; do echo "$x $y $z 0 0 0.1"; done; done; done; } > "$work/projects/inputs/map.fld"
printf '#BLTrackFile\n0 0 -50 0 0 28 0 -13 1 1 0 1\n' > "$work/projects/inputs/b1.txt"
printf '0 0 -40 0 0 28 0 -13 1 1 0 1\n' > "$work/projects/inputs/b2.txt"
# a STEP file that names materials, made by Accelotl's own export: two aluminium parts and a copper one
mkdir -p "$work/matsrc"; rm -rf "$work/matsrc/exports"
printf 'world material=G4_Galactic\npart al1 box size=10,10,10 material=G4_Al\npart al2 box size=10,10,10 material=G4_Al position=20,0,0\npart cu1 tubs rOut=5 length=10 material=G4_Cu position=40,0,0\n' > "$work/matsrc/m.acc"
"$root/acc" export "$work/matsrc/m.acc" --format step > /dev/null && cp "$work/matsrc"/exports/m-*.step "$work/projects/inputs/mats.step"
rm -rf "$work/g4src"; mkdir -p "$work/g4src/parts"           # a G4beamline input with a .tess file next to it
printf 'v 0 0 0\nv 10 0 0\nv 0 10 0\nv 0 0 10\nf 1 3 2\nf 1 2 4\nf 1 4 3\nf 2 3 4\n' > "$work/g4src/parts/tet.tess"
printf 'physics QGSP_BERT\ntubs Pipe innerRadius=10 outerRadius=12 length=100 material=Al\ntessellatedsolid Tet file=parts/tet.tess material=Cu\nbox B width=1 height=1 length=1 material=Cu\nplace Pipe z=0\nplace Tet x=50 z=0\nplace B x=30 z=0\n' > "$work/g4src/model.g4bl"
}
for t in review_flow selection_measure edit_mode projects; do
    write_fixture; [ $t = projects ] && write_projects; sleep 3      # the server notices the rewritten file
    echo "== $t"; node "$here/$t.test.js" "http://127.0.0.1:$port" "$root/ui" < /dev/null || status=1
done
kill $server 2>/dev/null; wait $server 2>/dev/null || true
pkill -f "[a]ccelotl gui $work/" 2>/dev/null || true             # instances the projects test opened in new tabs

# the Geant4 panel (needs the runner: ./acc build): a small geometry with a planted 1 mm overlap
if [ -n "$(ls "$root"/runner/build/*/accrun "$root"/runner/build/accrun 2>/dev/null)" ]; then
    mkdir -p "$work/run"
    # a small field map: B = (0, 0, 0.1 + 0.001 x) T on a 3x3x3 grid, -50..50 mm
    { echo "Grid Output Min: [-50mm -50mm -50mm] Max: [50mm 50mm 50mm] Grid Size: [50mm 50mm 50mm]"
      echo 'Vector data "Smooth(B_Vector)" # Field: tesla # Length: mm'
      for x in -50 0 50; do for y in -50 0 50; do for z in -50 0 50; do echo "$x $y $z 0 0 $(awk "BEGIN{print 0.1+0.001*$x}")"; done; done; done
    } > "$work/run/map.fld"
    cat > "$work/run/run.acc" <<ACC
world material=G4_Galactic
part blockA box size=20,20,20 material=G4_Al position=0,0,100
part blockB box size=20,20,20 material=G4_Cu position=0,0,119       # 1 mm overlap with blockA
part pipe tubs rIn=10 rOut=12 length=150 material=G4_Al
virtualdetector vd tubs rOut=40 length=0.01 position=0,0,82     # between the pipe end (75) and blockA (90)
beam particle=mu+ momentum=28 position=0,0,-90 direction=0,0,1
run events=1000 threads=2 seed=1 tracks=10
field solenoid uniform B=0,0,1.5 size=100,100,300
fieldmap grad file=map.fld position=0,0,100
ACC
    "$root/acc" gui "$work/run/run.acc" --no-browser --port "$port" > "$work/run/server.log" 2>&1 &
    server=$!
    i=0; until curl -s -o /dev/null "http://127.0.0.1:$port/"; do i=$((i+1)); [ $i -gt 60 ] && { echo "server did not start"; exit 1; }; sleep 1; done
    echo "== run_panel"; node "$here/run_panel.test.js" "http://127.0.0.1:$port" "$root/ui" < /dev/null || status=1
else
    echo "== run_panel skipped: the runner is not built (./acc build)"
fi
exit $status
