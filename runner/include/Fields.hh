// Electromagnetic fields: grid field maps (B or E, 3D or radial), uniform fields, time profiles.
//
// Field-map files: the grid export format of Ansys Maxwell, two header lines and data:
//   Grid Output Min: [-50mm -100mm -500mm] Max: [50mm 100mm 100mm] Grid Size: [2mm 2mm 2mm]
//   Vector data "Smooth(B_Vector)" # Field: tesla # Length: mm [# Radial: True] [Rotation: x a y b z c deg] [Translation: x a y b z c mm]
//   x y z Fx Fy Fz        (3D; one line per node, z fastest)      or      r z Fr Fz   (radial)
// "Step:" is accepted for "Grid Size:". The length unit of the data lines is "Length:" if given,
// otherwise the one that puts the first data line on the first grid node (mm, cm or m); every data
// line must lie on its node. A folder of files is a map in z slices. Reading is strict: any
// inconsistency is an error, never a guess.
#pragma once

#include "Json.hh"

#include "G4ElectroMagneticField.hh"
#include "G4RotationMatrix.hh"
#include "G4ThreeVector.hh"

#include <memory>
#include <string>
#include <vector>

namespace acc {

// interpolation between the nodes of a map (see Grid::value in Fields.cc)
enum class Interp { Spline, Centripetal, Linear };

// one grid (a file); all lengths mm, field values in Geant4 units
struct Grid {
  bool radial = false;
  int n[3] = {0, 0, 0};                 // nodes in x, y, z (radial: r, -, z with n[1] = 1)
  double lo[3] = {0, 0, 0}, step[3] = {1, 1, 1};
  std::vector<float> v;                 // node values, components interleaved (3 or 2 per node)
  bool inside(const G4ThreeVector& p) const;
  G4ThreeVector value(const G4ThreeVector& p, Interp interp) const;  // in the map frame
};

// a field-map file or a folder of z slices, with the map's own placement (header Rotation/Translation)
struct FieldMap {
  std::string path;
  bool electric = false, radial = false;
  std::vector<Grid> slices;             // sorted along z
  G4RotationMatrix rot;                 // map frame -> its parent, from the header
  G4ThreeVector trans;
  double zlo = 0, zhi = 0;
  static std::shared_ptr<const FieldMap> load(const std::string& path);   // throws with file:line on errors
  G4ThreeVector value(const G4ThreeVector& local, Interp interp) const;   // in the header's parent frame
  void bounds(double lo[3], double hi[3]) const;                          // of the map frame
};

struct TimeProfile {                     // "t_min t_max t_step" then lines "t I" (ns); 0 outside
  double tmin = 0, tmax = 0;
  std::vector<double> t, v;
  static std::shared_ptr<const TimeProfile> load(const std::string& path);
  double at(double time) const;
};

// one term of the total field (shared read-only by all threads)
struct FieldTerm {
  std::string name;
  std::shared_ptr<const FieldMap> map;          // or a uniform field:
  G4ThreeVector uniformB, uniformE;
  bool hasRegion = false;                       // uniform field only inside a box
  G4ThreeVector half;
  G4RotationMatrix rot;                         // map/region frame -> global (the .acc placement)
  G4ThreeVector pos;
  double scale = 1;
  Interp interp = Interp::Spline;               // uniform Catmull-Rom (default), centripetal Catmull-Rom or trilinear
  std::shared_ptr<const TimeProfile> profile;
  double t0 = 0;                                // with a trigger: the delay after the trigger time
  int trigger = -1;                             // index of the package's trigger, or -1 (Trigger.hh)
};

class TotalField : public G4ElectroMagneticField {
 public:
  explicit TotalField(const std::vector<FieldTerm>* terms);
  void GetFieldValue(const G4double point[4], G4double* field) const override;   // Bx By Bz Ex Ey Ez
  G4bool DoesFieldChangeEnergy() const override { return fElectric; }
 private:
  const std::vector<FieldTerm>* fTerms;
  bool fElectric = false;
};

// all terms of the package (maps loaded once, in the master)
std::vector<FieldTerm> loadFields(const Json& fields, std::string& report);

}  // namespace acc
