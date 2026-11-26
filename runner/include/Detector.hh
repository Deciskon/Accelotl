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
  G4RotationMatrix rot;          // object rotation: global = rot * local + pos
  G4ThreeVector pos;
};

struct MeshReport { std::string solid; long facets = 0, rejected = 0; double facetSeconds = 0, closeSeconds = 0; };

class DetectorConstruction : public G4VUserDetectorConstruction {
 public:
  explicit DetectorConstruction(const Package& p) : fP(p) {}
  G4VPhysicalVolume* Construct() override;
  void ConstructSDandField() override;

  const std::vector<PlacedVolume>& Placed() const { return fPlaced; }
  const std::vector<MeshReport>& Meshes() const { return fMeshes; }
  G4VPhysicalVolume* World() const { return fWorld; }

 private:
  G4Material* GetMaterial(const std::string& name);
  G4VSolid* MakeSolid(const Json& s);

  const Package& fP;
  std::vector<PlacedVolume> fPlaced;
  std::vector<MeshReport> fMeshes;
  std::vector<G4TessellatedSolid*> fToClose;
  G4VPhysicalVolume* fWorld = nullptr;
};

}  // namespace acc
