#pragma once

#include "Package.hh"

#include "G4RotationMatrix.hh"
#include "G4ThreeVector.hh"
#include "G4VUserDetectorConstruction.hh"

#include <string>
#include <vector>

class G4LogicalVolume;
class G4VPhysicalVolume;
class G4VSolid;
class G4Material;
class G4TessellatedSolid;

namespace acc {

struct PlacedVolume {
  std::string id, role;          // role: passive | virtual | edep
  G4VPhysicalVolume* pv = nullptr;
  G4LogicalVolume* lv = nullptr;
  const G4VSolid* solid = nullptr;
  G4RotationMatrix rot;          // GLOBAL object rotation: global = rot * local + pos (also inside a mother)
  G4ThreeVector pos;
  int parent = -1;               // index of the mother volume in Placed(), or -1 for the world
};

struct MeshReport { std::string solid; long facets = 0, rejected = 0; double facetSeconds = 0, closeSeconds = 0; };

class DetectorConstruction : public G4VUserDetectorConstruction {
 public:
  DetectorConstruction(const Package& p, const std::vector<struct FieldTerm>* fields) : fP(p), fFields(fields) {}
  G4VPhysicalVolume* Construct() override;
  void ConstructSDandField() override;

  const std::vector<PlacedVolume>& Placed() const { return fPlaced; }
  const std::vector<MeshReport>& Meshes() const { return fMeshes; }
  G4VPhysicalVolume* World() const { return fWorld; }

 private:
  G4Material* GetMaterial(const std::string& name);
  G4VSolid* MakeSolid(const Json& s);
  G4VSolid* MakeG4Solid(const Json& node, const std::string& name);   // a solid as Geant4 classes (GDML imports)

  const Package& fP;
  const std::vector<struct FieldTerm>* fFields;
  std::vector<PlacedVolume> fPlaced;
  std::vector<MeshReport> fMeshes;
  std::vector<G4TessellatedSolid*> fToClose;
  G4VPhysicalVolume* fWorld = nullptr;
};

}  // namespace acc
