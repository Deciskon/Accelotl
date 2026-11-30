#include "Actions.hh"
#include "Sensitive.hh"
#include "Trigger.hh"

#include "G4AnalysisManager.hh"
#include "G4Event.hh"
#include "G4EventManager.hh"
#include "G4Exception.hh"
#include "G4HCofThisEvent.hh"
#include "G4ParticleGun.hh"
#include "G4ParticleTable.hh"
#include "G4SDManager.hh"
#include "G4Step.hh"
#include "G4SystemOfUnits.hh"
#include "G4Threading.hh"
#include "G4Track.hh"
#include "G4VProcess.hh"

#include <atomic>
#include <cmath>
#include <sstream>

namespace acc {

// ------------------------------------------------------------------ primaries

PrimaryGenerator::PrimaryGenerator(const Package& p, const std::vector<BeamParticle>* beam, const RunConfig& cfg)
    : fP(p), fBeam(beam), fCfg(cfg), fGun(new G4ParticleGun(1)) {}

PrimaryGenerator::~PrimaryGenerator() { delete fGun; }

// the gun is always given a direction and the exact kinetic energy sqrt(p^2 + m^2) - m (switching
// between momentum and energy makes G4ParticleGun print a message for every event)
void PrimaryGenerator::setMomentum(const G4ParticleDefinition* def, const G4ThreeVector& p) {
  const G4double m = def->GetPDGMass(), pp = p.mag();
  fGun->SetParticleMomentumDirection(p.unit());
  fGun->SetParticleEnergy(std::sqrt(pp * pp + m * m) - m);
}

// beam polarization= (unit vector), used when the beam file has no spin columns, and by the gun
G4ThreeVector PrimaryGenerator::polarization(const Json& b) {
  if (!b.has("polarization")) return G4ThreeVector();
  const auto s = b["polarization"].vec();
  const G4ThreeVector v(s[0], s[1], s[2]);
  return v.mag2() > 0 ? v.unit() : v;
}

void PrimaryGenerator::GeneratePrimaries(G4Event* event) {
  const auto& b = fP["beam"];
  auto* table = G4ParticleTable::GetParticleTable();
  long inputId = event->GetEventID();
  if (fBeam) {
    const auto idx = static_cast<std::size_t>(event->GetEventID());
    if (idx >= fBeam->size()) G4Exception("accrun", "beam", FatalException, "more events than particles in the beam file");
    const BeamParticle& q = (*fBeam)[idx];
    G4ParticleDefinition* def = table->FindParticle(q.pdg);
    if (!def) {
      std::ostringstream m; m << "unknown PDG code " << q.pdg << " (EventID " << q.eventId << ")";
      G4Exception("accrun", "beam", FatalException, m.str().c_str());
    }
    fGun->SetParticleDefinition(def);
    fGun->SetParticlePosition(G4ThreeVector(q.x * mm, q.y * mm, q.z * mm));
    setMomentum(def, G4ThreeVector(q.px * MeV, q.py * MeV, q.pz * MeV));
    fGun->SetParticleTime(q.t * ns);
    fGun->SetParticlePolarization(q.hasSpin ? G4ThreeVector(q.sx, q.sy, q.sz) : polarization(b));
    inputId = q.eventId;
  } else {
    G4ParticleDefinition* def = table->FindParticle(b["particle"].s());
    if (!def) G4Exception("accrun", "beam", FatalException, ("unknown particle " + b["particle"].s()).c_str());
    fGun->SetParticleDefinition(def);
    const auto p = b["position"].vec(), d = b["direction"].vec();
    fGun->SetParticlePosition(G4ThreeVector(p[0] * mm, p[1] * mm, p[2] * mm));
    const G4ThreeVector dir(d[0], d[1], d[2]);
    if (b.has("momentum")) setMomentum(def, dir.unit() * b["momentum"].d() * MeV);
    else { fGun->SetParticleMomentumDirection(dir.unit()); fGun->SetParticleEnergy(b["energy"].d() * MeV); }
    fGun->SetParticleTime(0);
    fGun->SetParticlePolarization(polarization(b));
  }
  const G4ThreeVector x = fGun->GetParticlePosition();
  if (std::abs(x.x()) >= fCfg.worldHalf[0] * mm || std::abs(x.y()) >= fCfg.worldHalf[1] * mm || std::abs(x.z()) >= fCfg.worldHalf[2] * mm) {
    std::ostringstream m;
    m << "primary of EventID " << inputId << " starts outside the world at (" << x.x() / mm << ", " << x.y() / mm << ", " << x.z() / mm << ") mm";
    G4Exception("accrun", "beam", FatalException, m.str().c_str());
  }
  event->SetUserInformation(new EventInfo(inputId));
  fGun->GeneratePrimaryVertex(event);
}

// ------------------------------------------------------------------ output trees (docs/acc-format.md, "Output")

RunAction::RunAction(const RunConfig& cfg) : fCfg(cfg) {
  auto* am = G4AnalysisManager::Instance();
  am->SetDefaultFileType(fCfg.format);       // root or csv
  am->SetVerboseLevel(0);
  am->SetNtupleMerging(true);
  if (fCfg.virtualOut) {   // id 0
    am->CreateNtuple("VirtualOutput", "VirtualOutputS");
    am->CreateNtupleIColumn("EventID");
    am->CreateNtupleSColumn("DetName");
    am->CreateNtupleIColumn("TrackID");
    am->CreateNtupleIColumn("ParticleID");
    am->CreateNtupleIColumn("DetectorID");
    for (const char* c : {"Ekin,MeV", "Time,us", "pos_x,mm", "pos_y,mm", "pos_z,mm", "mom_x,MeV/c", "mom_y,MeV/c", "mom_z,MeV/c", "s_x", "s_y", "s_z"})
      am->CreateNtupleFColumn(c);
    am->FinishNtuple();
  }
  if (fCfg.edepOut) {      // id 1 (or 0)
    am->CreateNtuple("DetectorOutput", "DetectorOutputS");
    am->CreateNtupleIColumn("EventID");
    am->CreateNtupleSColumn("DetName");
    am->CreateNtupleIColumn("TrackID");
    am->CreateNtupleIColumn("ParticleID");
    am->CreateNtupleIColumn("DetectorID");
    for (const char* c : {"Edep", "Time", "pos_x", "pos_y", "pos_z"}) am->CreateNtupleDColumn(c);
    for (const char* c : {"mom_x", "mom_y", "mom_z"}) am->CreateNtupleFColumn(c);
    am->FinishNtuple();
  }
  if (fCfg.triggerOut) {   // after the others; one row per armed trigger and event
    am->CreateNtuple("TriggerOutput", "TriggerOutputS");
    am->CreateNtupleIColumn("EventID");
    am->CreateNtupleSColumn("Trigger");
    am->CreateNtupleIColumn("Fired");
    am->CreateNtupleIColumn("Vetoed");
    am->CreateNtupleDColumn("StartTime,us");
    am->CreateNtupleSColumn("StartPart");
    am->CreateNtupleIColumn("StartTrackID");
    am->CreateNtupleIColumn("StartParticleID");
    am->CreateNtupleDColumn("VetoTime,us");
    am->CreateNtupleSColumn("VetoPart");
    am->CreateNtupleIColumn("VetoTrackID");
    am->CreateNtupleIColumn("VetoParticleID");
    am->FinishNtuple();
  }
}

void RunAction::BeginOfRunAction(const G4Run*) {
  if (fCfg.virtualOut || fCfg.edepOut || fCfg.triggerOut) G4AnalysisManager::Instance()->OpenFile(fCfg.outDir + "/DetectorOutput." + fCfg.format);
}

void RunAction::EndOfRunAction(const G4Run*) {
  if (!(fCfg.virtualOut || fCfg.edepOut || fCfg.triggerOut)) return;
  auto* am = G4AnalysisManager::Instance();
  am->Write();
  am->CloseFile();
}

// ------------------------------------------------------------------ events

void EventAction::BeginOfEventAction(const G4Event* event) {
  fTracks.clear();
  fRecord = event->GetEventID() < fCfg.tracks;
}

void EventAction::Record(const G4Step* step) {
  if (!fRecord) return;
  const G4Track* t = step->GetTrack();
  const int id = t->GetTrackID();
  auto it = fTracks.find(id);
  if (it == fTracks.end()) {
    if (fTracks.size() >= 200) return;                     // at most 200 tracks per event
    it = fTracks.emplace(id, Track{t->GetDefinition()->GetPDGEncoding(), t->GetDefinition()->GetPDGCharge() / eplus, t->GetDefinition()->GetParticleName(), {}}).first;
    it->second.pts.push_back(step->GetPreStepPoint()->GetPosition());
  }
  if (it->second.pts.size() < 20000) it->second.pts.push_back(step->GetPostStepPoint()->GetPosition());
}

void EventAction::EndOfEventAction(const G4Event* event) {
  auto* am = G4AnalysisManager::Instance();
  const auto* info = static_cast<const EventInfo*>(event->GetUserInformation());
  const long eventId = info ? info->inputEventId : event->GetEventID();
  if (triggers::count() > 0) {
    triggers::endEvent();               // all tracks are done: decide what is still open
    if (fCfg.triggerOut) {
      const int tId = (fCfg.virtualOut ? 1 : 0) + (fCfg.edepOut ? 1 : 0);
      const auto& st = triggers::state();
      for (std::size_t i = 0; i < st.size(); ++i) {
        const TriggerState& s = st[i];
        if (!s.armed) continue;
        am->FillNtupleIColumn(tId, 0, static_cast<G4int>(eventId));
        am->FillNtupleSColumn(tId, 1, triggers::def(i).name);
        am->FillNtupleIColumn(tId, 2, s.fired ? 1 : 0);
        am->FillNtupleIColumn(tId, 3, s.vetoed ? 1 : 0);
        am->FillNtupleDColumn(tId, 4, s.tStart / us);
        am->FillNtupleSColumn(tId, 5, s.startPart);
        am->FillNtupleIColumn(tId, 6, s.armTrack);
        am->FillNtupleIColumn(tId, 7, s.armPdg);
        am->FillNtupleDColumn(tId, 8, s.vetoed ? s.tVeto / us : -1.0);
        am->FillNtupleSColumn(tId, 9, s.vetoPart);
        am->FillNtupleIColumn(tId, 10, s.vetoTrack);
        am->FillNtupleIColumn(tId, 11, s.vetoPdg);
        am->AddNtupleRow(tId);
      }
    }
  }
  auto* sdm = G4SDManager::GetSDMpointer();
  if (fVirtualHC == -2) fVirtualHC = fCfg.virtualOut ? sdm->GetCollectionID("Virtual/VirtualHits") : -1;
  if (fEdepHC == -2) fEdepHC = fCfg.edepOut ? sdm->GetCollectionID("Edep/EdepHits") : -1;
  const int vId = 0, eId = fCfg.virtualOut ? 1 : 0;
  G4HCofThisEvent* hce = event->GetHCofThisEvent();
  if (hce && fVirtualHC >= 0) {
    if (auto* hc = static_cast<HitsCollection*>(hce->GetHC(fVirtualHC))) {
      for (std::size_t i = 0; i < hc->entries(); ++i) {
        const AccHit* h = (*hc)[i];
        am->FillNtupleIColumn(vId, 0, static_cast<G4int>(eventId));
        am->FillNtupleSColumn(vId, 1, h->det);
        am->FillNtupleIColumn(vId, 2, h->trackId);
        am->FillNtupleIColumn(vId, 3, h->pdg);
        am->FillNtupleIColumn(vId, 4, h->detId);
        const G4double v[11] = {h->ekin / MeV, h->time / us, h->pos.x() / mm, h->pos.y() / mm, h->pos.z() / mm,
                                h->mom.x() / MeV, h->mom.y() / MeV, h->mom.z() / MeV, h->spin.x(), h->spin.y(), h->spin.z()};
        for (int k = 0; k < 11; ++k) am->FillNtupleFColumn(vId, 5 + k, static_cast<G4float>(v[k]));
        am->AddNtupleRow(vId);
      }
    }
  }
  if (hce && fEdepHC >= 0) {
    if (auto* hc = static_cast<HitsCollection*>(hce->GetHC(fEdepHC)); hc && hc->entries() > 0) {
      // consecutive steps of the same track, particle and detector within 1 ns and 1 mm of the first
      // are merged; the first step's time, position and momentum are kept
      auto save = [&](const AccHit& h, G4double edep) {
        am->FillNtupleIColumn(eId, 0, static_cast<G4int>(eventId));
        am->FillNtupleSColumn(eId, 1, h.det);
        am->FillNtupleIColumn(eId, 2, h.trackId);
        am->FillNtupleIColumn(eId, 3, h.pdg);
        am->FillNtupleIColumn(eId, 4, h.detId);
        am->FillNtupleDColumn(eId, 5, edep / keV);      // Edep in keV, Time in us
        am->FillNtupleDColumn(eId, 6, h.time / us);
        am->FillNtupleDColumn(eId, 7, h.pos.x() / mm);
        am->FillNtupleDColumn(eId, 8, h.pos.y() / mm);
        am->FillNtupleDColumn(eId, 9, h.pos.z() / mm);
        am->FillNtupleFColumn(eId, 10, static_cast<G4float>(h.mom.x() / MeV));
        am->FillNtupleFColumn(eId, 11, static_cast<G4float>(h.mom.y() / MeV));
        am->FillNtupleFColumn(eId, 12, static_cast<G4float>(h.mom.z() / MeV));
        am->AddNtupleRow(eId);
      };
      const AccHit* first = (*hc)[0];
      G4double sum = 0;
      for (std::size_t i = 0; i < hc->entries(); ++i) {
        const AccHit* h = (*hc)[i];
        if (h->detId != first->detId || h->det != first->det || h->time - first->time >= 1 * ns || h->pdg != first->pdg ||
            (h->pos - first->pos).mag() >= 1 * mm || h->trackId != first->trackId) {
          save(*first, sum);
          first = h;
          sum = h->edep;
        } else {
          sum += h->edep;
        }
      }
      save(*first, sum);
    }
  }
  if (fRecord && !fTracks.empty()) {
    if (!fTrackFile.is_open()) {
      const int tid = G4Threading::G4GetThreadId();
      fTrackFile.open(fCfg.outDir + "/tracks/thread_" + std::to_string(tid < 0 ? 0 : tid) + ".txt", std::ios::app);
    }
    for (const auto& [id, tr] : fTracks) {
      fTrackFile << "T " << event->GetEventID() << ' ' << eventId << ' ' << id << ' ' << tr.pdg << ' ' << tr.pts.size() << ' ' << tr.charge << ' ' << tr.name << '\n';
      for (const auto& p : tr.pts) fTrackFile << p.x() / mm << ' ' << p.y() / mm << ' ' << p.z() / mm << '\n';
    }
    fTrackFile.flush();
  }
}

namespace {
std::atomic<long> gStuckKilled{0};
}

long stuckTracksKilled() { return gStuckKilled.load(); }

void SteppingAction::UserSteppingAction(const G4Step* step) {
  if (fTriggers) triggers::step(step);
  // A track that no longer moves would step forever: e.g. a ~0 eV electron in matter with a strong E field, which
  // gains from the field what it loses by ionisation and drifts by picometres per step. After kMaxZeroSteps
  // consecutive steps shorter than kZeroLength (in all, less than 10 um) it is killed and reported; normal tracks
  // never come close to this.
  G4Track* track = step->GetTrack();
  if (step->GetStepLength() >= kZeroLength) {
    fZeroSteps = 0;
  } else {
    if (track != fZeroTrack || track->GetTrackID() != fZeroTrackId) {
      fZeroTrack = track;
      fZeroTrackId = track->GetTrackID();
      fZeroSteps = 0;
    }
    if (++fZeroSteps >= kMaxZeroSteps && track->GetTrackStatus() != fStopAndKill) {
      track->SetTrackStatus(fStopAndKill);
      fZeroSteps = 0;
      const long n = ++gStuckKilled;
      if (n <= 20) {
        const auto* ev = G4EventManager::GetEventManager()->GetConstCurrentEvent();
        const auto* proc = step->GetPostStepPoint()->GetProcessDefinedStep();
        const G4ThreeVector x = track->GetPosition();
        std::ostringstream m;
        m << "accrun: WARNING killed a stuck track: event " << (ev ? ev->GetEventID() : -1) << ", track " << track->GetTrackID() << " ("
          << track->GetDefinition()->GetParticleName() << ", Ekin " << track->GetKineticEnergy() / keV << " keV) in "
          << track->GetVolume()->GetName() << " at (" << x.x() / mm << ", " << x.y() / mm << ", " << x.z() / mm << ") mm, t "
          << track->GetGlobalTime() / ns << " ns, after " << kMaxZeroSteps << " steps shorter than " << kZeroLength * 1e6 << " nm (" << (proc ? proc->GetProcessName() : "?") << ")"
          << (n == 20 ? "; further ones are only counted" : "");
        G4cout << m.str() << G4endl;
      }
    }
  }
  fEv->Record(step);
}

// ------------------------------------------------------------------ wiring

void ActionInitialization::BuildForMaster() const { SetUserAction(new RunAction(fCfg)); }

void ActionInitialization::Build() const {
  SetUserAction(new PrimaryGenerator(fP, fBeam, fCfg));
  SetUserAction(new RunAction(fCfg));
  auto* ev = new EventAction(fCfg);
  SetUserAction(ev);
  const bool trig = triggers::count() > 0;
  SetUserAction(new SteppingAction(ev, trig));
  if (trig) SetUserAction(new TriggerStacking());    // holds tracks back at decision times (Trigger.hh)
}

}  // namespace acc
