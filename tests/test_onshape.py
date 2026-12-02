"""The read-only Onshape link, against a local mock of Onshape's API (no network, no account).

The mock checks every request's signature, answers the documented read endpoints, and records the HTTP method of
every request: anything but GET fails the tests. Also: the client refuses other paths and other hosts, the materials
proposal (reviewed edits, including a material Geant4 lacks) and the volume cross-check.
"""
import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from accelotl import cad, cli, compiler, edits, materials, onshape  # noqa: E402

KEYS = ("ACCESSKEY0123", "s3cr3t-key")
LINK = "https://cad.onshape.com/documents/D1/w/W1/e/E1"


class Mock:
    """Onshape's read endpoints with canned answers; volumes in m^3 as [nominal, min, max]"""

    def __init__(self, volumes_mm3, unit=1e-9):
        self.requests, self.volumes, self.unit = [], volumes_mm3, unit
        self.microversion = "mv2"
        mock = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _deny(self):
                mock.requests.append((self.command, self.path))
                self.send_response(405); self.end_headers()
            do_POST = do_PUT = do_DELETE = do_PATCH = _deny

            def do_GET(self):
                mock.requests.append(("GET", self.path))
                u = urllib.parse.urlsplit(self.path)
                auth = self.headers.get("Authorization", "")
                want = onshape.signature("get", self.headers.get("On-Nonce", ""), self.headers.get("Date", ""),
                                         self.headers.get("Content-Type", ""), u.path, u.query, KEYS[1])
                if auth != f"On {KEYS[0]}:HmacSHA256:{want}":
                    self.send_response(401); self.end_headers(); return
                body = mock.answer(u.path, urllib.parse.parse_qs(u.query))
                if body is None:
                    self.send_response(404); self.end_headers(); return
                data = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def answer(self, path, q):
        def mat(name, density, units):
            return {"displayName": name, "libraryName": "Onshape Material Library",
                    "properties": [{"name": "DENSITY", "displayName": "Density", "value": density, "units": units}]}
        if path == "/api/documents/d/D1/w/W1/currentmicroversion":
            return {"microversion": self.microversion}
        if path == "/api/documents" and q.get("sortColumn") == ["modifiedAt"]:
            return {"items": [{"name": "Detector assembly", "id": "D1", "owner": {"name": "someone"}, "modifiedAt": "2026-11-30T10:00:00Z"}], "next": None}
        if path == "/api/documents/D1":
            return {"name": "Detector assembly", "id": "D1", "defaultWorkspace": {"id": "W1", "name": "Main"}}
        if path == "/api/documents/d/D1/w/W1/elements":
            return [{"name": "Parts", "id": "E1", "elementType": "PARTSTUDIO"}, {"name": "Assembly 1", "id": "E2", "elementType": "ASSEMBLY"}]
        if path == "/api/documents/d/D1/versions":
            return [{"id": "V1", "name": "first release", "createdAt": "2026-11-01T10:00:00Z", "microversion": "mv1"}]
        if path == "/api/parts/d/D1/w/W1":
            return [
                {"name": "base", "partId": "JHD", "elementId": "E1", "material": mat("Aluminum - 6061", 2700, "kg/m^3")},
                {"name": "tube2", "partId": "JHH", "elementId": "E1", "material": mat("Copper", 8.96, "g/cm^3")},
                {"name": "block", "partId": "JHL", "elementId": "E1", "material": mat("PEEK", 1320, "kg/m^3")},
                {"name": "spare", "partId": "JHP", "elementId": "E1", "material": None},
            ]
        if path == "/api/partstudios/d/D1/w/W1/e/E1/massproperties" and q.get("massAsGroup") == ["false"]:
            bodies = {}
            for pid, v in self.volumes.items():
                x = v * self.unit
                bodies[pid] = {"volume": [x, x * (1 - 1e-6), x * (1 + 1e-6)], "mass": [0, 0, 0], "centroid": [0] * 9, "hasMass": True}
            return {"bodies": bodies, "microversionId": self.microversion}
        return None

    def close(self):
        self.server.shutdown()


@unittest.skipUnless(cad.ocp_available(), "OpenCASCADE not installed")
class Link(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from test_cad import make_step
        cls.tmp = tempfile.TemporaryDirectory()
        make_step(os.path.join(cls.tmp.name, "asm.step"))
        cls.acc = os.path.join(cls.tmp.name, "t.acc")
        cls.text = f"world material=G4_Galactic\nimport asm.step name=asm tol=0.01 material=G4_Al cad={LINK} cadv=mv1\n"
        with open(cls.acc, "w") as f:
            f.write(cls.text)
        cls.m, _ = compiler.compile_file(cls.acc)
        vol = {p.cad["product"]: p.rep["brep_volume"] for p in cls.m.placements}
        cls.mock = Mock({"JHD": vol["base"], "JHH": vol["tube2"], "JHL": vol["block"], "JHP": 123.0})
        cls.client = onshape.Client(cls.mock.base, KEYS, _testing=True)

    @classmethod
    def tearDownClass(cls):
        cls.mock.close()
        cls.tmp.cleanup()

    def tearDown(self):
        self.assertEqual({m for m, _ in self.mock.requests}, {"GET"} if self.mock.requests else set(), "only reads")

    def test_read_only_by_construction(self):
        self.assertFalse(any(hasattr(self.client, n) for n in ("post", "put", "delete", "patch", "request")))
        n = len(self.mock.requests)
        for path in ("/api/partstudios/d/D1/w/W1/e/E1/translations", "/api/translations/d/D1/w/W1",
                     "/api/documents/d/D1/w/W1", "/api/metadata/d/D1/w/W1/e/E1/p", "/api/documents/d/D1/w/W1/currentmicroversion/../x"):
            with self.assertRaises(onshape.OnshapeError):
                self.client.get(path)
        self.assertEqual(len(self.mock.requests), n)                 # refused before any request
        for base in ("http://cad.onshape.com", "https://evil.example.com", "https://onshape.com.evil.io"):
            with self.assertRaises(onshape.OnshapeError):
                onshape.Client(base, KEYS)
        with self.assertRaises(onshape.OnshapeError):
            onshape.Client("https://cad.onshape.com", None)            # no keys

    def test_links_and_signatures(self):
        self.assertEqual(onshape.parse_link(LINK), {"base": "https://cad.onshape.com", "did": "D1", "wvm": "w", "wvmid": "W1", "eid": "E1"})
        self.assertEqual(onshape.parse_link("https://acme.onshape.com/documents/a1/v/b2/e/c3?x=1")["wvm"], "v")
        self.assertIsNone(onshape.parse_link("https://example.com/documents/a/w/b/e/c"))
        bad = onshape.Client(self.mock.base, (KEYS[0], "wrong secret"), _testing=True)
        with self.assertRaises(onshape.OnshapeError) as e:
            bad.get("/api/documents/d/D1/versions")
        self.assertIn("401", str(e.exception))

    def test_documents(self):
        self.assertEqual(onshape.documents(self.client, 5), [{"name": "Detector assembly", "id": "D1", "owner": "someone", "modified": "2026-11-30T10:00:00Z"}])
        self.assertEqual(onshape.document(self.client, "D1"), {"name": "Detector assembly", "id": "D1", "workspace": "W1"})
        self.assertEqual([e["type"] for e in onshape.elements(self.client, "D1", "w", "W1")], ["PARTSTUDIO", "ASSEMBLY"])

    def test_status(self):
        r = onshape.status_report(self.m, "asm", self.client)
        self.assertEqual((r["recorded"], r["microversion"], r["changed"]), ("mv1", "mv2", True))
        self.assertEqual(r["versions"][0]["name"], "first release")
        self.mock.microversion = "mv1"
        try:
            self.assertIs(onshape.status_report(self.m, "asm", self.client)["changed"], False)
        finally:
            self.mock.microversion = "mv2"

    def test_materials_proposal_as_reviewed_edits(self):
        r = onshape.materials_report(self.m, "asm", self.client, materials.nist())
        prop = {row["id"]: row["proposal"] for row in r["rows"]}
        self.assertEqual(prop, {"asm/base": "G4_Al", "asm/tube": "G4_Cu", "asm/tube2": "G4_Cu", "asm/block": "PEEK"})
        ops = r["ops"]
        self.assertEqual([o["op"] for o in ops].count("define_material"), 1)
        self.assertEqual(next(o for o in ops if o["op"] == "define_material")["line"], "material PEEK density=1.32 elements=C:19,H:12,O:3")
        self.assertEqual(sorted(o["target"] for o in ops if o["op"] == "set"), ["asm/block", "asm/tube", "asm/tube2"])  # base already G4_Al
        sc = compiler.scene(self.m, "t", self.acc)
        index = {p["id"]: p for p in sc["placements"]}
        new, _ = edits.apply_ops(self.text, ops, index, {})
        with open(os.path.join(self.tmp.name, "applied.acc"), "w") as f:
            f.write(new)
        m2, _ = compiler.compile_file(os.path.join(self.tmp.name, "applied.acc"))
        self.assertEqual([d.message for d in m2.diagnostics if d.severity == "error"], [])
        self.assertEqual({p.id: p.material for p in m2.placements}, {"asm/base": "G4_Al", "asm/tube": "G4_Cu", "asm/tube2": "G4_Cu", "asm/block": "PEEK"})
        self.assertAlmostEqual(m2.materials["PEEK"]["density"], 1.32)
        with self.assertRaises(edits.EditError):            # never redefines an existing material
            edits.apply_ops(new, [o for o in ops if o["op"] == "define_material"], index, {})

    def test_material_mapping_and_densities(self):
        nist = materials.nist()
        self.assertEqual(onshape.propose_material("Stainless Steel 316", 8.0, nist)["material"], "G4_STAINLESS-STEEL")
        steel = onshape.propose_material("Steel", 7.85, nist)                       # G4_Fe is 7.874: within 2 %
        self.assertEqual(steel["material"], "G4_Fe")
        cfrp = onshape.propose_material("Carbon fiber", 1.6, nist)                  # G4_C is 2.0: Onshape's density
        self.assertEqual(cfrp["define"], "material Carbon_fiber density=1.6 fractions=G4_C:1")
        self.assertIsNone(onshape.propose_material("Unobtainium", 3.0, nist)["material"])
        self.assertIsNone(onshape.propose_material(None, None, nist)["material"])
        g = onshape._density_gcc
        self.assertAlmostEqual(g([{"name": "DENSITY", "value": "2700", "units": "kg/m^3"}]), 2.7)
        self.assertAlmostEqual(g([{"displayName": "Density", "value": 8.96, "units": "g/cm^3"}]), 8.96)
        self.assertAlmostEqual(g([{"name": "density", "value": 0.0975, "units": "lb/in^3"}]), 2.6988, places=4)
        self.assertIsNone(g([{"name": "density", "value": 1, "units": "furlong"}]))

    def test_volume_cross_check(self):
        r = onshape.volume_report(self.m, "asm", self.client)
        self.assertEqual(r["summary"]["compared"], 4)
        self.assertLess(r["summary"]["max_abs_brep_rel"], 1e-12)
        self.assertNotIn("warning", r["summary"])
        mesh = {row["id"]: row["mesh_rel"] for row in r["rows"] if row["mesh_rel"] is not None}   # exact parts have no mesh
        self.assertEqual(list(mesh), ["asm/block"])
        self.assertLess(abs(mesh["asm/block"]), 0.01)
        wrong = Mock({k: v for k, v in self.mock.volumes.items()}, unit=1.0)          # a server answering in mm^3
        try:
            r2 = onshape.volume_report(self.m, "asm", onshape.Client(wrong.base, KEYS, _testing=True))
        finally:
            wrong.close()
        self.assertIn("not m^3", r2["summary"]["warning"])

    def test_cli_without_keys_says_so(self):
        env = {k: os.environ.pop(k) for k in ("ACCELOTL_ONSHAPE_ACCESS_KEY", "ACCELOTL_ONSHAPE_SECRET_KEY") if k in os.environ}
        home = os.environ.get("HOME")
        os.environ["HOME"] = self.tmp.name                                         # no ~/.config/accelotl/config.json
        try:
            with self.assertRaises(SystemExit) as e, contextlib.redirect_stdout(io.StringIO()):
                cli.main(["onshape", "status", self.acc])
            self.assertIn("no Onshape API keys", str(e.exception))
        finally:
            os.environ["HOME"] = home
            os.environ.update(env)


if __name__ == "__main__":
    unittest.main()
