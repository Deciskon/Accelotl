"""Materials: Geant4's NIST database (names and densities dumped from Geant4 11.4.2,
accelotl/data/nist_materials.json) plus materials defined in the .acc file."""
import json
import os

ELEMENTS = ("H He Li Be B C N O F Ne Na Mg Al Si P S Cl Ar K Ca Sc Ti V Cr Mn Fe Co Ni Cu Zn Ga Ge As Se Br Kr "
            "Rb Sr Y Zr Nb Mo Tc Ru Rh Pd Ag Cd In Sn Sb Te I Xe Cs Ba La Ce Pr Nd Pm Sm Eu Gd Tb Dy Ho Er Tm Yb "
            "Lu Hf Ta W Re Os Ir Pt Au Hg Tl Pb Bi Po At Rn Fr Ra Ac Th Pa U Np Pu Am Cm Bk Cf").split()

_NIST = None


def nist():
    """{name: {"density": g/cm3, "state": ...}}"""
    global _NIST
    if _NIST is None:
        path = os.path.join(os.path.dirname(__file__), "data", "nist_materials.json")
        with open(path) as f:
            _NIST = {m["name"]: m for m in json.load(f)}
    return _NIST


_COMP = None


def nist_compositions():
    """Geant4's NIST materials as Geant4 builds them ({"materials": {name: {...}}, "elements": {name: {...}}}); written by
    `accrun --nist-dump accelotl/data/nist_compositions.json` (elements with isotopes, mass fractions, density g/cm3,
    state, temperature K, pressure Pa, mean excitation energy eV)"""
    global _COMP
    if _COMP is None:
        path = os.path.join(os.path.dirname(__file__), "data", "nist_compositions.json")
        with open(path) as f:
            d = json.load(f)
        _COMP = {"geant4": d["geant4"], "materials": {m["name"]: m for m in d["materials"]}, "elements": d["elements"]}
    return _COMP


def is_known(name, user_materials):
    return name in user_materials or name in nist()


# ---------------------------------------------------------------------------- display colours (GUI only)
# The colour a part is SHOWN with when nothing else gives it one (a GDML file carries no colours) or when the
# GUI colours by material. Physics never depends on it. First match wins (tested on the upper-case name).
_DISPLAY = [
    (("WATER",), (0.30, 0.55, 0.95)),
    (("COPPER", "G4_CU", "CU_"), (0.85, 0.52, 0.32)),
    (("BRASS", "BRONZE"), (0.85, 0.72, 0.35)),
    (("G4_AU", "GOLD"), (0.95, 0.78, 0.25)),
    (("G4_AL", "ALUMIN"), (0.78, 0.80, 0.84)),
    (("STAINLESS", "STEEL", "G4_FE", "IRON"), (0.56, 0.60, 0.66)),
    (("G4_TI", "TITAN"), (0.62, 0.62, 0.70)),
    (("TUNGSTEN", "G4_W", "LEAD", "G4_PB"), (0.38, 0.40, 0.46)),
    (("SCINT", "VINYLTOLUENE", "BC4", "BC-4", "EJ2", "EJ-2", "POLYSTYRENE"), (0.30, 0.80, 0.50)),
    (("PTFE", "TEFLON"), (0.95, 0.95, 0.93)),
    (("KAPTON", "POLYIMIDE"), (0.90, 0.58, 0.12)),
    (("MYLAR",), (0.80, 0.82, 0.92)),
    (("FR4", "FR-4", "G10"), (0.20, 0.55, 0.28)),
    (("PEEK",), (0.86, 0.78, 0.58)),
    (("POLYETHYLENE", "POLYURETHANE", "NYLON", "PMMA", "PLEXIGLAS", "ACRYLIC", "STYCAST", "EPOXY"), (0.88, 0.88, 0.80)),
    (("SIPM", "G4_SI", "SILICON"), (0.30, 0.32, 0.52)),
]


def display_color(name, density=None):
    """[r, g, b, a] to show a part of material `name` (density g/cm3): gases and vacuum faintly transparent."""
    import colorsys
    import hashlib
    if not name:
        return [0.7, 0.72, 0.76, 1.0]
    if density is not None and density < 0.01:
        return [0.55, 0.75, 1.0, 0.12]
    up = name.upper()
    for keys, rgb in _DISPLAY:
        if any(k in up for k in keys):
            return [*rgb, 1.0]
    h = int(hashlib.sha1(name.encode()).hexdigest()[:6], 16) % 360 / 360.0   # any other material: a stable hue
    return [*colorsys.hsv_to_rgb(h, 0.45, 0.82), 1.0]


def density_of(name, user_materials):
    if name in (user_materials or {}):
        return user_materials[name].get("density")
    m = nist().get(name)
    return m["density"] if m else None
