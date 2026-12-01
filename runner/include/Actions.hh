#pragma once

#include "Package.hh"

#include "G4ThreeVector.hh"
#include "G4UserEventAction.hh"
#include "G4UserRunAction.hh"
#include "G4UserSteppingAction.hh"
#include "G4VUserActionInitialization.hh"
#include "G4VUserEventInformation.hh"
#include "G4VUserPrimaryGeneratorAction.hh"

#include <fstream>
#include <map>
#include <string>
#include <vector>

class G4ParticleGun;
class G4ParticleDefinition;
class G4Track;

namespace acc {

struct RunConfig {
  std::string outDir;
  int tracks = 20;              // events whose trajectories are written for the GUI
  int maxTracksPerEvent = 200;  // trajectories kept per such event (a replay keeps all)
  bool virtualOut = true, edepOut = true, triggerOut = true, decayOut = false, seedOut = false;
  int idVirtual = -1, idEdep = -1, idTrigger = -1, idDecay = -1, idSeed = -1;   // ntuple ids, in this order
  std::vector<std::string> decayNames;                       // output decays=: particle names, "charged" or "any"
  std::vector<const G4ParticleDefinition*> decayDefs;        // resolved once the physics is built
  bool decayAny = false, decayCharged = false;
  long long runSeed = 0;        // every event is seeded from (runSeed, EventID): see eventSeeds
  long eventOffset = 0;         // particle gun: EventID = eventOffset + Geant4 event number
  std::string format = "root";   // root | csv
  double worldHalf[3] = {0, 0, 0};
};

// The seeds of one event: SplitMix64 of (run seed, EventID), as two 31-bit numbers. Every event reseeds the random
// engine with them before its primaries, so an event depends only on these two numbers: the same seed gives the
// same events with any number of threads, and a single event can be re-simulated alone (accrun --event).
// A beam file may repeat an EventID (one line = one event): the n-th repeat (n > 0) is mixed in as well.
void eventSeeds(long long runSeed, long eventId, int repeat, long seeds[2]);

struct EventInfo : public G4VUserEventInformation {
  EventInfo(long id, long s0, long s1) : inputEventId(id), seeds{s0, s1} {}
  void Print() const override {}
  long inputEventId;
  long seeds[2];
};

class PrimaryGenerator : public G4VUserPrimaryGeneratorAction {
 public:
  PrimaryGenerator(const Package& p, const std::vector<BeamParticle>* beam, const RunConfig& cfg);
  ~PrimaryGenerator() override;
  void GeneratePrimaries(G4Event* event) override;
 private:
  void setMomentum(const G4ParticleDefinition* def, const G4ThreeVector& p);
  static G4ThreeVector polarization(const Json& beam);
  const Package& fP;
  const std::vector<BeamParticle>* fBeam;
  const RunConfig& fCfg;
  G4ParticleGun* fGun;
};

class RunAction : public G4UserRunAction {
 public:
  explicit RunAction(const RunConfig& cfg);
  void BeginOfRunAction(const G4Run*) override;
  void EndOfRunAction(const G4Run*) override;
 private:
  const RunConfig& fCfg;
};

class EventAction : public G4UserEventAction {
 public:
  explicit EventAction(const RunConfig& cfg) : fCfg(cfg) {}
  void BeginOfEventAction(const G4Event*) override;
  void EndOfEventAction(const G4Event*) override;
  void Record(const G4Step* step);      // trajectories for the GUI (first `tracks` events)
 private:
  struct Track { int pdg = 0; double charge = 0; std::string name; std::vector<G4ThreeVector> pts; };   // charge in e; Geant4 name
  const RunConfig& fCfg;
  bool fRecord = false;
  std::map<int, Track> fTracks;
  std::ofstream fTrackFile;
  int fVirtualHC = -2, fEdepHC = -2;
};

class SteppingAction : public G4UserSteppingAction {
 public:
  SteppingAction(EventAction* ev, bool triggers, const RunConfig& cfg) : fEv(ev), fTriggers(triggers), fCfg(cfg) {}
  void UserSteppingAction(const G4Step* step) override;
  static constexpr long kMaxZeroSteps = 10000;      // consecutive "zero-length" steps before a track counts as stuck
  static constexpr double kZeroLength = 1e-6;       // mm (1 nm): shorter steps count as zero-length
 private:
  void RecordDecay(const G4Step* step);
  EventAction* fEv;
  bool fTriggers;
  const RunConfig& fCfg;
  const G4Track* fZeroTrack = nullptr;              // the track of the current run of zero-length steps
  int fZeroTrackId = 0;
  long fZeroSteps = 0;
};

// tracks killed because they were stuck (all threads), see SteppingAction
long stuckTracksKilled();
// decays written to DecayOutput (all threads)
long decaysRecorded();

class ActionInitialization : public G4VUserActionInitialization {
 public:
  ActionInitialization(const Package& p, const std::vector<BeamParticle>* beam, const RunConfig& cfg)
      : fP(p), fBeam(beam), fCfg(cfg) {}
  void BuildForMaster() const override;
  void Build() const override;
 private:
  const Package& fP;
  const std::vector<BeamParticle>* fBeam;
  const RunConfig& fCfg;
};

}  // namespace acc
