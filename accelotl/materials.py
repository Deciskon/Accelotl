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


def is_known(name, user_materials):
    return name in user_materials or name in nist()
