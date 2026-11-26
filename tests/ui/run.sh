#!/bin/sh
# Headless GUI tests: the real ui/ code in jsdom (WebGL stubbed; picking is real three.js math),
# against a server on a THROWAWAY .acc (the review-flow test writes to it).
#   cd tests/ui && npm install && ./run.sh
set -e
here=$(cd "$(dirname "$0")" && pwd); root=$(cd "$here/../.." && pwd)
work="$here/work"; mkdir -p "$work"          # kept between runs: its .accelotl/cache saves the CAD meshing
port=${ACCELOTL_TEST_PORT:-8799}
write_fixture() {
cat > "$work/t.acc" <<ACC
# throwaway test file (rewritten before every test)
param L=100
world material=G4_Galactic
material Scint density=1.032 elements=C:9,H:10
part plate box size=60,150,0.05 material=Scint position=0,0,\$L*2.5 rotation=Y(-37.5)
part pipe tubs rIn=10 rOut=12 length=\$L material=G4_Al
import "$work/demo/demo.step" name=trk material=G4_Al
ACC
}
[ -f "$work/demo/demo.step" ] || "$root/acc" example "$work/demo" > /dev/null     # the CAD fixture
write_fixture
"$root/acc" gui "$work/t.acc" --no-browser --port "$port" > "$work/server.log" 2>&1 &
server=$!
trap 'kill $server 2>/dev/null' EXIT
i=0; until curl -s -o /dev/null "http://127.0.0.1:$port/"; do i=$((i+1)); [ $i -gt 300 ] && { echo "server did not start"; cat "$work/server.log"; exit 1; }; sleep 1; done
status=0
for t in review_flow selection_measure; do
    write_fixture; sleep 3      # the server notices the rewritten file
    echo "== $t"; node "$here/$t.test.js" "http://127.0.0.1:$port" "$root/ui" < /dev/null || status=1
done
kill $server 2>/dev/null; wait $server 2>/dev/null || true

# the Geant4 panel (needs runner/build/accrun): a small geometry with a planted 1 mm overlap
if [ -x "$root/runner/build/accrun" ]; then
    mkdir -p "$work/run"
    cat > "$work/run/run.acc" <<ACC
world material=G4_Galactic
part blockA box size=20,20,20 material=G4_Al position=0,0,100
part blockB box size=20,20,20 material=G4_Cu position=0,0,119       # 1 mm overlap with blockA
part pipe tubs rIn=10 rOut=12 length=150 material=G4_Al
virtualdetector vd tubs rOut=40 length=0.01 position=0,0,82     # between the pipe end (75) and blockA (90)
beam particle=mu+ momentum=28 position=0,0,-90 direction=0,0,1
run events=1000 threads=2 seed=1 tracks=10
ACC
    "$root/acc" gui "$work/run/run.acc" --no-browser --port "$port" > "$work/run/server.log" 2>&1 &
    server=$!
    i=0; until curl -s -o /dev/null "http://127.0.0.1:$port/"; do i=$((i+1)); [ $i -gt 60 ] && { echo "server did not start"; exit 1; }; sleep 1; done
    echo "== run_panel"; node "$here/run_panel.test.js" "http://127.0.0.1:$port" "$root/ui" < /dev/null || status=1
else
    echo "== run_panel skipped: runner/build/accrun is not built (./acc build)"
fi
exit $status
