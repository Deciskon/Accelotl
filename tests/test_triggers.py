"""Triggers: a field switched on t0 after a particle hits a start part, unless a veto part is hit within the window.

Checked against analytic motion (a muon in a field that switches on mid-flight), the veto window, the causal
decision (a veto by a secondary that Geant4 tracks after its parent), threads, the probe and the compiler.
Needs the runner (./acc build); the runner tests are skipped otherwise.
"""
import glob
import math
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from accelotl import compiler, fields, package, runner  # noqa: E402
from test_fields import read_csv_ntuple  # noqa: E402

ACCRUN = runner.accrun_path()
P, M = 28.0, 105.6583755                    # mu+ momentum (MeV/c) and mass (MeV)
V = P / math.hypot(P, M) * 299.792458        # its speed (mm/ns)
R = P / 299.792458 * 1000                    # its radius in 1 T (mm)

# a mu+ along +z from z = -100; a 1 um plate at z = -50 arms the trigger; a 1 T field (everywhere) switches on
# t0 after that; a virtual detector at z = 40 (hits are recorded on its far face, z = 40.0005)
BASE = """world material=G4_Galactic size=600,600,400
part Gate box size=40,40,0.001 material=G4_Galactic position=0,0,-50
virtualdetector VD box size=500,500,0.001 position=0,0,40
beam particle=mu+ momentum=28 position=0,0,-100 direction=0,0,1
physics FTFP_BERT
output format=csv
tracking deltaOneStep=1e-5 deltaChord=0.001 epsMax=1e-9 epsMin=1e-12
"""
T_GATE = (-50 - 0.0005 + 100) / V            # when the muon hits the gate (ns)
# Geant4's CSV writer prints 6 significant digits: x = -15.55 mm is known to +-5e-5 mm only; the field switching on
# within a step adds ~3e-5 mm (depends on where the steps end, i.e. on the event's random numbers)
X_TOL = 1e-4


def x_at_vd(t0):
    """the analytic x of the muon at the detector when the field switches on t0 after the gate"""
    z_on = -50.0005 + t0 * V
    dz = 40.0005 - z_on
    return -(R - math.sqrt(R * R - dz * dz)), dz


def rows(out, name):
    """a CSV tree: one file, or one per thread (_t0, _t1, ...) with several threads; [] if absent"""
    files = sorted(glob.glob(os.path.join(out, f"DetectorOutput_nt_{name}.csv")) + glob.glob(os.path.join(out, f"DetectorOutput_nt_{name}_t*.csv")))
    out_rows = []
    for f in files:
        d = os.path.dirname(f)
        tmp = os.path.join(d, ".one")
        os.makedirs(tmp, exist_ok=True)
        shutil.copy(f, os.path.join(tmp, f"DetectorOutput_nt_{name}.csv"))
        out_rows += read_csv_ntuple(tmp, name)
    return out_rows


class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def model(self, text):
        path = os.path.join(self.d, "t.acc")
        with open(path, "w") as f:
            f.write(text)
        m, _ = compiler.compile_file(path)
        return m, path, [d.message for d in m.diagnostics if d.severity == "error"]

    def run_acc(self, text):
        m, path, errs = self.model(text)
        self.assertEqual(errs, [])
        pkg, out = package.write_package(m, path, text)
        lines = []
        self.assertEqual(runner.run(runner.command(pkg), on_line=lines.append), 0, "\n".join(lines[-15:]))
        return out, lines

    def outputs(self, out):
        return rows(out, "VirtualOutput"), rows(out, "TriggerOutput")


@unittest.skipUnless(ACCRUN, "accrun not built (./acc build)")
class Runs(Base):
    def test_field_switches_on_t0_after_the_particle_hits_the_start_part(self):
        out, lines = self.run_acc(BASE + "trigger k start=Gate\nfield kick uniform B=0,1,0 trigger=k t0=0.5\nrun events=1 threads=1 seed=7 tracks=1\n")
        vd, trig = self.outputs(out)
        self.assertEqual(len(trig), 1)
        t = trig[0]
        self.assertEqual((t["Trigger"], t["Fired"], t["Vetoed"], t["StartPart"], t["StartTrackID"], t["StartParticleID"]),
                         ("k", "1", "0", "Gate", "1", "-13"))
        self.assertAlmostEqual(float(t["StartTime,us"]) * 1000, T_GATE, delta=5e-6)       # the moment it hits the gate
        self.assertEqual(float(t["VetoTime,us"]), -1)
        # straight until T_GATE + t0, then the circle of radius R (bending towards -x for mu+ in +y)
        x, dz = x_at_vd(0.5)
        h = min((r for r in vd if r["ParticleID"] == "-13" and r["DetName"] == "VD"), key=lambda r: float(r["Time,us"]))
        self.assertAlmostEqual(float(h["pos_x,mm"]), x, delta=X_TOL)
        self.assertAlmostEqual(float(h["mom_x,MeV/c"]) / float(h["mom_z,MeV/c"]), -math.tan(math.asin(dz / R)), delta=1e-5)
        arc = R * math.asin(dz / R)
        self.assertAlmostEqual(float(h["Time,us"]) * 1000, T_GATE + 0.5 + arc / V, delta=1e-5)
        self.assertTrue(any("trigger k: armed in 1 events, fired 1, vetoed 0" in l for l in lines))

    def test_a_veto_within_the_window_keeps_the_field_off(self):
        # the veto plate at z = -30 is reached 20 mm / V = 0.26 ns after the gate
        veto = "part Veto box size=40,40,0.001 material=G4_Galactic position=0,0,-30\n"
        out, _ = self.run_acc(BASE + veto + "trigger k start=Gate veto=Veto window=0.4\n"
                              "field kick uniform B=0,1,0 trigger=k t0=0.5\nrun events=1 threads=1 seed=7\n")
        vd, trig = self.outputs(out)
        t = trig[0]
        self.assertEqual((t["Fired"], t["Vetoed"], t["VetoPart"], t["VetoTrackID"], t["VetoParticleID"]), ("0", "1", "Veto", "1", "-13"))
        self.assertAlmostEqual(float(t["VetoTime,us"]) * 1000, (-30 - 0.0005 + 100) / V, delta=5e-6)
        h = next(r for r in vd if r["ParticleID"] == "-13")
        self.assertEqual(float(h["pos_x,mm"]), 0.0)                                # never bent
        # the same plate reached after a 0.2 ns window does not count: the field fires as without it
        out, _ = self.run_acc(BASE + veto + "trigger k start=Gate veto=Veto window=0.2\n"
                              "field kick uniform B=0,1,0 trigger=k t0=0.5\nrun events=1 threads=1 seed=7\n")
        vd, trig = self.outputs(out)
        self.assertEqual((trig[0]["Fired"], trig[0]["Vetoed"]), ("1", "0"))
        h = min((r for r in vd if r["ParticleID"] == "-13"), key=lambda r: float(r["Time,us"]))
        self.assertAlmostEqual(float(h["pos_x,mm"]), x_at_vd(0.5)[0], delta=X_TOL)
        # and a veto by another particle type does not count either (vetoParticle defaults to particle=)
        out, _ = self.run_acc(BASE + veto + "trigger k start=Gate veto=Veto window=0.4 vetoParticle=e+\n"
                              "field kick uniform B=0,1,0 trigger=k t0=0.5\nrun events=1 threads=1 seed=7\n")
        self.assertEqual(self.outputs(out)[1][0]["Fired"], "1")

    def test_without_arming_the_field_stays_off(self):
        out, lines = self.run_acc(BASE + "part Aside box size=10,10,1 material=G4_Galactic position=100,0,-50\n"
                                  "trigger k start=Aside\nfield kick uniform B=0,1,0 trigger=k t0=0\nrun events=2 threads=1 seed=7\n")
        vd, trig = self.outputs(out)
        self.assertEqual(trig, [])
        self.assertEqual([float(r["pos_x,mm"]) for r in vd if r["ParticleID"] == "-13"], [0.0, 0.0])
        self.assertTrue(any("trigger k: armed in 0 events, fired 0, vetoed 0" in l for l in lines))

    def test_the_decision_is_causal_for_secondaries(self):
        # The mu+ arms the trigger at the gate and stops in a plastic block, the veto part for e+ (window 2197 ns, one
        # lifetime). Its decay e+ starts inside the block, so it vetoes if the muon decays within the window. A triggered
        # B field switches on at the end of the window. Geant4 tracks the e+ after the muon has ended, so:
        #  - decay within the window: vetoed, and the e+ must fly straight (equal directions on two detector shells);
        #  - decay later: the trigger must fire BEFORE the e+ is tracked (it is held back until then) and the e+ is bent.
        text = """world material=G4_Galactic size=200,200,240
part Gate box size=20,20,0.001 material=G4_Galactic position=0,0,-50
part Block box size=10,10,10 material=G4_PLASTIC_SC_VINYLTOLUENE
virtualdetector Shell1 sphere rIn=29.999 rOut=30
virtualdetector Shell2 sphere rIn=59.999 rOut=60
trigger k start=Gate veto=Block window=2197 vetoParticle=e+
field push uniform B=0,0.1,0 trigger=k t0=2197
beam particle=mu+ momentum=28 position=0,0,-100 direction=0,0,1
physics FTFP_BERT
run events=40 threads=1 seed=11
output format=csv
"""
        out, _ = self.run_acc(text)
        vd, trig = self.outputs(out)
        self.assertEqual(len(trig), 40)
        hits = {}
        for r in vd:
            if r["ParticleID"] == "-11":
                hits.setdefault((r["EventID"], r["TrackID"]), {})[r["DetName"]] = r
        def direction(r):
            p = [float(r[f"mom_{c},MeV/c"]) for c in "xyz"]
            n = math.sqrt(sum(c * c for c in p))
            return [c / n for c in p]
        seen = {"0": 0, "1": 0}
        for t in trig:
            ev = t["EventID"]
            tracks = [h for (e, _), h in hits.items() if e == ev and "Shell1" in h and "Shell2" in h]
            if not tracks:
                continue                                    # e.g. the e+ annihilated in the block
            a, b = direction(tracks[0]["Shell1"]), direction(tracks[0]["Shell2"])
            bend = math.acos(max(-1.0, min(1.0, sum(x * y for x, y in zip(a, b)))))
            if t["Vetoed"] == "1":
                self.assertEqual((t["VetoParticleID"], t["Fired"]), ("-11", "0"))
                self.assertNotEqual(t["VetoTrackID"], "1")            # a secondary vetoed
                self.assertLess(bend, 1e-5, f"event {ev}: vetoed, but the e+ was bent by {bend}")
            else:
                self.assertEqual(t["Fired"], "1")
                self.assertGreater(bend, 1e-4, f"event {ev}: fired, but the e+ flew straight")   # 30 mm in 0.1 T: ~0.02 rad
            seen[t["Vetoed"]] += 1
        self.assertGreater(seen["0"], 3)
        self.assertGreater(seen["1"], 3)

    def test_threads_give_the_same_decisions(self):
        out, _ = self.run_acc(BASE + "trigger k start=Gate\nfield kick uniform B=0,1,0 trigger=k t0=0.5\nrun events=16 threads=4 seed=3\n")
        vd, trig = self.outputs(out)
        self.assertEqual(len(trig), 16)
        self.assertEqual({(t["Fired"], t["StartTime,us"]) for t in trig}, {("1", trig[0]["StartTime,us"])})
        first = {}                                          # the first crossing per event (the muon keeps circling in the field)
        for r in vd:
            if r["ParticleID"] == "-13" and r["TrackID"] == "1":
                if r["EventID"] not in first or float(r["Time,us"]) < float(first[r["EventID"]]["Time,us"]):
                    first[r["EventID"]] = r
        xs = [float(r["pos_x,mm"]) for r in first.values()]
        self.assertGreaterEqual(len(xs), 15)                # a muon may decay in flight
        # a constant field switched on at once is a jump in time: the integration step across it is good to ~1e-4 mm,
        # and where it falls varies a little between events (Geant4 also samples step limits in the near-vacuum)
        for x in xs:
            self.assertAlmostEqual(x, x_at_vd(0.5)[0], delta=2e-4)


@unittest.skipUnless(ACCRUN, "accrun not built (./acc build)")
class Probe(Base):
    def test_probe_time_counts_from_the_trigger(self):
        with open(os.path.join(self.d, "pulse.txt"), "w") as f:
            f.write("-10 20 1\n-10 0\n0 0\n10 1\n20 0\n")
        m, path, errs = self.model("part G box size=1,1,1 material=G4_Galactic\ntrigger k start=G\n"
                                   "field a uniform B=0,0,2 trigger=k t0=5\nfield b uniform B=0,0,1 trigger=k t0=5 time=pulse.txt\n")
        self.assertEqual(errs, [])
        d, key = package.write_probe_package(m, path)
        prober = fields.Prober()
        try:
            v = prober.probe(d, key, [[0, 0, 0, 4], [0, 0, 0, 6], [0, 0, 0, 10], [0, 0, 0, 15]])
        finally:
            prober.close()
        self.assertEqual([round(x[2], 9) for x in v], [0.0, 2.1, 2.5, 3.0])     # a: on from 5 ns; b: I(t - 5)


class Compiler(Base):
    def errors(self, text):
        return self.model("part G box size=1,1,1 material=G4_Galactic\npart V box size=1,1,1 material=G4_Galactic position=5,0,0\n" + text)[2]

    def test_valid_triggers(self):
        m, _, errs = self.model("part Gate1 box size=1,1,1 material=G4_Galactic\npart Gate2 box size=1,1,1 material=G4_Galactic position=3,0,0\n"
                                "part V box size=1,1,1 material=G4_Galactic position=5,0,0\nparam who=mu+\n"
                                "trigger k start=Gate* veto=V window=10 particle=$who,pi+ vetoParticle=charged\n"
                                "field f uniform B=0,0,1 trigger=k t0=10\n")
        self.assertEqual(errs, [])
        t = m.triggers[0]
        self.assertEqual((t["start"], t["veto"], t["window"], t["particle"], t["vetoParticle"]), (["Gate1", "Gate2"], ["V"], 10.0, ["mu+", "pi+"], ["charged"]))
        self.assertEqual(m.fields[0]["trigger_index"], 0)

    def test_mistakes_are_errors(self):
        cases = {
            "trigger k veto=V window=1\n": "start=",
            "trigger k start=Nope\n": "matches no",
            "trigger k start=G veto=V\n": "needs window=",
            "trigger k start=G vetoParticle=e+\n": "without veto=",
            "trigger k start=G window=-1\n": ">= 0",
            "trigger k start=G,V veto=V window=1\n": "both a start and a veto",
            "trigger k start=G\ntrigger k start=V\n": "already used",
            "field f uniform B=0,0,1 trigger=nope\n": "no trigger named",
            "trigger k start=G veto=V window=10\nfield f uniform B=0,0,1 trigger=k t0=5\n": "before the trigger's decision",
            "trigger k start=G bogus=1\n": "no attribute 'bogus'",
        }
        for text, expect in cases.items():
            errs = self.errors(text)
            self.assertTrue(any(expect in e for e in errs), f"{text!r}: {errs}")

    def test_a_time_profile_counts_from_its_first_nonzero_current(self):
        # zero current until 0 ns, rising after: the field can only be on from t0 + 0 (not t0 + t_min = t0 - 88.5)
        with open(os.path.join(self.d, "p.txt"), "w") as f:
            f.write("-88.5 20 0.5\n-88.5 -0.0\n-10 0\n0 0\n10 0.5\n20 1\n")
        self.assertEqual(self.errors("trigger k start=G veto=V window=10\nfield f uniform B=0,0,1 trigger=k t0=10 time=p.txt\n"), [])
        errs = self.errors("trigger k start=G veto=V window=10\nfield f uniform B=0,0,1 trigger=k t0=9 time=p.txt\n")
        self.assertTrue(any("at least 10 ns" in e for e in errs), errs)


if __name__ == "__main__":
    unittest.main()
