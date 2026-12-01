#include "Checks.hh"
#include "G4IonisParamMat.hh"

#ifdef ACCRUN_GDML
#include "G4GDMLParser.hh"
#endif
#include "G4LogicalVolume.hh"
#include "G4Track.hh"
#include "G4UserLimits.hh"
#include "G4Material.hh"
#include "G4SystemOfUnits.hh"
#include "G4VPhysicalVolume.hh"
#include "G4VSolid.hh"

#include <algorithm>
#include <chrono>
#include <cstdio>
#include <fstream>
#include <iomanip>
#include <limits>
#include <map>
#include <sstream>
#include <stdexcept>

namespace acc {

std::string jsonEscape(const std::string& s) {
  std::string o;
  for (char c : s) {
    if (c == '"' || c == '\\') { o += '\\'; o += c; }
    else if (c == '\n') o += "\\n";
    else if (static_cast<unsigned char>(c) < 0x20) { char b[8]; std::snprintf(b, sizeof b, "\\u%04x", c); o += b; }
    else o += c;
  }
  return o;
}

namespace {
struct Box { G4ThreeVector lo, hi; };
Box worldBox(const PlacedVolume& v) {
  G4ThreeVector a, b;
  v.solid->BoundingLimits(a, b);
  Box w{G4ThreeVector(1e300, 1e300, 1e300), G4ThreeVector(-1e300, -1e300, -1e300)};
  for (int i = 0; i < 8; ++i) {
    const G4ThreeVector c((i & 1) ? b.x() : a.x(), (i & 2) ? b.y() : a.y(), (i & 4) ? b.z() : a.z());
    const G4ThreeVector g = v.rot * c + v.pos;
    w.lo.set(std::min(w.lo.x(), g.x()), std::min(w.lo.y(), g.y()), std::min(w.lo.z(), g.z()));
    w.hi.set(std::max(w.hi.x(), g.x()), std::max(w.hi.y(), g.y()), std::max(w.hi.z(), g.z()));
  }
  return w;
}
bool inBox(const Box& b, const G4ThreeVector& p, double m) {
  return p.x() > b.lo.x() - m && p.x() < b.hi.x() + m && p.y() > b.lo.y() - m && p.y() < b.hi.y() + m && p.z() > b.lo.z() - m && p.z() < b.hi.z() + m;
}
std::string vec(const G4ThreeVector& v) {
  std::ostringstream o; o << std::setprecision(10) << '[' << v.x() / mm << ", " << v.y() / mm << ", " << v.z() / mm << ']'; return o.str();
}
}  // namespace

int checkOverlaps(const DetectorConstruction& det, int points, double tolMm, const std::string& jsonPath) {
  const auto t0 = std::chrono::steady_clock::now();
  const auto& vols = det.Placed();
  const G4VSolid* world = det.World()->GetLogicalVolume()->GetSolid();
  std::vector<Box> boxes;
  for (const auto& v : vols) boxes.push_back(worldBox(v));
  struct Found { double depth = 0; G4ThreeVector where; long count = 0; };
  // (i, j): a surface point of i lies inside its sibling j, or outside its mother j (j = -1: outside the world).
  // As in Geant4, a daughter inside its mother is correct; volumes in different mothers cannot touch.
  std::map<std::pair<int, int>, Found> pairs;
  const double tol = tolMm * mm;
  for (std::size_t i = 0; i < vols.size(); ++i) {
    const auto& a = vols[i];
    for (int k = 0; k < points; ++k) {
      const G4ThreeVector g = a.rot * a.solid->GetPointOnSurface() + a.pos;
      if (a.parent < 0 && world->Inside(g) != kInside) {
        const double d = world->Inside(g) == kOutside ? world->DistanceToIn(g) : 0.;
        auto& f = pairs[{static_cast<int>(i), -1}];
        if (d >= f.depth) { f.depth = d; f.where = g; }
        ++f.count;
        continue;
      }
      if (a.parent >= 0) {
        const auto& m = vols[static_cast<std::size_t>(a.parent)];
        const G4ThreeVector l = m.rot.inverse() * (g - m.pos);
        if (m.solid->Inside(l) == kOutside) {
          const double d = m.solid->DistanceToIn(l);
          auto& f = pairs[{static_cast<int>(i), a.parent}];
          if (d >= f.depth) { f.depth = d; f.where = g; }
          ++f.count;
          continue;
        }
      }
      for (std::size_t j = 0; j < vols.size(); ++j) {
        if (j == i || vols[j].parent != a.parent || !inBox(boxes[j], g, tol)) continue;
        const auto& b = vols[j];
        const G4ThreeVector l = b.rot.inverse() * (g - b.pos);
        if (b.solid->Inside(l) != kInside) continue;
        const double d = b.solid->DistanceToOut(l);
        const auto key = std::make_pair(static_cast<int>(std::min(i, j)), static_cast<int>(std::max(i, j)));
        auto& f = pairs[key];
        if (d >= f.depth) { f.depth = d; f.where = g; }
        ++f.count;
      }
    }
  }
  const double secs = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
  std::vector<std::pair<std::pair<int, int>, Found>> list(pairs.begin(), pairs.end());
  std::sort(list.begin(), list.end(), [](const auto& x, const auto& y) { return x.second.depth > y.second.depth; });
  int above = 0;
  std::ofstream o(jsonPath);
  o << std::setprecision(10) << "{\"points_per_volume\": " << points << ", \"tolerance_mm\": " << tolMm << ", \"seconds\": " << secs
    << ", \"volumes\": " << vols.size() << ", \"overlaps\": [";
  bool first = true;
  for (const auto& [key, f] : list) {
    const bool big = f.depth > tol;
    if (big) ++above;
    o << (first ? "\n  " : ",\n  ") << "{\"a\": \"" << jsonEscape(vols[static_cast<std::size_t>(key.first)].id) << "\", \"b\": \""
      << (key.second < 0 ? std::string("(outside the world)") : jsonEscape(vols[static_cast<std::size_t>(key.second)].id))
      << "\", \"depth_mm\": " << f.depth / mm << ", \"points\": " << f.count << ", \"where\": " << vec(f.where)
      << ", \"above_tolerance\": " << (big ? "true" : "false") << "}";
    first = false;
  }
  o << "\n]}\n";
  return above;
}

// the step limit Geant4 holds for a logical volume (mm), 0 if none
static double stepLimit(const G4LogicalVolume* lv) {
  G4UserLimits* u = lv->GetUserLimits();
  if (!u) return 0;
  // G4UserLimits' maximum step does not depend on the track; never deleted (a static G4Track would be destroyed
  // after Geant4's allocators at exit)
  static const G4Track* probe = new G4Track();
  return u->GetMaxAllowedStep(*probe) / mm;
}

void dumpGeometry(const DetectorConstruction& det, const std::string& jsonPath) {
  std::ofstream o(jsonPath);
  o << std::setprecision(17) << "{\"world_stepmax_mm\": " << stepLimit(det.World()->GetLogicalVolume()) << ", \"volumes\": [";
  bool first = true;
  for (const auto& v : det.Placed()) {
    const G4RotationMatrix& R = v.rot;              // global, also for daughters (their PV holds the local placement)
    const G4ThreeVector& t = v.pos;
    const G4Material* m = v.lv->GetMaterial();
    o << (first ? "\n  " : ",\n  ") << "{\"id\": \"" << jsonEscape(v.id) << "\", \"copy\": " << v.pv->GetCopyNo() << ", \"parent\": " << v.parent
      << ", \"rotation\": [" << R.xx() << ", " << R.xy() << ", " << R.xz() << ", " << R.yx() << ", " << R.yy() << ", " << R.yz()
      << ", " << R.zx() << ", " << R.zy() << ", " << R.zz() << "], \"position\": [" << t.x() / mm << ", " << t.y() / mm << ", " << t.z() / mm
      << "], \"solid\": \"" << v.solid->GetEntityType() << "\", \"volume_mm3\": " << const_cast<G4VSolid*>(v.solid)->GetCubicVolume() / mm3
      << ", \"material\": \"" << jsonEscape(m->GetName()) << "\", \"density\": " << m->GetDensity() / (g / cm3)
      << ", \"mee_eV\": " << m->GetIonisation()->GetMeanExcitationEnergy() / eV << ", \"temperature_K\": " << m->GetTemperature() / kelvin
      << ", \"pressure_Pa\": " << m->GetPressure() / hep_pascal << ", \"state\": " << static_cast<int>(m->GetState())
      << ", \"sensitive\": \"" << v.role << "\", \"stepmax_mm\": " << stepLimit(v.lv) << "}";
    first = false;
  }
  o << "\n], \"meshes\": [";
  first = true;
  for (const auto& r : det.Meshes()) {
    o << (first ? "\n  " : ",\n  ") << "{\"solid\": \"" << jsonEscape(r.solid) << "\", \"facets\": " << r.facets << ", \"rejected\": " << r.rejected << "}";
    first = false;
  }
  o << "\n]}\n";
}

#ifdef ACCRUN_GDML
void exportGDML(const DetectorConstruction& det, const std::string& path) {
  std::remove(path.c_str());               // G4GDMLParser refuses to overwrite
  G4GDMLParser parser;
  parser.Write(path, det.World(), false);  // plain names (ours are unique)
}
bool gdmlAvailable() { return true; }
#else
void exportGDML(const DetectorConstruction&, const std::string&) {
  throw std::runtime_error("this accrun was built without GDML support (Xerces-C was not found at build time)");
}
bool gdmlAvailable() { return false; }
#endif

}  // namespace acc
