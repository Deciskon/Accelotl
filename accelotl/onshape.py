"""A READ-ONLY link to Onshape: has the CAD document changed, which materials do its parts have, and do the volumes
Onshape computes (with its own geometry kernel) agree with the imported STEP?

Read-only by construction: the client has a GET method and nothing else, and it only requests paths from the fixed
list READ_PATHS below. It never creates, changes or deletes anything on the Onshape account (no translations, no
versions, no metadata edits). The STEP file itself is exported from Onshape by hand, as before.

Endpoints, parameters, JSON fields and the request signature follow Onshape's official Python client
(onshape-client 1.6.3, generated from Onshape's API specification). Two things that client does not state are checked
when the data arrive instead of being assumed: mass-property values may be [nominal, min, max] triples (the median is
the nominal value either way), and volumes are expected in m^3 (the volume check reports it if the ratio says else).
Both held on a real assembly (the median Accelotl/Onshape volume ratio was 0.99999).

Credentials: environment ACCELOTL_ONSHAPE_ACCESS_KEY and ACCELOTL_ONSHAPE_SECRET_KEY, or {"onshape": {"access_key",
"secret_key"}} in ~/.config/accelotl/config.json. Accelotl never writes them anywhere, and only sends signed requests
to https://*.onshape.com.
"""
import base64
import datetime
import hashlib
import hmac
import json
import os
import re
import secrets
import string
import time
import urllib.error
import urllib.parse
import urllib.request

READ_PATHS = [re.compile(p) for p in (
    r"^/api/documents$",                                   # the documents the keys can see (names, ids)
    r"^/api/documents/\w+$",                               # one document (its main workspace)
    r"^/api/documents/d/\w+/[wv]/\w+/currentmicroversion$",
    r"^/api/documents/d/\w+/versions$",
    r"^/api/documents/d/\w+/[wvm]/\w+/elements$",
    r"^/api/parts/d/\w+/[wvm]/\w+$",
    r"^/api/partstudios/d/\w+/[wvm]/\w+/e/\w+/massproperties$",
)]

URL = re.compile(r"^(https://[A-Za-z0-9.-]+\.onshape\.com)/documents/(\w+)/([wvm])/(\w+)(?:/e/(\w+))?/?(?:[?#].*)?$")


class OnshapeError(Exception):
    pass


def parse_link(url):
    """'https://cad.onshape.com/documents/<did>/w/<wid>/e/<eid>' -> dict(base, did, wvm, wvmid, eid) or None"""
    m = URL.match((url or "").strip())
    if not m:
        return None
    return {"base": m.group(1), "did": m.group(2), "wvm": m.group(3), "wvmid": m.group(4), "eid": m.group(5)}


def credentials(config=None):
    """(access key, secret key) from the environment or the user's config file, else None"""
    a, s = os.environ.get("ACCELOTL_ONSHAPE_ACCESS_KEY"), os.environ.get("ACCELOTL_ONSHAPE_SECRET_KEY")
    if a and s:
        return a, s
    cfg = (config or {}).get("onshape") or {}
    if cfg.get("access_key") and cfg.get("secret_key"):
        return cfg["access_key"], cfg["secret_key"]
    return None


def signature(method, nonce, date, ctype, path, query, secret):
    """Onshape's API-key signature (HMAC-SHA256 of the lower-cased request description)"""
    text = f"{method}\n{nonce}\n{date}\n{ctype}\n{path}\n{query}\n".lower().encode("utf-8")
    return base64.b64encode(hmac.new(secret.encode("utf-8"), text, hashlib.sha256).digest()).decode("ascii")


class Client:
    """Signed GET requests to the read endpoints only."""
    CTYPE = "application/json"

    def __init__(self, base, keys, timeout=10, retries=4, _testing=False):
        if not _testing and not re.match(r"^https://[A-Za-z0-9.-]+\.onshape\.com$", base):
            raise OnshapeError(f"not an Onshape server: {base}")
        if not keys:
            raise OnshapeError("no Onshape API keys: set ACCELOTL_ONSHAPE_ACCESS_KEY and ACCELOTL_ONSHAPE_SECRET_KEY, "
                               "or \"onshape\": {\"access_key\": ..., \"secret_key\": ...} in ~/.config/accelotl/config.json")
        self.base, self.keys, self.timeout, self.retries = base.rstrip("/"), keys, timeout, retries

    def get(self, path, query=None):
        if not any(p.match(path) for p in READ_PATHS):
            raise OnshapeError(f"refused: {path} is not one of the read-only requests")
        qs = urllib.parse.urlencode(query or {})
        nonce = "".join(secrets.choice(string.ascii_letters + string.digits) for _ in range(25))
        date = datetime.datetime.now(datetime.timezone.utc).strftime("%a, %d %b %Y %H:%M:%S GMT")
        sig = signature("get", nonce, date, self.CTYPE, path, qs, self.keys[1])
        req = urllib.request.Request(self.base + path + ("?" + qs if qs else ""), method="GET", headers={
            "Date": date, "On-Nonce": nonce, "Authorization": f"On {self.keys[0]}:HmacSHA256:{sig}",
            "Content-Type": self.CTYPE, "Accept": "application/json"})
        for attempt in range(self.retries + 1):     # reads are safe to repeat: retry a failed connection
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    return json.loads(r.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                raise OnshapeError(f"Onshape answered {e.code} for {path}" + (": check the API keys" if e.code in (401, 403) else "")) from None
            except (urllib.error.URLError, TimeoutError, OSError) as e:
                if attempt == self.retries:
                    raise OnshapeError(f"cannot reach {self.base} ({getattr(e, 'reason', e)}): is it allowed by this machine's "
                                       f"firewall (all of its addresses)?") from None
                time.sleep(2)


# --------------------------------------------------------------------------- what Accelotl reads

def document(client, did):
    """-> dict(name, id, workspace): the document and its main (default) workspace"""
    d = client.get(f"/api/documents/{did}") or {}
    return {"name": d.get("name"), "id": d.get("id", did), "workspace": (d.get("defaultWorkspace") or {}).get("id")}


def elements(client, did, wvm, wvmid):
    """the tabs of a document -> [dict(name, id, type)] (type: PARTSTUDIO, ASSEMBLY, ...)"""
    return [{"name": e.get("name"), "id": e.get("id"), "type": e.get("elementType")}
            for e in client.get(f"/api/documents/d/{did}/{wvm}/{wvmid}/elements") or []]


def documents(client, limit=20):
    """The most recently modified documents the keys can read -> [dict(name, id, owner, modified)]"""
    r = client.get("/api/documents", {"limit": str(int(limit)), "sortColumn": "modifiedAt", "sortOrder": "desc"}) or {}
    return [{"name": d.get("name"), "id": d.get("id"), "owner": (d.get("owner") or {}).get("name"), "modified": d.get("modifiedAt")}
            for d in r.get("items", [])]


def status(client, link, recorded=None):
    """Has the document changed? -> dict(microversion, recorded, changed, versions)"""
    d, wvm, wid = link["did"], link["wvm"], link["wvmid"]
    out = {"recorded": recorded, "microversion": None, "changed": None}
    if wvm == "w":
        out["microversion"] = client.get(f"/api/documents/d/{d}/w/{wid}/currentmicroversion").get("microversion")
        out["changed"] = None if not recorded else out["microversion"] != recorded
    elif wvm == "v":
        out["changed"] = False                       # a version never changes
    vs = client.get(f"/api/documents/d/{d}/versions") or []
    out["versions"] = [{"id": v.get("id"), "name": v.get("name"), "created": str(v.get("createdAt", "")), "microversion": v.get("microversion")}
                       for v in vs][-5:]
    return out


def _density_gcc(props):
    """density from a material's properties ([{name, displayName, value, units}]) in g/cm3, or None"""
    for p in props or []:
        if "density" in f"{p.get('name', '')} {p.get('displayName', '')}".lower():
            try:
                v = float(p.get("value"))
            except (TypeError, ValueError):
                return None
            u = (p.get("units") or "kg/m^3").replace(" ", "").lower()
            if u in ("kg/m^3", "kg/m3", "kgm^-3"):
                return v / 1000.0
            if u in ("g/cm^3", "g/cm3", "g/cc"):
                return v
            if u in ("lb/in^3", "lb/in3"):
                return v * 27.679905
            return None
    return None


def parts(client, link):
    """The document's parts -> [dict(name, partId, elementId, material, density)] (density in g/cm3)"""
    rows = client.get(f"/api/parts/d/{link['did']}/{link['wvm']}/{link['wvmid']}",
                      {"withThumbnails": "false", "includePropertyDefaults": "true"}) or []
    out = []
    for r in rows:
        mat = r.get("material") or {}
        out.append({"name": r.get("name", ""), "partId": r.get("partId"), "elementId": r.get("elementId"),
                    "material": mat.get("displayName"), "library": mat.get("libraryName"),
                    "density": _density_gcc(mat.get("properties"))})
    return out


def _nominal(v):
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, list) and v:
        return sorted(float(x) for x in v)[len(v) // 2] if len(v) == 3 else float(v[0])
    return None


def volumes(client, link, element_ids):
    """Onshape's volume of every part of these Part Studios -> {(elementId, partId): mm^3} (from m^3)"""
    out = {}
    for eid in sorted(set(e for e in element_ids if e)):
        r = client.get(f"/api/partstudios/d/{link['did']}/{link['wvm']}/{link['wvmid']}/e/{eid}/massproperties",
                       {"massAsGroup": "false"})
        for pid, body in ((r or {}).get("bodies") or {}).items():
            v = _nominal(body.get("volume"))
            if v is not None:
                out[(eid, pid)] = v * 1e9
    return out


# --------------------------------------------------------------------------- matching and proposals

def base_name(product):
    """an imported part's STEP product name -> the Onshape part name it came from (no instance or body suffix)"""
    n = re.sub(r"~\d+$", "", product or "")
    n = re.sub(r"__Body\d+$", "", n)
    n = re.sub(r":\d+$", "", n)
    return n


def _key(name):
    return re.sub(r"[\s_]+", " ", name or "").strip().lower()


def match(model_parts, onshape_parts, onshape_volumes=None):
    """Pair Accelotl parts (placements of one import) with Onshape parts by name; if several Onshape parts share a
    name, the one with the nearest volume. -> {placement id: onshape part or None}"""
    by_name = {}
    for o in onshape_parts:
        by_name.setdefault(_key(o["name"]), []).append(o)
    out = {}
    for p in model_parts:
        cands = by_name.get(_key(base_name(p.cad.get("product", ""))), [])
        if len(cands) > 1 and onshape_volumes:
            v = p.rep.get("brep_volume") or 0
            cands = sorted(cands, key=lambda o: abs(onshape_volumes.get((o["elementId"], o["partId"]), 1e300) - v))
        out[p.id] = cands[0] if cands else None
    return out


# Onshape material names -> Geant4 (NIST) materials, by keywords (first match wins); compositions for those NIST lacks
G4_BY_KEYWORD = [
    (("stainless",), "G4_STAINLESS-STEEL"), (("alumin",), "G4_Al"), (("copper",), "G4_Cu"), (("brass",), "G4_BRASS"),
    (("bronze",), "G4_BRONZE"), (("titanium",), "G4_Ti"), (("tungsten",), "G4_W"), (("lead",), "G4_Pb"),
    (("gold",), "G4_Au"), (("nickel",), "G4_Ni"), (("silicon",), "G4_Si"), (("steel", "iron"), "G4_Fe"),
    (("ptfe", "teflon"), "G4_TEFLON"), (("kapton", "polyimide", "vespel"), "G4_KAPTON"),
    (("pmma", "acrylic", "plexiglas"), "G4_PLEXIGLASS"), (("polycarbonate",), "G4_POLYCARBONATE"),
    (("polystyrene",), "G4_POLYSTYRENE"), (("polyethylene", "hdpe", "ldpe", "uhmw"), "G4_POLYETHYLENE"),
    (("nylon", "polyamide"), "G4_NYLON-6-6"), (("delrin", "acetal", "pom", "polyoxymethylene"), "G4_POLYOXYMETHYLENE"),
    (("mylar",), "G4_MYLAR"), (("vinyltoluene", "scintillator", "pvt"), "G4_PLASTIC_SC_VINYLTOLUENE"),
    (("pyrex", "borosilicate"), "G4_Pyrex_Glass"), (("glass",), "G4_GLASS_PLATE"), (("graphite", "carbon"), "G4_C"),
]
COMPOSITIONS = {   # materials NIST does not have: elements by atom count (as `material NAME elements=`)
    "peek": "C:19,H:12,O:3",
    "abs": "C:15,H:17,N:1",
}
DENSITY_TOLERANCE = 0.02       # a NIST material is used as is if its density is within 2 % of the stated one


def _ident(name):
    return re.sub(r"\W+", "_", name).strip("_")


def _kg(d):
    """a density (g/cm^3) as shown: kg/m^3"""
    return f"{d * 1000:.6g} kg/m³"


def propose_material(name, density, nist, user_materials=(), source="Onshape"):
    """-> dict(material=, define=None|"material ... line", note=) or dict(material=None, note=) if unknown.
    density in g/cm^3 (the notes show kg/m^3). source names where the material comes from ("Onshape", "the file").
    Exact names first (a material of the .acc file; a NIST material by its Geant4 name or the name Accelotl gives it in
    CAD files), then keywords (aluminium, stainless, ...), then known formulas (PEEK, ABS)."""
    from .cadmaterials import nist_by_cad_name
    low = (name or "").lower()
    if not name:
        return {"material": None, "note": f"no material in {source}"}

    def judged(g4, nd):
        if density is None or nd is None or abs(density - nd) <= DENSITY_TOLERANCE * nd:
            return {"material": g4, "note": f"{g4}" + (f" ({_kg(nd)}; {source}: {_kg(density)})" if density and nd else "")}
        mine = _ident(name)
        if mine == g4:
            mine += "_" + f"{density * 1000:.0f}"
        return {"material": mine, "define": f"material {mine} density={density:g} fractions={g4}:1",
                "note": f"{g4}'s composition at {source}'s density {_kg(density)} ({g4}: {_kg(nd)})"}
    own = next((m for m in user_materials if m.lower() == low.strip()), None)
    if own is not None:
        od = user_materials[own].get("density") if isinstance(user_materials, dict) else None
        if density is None or od is None or abs(density - od) <= DENSITY_TOLERANCE * od:
            return {"material": own, "note": f"{own}, defined in this file" + (f" ({_kg(od)})" if od else "")}
    exact = nist_by_cad_name(name, nist)
    if exact:
        nd = nist.get(exact)
        return judged(exact, nd.get("density") if isinstance(nd, dict) else nd)
    for keys, g4 in G4_BY_KEYWORD:
        if any(re.search(r"\b" + re.escape(k), low) for k in keys):
            nd = nist.get(g4)
            return judged(g4, nd.get("density") if isinstance(nd, dict) else nd)
    for k, comp in COMPOSITIONS.items():
        if re.search(r"\b" + k + r"\b", low):
            if density is None:
                return {"material": None, "note": f"{name}: no density in {source}"}
            mine = _ident(name)
            return {"material": mine, "define": f"material {mine} density={density:g} elements={comp}",
                    "note": f"its formula at {source}'s density {_kg(density)}"}
    return {"material": None, "note": f"{name}: no Geant4 material known for it"}


# --------------------------------------------------------------------------- reports for one import of a model

def _import_parts(model, import_id):
    return [p for p in model.placements if p.cad and p.cad.get("import") == import_id]


def link_of(model, import_id):
    imp = next((i for i in model.imports if i["id"] == import_id), None)
    if imp is None:
        raise OnshapeError(f"no import '{import_id}'")
    link = parse_link(imp.get("cad"))
    if link is None:
        raise OnshapeError(f"import '{import_id}' has no Onshape link: add cad=https://cad.onshape.com/documents/...")
    return imp, link


def status_report(model, import_id, client):
    imp, link = link_of(model, import_id)
    s = status(client, link, imp.get("cadv"))
    s.update(import_id=import_id, link=imp["cad"])
    return s


def materials_report(model, import_id, client, nist):
    """Onshape's material of every imported part, and the Geant4 material proposed for it (reviewed edits)."""
    _, link = link_of(model, import_id)
    ons = parts(client, link)
    names = {}
    for o in ons:
        names.setdefault(_key(o["name"]), []).append(o)
    needs_vol = any(len(v) > 1 for v in names.values())
    vols = volumes(client, link, {o["elementId"] for o in ons}) if needs_vol else {}
    ps = _import_parts(model, import_id)
    m = match(ps, ons, vols)
    rows, ops, defined = [], [], {}
    for p in ps:
        o = m.get(p.id)
        row = {"id": p.id, "current": p.material, "onshape": o["name"] if o else None,
               "material": o["material"] if o else None, "density": o["density"] if o else None}
        if o is None:
            row.update(proposal=None, note="not found in the Onshape document (standard content or another document?)")
        else:
            pr = propose_material(o["material"], o["density"], nist, model.materials)
            row.update(proposal=pr["material"], note=pr["note"])
            if pr.get("define") and pr["material"] not in model.materials and pr["material"] not in defined:
                defined[pr["material"]] = pr["define"]
                ops.append({"op": "define_material", "name": pr["material"], "line": pr["define"],
                            "label": f"define {pr['material']} (Onshape: {o['material']})"})
            if pr["material"] and pr["material"] != p.material:
                ops.append({"op": "set", "target": p.id, "key": "material", "value": pr["material"],
                            "label": f"{p.id}: material {p.material or '—'} → {pr['material']} (Onshape: {o['material']})"})
        rows.append(row)
    return {"import_id": import_id, "rows": rows, "ops": ops,
            "summary": {"parts": len(ps), "found": sum(1 for r in rows if r["onshape"]), "proposals": sum(1 for o in ops if o["op"] == "set")}}


def volume_report(model, import_id, client):
    """Onshape's volume of every imported part (its own kernel) against Accelotl's exact B-rep and simulation mesh."""
    _, link = link_of(model, import_id)
    ons = parts(client, link)
    vols = volumes(client, link, {o["elementId"] for o in ons})
    ps = _import_parts(model, import_id)
    m = match(ps, ons, vols)
    rows, ratios = [], []
    for p in ps:
        o = m.get(p.id)
        v = vols.get((o["elementId"], o["partId"])) if o else None
        b, me = p.rep.get("brep_volume"), p.rep.get("mesh_volume")
        row = {"id": p.id, "onshape": o["name"] if o else None, "onshape_mm3": v, "brep_mm3": b, "mesh_mm3": me,
               "brep_rel": (b - v) / v if v and b else None, "mesh_rel": (me - v) / v if v and me else None}
        if v and b:
            ratios.append(b / v)
        rows.append(row)
    ratios.sort()
    med = ratios[len(ratios) // 2] if ratios else None
    rel = sorted(abs(r["brep_rel"]) for r in rows if r["brep_rel"] is not None)
    summary = {"parts": len(ps), "compared": len(rel), "median_ratio": med,
               "max_abs_brep_rel": rel[-1] if rel else None, "median_abs_brep_rel": rel[len(rel) // 2] if rel else None}
    if med is not None and not 0.5 < med < 2:
        summary["warning"] = (f"Accelotl/Onshape volume ratio {med:.3g} for the typical part: Onshape's units are not m^3 "
                              f"as assumed, or the parts are matched wrongly; the per-part numbers are not meaningful")
    return {"import_id": import_id, "rows": rows, "summary": summary}
