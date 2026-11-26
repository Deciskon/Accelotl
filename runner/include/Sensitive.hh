// Sensitive detectors. Their conventions define the VirtualOutput / DetectorOutput trees (see
// docs/acc-format.md, "Output"); they follow a widely used Geant4 analysis layout.
#pragma once

#include "G4THitsCollection.hh"
#include "G4ThreeVector.hh"
#include "G4VHit.hh"
#include "G4VSensitiveDetector.hh"

#include <string>

namespace acc {

struct AccHit : public G4VHit {
  G4int trackId = 0, pdg = 0, detId = 0;
  std::string det;
  G4double edep = 0, ekin = 0, time = 0;
  G4ThreeVector pos, mom, spin;
};
using HitsCollection = G4THitsCollection<AccHit>;

// a hit when a step ENDS on a volume boundary: Ekin of the pre-step point,
// position, time and spin of the post-step point, momentum of the track
class VirtualSD : public G4VSensitiveDetector {
 public:
  explicit VirtualSD(const G4String& name);
  void Initialize(G4HCofThisEvent* hce) override;
  G4bool ProcessHits(G4Step* step, G4TouchableHistory*) override;
 private:
  HitsCollection* fHC = nullptr;
};

// every step with an energy deposit; EventAction merges consecutive steps
class EdepSD : public G4VSensitiveDetector {
 public:
  explicit EdepSD(const G4String& name);
  void Initialize(G4HCofThisEvent* hce) override;
  G4bool ProcessHits(G4Step* step, G4TouchableHistory*) override;
 private:
  HitsCollection* fHC = nullptr;
};

}  // namespace acc
