#include "Sensitive.hh"

#include "G4HCofThisEvent.hh"
#include "G4Step.hh"
#include "G4StepPoint.hh"
#include "G4Track.hh"
#include "G4VPhysicalVolume.hh"
#include "G4VTouchable.hh"

namespace acc {

static bool isOptical(const G4Step* s) { return s->GetTrack()->GetDefinition()->GetParticleName() == "opticalphoton"; }

VirtualSD::VirtualSD(const G4String& name) : G4VSensitiveDetector(name) { collectionName.insert("VirtualHits"); }

void VirtualSD::Initialize(G4HCofThisEvent* hce) {
  fHC = new HitsCollection(SensitiveDetectorName, collectionName[0]);
  hce->AddHitsCollection(GetCollectionID(0), fHC);
}

G4bool VirtualSD::ProcessHits(G4Step* step, G4TouchableHistory*) {
  if (isOptical(step)) return false;
  const G4StepPoint* post = step->GetPostStepPoint();
  if (!post || post->GetStepStatus() != fGeomBoundary) return false;
  const G4StepPoint* pre = step->GetPreStepPoint();
  auto* h = new AccHit();
  h->trackId = step->GetTrack()->GetTrackID();
  h->pdg = step->GetTrack()->GetDefinition()->GetPDGEncoding();
  h->det = pre->GetTouchable()->GetVolume()->GetName();
  h->detId = pre->GetTouchable()->GetCopyNumber();
  h->ekin = pre->GetKineticEnergy();
  h->pos = post->GetPosition();
  h->time = post->GetGlobalTime();
  h->mom = step->GetTrack()->GetMomentum();
  h->spin = post->GetPolarization();
  fHC->insert(h);
  return true;
}

EdepSD::EdepSD(const G4String& name) : G4VSensitiveDetector(name) { collectionName.insert("EdepHits"); }

void EdepSD::Initialize(G4HCofThisEvent* hce) {
  fHC = new HitsCollection(SensitiveDetectorName, collectionName[0]);
  hce->AddHitsCollection(GetCollectionID(0), fHC);
}

G4bool EdepSD::ProcessHits(G4Step* step, G4TouchableHistory*) {
  if (isOptical(step)) return false;
  const G4double edep = step->GetTotalEnergyDeposit();
  if (edep == 0.) return false;
  const G4StepPoint* pre = step->GetPreStepPoint();
  auto* h = new AccHit();
  h->trackId = step->GetTrack()->GetTrackID();
  h->pdg = step->GetTrack()->GetDefinition()->GetPDGEncoding();
  h->det = pre->GetTouchable()->GetVolume()->GetName();
  h->detId = pre->GetTouchable()->GetCopyNumber();
  h->edep = edep;
  h->pos = pre->GetPosition();
  h->time = step->GetTrack()->GetGlobalTime();
  h->mom = step->GetTrack()->GetMomentum();
  fHC->insert(h);
  return true;
}

}  // namespace acc
