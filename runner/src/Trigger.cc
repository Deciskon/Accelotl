#include "Trigger.hh"

#include "G4ParticleDefinition.hh"
#include "G4ParticleTable.hh"
#include "G4PhysicalVolumeStore.hh"
#include "G4StackManager.hh"
#include "G4Step.hh"
#include "G4SystemOfUnits.hh"
#include "G4Track.hh"
#include "G4VPhysicalVolume.hh"

#include <algorithm>
#include <limits>
#include <stdexcept>
#include <unordered_map>

namespace acc {

namespace {

std::vector<std::unique_ptr<TriggerDef>> gDefs;   // defined in the master before the run; read only afterwards
bool gProbe = false;
constexpr double kNever = std::numeric_limits<double>::infinity();

struct Role {
  int trigger;
  bool veto;
};

struct ThreadState {
  std::vector<TriggerState> st;                                             // the current event
  std::unordered_map<const G4VPhysicalVolume*, std::vector<Role>> roles;   // start/veto volumes
  bool rolesBuilt = false;
  double waitingMin = kNever;     // earliest time of the tracks sent to the waiting stack since the last stage
};

ThreadState& ts() {
  static thread_local ThreadState s;
  return s;
}

ParticleSet particleSet(const Json& j, const std::string& what) {
  ParticleSet p;
  if (j.type != Json::Array || j.size() == 0) throw std::runtime_error(what + ": a list of particle names, 'any' or 'charged'");
  for (const auto& e : j.arr) {
    const std::string n = e.s();
    if (n == "any") p.any = true;
    else if (n == "charged") p.charged = true;
    else p.names.push_back(n);
  }
  return p;
}

void buildRoles(ThreadState& s) {
  std::unordered_map<std::string, std::vector<Role>> byName;
  for (std::size_t i = 0; i < gDefs.size(); ++i) {
    for (const auto& n : gDefs[i]->start) byName[n].push_back({static_cast<int>(i), false});
    for (const auto& n : gDefs[i]->veto) byName[n].push_back({static_cast<int>(i), true});
  }
  for (const auto* pv : *G4PhysicalVolumeStore::GetInstance()) {
    auto it = byName.find(pv->GetName());
    if (it != byName.end()) s.roles[pv] = it->second;
  }
  s.rolesBuilt = true;
}

// the earliest decision time of the armed, undecided triggers
double barrier(const ThreadState& s) {
  double b = kNever;
  for (std::size_t i = 0; i < s.st.size(); ++i)
    if (s.st[i].armed && !s.st[i].decided) b = std::min(b, s.st[i].tStart + gDefs[i]->window);
  return b;
}

// decide every armed trigger whose decision time is <= time (all tracks before it are done)
void decideUpTo(ThreadState& s, double time) {
  for (std::size_t i = 0; i < s.st.size(); ++i) {
    auto& t = s.st[i];
    if (!t.armed || t.decided || t.tStart + gDefs[i]->window > time) continue;
    t.decided = true;
    t.fired = !t.vetoed;
    ++(t.fired ? gDefs[i]->fired : gDefs[i]->vetoed);
  }
}

}  // namespace

bool ParticleSet::has(const G4ParticleDefinition* d) const {
  if (any) return true;
  if (charged && d->GetPDGCharge() != 0) return true;
  return std::find(defs.begin(), defs.end(), d) != defs.end();
}

std::string ParticleSet::str() const {
  std::string s = any ? "any" : charged ? "charged" : "";
  for (const auto& n : names) s += (s.empty() ? "" : ",") + n;
  return s;
}

namespace triggers {

void define(const Json& j) {
  gDefs.clear();
  if (j.type != Json::Array) return;
  for (const auto& t : j.arr) {
    auto d = std::make_unique<TriggerDef>();
    d->name = t["name"].s();
    for (const auto& n : t["start"].arr) d->start.push_back(n.s());
    for (const auto& n : t["veto"].arr) d->veto.push_back(n.s());
    if (d->start.empty()) throw std::runtime_error("trigger " + d->name + ": no start volume");
    d->window = t["window"].d(0.0) * ns;
    if (d->window < 0) throw std::runtime_error("trigger " + d->name + ": window must be >= 0");
    d->particle = particleSet(t["particle"], "trigger " + d->name + " particle");
    d->vetoParticle = particleSet(t["vetoParticle"], "trigger " + d->name + " vetoParticle");
    gDefs.push_back(std::move(d));
  }
}

void resolve() {
  auto* table = G4ParticleTable::GetParticleTable();
  auto* store = G4PhysicalVolumeStore::GetInstance();
  for (auto& d : gDefs) {
    for (ParticleSet* p : {&d->particle, &d->vetoParticle}) {
      p->defs.clear();
      for (const auto& n : p->names) {
        const G4ParticleDefinition* def = table->FindParticle(n);
        if (!def) throw std::runtime_error("trigger " + d->name + ": unknown particle '" + n + "' (a Geant4 particle name, 'any' or 'charged')");
        p->defs.push_back(def);
      }
    }
    for (const auto* list : {&d->start, &d->veto})
      for (const auto& n : *list)
        if (!store->GetVolume(n, false)) throw std::runtime_error("trigger " + d->name + ": no volume '" + n + "' in the geometry");
  }
}

std::size_t count() { return gDefs.size(); }
TriggerDef& def(std::size_t i) { return *gDefs.at(i); }
void setProbe(bool on) { gProbe = on; }

bool fieldTime(int trigger, double& t) {
  if (gProbe) return true;
  const auto& st = ts().st;
  if (trigger < 0 || static_cast<std::size_t>(trigger) >= st.size()) return false;
  const TriggerState& s = st[static_cast<std::size_t>(trigger)];
  if (!s.fired) return false;
  t -= s.tStart;
  return true;
}

void beginEvent() {
  auto& s = ts();
  s.st.assign(gDefs.size(), TriggerState{});
  s.waitingMin = kNever;
}

void step(const G4Step* step) {
  auto& s = ts();
  if (!s.rolesBuilt) buildRoles(s);
  G4Track* track = step->GetTrack();
  const G4StepPoint* pre = step->GetPreStepPoint();
  const auto it = s.roles.find(pre->GetPhysicalVolume());
  if (it != s.roles.end()) {
    const double t = pre->GetGlobalTime();
    const G4ParticleDefinition* pd = track->GetDefinition();
    for (const auto& r : it->second) {
      TriggerState& x = s.st[static_cast<std::size_t>(r.trigger)];
      TriggerDef& d = *gDefs[static_cast<std::size_t>(r.trigger)];
      if (!r.veto) {
        if (!x.armed && d.particle.has(pd)) {        // the first arming particle: the trigger time
          x.armed = true;
          x.tStart = t;
          x.armTrack = track->GetTrackID();
          x.armPdg = pd->GetPDGEncoding();
          x.startPart = pre->GetPhysicalVolume()->GetName();
          ++d.armed;
        }
      } else if (x.armed && !x.decided && !x.vetoed && d.vetoParticle.has(pd) && t >= x.tStart && t <= x.tStart + d.window) {
        x.vetoed = true;
        x.tVeto = t;
        x.vetoTrack = track->GetTrackID();
        x.vetoPdg = pd->GetPDGEncoding();
        x.vetoPart = pre->GetPhysicalVolume()->GetName();
      }
    }
  }
  // a track that reaches a decision time waits until every track before that time is done
  if (track->GetTrackStatus() == fAlive) {
    const double tpost = step->GetPostStepPoint()->GetGlobalTime();
    if (tpost >= barrier(s)) {
      track->SetTrackStatus(fSuspendAndWait);
      s.waitingMin = std::min(s.waitingMin, tpost);
    }
  }
}

void endEvent() { decideUpTo(ts(), kNever); }

const std::vector<TriggerState>& state() { return ts().st; }

}  // namespace triggers

G4ClassificationOfNewTrack TriggerStacking::ClassifyNewTrack(const G4Track* track) {
  auto& s = ts();
  const double t = track->GetGlobalTime();
  if (t >= barrier(s)) {
    s.waitingMin = std::min(s.waitingMin, t);
    return fWaiting;
  }
  return fUrgent;
}

// every track with a time before waitingMin is done: decide up to it, then release what may go on
void TriggerStacking::NewStage() {
  auto& s = ts();
  const double upTo = s.waitingMin;
  s.waitingMin = kNever;
  decideUpTo(s, upTo);
  stackManager->ReClassify();
}

void TriggerStacking::PrepareNewEvent() { triggers::beginEvent(); }

}  // namespace acc
