"""Multi-Beam Mode with Geant4: every event from one of several beams (two files, one in cm and placed, and a particle
gun), drawn with percent=. Checked: the shares (within 5 standard deviations), every source where its beam line puts
it, the same events with 1 and 4 threads, two jobs (--event-offset) = one run, a replayed event = the original, and
beam_mixture.csv (EventID -> source)."""
import collections
import contextlib
import csv
import io
import math
import os
import random
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from accelotl import cli, runner  # noqa: E402
from test_triggers import rows  # noqa: E402

ACCRUN = runner.accrun_path()
ACC = """world material=G4_Galactic
virtualdetector vd tubs rOut=100 length=0.01 position=0,0,100
beam file=a.txt position=0,0,-50 percent=50 enabled=1
beam file=b.txt position=0,30,-50 percent=30 enabled=1
# beam file=c.txt enabled=0 percent=40
beam particle=mu+ momentum=28 position=0,-30,-50 direction=0,0,1 percent=20 enabled=1
physics FTFP_BERT
run events=2000 threads=1 seed=7 tracks=0
output format=csv
"""


@unittest.skipUnless(ACCRUN, "the runner is not built (./acc build)")
class MultiBeam(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d = tempfile.mkdtemp()
        r = random.Random(1)
        with open(os.path.join(cls.d, "a.txt"), "w") as f:          # e+ around the axis
            f.write("#BLTrackFile\n")
            for k in range(1, 3001):
                f.write(f"{r.uniform(-1, 1)} {r.uniform(-1, 1)} 0 0 0 28 0 -11 {k} 1 0 1\n")
        with open(os.path.join(cls.d, "b.txt"), "w") as f:          # mu-, positions in cm (all at 0 here)
            f.write("#cm\n")
            for k in range(1, 3001):
                f.write(f"0 0 0 0 0 28 0 13 {k + 100000} 1 0 1\n")
        cls.acc = os.path.join(cls.d, "m.acc")
        with open(cls.acc, "w") as f:
            f.write(ACC)
        cls.acc_cmd(["run", cls.acc])
        cls.acc_cmd(["run", cls.acc, "--threads", "4", "--output", os.path.join(cls.d, "t4")])
        cls.acc_cmd(["run", cls.acc, "--events", "1200", "--output", os.path.join(cls.d, "j1")])
        cls.acc_cmd(["run", cls.acc, "--events", "800", "--event-offset", "1200", "--output", os.path.join(cls.d, "j2")])
        cls.acc_cmd(["run", cls.acc, "--event", "5"])

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.d, ignore_errors=True)

    @staticmethod
    def acc_cmd(args):
        with contextlib.redirect_stdout(io.StringIO()):
            assert cli.main(args) in (0, None), args

    def vd(self, out):
        return sorted(tuple(sorted(r.items())) for r in rows(out, "VirtualOutput"))

    def test_shares_sources_and_map(self):
        out = os.path.join(self.d, "results", "m")
        with open(os.path.join(out, "beam_mixture.csv")) as f:
            m = list(csv.DictReader(l for l in f if not l.startswith("#")))
        self.assertEqual([int(r["EventID"]) for r in m], list(range(1, 2001)))
        n = collections.Counter(r["Source"] for r in m)
        for src, p in (("1", 0.5), ("2", 0.3), ("3", 0.2)):
            self.assertLess(abs(n[src] - 2000 * p), 5 * math.sqrt(2000 * p * (1 - p)), (src, n))
        # the files are read in order: source 2's events are b.txt's EventIDs 100001, 100002, ...
        self.assertEqual([int(r["SourceEventID"]) for r in m if r["Source"] == "2"][:3], [100001, 100002, 100003])
        by = collections.defaultdict(list)          # PDG id -> y at the detector: each source where its line puts it
        for r in rows(out, "VirtualOutput"):
            by[int(float(r["ParticleID"]))].append(float(r["pos_y,mm"]))
        self.assertAlmostEqual(sum(by[13]) / len(by[13]), 30.0, delta=1e-6)      # b.txt: position 0,30,-50
        self.assertAlmostEqual(sum(by[-13]) / len(by[-13]), -30.0, delta=1e-6)   # the gun
        self.assertLess(abs(sum(by[-11]) / len(by[-11])), 0.1)                      # a.txt around the axis
        for pdg, src in ((13, "2"), (-13, "3"), (-11, "1")):       # one hit per event (a muon may decay on the way: rare)
            self.assertTrue(n[src] - 3 <= len(by[pdg]) <= n[src], (pdg, len(by[pdg]), n[src]))

    def test_threads_jobs_and_replay(self):
        one = self.vd(os.path.join(self.d, "results", "m"))
        self.assertEqual(one, self.vd(os.path.join(self.d, "t4")))
        self.assertEqual(one, sorted(self.vd(os.path.join(self.d, "j1")) + self.vd(os.path.join(self.d, "j2"))))
        rep = self.vd(os.path.join(self.d, "results", "m", "replay_5"))
        self.assertEqual(rep, [r for r in one if dict(r)["EventID"] == "5"])
        self.assertTrue(rep)


if __name__ == "__main__":
    unittest.main()
