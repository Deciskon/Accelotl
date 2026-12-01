"""Output integration: the DecayOutput and SeedOutput trees, per-event seeds, runs split into jobs and single-event
replay (accrun --event-offset / --event, acc run --output / --event, the GUI server's replay job).

Every event is seeded from (run seed, EventID), so a run gives the same events with any number of threads, a run
split into jobs gives the same events as one run, and a replayed event is the same event. Needs the runner
(./acc build); the runner tests are skipped otherwise.
"""
import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from accelotl import cli, compiler, package, runner  # noqa: E402
from test_triggers import rows  # noqa: E402

ACCRUN = runner.accrun_path()
TAU_MU = 2.1969811                      # mu+ lifetime (us)
EKIN_E_MAX = 52.83                      # the e+ of a muon decay at rest stays below (m_mu^2 + m_e^2) / 2 m_mu - m_e = 52.32 MeV

# 28 MeV/c mu+ stop in a copper block (range ~0.2 mm); a virtual detector in front of it
STOP = """world material=G4_Galactic size=400,400,400
part Block box size=100,100,20 material=G4_Cu position=0,0,0
virtualdetector VD box size=300,300,0.001 position=0,0,-50
physics FTFP_BERT
"""
GUN = "beam particle=mu+ momentum=28 position=0,0,-100 direction=0,0,1\n"
TREES = ("VirtualOutput", "DecayOutput", "SeedOutput")

M64 = (1 << 64) - 1


def splitmix(z):
    z = (z + 0x9E3779B97F4A7C15) & M64
    z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & M64
    z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & M64
    return z ^ (z >> 31)


def event_seeds(run_seed, event_id, repeat=0):
    """an independent reference for accrun's eventSeeds (documented in docs/acc-format.md)"""
    a = splitmix((splitmix(run_seed & M64) + event_id) & M64)
    if repeat:
        a = splitmix((a + repeat) & M64)
    b = splitmix(a)
    return (a & 0x7fffffff) | 1, (b & 0x7fffffff) | 1


def table(out, tree, event=None):
    """a tree as a sorted list of rows (one event's rows if event is given): order-free comparison"""
    return sorted(tuple(sorted(r.items())) for r in rows(out, tree) if event is None or r["EventID"] == str(event))


class Base(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.d, ignore_errors=True)

    def write(self, text, files=None):
        path = os.path.join(self.d, "t.acc")
        with open(path, "w") as f:
            f.write(text)
        for name, body in (files or {}).items():
            with open(os.path.join(self.d, name), "w") as f:
                f.write(body)
        return path

    def package(self, text, files=None):
        path = self.write(text, files)
        m, _ = compiler.compile_file(path)
        self.assertEqual([d.message for d in m.diagnostics if d.severity == "error"], [])
        return package.write_package(m, path, text)

    def accrun(self, pkg, **kw):
        lines = []
        rc = runner.run(runner.command(pkg, **kw), on_line=lines.append)
        self.assertEqual(rc, 0, "\n".join(lines[-15:]))
        return lines


class Compiler(Base):
    def test_output_keys(self):
        cases = {"": (["mu+", "mu-"], False), " decays=mu+ seeds=1": (["mu+"], True), " decays=0": ([], False),
                 " decays=none": ([], False), " decays=charged": (["charged"], False)}
        for extra, (decays, seeds) in cases.items():
            pkg, out = self.package(STOP + GUN + "output format=csv" + extra + "\n")
            with open(os.path.join(pkg, "geometry.json")) as f:
                o = json.load(f)["output"]
            self.assertEqual((o["decays"], o["seeds"]), (decays, seeds), extra)
        path = self.write(STOP + GUN + "output decays= \n")
        m, _ = compiler.compile_file(path)
        self.assertTrue(any("decays" in d.message for d in m.diagnostics if d.severity == "error"))

    def test_seed_reference(self):
        # the reference formula itself: distinct per event and per repeat, positive 31-bit, deterministic
        s = {event_seeds(7, e) for e in range(1000)} | {event_seeds(7, 5, r) for r in range(1, 50)}
        self.assertEqual(len(s), 1049)
        self.assertTrue(all(0 < x < 2 ** 31 for p in s for x in p))
        self.assertNotEqual(event_seeds(7, 0), event_seeds(8, 0))


@unittest.skipUnless(ACCRUN, "accrun not built (./acc build)")
class Decays(Base):
    def test_muon_decays_at_rest(self):
        pkg, out = self.package(STOP + GUN + "run events=200 seed=11 tracks=0\noutput format=csv seeds=1\n")
        lines = self.accrun(pkg)
        dec = rows(out, "DecayOutput")
        self.assertEqual(len(dec), 200, "every stopped mu+ decays once")
        self.assertTrue(any("200 decays recorded" in l for l in lines))
        self.assertEqual({r["ParticleID"] for r in dec}, {"-13"})
        self.assertEqual({r["TrackID"] for r in dec}, {"1"})
        self.assertEqual({r["DetName"] for r in dec}, {"Block"})
        self.assertEqual({r["AtRest"] for r in dec}, {"1"})
        self.assertEqual({r["DaughterID"] for r in dec}, {"-11"})
        z = [float(r["pos_z,mm"]) for r in dec]
        self.assertTrue(all(-10 < v < -9 for v in z), (min(z), max(z)))   # within ~1 mm of the front face (z = -10)
        for r in dec:
            p = [float(r[f"mom_{c},MeV/c"]) for c in "xyz"]
            self.assertEqual(p, [0.0, 0.0, 0.0])                            # at rest
            ek = float(r["dEkin,MeV"])
            self.assertTrue(0 < ek < EKIN_E_MAX, ek)
            pe = sum(float(r[f"dmom_{c},MeV/c"]) ** 2 for c in "xyz") ** 0.5
            self.assertAlmostEqual(pe, ((ek + 0.51099895) ** 2 - 0.51099895 ** 2) ** 0.5, delta=1e-3 * pe)
        t = [float(r["Time,us"]) for r in dec]
        mean = sum(t) / len(t)                    # stopping takes ~ns: the decay times are exponential with tau
        self.assertAlmostEqual(mean, TAU_MU, delta=4 * TAU_MU / len(t) ** 0.5)
        md = runner.read_json(os.path.join(out, "metadata.json"))
        self.assertEqual(md["decays_recorded"], 200)
        self.assertEqual(md["seeding"], "per event: SplitMix64(seed, EventID)")

    def test_seed_tree_and_off_switches(self):
        pkg, out = self.package(STOP + GUN + "run events=20 seed=123456789 tracks=0\noutput format=csv seeds=1\n")
        self.accrun(pkg)
        seeds = {int(r["EventID"]): (int(r["Seed1"]), int(r["Seed2"])) for r in rows(out, "SeedOutput")}
        self.assertEqual(seeds, {e: event_seeds(123456789, e) for e in range(20)})
        pkg, out = self.package(STOP + GUN + "run events=5 seed=1 tracks=0\noutput format=csv decays=0\n")
        shutil.rmtree(out)
        self.accrun(pkg)
        self.assertEqual(rows(out, "DecayOutput"), [])
        self.assertEqual(rows(out, "SeedOutput"), [])
        self.assertTrue(rows(out, "VirtualOutput"))


@unittest.skipUnless(ACCRUN, "accrun not built (./acc build)")
class Seeds(Base):
    def test_threads_jobs_and_replay_give_the_same_events(self):
        pkg, out = self.package(STOP + GUN + "run events=40 seed=5 tracks=3\noutput format=csv seeds=1\n")
        one, four, jobs = (os.path.join(self.d, x) for x in ("one", "four", "jobs"))
        self.accrun(pkg, threads=1, output=one)
        self.accrun(pkg, threads=4, output=four)
        for k, (n, off) in enumerate([(15, 0), (25, 15)]):                    # one run as two jobs
            self.accrun(pkg, events=n, threads=2, output=os.path.join(jobs, str(k)), event_offset=off)
        for tree in TREES:
            ref = table(one, tree)
            self.assertTrue(ref, tree)
            self.assertEqual(table(four, tree), ref, f"{tree}: 1 vs 4 threads")
            self.assertEqual(sorted(table(os.path.join(jobs, "0"), tree) + table(os.path.join(jobs, "1"), tree)), ref, f"{tree}: two jobs")
        self.assertEqual({r["EventID"] for r in rows(os.path.join(jobs, "1"), "SeedOutput")}, {str(e) for e in range(15, 40)})
        # replay: the same rows, and every trajectory of the event (the run kept trajectories of 3 events)
        rep = os.path.join(self.d, "replay")
        lines = self.accrun(pkg, seed=5, event=27, output=rep)
        self.assertTrue(any("re-simulating EventID 27" in l for l in lines))
        for tree in TREES:
            self.assertEqual(table(rep, tree), table(one, tree, 27), tree)
        tr = runner.read_tracks(rep)
        self.assertEqual({t["input_event"] for t in tr}, {27})
        self.assertGreater(len(tr), 3)                                           # the mu+, its e+ and more
        md = runner.read_json(os.path.join(rep, "metadata.json"))
        self.assertEqual((md["replay_event"], md["seed"], md["events"]), (27, 5, 1))
        self.assertIsNone(runner.read_json(os.path.join(one, "metadata.json"))["replay_event"])

    def test_beam_file_replay_offset_and_repeated_event_ids(self):
        lines = ["#cm cm cm MeV/c MeV/c MeV/c ns - - - - -"]
        ids = [100, 101, 102, 102, 103, 104, 105, 106]           # 102 twice: one line = one event, different seeds
        lines += [f"0 0 -10 0 0 28 0 -13 {e} 0 0 1" for e in ids]
        text = STOP + "beam file=beam.txt\nrun events=100 seed=9 tracks=0\noutput format=csv seeds=1\n"
        pkg, out = self.package(text, files={"beam.txt": "\n".join(lines) + "\n"})
        self.accrun(pkg)
        seeds = rows(out, "SeedOutput")
        self.assertEqual(sorted((int(r["EventID"]), int(r["Seed1"]), int(r["Seed2"])) for r in seeds),
                         sorted([(e, *event_seeds(9, e)) for e in ids[:3] + ids[4:]] + [(102, *event_seeds(9, 102, 1))]))
        dec = table(out, "DecayOutput")
        self.assertEqual(len(dec), len(ids))
        # a job from the 4th particle on (the second 102) gives the same events as the run
        job = os.path.join(self.d, "job")
        self.accrun(pkg, event_offset=3, output=job)
        self.assertEqual(sorted(int(r["EventID"]) for r in rows(job, "SeedOutput")), ids[3:])
        jd = table(job, "DecayOutput")
        ev = lambda r: dict(r)["EventID"]                          # noqa: E731
        self.assertEqual([r for r in jd if ev(r) != "102"], [r for r in dec if ev(r) in ("103", "104", "105", "106")])
        second = [r for r in jd if ev(r) == "102"]
        self.assertEqual(len(second), 1)
        self.assertIn(second[0], dec)                              # the second 102 of the run
        for e in (104, 102):                                       # replay by EventID: 102 = both of its lines
            rep = os.path.join(self.d, f"r{e}")
            self.accrun(pkg, seed=9, event=e, output=rep)
            self.assertEqual(table(rep, "DecayOutput"), table(out, "DecayOutput", e))
            self.assertEqual(len(table(rep, "SeedOutput")), ids.count(e))
        lines = []
        rc = runner.run(runner.command(pkg, seed=9, event=999, output=os.path.join(self.d, "none")), on_line=lines.append)
        self.assertNotEqual(rc, 0)
        self.assertTrue(any("no particle with EventID 999" in l for l in lines))

    def test_cli_batch_and_replay(self):
        path = self.write(STOP + GUN + "run events=12 seed=31 tracks=2\noutput format=csv\n")
        out = os.path.join(self.d, "batch")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(["run", path, "--output", out, "--threads", "2", "--tracks", "0"]), 0)
        md = runner.read_json(os.path.join(out, "metadata.json"))
        self.assertEqual((md["seed"], md["threads"], md["tracks"], md["output"]), (31, 2, 0, out))
        self.assertEqual(os.listdir(os.path.join(out, "tracks")), [])
        # --event: the seed comes from the run's record; the replay goes next to the run, which stays as it is
        before = table(out, "DecayOutput")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(cli.main(["run", path, "--output", out, "--event", "7"]), 0)
        rep = os.path.join(out, "replay_7")
        self.assertIn(f"output: {rep}", buf.getvalue())
        self.assertEqual(table(rep, "DecayOutput"), table(out, "DecayOutput", 7))
        self.assertEqual(table(out, "DecayOutput"), before)
        self.assertEqual(runner.read_json(os.path.join(rep, "metadata.json"))["seed"], 31)
        # a changed model is replayed as it is now, with a warning
        with open(path, "a") as f:
            f.write("# changed\n")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            self.assertEqual(cli.main(["run", path, "--output", out, "--event", "7"]), 0)
        self.assertIn("changed since that run", buf.getvalue())
        # no run to take the seed from
        with self.assertRaises(SystemExit), contextlib.redirect_stdout(io.StringIO()):
            cli.main(["run", path, "--output", os.path.join(self.d, "empty"), "--event", "1"])


if __name__ == "__main__":
    unittest.main()
