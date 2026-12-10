"""Materials named in STEP files, and Geant4 materials proposed for them.

A STEP file (AP214, AP242) may give a part a material name and a density. CAD programs write it in one of two ways:

- the recommended practice: PROPERTY_DEFINITION('material property', 'material name' | 'density ...', <product shape>),
  each with a representation holding the name (DESCRIPTIVE_REPRESENTATION_ITEM) or the density (a measure with a unit);
- the older MATERIAL_DESIGNATION('<name>', (<product shapes>)).

Both are read here from the file's text (ISO 10303-21), without OpenCASCADE: its reader converts some density units
wrongly (7850 kg/m^3 came back as 0.00785 g/cm^3), and a density goes straight into the physics. Densities are converted
to g/cm^3 from the units the file states (SI prefixes, derived units, conversion-based units such as pounds and
inches); a density whose unit cannot be understood is reported, never guessed.

A file names materials, it does not define them: Geant4 needs a composition. So every part's material is only
PROPOSED (a NIST material when its density agrees within 2 %, or that composition at the file's density), as reviewed
edits, exactly like the materials of an Onshape document (onshape.propose_material).
"""
import re

_KEYWORDS = re.compile(rb"(?i)material property|material_designation")
_ENTITY = re.compile(r"#(\d+)\s*=\s*((?:[^;']|'(?:[^']|'')*')*);", re.S)
_TOKEN = re.compile(r"\s*(?:('(?:[^']|'')*')|#(\d+)|\.([A-Za-z_0-9]+)\.|([-+]?(?:\d+\.?\d*|\.\d+)(?:[Ee][-+]?\d+)?)"
                    r"|(\$)|(\*)|([A-Za-z_][A-Za-z_0-9]*)|([(),]))")
_KEEP = ("PROPERTY_DEFINITION", "REPRESENTATION", "DESCRIPTIVE_REPRESENTATION_ITEM", "MEASURE_REPRESENTATION_ITEM",
         "DERIVED_UNIT", "CONVERSION_BASED_UNIT", "MEASURE_WITH_UNIT", "MATERIAL_DESIGNATION", "PRODUCT", "SHAPE_ASPECT",
         "CHARACTERIZED_OBJECT")
SI_PREFIX = {None: 1.0, "EXA": 1e18, "PETA": 1e15, "TERA": 1e12, "GIGA": 1e9, "MEGA": 1e6, "KILO": 1e3, "HECTO": 1e2,
             "DECA": 1e1, "DECI": 1e-1, "CENTI": 1e-2, "MILLI": 1e-3, "MICRO": 1e-6, "NANO": 1e-9, "PICO": 1e-12}
DENSITY_RANGE = (0.0, 30.0)           # g/cm^3: above that, a unit was not understood (kg/m^3 taken for g/cm^3)
_GENERIC = {"", "material", "material name", "name", "material property"}


class Ref(int):
    """#123 in a STEP file"""


class _Enum(str):
    """.KILO. in a STEP file"""


def _unescape(s):
    """a STEP string's text: '' -> ', and the \\X\\hh, \\X2\\hhhh..\\X0\\ escapes"""
    s = s.replace("''", "'")
    s = re.sub(r"\\X2\\((?:[0-9A-Fa-f]{4})+)\\X0\\",
               lambda m: "".join(chr(int(m.group(1)[i:i + 4], 16)) for i in range(0, len(m.group(1)), 4)), s)
    s = re.sub(r"\\X\\([0-9A-Fa-f]{2})", lambda m: chr(int(m.group(1), 16)), s)
    return s


def _parse(body):
    """an entity's text -> (TYPE, [args]), or ("", [(TYPE, [args]), ...]) for a complex entity "( A() B(..) )" """
    toks = [m for m in _TOKEN.finditer(body)]
    pos = [0]

    def peek():
        return toks[pos[0]] if pos[0] < len(toks) else None

    def value():
        m = toks[pos[0]]
        pos[0] += 1
        if m.group(1) is not None:
            return _unescape(m.group(1)[1:-1])
        if m.group(2) is not None:
            return Ref(int(m.group(2)))
        if m.group(3) is not None:
            return _Enum(m.group(3).upper())
        if m.group(4) is not None:
            return float(m.group(4))
        if m.group(5) is not None:
            return None
        if m.group(6) is not None:
            return "*"
        if m.group(7) is not None:                       # TYPE(args) or a bare identifier
            nxt = peek()
            if nxt is not None and nxt.group(8) == "(":
                return (m.group(7).upper(), listing())
            return m.group(7)
        if m.group(8) == "(":
            pos[0] -= 1
            return listing()
        raise ValueError(f"unexpected '{m.group(0)}'")

    def listing():
        pos[0] += 1                                       # "("
        out = []
        while True:
            m = peek()
            if m is None:
                raise ValueError("unbalanced parentheses")
            if m.group(8) == ")":
                pos[0] += 1
                return out
            if m.group(8) == ",":
                pos[0] += 1
                continue
            out.append(value())

    v = value()
    if isinstance(v, list):                               # complex entity: a list of (TYPE, args)
        return "", [x for x in v if isinstance(x, tuple)]
    if not isinstance(v, tuple):
        raise ValueError("not an entity")
    return v


def _entities(text):
    """the entities a material can involve: id -> (TYPE, args)"""
    out = {}
    for m in _ENTITY.finditer(text):
        body = m.group(2).strip()
        t = body.split("(", 1)[0].strip().upper()
        if (not t and re.search(r"UNIT|MEASURE", body)) or (t and (t.startswith(_KEEP) or t.endswith("MEASURE_WITH_UNIT"))):
            try:
                out[int(m.group(1))] = _parse(body)
            except (ValueError, IndexError):
                pass
    return out


def _sub(ent, kind, suffix=False):
    """the arguments of the part named kind (or, with suffix, ending in kind) of an entity, simple or complex"""
    t, a = ent

    def hit(name):
        return name.endswith(kind) if suffix else name == kind
    if t and hit(t):
        return a
    if t == "":
        for st, sa in a:
            if hit(st) and (sa or not suffix):
                return sa
    return None


def _product(ents, ref, depth=0):
    """the product (name, id) a property's target belongs to: product shape -> product definition -> formation ->
    product (also through shape aspects)"""
    e = ents.get(ref) if isinstance(ref, Ref) else None
    if e is None or depth > 8:
        return None
    t, a = e
    if t == "PRODUCT":
        return a[1] or a[0], a[0]
    if t == "PRODUCT_DEFINITION_SHAPE" or t == "SHAPE_ASPECT":
        return _product(ents, a[2], depth + 1)
    if t.startswith("PRODUCT_DEFINITION_FORMATION") or t.startswith("PRODUCT_DEFINITION"):
        return _product(ents, a[2], depth + 1)
    return None


def _unit_elements(ents, ref, depth=0):
    """a unit -> [(dimension 'mass' | 'length' | other, factor to g or cm, exponent)], or None"""
    e = ents.get(ref) if isinstance(ref, Ref) else None
    if e is None or depth > 8:
        return None
    du = _sub(e, "DERIVED_UNIT")
    if du is not None:
        out = []
        for el in du[0]:
            de = ents.get(el)
            if de is None or de[0] != "DERIVED_UNIT_ELEMENT":
                return None
            sub = _unit_elements(ents, de[1][0], depth + 1)
            if sub is None:
                return None
            out += [(d, f, x * de[1][1]) for d, f, x in sub]
        return out
    dim = "mass" if _sub(e, "MASS_UNIT") is not None else "length" if _sub(e, "LENGTH_UNIT") is not None else "other"
    si = _sub(e, "SI_UNIT")
    if si is not None:
        prefix = SI_PREFIX.get(si[0])
        if prefix is None:
            return None
        if si[1] == "GRAM":
            return [("mass", prefix, 1)]
        if si[1] == "METRE":
            return [("length", prefix * 100.0, 1)]
        return [(dim, None, 1)]
    cb = _sub(e, "CONVERSION_BASED_UNIT")
    if cb is not None:                                    # e.g. POUND = 0.45359237 kg, INCH = 25.4 mm
        mw = ents.get(cb[1])
        mwu = _sub(mw, "MEASURE_WITH_UNIT", suffix=True) if mw else None
        if not mwu:
            return None
        val = mwu[0][1][0] if isinstance(mwu[0], tuple) else mwu[0]
        base = _unit_elements(ents, mwu[1], depth + 1)
        if base is None or len(base) != 1 or base[0][1] is None:
            return None
        d, f, x = base[0]
        return [(d, float(val) * f, 1)]
    return None


def _density(ents, item_ref):
    """a density measure -> (g/cm^3 or None, note or None)"""
    e = ents.get(item_ref)
    if e is None:
        return None, "density not found"
    mri = _sub(e, "MEASURE_REPRESENTATION_ITEM")
    if mri is None:
        return None, "density not given as a measure"
    v = mri[1][1][0] if isinstance(mri[1], tuple) else mri[1]
    if not isinstance(v, float):
        return None, "density not a number"
    els = _unit_elements(ents, mri[2])
    if not els:
        return None, f"density {v:g}: unit not understood"
    dims = {}                                             # dimension -> (product of factor^exponent, total exponent)
    for d, f, x in els:
        if f is None or d not in ("mass", "length"):
            return None, f"density {v:g}: unit not understood"
        pf, px = dims.get(d, (1.0, 0.0))
        dims[d] = (pf * f ** x, px + x)
    if set(dims) != {"mass", "length"}:
        return None, f"density {v:g}: unit is not mass per volume"
    (fm, xm), (fl, xl) = dims["mass"], dims["length"]
    note = None
    if (xm, xl) == (3, 2):                                # OpenCASCADE's own writer states g/cm^3 this way
        fm, fl = fm ** (1 / 3), fl ** (1 / 2)             # its units, with the exponents of a density
        fm, fl = fm, fl ** -3
        note = "density unit written as OpenCASCADE does (taken as mass per volume)"
    elif (xm, xl) != (1, -3):
        return None, f"density {v:g}: unit is not mass per volume (mass^{xm:g} length^{xl:g})"
    d = v * fm * fl
    if not DENSITY_RANGE[0] < d < DENSITY_RANGE[1]:
        return None, f"density {d:g} g/cm3 is implausible (unit not understood?)"
    return d, note


def read_step(path):
    """-> ({product name or id: {"name", "density" (g/cm^3) or None, "note"}}, mentions) for the materials a STEP file
    states; mentions is True when the file speaks of materials at all (also if none could be read)"""
    with open(path, "rb") as f:
        data = f.read()
    if not _KEYWORDS.search(data):
        return {}, False
    ents = _entities(data.decode("latin-1"))
    by_target = {}                                        # product shape (or definition) -> {"name", "density", "note"}
    reps = {}                                             # property definition -> representation
    for eid, (t, a) in ents.items():
        if t == "PROPERTY_DEFINITION_REPRESENTATION":
            reps[a[0]] = a[1]
    for eid, (t, a) in ents.items():
        if t != "PROPERTY_DEFINITION" or (a[0] or "").strip().lower() != "material property":
            continue
        rep = ents.get(reps.get(Ref(eid)))
        if rep is None or rep[0] != "REPRESENTATION":
            continue
        slot = by_target.setdefault(a[2], {"name": None, "density": None, "note": None})
        if "density" in (a[1] or "").lower():
            for item in rep[1][1]:
                d, note = _density(ents, item)
                if d is not None or slot["density"] is None:
                    slot["density"], slot["note"] = d, note
        else:
            for item in rep[1][1]:
                it = ents.get(item)
                if it and it[0] == "DESCRIPTIVE_REPRESENTATION_ITEM":
                    n, desc = (it[1][0] or "").strip(), (it[1][1] or "").strip()
                    slot["name"] = desc if n.lower() in _GENERIC and desc else n or desc
    for eid, (t, a) in ents.items():
        if t == "MATERIAL_DESIGNATION":
            for target in (a[1] if isinstance(a[1], list) else [a[1]]):
                slot = by_target.setdefault(target, {"name": None, "density": None, "note": None})
                slot["name"] = slot["name"] or (a[0] or "").strip()
    out = {}
    for target, slot in by_target.items():
        if not slot["name"] and slot["density"] is None:
            continue
        prod = _product(ents, target)
        if prod is None:
            continue
        for key in dict.fromkeys(prod):                   # name, and id when it differs
            if key:
                old = out.get(key)
                if old and (old["name"], old["density"]) != (slot["name"], slot["density"]):
                    old["note"] = "the file gives this product different materials; the first is used"
                else:
                    out[key] = dict(slot)
    return out, True


# ------------------------------------------------------------------ material types: import (CAD -> Geant4) and export

VACUUM = "G4_Galactic"
ELEMENT_NAMES = dict(zip(
    "H He Li Be B C N O F Ne Na Mg Al Si P S Cl Ar K Ca Sc Ti V Cr Mn Fe Co Ni Cu Zn Ga Ge As Se Br Kr Rb Sr Y Zr Nb Mo "
    "Tc Ru Rh Pd Ag Cd In Sn Sb Te I Xe Cs Ba La Ce Pr Nd Pm Sm Eu Gd Tb Dy Ho Er Tm Yb Lu Hf Ta W Re Os Ir Pt Au Hg Tl "
    "Pb Bi Po At Rn Fr Ra Ac Th Pa U Np Pu Am Cm Bk Cf".split(),
    "Hydrogen Helium Lithium Beryllium Boron Carbon Nitrogen Oxygen Fluorine Neon Sodium Magnesium Aluminium Silicon "
    "Phosphorus Sulfur Chlorine Argon Potassium Calcium Scandium Titanium Vanadium Chromium Manganese Iron Cobalt Nickel "
    "Copper Zinc Gallium Germanium Arsenic Selenium Bromine Krypton Rubidium Strontium Yttrium Zirconium Niobium "
    "Molybdenum Technetium Ruthenium Rhodium Palladium Silver Cadmium Indium Tin Antimony Tellurium Iodine Xenon Caesium "
    "Barium Lanthanum Cerium Praseodymium Neodymium Promethium Samarium Europium Gadolinium Terbium Dysprosium Holmium "
    "Erbium Thulium Ytterbium Lutetium Hafnium Tantalum Tungsten Rhenium Osmium Iridium Platinum Gold Mercury Thallium "
    "Lead Bismuth Polonium Astatine Radon Francium Radium Actinium Thorium Protactinium Uranium Neptunium Plutonium "
    "Americium Curium Berkelium Californium".split()))
EXPORT_NAMES = {          # CAD material names for Geant4 materials (read back as the same material, see propose)
    "G4_Galactic": "Vacuum", "G4_AIR": "Air", "G4_WATER": "Water", "G4_STAINLESS-STEEL": "Stainless steel",
    "G4_PLASTIC_SC_VINYLTOLUENE": "Plastic scintillator (PVT)", "G4_KAPTON": "Kapton", "G4_MYLAR": "Mylar",
    "G4_PLEXIGLASS": "PMMA (acrylic)", "G4_POLYETHYLENE": "Polyethylene", "G4_TEFLON": "PTFE (Teflon)",
    "G4_NYLON-6-6": "Nylon 6-6", "G4_POLYCARBONATE": "Polycarbonate", "G4_POLYSTYRENE": "Polystyrene",
    "G4_POLYOXYMETHYLENE": "POM (Delrin)", "G4_Pyrex_Glass": "Borosilicate glass (Pyrex)", "G4_GLASS_PLATE": "Glass",
    "G4_BRASS": "Brass", "G4_BRONZE": "Bronze", "G4_C": "Carbon (graphite)",
}


def cad_name(material):
    """the name a Geant4 material gets in a CAD file: Aluminium for G4_Al, Stainless steel, ...; own materials keep
    their name"""
    if material in EXPORT_NAMES:
        return EXPORT_NAMES[material]
    if material.startswith("G4_"):
        rest = material[3:]
        if rest in ELEMENT_NAMES:
            return ELEMENT_NAMES[rest]
        words = re.split(r"[_]+", rest)
        return " ".join(w if len(w) <= 4 and w.isupper() else w.lower() for w in words).capitalize() \
            if len(words) > 1 else rest
    return material


_REVERSE = {}


def nist_by_cad_name(name, nist):
    """the NIST material a CAD name stands for, exactly: its Geant4 name (with or without G4_) or the name Accelotl
    writes for it on export (case-insensitive); None if there is none"""
    if not _REVERSE:
        for g4 in nist:
            _REVERSE.setdefault(cad_name(g4).lower(), g4)
            _REVERSE.setdefault(g4.lower(), g4)
            _REVERSE.setdefault(g4[3:].lower() if g4.startswith("G4_") else g4.lower(), g4)
    return _REVERSE.get((name or "").strip().lower())


def kg_m3(d_g_cm3):
    """g/cm^3 -> kg/m^3, for display"""
    return None if d_g_cm3 is None else d_g_cm3 * 1000.0


def _density_of(material, nist, user_materials):
    if material in user_materials:
        return user_materials[material].get("density")
    nd = nist.get(material)
    return nd.get("density") if isinstance(nd, dict) else nd


def import_groups(model, import_id, nist):
    """the material types the CAD file names for the parts of an import, in the order the parts come in the file;
    for each: the parts, the file's density, the Geant4 material proposed for ALL of them, and what they are now.
    The parts without a material in the file come last, as one group (name None)."""
    if not any(i["id"] == import_id for i in model.imports):
        raise ValueError(f"no import '{import_id}'")
    ps = [(p.id, p.cad.get("file_material"), p.material) for p in model.placements if p.cad and p.cad.get("import") == import_id]
    return _groups(ps, nist, model.materials)


def file_groups(path, fmt_, cache, nist, user_materials, name):
    """the material types of a CAD file that is not imported yet (e.g. dropped onto the view), its parts named as
    the import `name` would name them; files other than STEP name no materials: one group, all parts"""
    if fmt_ != "step":
        return [{"name": None, "density": None, "parts": [], "count": None, "current": [], "proposal": None,
                 "define": None, "note": "the file names no materials", "density_kg_m3": None, "proposal_density_kg_m3": None}]
    data = cache.read(path, "step", 1.0)[3]
    ps = [(name + "/" + "/".join(s.path) if s.path else name, getattr(s, "material", None), None) for s in data]
    return _groups(ps, nist, user_materials)


def _groups(ps, nist, user_materials):
    """[(part id, file material or None, current material)] -> the material types (see import_groups)"""
    from .onshape import propose_material
    order, by = [], {}
    for pid, fm, current in ps:
        key = fm["name"] if fm else None
        g = by.get(key)
        if g is None:
            g = by[key] = {"name": key, "density": fm["density"] if fm else None, "parts": [], "current": [],
                           "file_note": fm.get("note") if fm and fm["density"] is None else None, "mixed": False}
            order.append(key)
        g["parts"].append(pid)
        if current is not None and current not in g["current"]:
            g["current"].append(current)
        if fm and fm["density"] is not None and g["density"] is not None and abs(fm["density"] - g["density"]) > 1e-9 * g["density"]:
            g["mixed"] = True
    out = []
    for key in [k for k in order if k is not None] + ([None] if None in by else []):
        g = by[key]
        if key is None:
            g.update(proposal=None, define=None, note="no material in the file")
        else:
            pr = propose_material(key, g["density"], nist, user_materials, source="the file")
            g.update(proposal=pr["material"], define=pr.get("define"), note=pr["note"])
            if g["file_note"]:
                g["note"] += f"; {g['file_note']}"
            if g["mixed"]:
                g["note"] += "; the file gives these parts different densities (the first is used)"
        g["density_kg_m3"] = kg_m3(g["density"])
        pd = g["density"] if g["define"] else _density_of(g["proposal"], nist, user_materials) if g["proposal"] else None
        g["proposal_density_kg_m3"] = kg_m3(pd)
        g["count"] = len(g["parts"])
        out.append(g)
    return out


def import_ops(import_id, decisions, new_import=None):
    """the user's choices -> reviewed edits. decisions: [{"name": CAD material or None, "material": Geant4 material,
    "define": a `material` line or None}]. A named material: one override line for all its parts
    (`override ID/* cadmaterial="Steel" material=G4_Fe`); the parts without one: the import's material=.
    new_import: the `import ...` line of an import not in the file yet (a dropped file): its material and override
    lines become part of that one edit (each reviewed edit must stand on its own)"""
    from .syntax import quote
    ops, defined, lines = [], set(), []
    material = None
    for d in decisions:
        if d.get("define") and d["material"] not in defined:
            defined.add(d["material"])
            ops.append({"op": "define_material", "name": d["material"], "line": d["define"],
                        "label": f"define {d['material']} (CAD file: {d.get('name')})"})
        if d.get("name") is None:
            material = d["material"]
            if new_import is None:
                ops.append({"op": "set_import", "target": import_id, "key": "material", "value": d["material"],
                            "label": f"{import_id}: parts without a material in the file → {d['material']}"})
        elif new_import is None:
            ops.append({"op": "cad_material", "import": import_id, "cadmaterial": d["name"], "material": d["material"]})
        else:
            if '"' in d["name"]:
                raise ValueError(f"the CAD material name {d['name']!r} has a double quote, which an .acc file cannot hold")
            lines.append(f"  override {import_id}/* cadmaterial={quote(d['name'].strip())} material={d['material']}")
    if new_import is not None:
        line = new_import + (f" material={material}" if material else "")
        ops.append({"op": "add_import", "name": import_id, "line": "\n".join([line] + lines),
                    "label": f"import {import_id}" + (f" ({len(lines)} material type{'' if len(lines) == 1 else 's'} from the file)" if lines else "")})
    return ops


def export_groups(model, nist):
    """the Geant4 materials of the parts a CAD export writes (enabled parts), in order of the first part of each;
    for each: the parts, the CAD name proposed for ALL of them, and the material's density"""
    order, by = [], {}
    for p in model.placements:
        if not p.enabled or p.material is None:
            continue
        g = by.get(p.material)
        if g is None:
            d = _density_of(p.material, nist, model.materials)
            g = by[p.material] = {"material": p.material, "cad_name": cad_name(p.material), "density": d,
                                  "density_kg_m3": kg_m3(d), "parts": []}
            order.append(p.material)
        g["parts"].append(p.id)
    return [dict(by[k], count=len(by[k]["parts"])) for k in order]


def export_materials(model, nist, names=None):
    """part id -> {"name", "density" (g/cm^3)} for a CAD export. names: Geant4 material -> CAD name, or None/""
    for "no material in the CAD file"; materials not in names get their proposed CAD name (names=None: all of them)"""
    out = {}
    for g in export_groups(model, nist):
        nm = g["cad_name"] if names is None or g["material"] not in names else names[g["material"]]
        if nm:
            for pid in g["parts"]:
                out[pid] = {"name": nm, "density": g["density"]}
    return out
