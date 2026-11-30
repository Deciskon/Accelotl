// Per-event triggers (`trigger NAME ...` in the .acc file). A field with trigger=NAME is switched
// on t0 after the trigger time, and only in events in which the trigger fired.
//
//   arm     the first step of an arming particle that starts inside a start volume; the trigger time
//           is the start of that step, i.e. the moment the particle hits the volume
//   veto    a step of a veto particle that starts inside a veto volume, at a time in
//           [trigger time, trigger time + window]
//   decide  at trigger time + window: fired unless vetoed. One decision per trigger and event.
//
// Geant4 tracks particles one after the other, not in time order (a secondary is tracked after its
// parent has finished). To keep the decision causal, every track that reaches the decision time is
// held back (fSuspendAndWait); when all tracks before that time are done (a new stacking stage),
// the trigger decides and the held tracks continue. Arming is causal for the particles tracked
// first (the primaries), which is the intended use.
//
// The state is per thread: a worker thread processes one event at a time.
#pragma once

#include "Json.hh"

#include "G4UserStackingAction.hh"

#include <atomic>
#include <memory>
#include <string>
#include <vector>

class G4ParticleDefinition;
class G4Step;

namespace acc {

struct ParticleSet {                       // "any", "charged" or particle names
  bool any = false, charged = false;
  std::vector<std::string> names;
  std::vector<const G4ParticleDefinition*> defs;   // resolved once the physics is built
  bool has(const G4ParticleDefinition* d) const;
  std::string str() const;
};

struct TriggerDef {
  std::string name;
  std::vector<std::string> start, veto;    // part (physical volume) names
  double window = 0;                       // Geant4 units
  ParticleSet particle, vetoParticle;
  std::atomic<long> armed{0}, fired{0}, vetoed{0};   // run totals over all threads
};

struct TriggerState {                      // one trigger in the event this thread is processing
  bool armed = false, decided = false, fired = false, vetoed = false;
  double tStart = 0, tVeto = -1;           // Geant4 units
  int armTrack = 0, armPdg = 0, vetoTrack = 0, vetoPdg = 0;
  std::string startPart, vetoPart;
};

namespace triggers {

void define(const Json& defs);             // master, before the run; throws on malformed input
void resolve();                            // master, after the physics and geometry are built; throws on unknown names
std::size_t count();
TriggerDef& def(std::size_t i);
void setProbe(bool on);                    // field probe: every trigger counts as fired at t = 0

// for the field: false if the field is off; otherwise t becomes the time since the trigger
bool fieldTime(int trigger, double& t);

// per thread and event
void beginEvent();
void step(const G4Step* step);             // arm, veto, hold the track back at the decision time
void endEvent();                           // decides what is still open (all tracks are done)
const std::vector<TriggerState>& state();

}  // namespace triggers

// holds tracks back at the decision time and decides at the new stage (see above)
class TriggerStacking : public G4UserStackingAction {
 public:
  G4ClassificationOfNewTrack ClassifyNewTrack(const G4Track* track) override;
  void NewStage() override;
  void PrepareNewEvent() override;
};

}  // namespace acc
