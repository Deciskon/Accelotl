#include "Detector.hh"
#include "Sensitive.hh"

#include "G4Box.hh"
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
    if (md.has("elements")) {
      const auto& comp = md["elements"].arr;
      auto* m = new G4Material(name, md["density"].d() * g / cm3, static_cast<G4int>(comp.size()), state);
      for (const auto& c : comp) {
        G4Element* e = nist->FindOrBuildElement(c[0].s());
        if (!e) throw std::runtime_error("unknown element " + c[0].s() + " in " + name);
        m->AddElement(e, static_cast<G4int>(c[1].d()));
      }
      return m;
    }
    const auto& comp = md["fractions"].arr;
    auto* m = new G4Material(name, md["density"].d() * g / cm3, static_cast<G4int>(comp.size()), state);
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
    return m;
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
  throw std::runtime_error("unknown solid kind " + kind);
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

  G4UserLimits* limits = nullptr;
  const auto& phys = fP["physics"];
  if (phys.has("stepmax")) {
    limits = new G4UserLimits(phys["stepmax"].d() * mm);
    worldLV->SetUserLimits(limits);
  }
  for (const auto& vd : fP["volumes"].arr) {
    PlacedVolume pv;
    pv.id = vd["id"].s();
    pv.role = vd["role"].s("passive");
    pv.solid = solids.at(static_cast<std::size_t>(vd["solid"].i()));
    const auto R = vd["rotation"].vec(), t = vd["position"].vec();
    CLHEP::HepRep3x3 rep(R[0], R[1], R[2], R[3], R[4], R[5], R[6], R[7], R[8]);
    pv.rot = G4RotationMatrix(rep);
    pv.rot.rectify();                                     // remove the last-digit non-orthogonality of the doubles
    pv.pos = G4ThreeVector(t[0] * mm, t[1] * mm, t[2] * mm);
    pv.lv = new G4LogicalVolume(const_cast<G4VSolid*>(pv.solid), GetMaterial(vd["material"].s()), pv.id);
    if (limits) pv.lv->SetUserLimits(limits);
    // G4PVPlacement with a G4Transform3D takes the OBJECT rotation (unlike the G4RotationMatrix* form)
    pv.pv = new G4PVPlacement(G4Transform3D(pv.rot, pv.pos), pv.lv, pv.id, worldLV, false, static_cast<G4int>(vd["detector_id"].i()), false);
    fPlaced.push_back(pv);
  }
  return fWorld;
}

void DetectorConstruction::ConstructSDandField() {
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
