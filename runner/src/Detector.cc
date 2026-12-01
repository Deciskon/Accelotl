#include "Detector.hh"
#include "Fields.hh"
#include "Sensitive.hh"

#include "G4ChordFinder.hh"
#include "G4ClassicalRK4.hh"
#include "G4DormandPrince745.hh"
#include "G4EqEMFieldWithEDM.hh"
#include "G4EqEMFieldWithSpin.hh"
#include "G4EqMagElectricField.hh"
#include "G4FieldManager.hh"
#include "G4MagIntegratorDriver.hh"
#include "G4PropagatorInField.hh"
#include "G4TransportationManager.hh"

#include "G4Box.hh"
#include "G4Cons.hh"
#include "G4CutTubs.hh"
#include "G4DisplacedSolid.hh"
#include "G4Ellipsoid.hh"
#include "G4EllipticalTube.hh"
#include "G4ExtrudedSolid.hh"
#include "G4GenericPolycone.hh"
#include "G4IntersectionSolid.hh"
#include "G4IonisParamMat.hh"
#include "G4MultiUnion.hh"
#include "G4Orb.hh"
#include "G4Para.hh"
#include "G4Polyhedra.hh"
#include "G4QuadrangularFacet.hh"
#include "G4SubtractionSolid.hh"
#include "G4Torus.hh"
#include "G4Trap.hh"
#include "G4Trd.hh"
#include "G4UnionSolid.hh"
#include "G4Exception.hh"
#include "G4LogicalVolume.hh"
#include "G4Material.hh"
#include "G4NistManager.hh"
#include "G4PVPlacement.hh"
#include "G4Polycone.hh"
#include "G4SDManager.hh"
#include "G4Sphere.hh"
#include "G4SystemOfUnits.hh"
#include "G4TessellatedSolid.hh"
#include "G4Transform3D.hh"
#include "G4TriangularFacet.hh"
#include "G4Tubs.hh"
#include "G4UserLimits.hh"
#include "G4VisAttributes.hh"

#include <algorithm>
#include <atomic>
#include <chrono>
#include <thread>
#include <cstdint>
#include <fstream>
#include <stdexcept>

namespace acc {

G4Material* DetectorConstruction::GetMaterial(const std::string& name) {
  if (G4Material* m = G4Material::GetMaterial(name, false)) return m;
  auto* nist = G4NistManager::Instance();
  for (const auto& md : fP["materials"].arr) {           // defined in the .acc file
    if (md["name"].s() != name) continue;
    const std::string st = md["state"].s("solid");
    const G4State state = st == "gas" ? kStateGas : st == "liquid" ? kStateLiquid : kStateSolid;
    const double temp = md["temperature"].d(NTP_Temperature / kelvin) * kelvin;    // Geant4's defaults
    const double pres = md["pressure"].d(CLHEP::STP_Pressure / hep_pascal) * hep_pascal;
    auto finish = [&](G4Material* m) {
      if (md.has("mee")) m->GetIonisation()->SetMeanExcitationEnergy(md["mee"].d() * eV);
      return m;
    };
    if (md.has("elements")) {
      const auto& comp = md["elements"].arr;
      auto* m = new G4Material(name, md["density"].d() * g / cm3, static_cast<G4int>(comp.size()), state, temp, pres);
      for (const auto& c : comp) {
        G4Element* e = nist->FindOrBuildElement(c[0].s());
        if (!e) throw std::runtime_error("unknown element " + c[0].s() + " in " + name);
        m->AddElement(e, static_cast<G4int>(c[1].d()));
      }
      return finish(m);
    }
    const auto& comp = md["fractions"].arr;
    auto* m = new G4Material(name, md["density"].d() * g / cm3, static_cast<G4int>(comp.size()), state, temp, pres);
    for (const auto& c : comp) {          // [ref, mass fraction, "element" | "material"] (marked by the compiler)
      const std::string ref = c[0].s();
      if (c[2].s() == "element") {
        G4Element* e = nist->FindOrBuildElement(ref);   // natural isotope composition
        if (!e) throw std::runtime_error("unknown element " + ref + " in " + name);
        m->AddElement(e, c[1].d());
      } else {
        m->AddMaterial(GetMaterial(ref), c[1].d());
      }
    }
    return finish(m);
  }
  if (G4Material* m = nist->FindOrBuildMaterial(name)) return m;   // NIST, natural isotopes
  throw std::runtime_error("unknown material " + name);
}

G4VSolid* DetectorConstruction::MakeSolid(const Json& s) {
  const std::string kind = s["kind"].s(), name = s["key"].s();
  if (kind == "box") {
    const auto h = s["half"].vec();
    return new G4Box(name, h[0] * mm, h[1] * mm, h[2] * mm);
  }
  if (kind == "tubs")
    return new G4Tubs(name, s["rmin"].d() * mm, s["rmax"].d() * mm, s["dz"].d() * mm, s["sphi"].d() * deg, s["dphi"].d() * deg);
  if (kind == "sphere")
    return new G4Sphere(name, s["rmin"].d() * mm, s["rmax"].d() * mm, s["sphi"].d() * deg, s["dphi"].d() * deg,
                        s["stheta"].d() * deg, s["dtheta"].d() * deg);
  if (kind == "polycone") {
    auto z = s["z"].vec(), rmin = s["rmin"].vec(), rmax = s["rmax"].vec();
    for (auto* v : {&z, &rmin, &rmax}) for (auto& x : *v) x *= mm;
    return new G4Polycone(name, s["sphi"].d() * deg, s["dphi"].d() * deg, static_cast<G4int>(z.size()), z.data(), rmin.data(), rmax.data());
  }
  if (kind == "tessellated") {
    std::ifstream f(fP.path(s["mesh_file"].s()), std::ios::binary);
    if (!f) throw std::runtime_error("cannot open the mesh file of " + name);
    const long nv = s["nv"].i(), nf = s["nf"].i();
    std::vector<double> v(static_cast<std::size_t>(3 * nv));
    std::vector<std::uint32_t> fc(static_cast<std::size_t>(3 * nf));
    f.seekg(s["v_offset"].i());
    f.read(reinterpret_cast<char*>(v.data()), static_cast<std::streamsize>(v.size() * sizeof(double)));
    f.seekg(s["f_offset"].i());
    f.read(reinterpret_cast<char*>(fc.data()), static_cast<std::streamsize>(fc.size() * sizeof(std::uint32_t)));
    if (!f) throw std::runtime_error("short mesh file for " + name);
    const auto t0 = std::chrono::steady_clock::now();
    auto* t = new G4TessellatedSolid(name);
    MeshReport rep{name, nf, 0};
    auto P = [&](std::uint32_t k) { return G4ThreeVector(v[3 * k] * mm, v[3 * k + 1] * mm, v[3 * k + 2] * mm); };
    for (long i = 0; i < nf; ++i) {
      auto* facet = new G4TriangularFacet(P(fc[3 * i]), P(fc[3 * i + 1]), P(fc[3 * i + 2]), ABSOLUTE);
      if (!facet->IsDefined() || !t->AddFacet(facet)) ++rep.rejected;   // degenerate (too small / too narrow)
    }
    rep.facetSeconds = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
    fMeshes.push_back(rep);
    fToClose.push_back(t);          // closed later, in parallel (see Construct)
    return t;
  }
  if (kind == "g4") return MakeG4Solid(s["node"], name);
  throw std::runtime_error("unknown solid kind " + kind);
}

// A solid given as Geant4 class name and constructor arguments (lengths mm, angles deg), as Geant4's GDML reader
// builds it (G4GDMLReadSolids): booleans, displaced solids and multi-union nodes take G4Transform3D(rot, pos).
G4VSolid* DetectorConstruction::MakeG4Solid(const Json& n, const std::string& name) {
  const std::string t = n["type"].s();
  auto L = [&](const char* k) { return n[k].d(0.0) * mm; };
  auto A = [&](const char* k) { return n[k].d(0.0) * deg; };
  auto Ls = [&](const char* k) { auto v = n[k].vec(); for (auto& x : v) x *= mm; return v; };
  auto transform = [](const Json& r, const Json& p) {
    const auto R = r.vec(), t = p.vec();
    G4RotationMatrix rot(CLHEP::HepRep3x3(R[0], R[1], R[2], R[3], R[4], R[5], R[6], R[7], R[8]));
    rot.rectify();
    return G4Transform3D(rot, G4ThreeVector(t[0] * mm, t[1] * mm, t[2] * mm));
  };
  if (t == "G4Box") return new G4Box(name, L("dx"), L("dy"), L("dz"));
  if (t == "G4Tubs") return new G4Tubs(name, L("rmin"), L("rmax"), L("dz"), A("sphi"), A("dphi"));
  if (t == "G4CutTubs") {
    const auto lo = n["low"].vec(), hi = n["high"].vec();
    return new G4CutTubs(name, L("rmin"), L("rmax"), L("dz"), A("sphi"), A("dphi"), G4ThreeVector(lo[0], lo[1], lo[2]),
                         G4ThreeVector(hi[0], hi[1], hi[2]));
  }
  if (t == "G4Cons") return new G4Cons(name, L("rmin1"), L("rmax1"), L("rmin2"), L("rmax2"), L("dz"), A("sphi"), A("dphi"));
  if (t == "G4Polycone" || t == "G4Polyhedra") {
    auto z = Ls("z"), rmin = Ls("rmin"), rmax = Ls("rmax");
    const auto nz = static_cast<G4int>(z.size());
    if (t == "G4Polycone") return new G4Polycone(name, A("sphi"), A("dphi"), nz, z.data(), rmin.data(), rmax.data());
    return new G4Polyhedra(name, A("sphi"), A("dphi"), static_cast<G4int>(n["nside"].i()), nz, z.data(), rmin.data(), rmax.data());
  }
  if (t == "G4GenericPolycone" || t == "G4GenericPolyhedra") {
    auto r = Ls("r"), z = Ls("z");
    const auto nr = static_cast<G4int>(r.size());
    if (t == "G4GenericPolycone") return new G4GenericPolycone(name, A("sphi"), A("dphi"), nr, r.data(), z.data());
    return new G4Polyhedra(name, A("sphi"), A("dphi"), static_cast<G4int>(n["nside"].i()), nr, r.data(), z.data());
  }
  if (t == "G4Sphere") return new G4Sphere(name, L("rmin"), L("rmax"), A("sphi"), A("dphi"), A("stheta"), A("dtheta"));
  if (t == "G4Orb") return new G4Orb(name, L("r"));
  if (t == "G4Torus") return new G4Torus(name, L("rmin"), L("rmax"), L("rtor"), A("sphi"), A("dphi"));
  if (t == "G4Trd") return new G4Trd(name, L("dx1"), L("dx2"), L("dy1"), L("dy2"), L("dz"));
  if (t == "G4Trap")
    return new G4Trap(name, L("dz"), A("theta"), A("phi"), L("dy1"), L("dx1"), L("dx2"), A("alpha1"), L("dy2"), L("dx3"), L("dx4"), A("alpha2"));
  if (t == "G4Para") return new G4Para(name, L("dx"), L("dy"), L("dz"), A("alpha"), A("theta"), A("phi"));
  if (t == "G4EllipticalTube") return new G4EllipticalTube(name, L("dx"), L("dy"), L("dz"));
  if (t == "G4Ellipsoid") return new G4Ellipsoid(name, L("ax"), L("by"), L("cz"), L("zcut1"), L("zcut2"));
  if (t == "G4ExtrudedSolid") {
    std::vector<G4TwoVector> poly;
    for (const auto& p : n["polygon"].arr) poly.emplace_back(p[0].d() * mm, p[1].d() * mm);
    std::vector<G4ExtrudedSolid::ZSection> secs;
    for (const auto& s : n["sections"].arr) secs.emplace_back(s[0].d() * mm, G4TwoVector(s[1].d() * mm, s[2].d() * mm), s[3].d());
    return new G4ExtrudedSolid(name, poly, secs);
  }
  if (t == "G4TessellatedSolid") {
    auto* ts = new G4TessellatedSolid(name);
    MeshReport rep{name, 0, 0};
    for (const auto& f : n["facets"].arr) {
      const auto& v = f["v"].arr;
      auto P = [&](std::size_t i) { return G4ThreeVector(v[i][0].d() * mm, v[i][1].d() * mm, v[i][2].d() * mm); };
      const G4FacetVertexType type = f["rel"].truthy(false) ? RELATIVE : ABSOLUTE;
      G4VFacet* facet = v.size() == 4 ? static_cast<G4VFacet*>(new G4QuadrangularFacet(P(0), P(1), P(2), P(3), type))
                                      : static_cast<G4VFacet*>(new G4TriangularFacet(P(0), P(1), P(2), type));
      ++rep.facets;
      if (!facet->IsDefined() || !ts->AddFacet(facet)) ++rep.rejected;
    }
    fMeshes.push_back(rep);
    fToClose.push_back(ts);          // closed later, with the other meshes
    return ts;
  }
  if (t == "G4UnionSolid" || t == "G4SubtractionSolid" || t == "G4IntersectionSolid") {
    G4VSolid* a = MakeG4Solid(n["a"], name + "_a");
    G4VSolid* b = MakeG4Solid(n["b"], name + "_b");
    const G4Transform3D tr = transform(n["rot"], n["pos"]);
    if (t == "G4UnionSolid") return new G4UnionSolid(name, a, b, tr);
    if (t == "G4SubtractionSolid") return new G4SubtractionSolid(name, a, b, tr);
    return new G4IntersectionSolid(name, a, b, tr);
  }
  if (t == "G4DisplacedSolid") return new G4DisplacedSolid(name, MakeG4Solid(n["solid"], name + "_d"), transform(n["rot"], n["pos"]));
  if (t == "G4MultiUnion") {
    auto* mu = new G4MultiUnion(name);
    int k = 0;
    for (const auto& x : n["nodes"].arr) mu->AddNode(MakeG4Solid(x["solid"], name + "_n" + std::to_string(k++)), transform(x["rot"], x["pos"]));
    mu->Voxelize();
    return mu;
  }
  throw std::runtime_error("unknown Geant4 solid type " + t + " in " + name);
}

G4VPhysicalVolume* DetectorConstruction::Construct() {
  const auto& w = fP["world"];
  const auto h = w["half"].vec();
  auto* worldSolid = new G4Box("world", h[0] * mm, h[1] * mm, h[2] * mm);
  auto* worldLV = new G4LogicalVolume(worldSolid, GetMaterial(w["material"].s()), "world");
  worldLV->SetVisAttributes(G4VisAttributes::GetInvisible());
  fWorld = new G4PVPlacement(nullptr, G4ThreeVector(), worldLV, "world", nullptr, false, 0, false);

  std::vector<G4VSolid*> solids;
  for (const auto& s : fP["solids"].arr) solids.push_back(MakeSolid(s));
  // Closing a G4TessellatedSolid (voxelisation and checks) grows faster than linearly with its facets
  // (measured: 470k facets 44 s); the solids are independent, so they are closed in parallel threads.
  {
    const auto t0 = std::chrono::steady_clock::now();
    std::atomic<std::size_t> next{0};
    std::vector<double> secs(fToClose.size());
    auto work = [&]() {
      for (std::size_t i; (i = next++) < fToClose.size();) {
        const auto a = std::chrono::steady_clock::now();
        fToClose[i]->SetSolidClosed(true);
        secs[i] = std::chrono::duration<double>(std::chrono::steady_clock::now() - a).count();
      }
    };
    const unsigned n = std::max(1u, std::min<unsigned>(std::thread::hardware_concurrency(), static_cast<unsigned>(fToClose.size())));
    std::vector<std::thread> pool;
    for (unsigned k = 1; k < n; ++k) pool.emplace_back(work);
    work();
    for (auto& th : pool) th.join();
    for (std::size_t i = 0; i < fToClose.size(); ++i) fMeshes[i].closeSeconds = secs[i];
    const double total = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
    if (total > 2) G4cout << "accrun: " << fToClose.size() << " meshes closed in " << total << " s (" << n << " threads)" << G4endl;
  }

  // step limits: `physics stepmax` in every volume, a volume's own (finer) stepmax in that volume only.
  // One logical volume per placement, so a limit never reaches another part (nor a daughter: Geant4 limits
  // belong to the logical volume they are set on).
  G4UserLimits* limits = nullptr;
  const auto& phys = fP["physics"];
  if (phys.has("stepmax")) limits = new G4UserLimits(phys["stepmax"].d() * mm);
  if (w.has("stepmax")) worldLV->SetUserLimits(new G4UserLimits(w["stepmax"].d() * mm));
  else if (limits) worldLV->SetUserLimits(limits);
  for (const auto& vd : fP["volumes"].arr) {
    PlacedVolume pv;
    pv.id = vd["id"].s();
    pv.role = vd["role"].s("passive");
    pv.solid = solids.at(static_cast<std::size_t>(vd["solid"].i()));
    const auto R = vd["rotation"].vec(), t = vd["position"].vec();       // in the mother's frame
    CLHEP::HepRep3x3 rep(R[0], R[1], R[2], R[3], R[4], R[5], R[6], R[7], R[8]);
    G4RotationMatrix rot(rep);
    rot.rectify();                                        // remove the last-digit non-orthogonality of the doubles
    const G4ThreeVector pos(t[0] * mm, t[1] * mm, t[2] * mm);
    G4LogicalVolume* mother = worldLV;
    pv.rot = rot;
    pv.pos = pos;
    if (vd.has("parent")) {                               // a daughter (GDML imports): placed in its mother volume
      pv.parent = static_cast<int>(vd["parent"].i());
      if (pv.parent < 0 || pv.parent >= static_cast<int>(fPlaced.size())) throw std::runtime_error("volume " + pv.id + ": bad parent index");
      const PlacedVolume& m = fPlaced[static_cast<std::size_t>(pv.parent)];
      mother = m.lv;
      pv.rot = m.rot * rot;
      pv.pos = m.rot * pos + m.pos;
    }
    pv.lv = new G4LogicalVolume(const_cast<G4VSolid*>(pv.solid), GetMaterial(vd["material"].s()), pv.id);
    if (vd.has("stepmax")) pv.lv->SetUserLimits(new G4UserLimits(vd["stepmax"].d() * mm));
    else if (limits) pv.lv->SetUserLimits(limits);
    // G4PVPlacement with a G4Transform3D takes the OBJECT rotation (unlike the G4RotationMatrix* form)
    pv.pv = new G4PVPlacement(G4Transform3D(rot, pos), pv.lv, pv.id, mother, false, static_cast<G4int>(vd["detector_id"].i()), false);
    fPlaced.push_back(pv);
  }
  return fWorld;
}

void DetectorConstruction::ConstructSDandField() {
  // the field (per thread; the maps themselves are shared, read only)
  if (fFields && !fFields->empty()) {
    auto* field = new TotalField(fFields);
    const auto& sp = fP["spin"];
    const auto& tr = fP["tracking"];
    const bool spin = sp.truthy(false) || sp.type == Json::Object;
    G4EquationOfMotion* eq;
    int nvar;
    if (spin && sp.has("eta")) {            // BMT + EDM (G4EqEMFieldWithEDM: d = eta e hbar / (4 m c))
      auto* e = new G4EqEMFieldWithEDM(field);
      e->SetEta(sp["eta"].d());
      if (sp.has("anomaly")) e->SetAnomaly(sp["anomaly"].d());
      eq = e; nvar = 12;
    } else if (spin) {                      // BMT; the anomaly comes from each particle's magnetic moment
      eq = new G4EqEMFieldWithSpin(field); nvar = 12;
    } else {                                // Lorentz force with B and E (also right for B alone)
      eq = new G4EqMagElectricField(field); nvar = 8;
    }
    const std::string sname = tr["stepper"].s("dp745");
    G4MagIntegratorStepper* stepper = sname == "rk4" ? static_cast<G4MagIntegratorStepper*>(new G4ClassicalRK4(eq, nvar))
                                                     : static_cast<G4MagIntegratorStepper*>(new G4DormandPrince745(eq, nvar));
    const double minStep = tr["minStep"].d(0.001) * mm;
    auto* chord = new G4ChordFinder(new G4MagInt_Driver(minStep, stepper, nvar));
    chord->SetDeltaChord(tr["deltaChord"].d(0.01) * mm);
    auto* tm = G4TransportationManager::GetTransportationManager();
    G4FieldManager* fm = tm->GetFieldManager();
    fm->SetDetectorField(field);
    fm->SetChordFinder(chord);
    fm->SetFieldChangesEnergy(field->DoesFieldChangeEnergy());
    fm->SetDeltaOneStep(tr["deltaOneStep"].d(0.001) * mm);
    fm->SetDeltaIntersection(tr["deltaIntersection"].d(0.0001) * mm);
    fm->SetMinimumEpsilonStep(tr["epsMin"].d(1e-9));
    fm->SetMaximumEpsilonStep(tr["epsMax"].d(1e-7));
    if (tr.has("maxStep")) tm->GetPropagatorInField()->SetLargestAcceptableStep(tr["maxStep"].d() * mm);
  }
  const auto& out = fP["output"];
  VirtualSD* vsd = nullptr;
  EdepSD* esd = nullptr;
  for (const auto& pv : fPlaced) {
    if (pv.role == "virtual" && out["virtual"].truthy(true)) {
      if (!vsd) { vsd = new VirtualSD("Virtual"); G4SDManager::GetSDMpointer()->AddNewDetector(vsd); }
      SetSensitiveDetector(pv.lv, vsd);
    } else if (pv.role == "edep" && out["edep"].truthy(true)) {
      if (!esd) { esd = new EdepSD("Edep"); G4SDManager::GetSDMpointer()->AddNewDetector(esd); }
      SetSensitiveDetector(pv.lv, esd);
    }
  }
}

}  // namespace acc
