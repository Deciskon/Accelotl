"""A self-contained demo project: a synthetic STEP assembly (made with OpenCASCADE) and a .acc
file that imports it, adds primitives, detectors and a beam. `./acc example DIR` writes it; the
GUI tests use it as their CAD fixture."""
import math
import os

from . import cad, geom

DEMO_ACC = """# Accelotl demo: a synthetic CAD assembly (demo.step) plus primitives, detectors and a beam.
#   ./acc gui demo.acc        ./acc run demo.acc        ./acc run demo.acc --check
param tol=0.01

world material=G4_Galactic

# the CAD assembly: every part gets a material (the STEP file carries none)
# (the six bolts go through the downstream flange, which has no holes: "Check geometry" finds these 6 overlaps)
import demo.step name=demo tol=$tol mode=auto material=G4_Al
  override demo/bolt* material=G4_STAINLESS-STEEL
  override demo/flange* material=G4_Cu

material Scint density=1.032 elements=C:9,H:10
part screen box size=80,80,2 material=Scint position=0,0,140 sensitive=edep
virtualdetector entrance tubs rOut=60 length=0.01 position=0,0,-80
virtualdetector exit tubs rOut=60 length=0.01 position=0,0,160

beam particle=mu+ momentum=28 position=0,0,-120 direction=0,0,1
physics FTFP_BERT
run events=1000 threads=2 seed=1 tracks=20
"""


def write_demo_step(path):
    """13 solids in a two-level assembly: a tube, two flanges, a ring of six bolts, three blocks
    (one with a fillet, so it is meshed) and a sleeve."""
    from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
    from OCP.BRepFilletAPI import BRepFilletAPI_MakeFillet
    from OCP.TopAbs import TopAbs_EDGE
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    from OCP.gp import gp_Pnt
    T = geom.Transform
    R = geom.rotation_matrix
    tube = cad.primitive_shape("tubs", {"rIn": 18, "rOut": 20, "length": 120})
    flange = cad.primitive_shape("tubs", {"rIn": 20, "rOut": 45, "length": 6})
    bolt = cad.primitive_shape("tubs", {"rIn": 0, "rOut": 2, "length": 14})
    sleeve = cad.primitive_shape("tubs", {"rIn": 20, "rOut": 22, "length": 30})
    block = cad.primitive_shape("box", {"size": [30, 12, 8]})
    raw = BRepPrimAPI_MakeBox(gp_Pnt(-15, -6, -4), 30, 12, 8).Shape()
    f = BRepFilletAPI_MakeFillet(raw)
    e = TopExp_Explorer(raw, TopAbs_EDGE)
    f.Add(2.0, TopoDS.Edge(e.Current()))
    rounded = f.Shape()
    items = [
        {"name": "tube", "shape": tube, "transform": T(), "color": (0.75, 0.77, 0.80)},
        {"name": "flange_us", "shape": flange, "transform": T(t=(0, 0, -63)), "color": (0.85, 0.5, 0.25)},
        {"name": "flange_ds", "shape": flange, "transform": T(t=(0, 0, 63)), "color": (0.85, 0.5, 0.25)},
        {"name": "sleeve", "shape": sleeve, "transform": T(t=(0, 0, 20)), "color": (0.5, 0.6, 0.75)},
    ]
    for k in range(6):
        a = math.radians(60 * k)
        items.append({"name": f"bolt_{k + 1}", "shape": bolt, "transform": T(t=(36 * math.cos(a), 36 * math.sin(a), 63)), "color": (0.35, 0.35, 0.38)})
    items.append({"name": "support_left", "shape": block, "transform": T(R([("Z", 20)]), (-45, -40, 0)), "color": (0.3, 0.55, 0.35)})
    items.append({"name": "support_right", "shape": block, "transform": T(R([("Z", -20)]), (45, -40, 0)), "color": (0.3, 0.55, 0.35)})
    items.append({"name": "bracket", "shape": rounded, "transform": T(R([("X", 90), ("Y", 15)]), (0, 50, -30)), "color": (0.6, 0.4, 0.7)})
    cad.write_step(path, items)
    return len(items)


def write_example(dir_):
    os.makedirs(dir_, exist_ok=True)
    n = write_demo_step(os.path.join(dir_, "demo.step"))
    acc = os.path.join(dir_, "demo.acc")
    if not os.path.exists(acc):
        with open(acc, "w") as f:
            f.write(DEMO_ACC)
    return acc, n
