// accrun: the generic Geant4 program behind Accelotl. It reads a geometry package written by
// `acc run` (geometry.json + meshes.bin), builds the geometry, optionally checks it, and simulates.
//
//   accrun PACKAGE_DIR [--events N] [--threads N] [--seed N] [--output DIR] [--tracks N]
//                      [--event-offset N | --event ID] [--overlaps POINTS] [--overlap-tol MM]
//                      [--dump FILE.json] [--gdml FILE.gdml] [--no-run]
//   accrun PACKAGE_DIR --probe      field probe without Geant4: stdin lines "x y z t" (mm, ns) ->
//                                   stdout "Bx By Bz Ex Ey Ez" (tesla, kV/mm); "#" lines are echoed
//   accrun --nist-dump FILE.json    every Geant4 NIST material as Geant4 builds it (elements with their
//                                   isotopes, mass fractions, density, state, T, P, mean excitation energy):
//                                   the source of accelotl/data/nist_compositions.json (GDML export)
//
// Output (in the package's output directory, or --output DIR): DetectorOutput.root (VirtualOutput,
// DetectorOutput, TriggerOutput, DecayOutput and SeedOutput trees, docs/acc-format.md), tracks/ (trajectories
// of the first --tracks events, for the GUI), overlaps.json, metadata.json. Needs no Python, OpenCASCADE or
// ROOT: it runs on the cluster as is.
//
// Every event is seeded from (run seed, EventID), so the results do not depend on the number of threads, a
// large run can be split into jobs (--event-offset, same --seed) and any event can be re-simulated alone
// (--event ID, same --seed): see eventSeeds in Actions.hh.
#include "Actions.hh"
#include "Checks.hh"
#include "Detector.hh"
#include "Fields.hh"
#include "Trigger.hh"
#include "Package.hh"

#include "G4SpinDecayPhysics.hh"
#include "G4SystemOfUnits.hh"

#include "G4Element.hh"
#include "G4IonisParamMat.hh"
#include "G4Isotope.hh"
#include "G4Material.hh"
#include "G4NistManager.hh"
#include "G4ParticleTable.hh"
#include "G4PhysListFactory.hh"
#include "G4RunManager.hh"
#include "G4RunManagerFactory.hh"
#include "G4StepLimiterPhysics.hh"
#include "G4Threading.hh"
#include "G4UImanager.hh"
#include "G4VModularPhysicsList.hh"
#include "G4Version.hh"
#include "Randomize.hh"

#include <chrono>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <map>
#include <random>
#include <sstream>
#include <string>

using namespace acc;

static void usage() {
  std::cerr << "usage: accrun PACKAGE_DIR [--events N] [--threads N] [--seed N] [--output DIR] [--tracks N]\n"
               "                          [--event-offset N | --event ID] [--overlaps POINTS] [--overlap-tol MM]\n"
               "                          [--dump FILE.json] [--gdml FILE.gdml] [--no-run]\n"
               "         --output DIR       write the results to DIR instead of the package's output directory\n"
               "         --tracks N         trajectories of the first N events for the GUI (0: none)\n"
               "         --event-offset N   start at the N-th event (gun: EventID N; beam file: its N-th particle);\n"
               "                            jobs with the same --seed and consecutive offsets make up one run\n"
               "         --event ID         re-simulate the event with this EventID alone, with all its trajectories\n"
               "       accrun PACKAGE_DIR --probe   (stdin: x y z t [mm ns] -> stdout: Bx By Bz [T] Ex Ey Ez [kV/mm])\n"
               "       accrun --nist-dump FILE.json (Geant4's NIST materials, as Geant4 builds them)\n";
}

// every NIST material as Geant4 builds it; elements by name (NIST elements are named by their symbol) with isotopes
static int NistDump(const std::string& path) {
  auto* nist = G4NistManager::Instance();
  std::ofstream o(path);
  if (!o) { std::cerr << "accrun: cannot write " << path << "\n"; return 1; }
  o << std::setprecision(17);
  auto q = [](const G4String& s) { std::string r = "\""; for (char c : s) { if (c == '"' || c == '\\') r += '\\'; r += c; } return r + "\""; };
  std::map<std::string, const G4Element*> elements;
  o << "{\"geant4\": " << q(G4Version) << ",\n \"materials\": [";
  bool first = true;
  for (const auto& name : nist->GetNistMaterialNames()) {
    const G4Material* m = nist->FindOrBuildMaterial(name, false, false);
    if (m == nullptr) continue;
    const char* state = m->GetState() == kStateSolid ? "solid" : m->GetState() == kStateLiquid ? "liquid" : m->GetState() == kStateGas ? "gas" : "undefined";
    o << (first ? "\n" : ",\n") << "  {\"name\": " << q(m->GetName()) << ", \"formula\": " << q(m->GetChemicalFormula())
      << ", \"density\": " << m->GetDensity() / (g / cm3) << ", \"state\": \"" << state << "\""
      << ", \"temperature\": " << m->GetTemperature() / kelvin << ", \"pressure\": " << m->GetPressure() / hep_pascal
      << ", \"mee\": " << m->GetIonisation()->GetMeanExcitationEnergy() / eV << ", \"fractions\": [";
    first = false;
    const G4double* f = m->GetFractionVector();
    for (size_t i = 0; i < m->GetNumberOfElements(); ++i) {
      const G4Element* e = m->GetElement((G4int)i);
      elements[e->GetName()] = e;
      o << (i ? ", " : "") << "[" << q(e->GetName()) << ", " << f[i] << "]";
    }
    o << "]}";
  }
  o << "\n ],\n \"elements\": {";
  first = true;
  for (const auto& [name, e] : elements) {
    o << (first ? "\n" : ",\n") << "  " << q(name) << ": {\"symbol\": " << q(e->GetSymbol()) << ", \"Z\": " << e->GetZ()
      << ", \"A\": " << e->GetA() / (g / mole) << ", \"isotopes\": [";
    first = false;
    const G4double* ab = e->GetRelativeAbundanceVector();
    for (size_t i = 0; i < e->GetNumberOfIsotopes(); ++i) {
      const G4Isotope* iso = e->GetIsotope((G4int)i);
      o << (i ? ", " : "") << "[" << q(iso->GetName()) << ", " << iso->GetZ() << ", " << iso->GetN() << ", " << iso->GetA() / (g / mole) << ", " << ab[i] << "]";
    }
    o << "]}";
  }
  o << "\n }\n}\n";
  return 0;
}

int main(int argc, char** argv) {
  if (argc < 2) { usage(); return 2; }
  if (std::string(argv[1]) == "--nist-dump") {
    if (argc != 3) { usage(); return 2; }
    return NistDump(argv[2]);
  }
  std::string dir = argv[1], dump, gdml, outDir;
  long events = -1, threads = -1, overlapPoints = 0, tracks = -1, eventOffset = 0, replay = -1;
  bool replaying = false;
  long long seed = -1;
  double overlapTol = 0.001;
  bool noRun = false, probe = false;
  for (int k = 2; k < argc; ++k) {
    const std::string a = argv[k];
    auto next = [&]() -> std::string { if (k + 1 >= argc) { usage(); std::exit(2); } return argv[++k]; };
    if (a == "--events") events = std::stol(next());
    else if (a == "--threads") threads = std::stol(next());
    else if (a == "--seed") seed = std::stoll(next());
    else if (a == "--output") outDir = next();
    else if (a == "--tracks") tracks = std::stol(next());
    else if (a == "--event-offset") eventOffset = std::stol(next());
    else if (a == "--event") { replay = std::stol(next()); replaying = true; }
    else if (a == "--overlaps") overlapPoints = std::stol(next());
    else if (a == "--overlap-tol") overlapTol = std::stod(next());
    else if (a == "--dump") dump = next();
    else if (a == "--gdml") gdml = next();
    else if (a == "--no-run") noRun = true;
    else if (a == "--probe") probe = true;
    else { usage(); return 2; }
  }
  if (replaying && eventOffset != 0) { std::cerr << "accrun: error: --event and --event-offset exclude each other" << std::endl; return 2; }
  if (eventOffset < 0) { std::cerr << "accrun: error: --event-offset must be >= 0" << std::endl; return 2; }
  Package pkg;
  std::vector<BeamParticle> beam;
  RunConfig cfg;
  std::vector<FieldTerm> fields;
  try {
    pkg = Package::load(dir);
    std::string report;
    fields = loadFields(pkg["fields"], report);       // once, in the master: all threads share the maps
    if (probe) {
      triggers::setProbe(true);                        // triggered fields: t counts from the trigger
      std::cout << report << "accrun: probe ready" << std::endl;
      TotalField f(&fields);
      std::string line;
      std::cout << std::setprecision(10);
      while (std::getline(std::cin, line)) {
        if (line == "quit") break;
        if (line.empty() || line[0] == '#') { std::cout << line << std::endl; continue; }
        std::istringstream s(line);
        double x, y, z, t = 0;
        if (!(s >> x >> y >> z)) { std::cout << "error: expected x y z [t]" << std::endl; continue; }
        s >> t;
        const G4double pt[4] = {x * mm, y * mm, z * mm, t * ns};
        G4double v[6];
        f.GetFieldValue(pt, v);
        std::cout << v[0] / tesla << ' ' << v[1] / tesla << ' ' << v[2] / tesla << ' '
                  << v[3] / (kilovolt / mm) << ' ' << v[4] / (kilovolt / mm) << ' ' << v[5] / (kilovolt / mm) << std::endl;
      }
      return 0;
    }
    std::cout << report << std::flush;
    triggers::define(pkg["triggers"]);
    for (const auto& f : fields)
      if (f.trigger >= static_cast<int>(triggers::count())) throw std::runtime_error("field " + f.name + ": unknown trigger");
    for (std::size_t i = 0; i < triggers::count(); ++i) {
      const auto& d = triggers::def(i);
      std::cout << "accrun: trigger " << d.name << ": " << d.particle.str() << " in " << d.start.size() << " start volume(s)";
      if (!d.veto.empty()) std::cout << ", veto by " << d.vetoParticle.str() << " in " << d.veto.size() << " volume(s) within " << d.window / ns << " ns";
      std::cout << std::endl;
    }
    const auto& run = pkg["run"];
    if (events < 0) events = run["events"].i();
    if (threads < 0) threads = run["threads"].i();
    if (seed < 0 && run.has("seed")) seed = static_cast<long long>(run["seed"].d());
    const auto& out = pkg["output"];
    cfg.outDir = outDir.empty() ? out["dir"].s() : outDir;
    cfg.tracks = static_cast<int>(tracks >= 0 ? tracks : static_cast<long>(run["tracks"].d(20)));
    cfg.virtualOut = out["virtual"].truthy(true);
    cfg.edepOut = out["edep"].truthy(true);
    cfg.triggerOut = out["trigger"].truthy(true) && triggers::count() > 0;
    if (out.has("decays") && out["decays"].type == Json::Array)
      for (const auto& n : out["decays"].arr) {
        const std::string s = n.s();
        if (s == "any") cfg.decayAny = true;
        else if (s == "charged") cfg.decayCharged = true;
        else cfg.decayNames.push_back(s);
      }
    cfg.decayOut = cfg.decayAny || cfg.decayCharged || !cfg.decayNames.empty();
    cfg.seedOut = out["seeds"].truthy(false);
    int nt = 0;                                    // ntuple ids, in the order RunAction creates them
    if (cfg.virtualOut) cfg.idVirtual = nt++;
    if (cfg.edepOut) cfg.idEdep = nt++;
    if (cfg.triggerOut) cfg.idTrigger = nt++;
    if (cfg.decayOut) cfg.idDecay = nt++;
    if (cfg.seedOut) cfg.idSeed = nt++;
    cfg.format = out["format"].s("root");
    const auto h = pkg["world"]["half"].vec();
    for (int i = 0; i < 3; ++i) cfg.worldHalf[i] = h[static_cast<std::size_t>(i)];
    std::filesystem::create_directories(cfg.outDir + "/tracks");   // emptied only when events are simulated (below)
    if (pkg["beam"]["type"].s("") == "file") {
      beam = loadBeamFile(pkg["beam"]);
      std::cout << "accrun: " << beam.size() << " particles in the beam file" << std::endl;
      if (replaying) {                 // the line(s) with this EventID; their seeds are those of the run
        std::vector<BeamParticle> keep;
        for (const auto& q : beam) if (q.eventId == replay) keep.push_back(q);
        if (keep.empty()) throw std::runtime_error("no particle with EventID " + std::to_string(replay) + " in the beam file");
        beam.swap(keep);
        events = static_cast<long>(beam.size());
      } else if (eventOffset > 0) {
        if (eventOffset >= static_cast<long>(beam.size()))
          throw std::runtime_error("--event-offset " + std::to_string(eventOffset) + ": the beam file has only " + std::to_string(beam.size()) + " particles");
        beam.erase(beam.begin(), beam.begin() + eventOffset);
        std::cout << "accrun: starting at particle " << eventOffset << " of the beam file (EventID " << beam.front().eventId << ")" << std::endl;
      }
      if (events > static_cast<long>(beam.size())) {
        std::cout << "accrun: only " << beam.size() << " particles: simulating " << beam.size() << " events, not " << events << std::endl;
        events = static_cast<long>(beam.size());
      }
    }
  } catch (const std::exception& e) {
    std::cerr << "accrun: error: " << e.what() << std::endl;
    return 2;
  }
  if (replaying) {
    if (beam.empty()) { cfg.eventOffset = replay; events = 1; }    // the gun: EventID = event number
    cfg.tracks = static_cast<int>(events);                         // a replay is for looking at: all trajectories
    cfg.maxTracksPerEvent = 100000;
    if (seed < 0) std::cout << "accrun: WARNING --event without --seed: a new random seed, not the original event" << std::endl;
  } else {
    cfg.eventOffset = eventOffset;
  }
  if (seed < 0) seed = static_cast<long long>(std::random_device{}() & 0x7fffffff);
  cfg.runSeed = seed;

  const auto type = threads > 1 ? G4RunManagerType::Default : G4RunManagerType::SerialOnly;
  G4RunManager* rm = G4RunManagerFactory::CreateRunManager(type);
  if (threads > 1) rm->SetNumberOfThreads(static_cast<G4int>(threads));
  rm->SetVerboseLevel(0);
  auto* det = new DetectorConstruction(pkg, &fields);
  rm->SetUserInitialization(det);
  G4PhysListFactory factory;
  factory.SetVerbose(0);
  const std::string listName = pkg["physics"]["list"].s("FTFP_BERT");
  // checked first: for an unknown name GetReferencePhysList ends the program with a fatal G4Exception (Geant4 11.4)
  G4VModularPhysicsList* phys = factory.IsReferencePhysList(listName) ? factory.GetReferencePhysList(listName) : nullptr;
  if (!phys) {
    std::cerr << "accrun: error: unknown physics list " << listName << "; available:";
    for (const auto& n : factory.AvailablePhysLists()) std::cerr << ' ' << n;
    std::cerr << " (each optionally followed by an electromagnetic option:";
    for (const auto& n : factory.AvailablePhysListsEM()) if (!n.empty()) std::cerr << ' ' << n;
    std::cerr << ")" << std::endl;
    return 2;
  }
  phys->SetVerboseLevel(0);
  bool stepLimits = pkg["physics"].has("stepmax") || pkg["world"].has("stepmax");   // also a volume's own stepmax
  for (const auto& v : pkg["volumes"].arr) stepLimits = stepLimits || v.has("stepmax");
  if (stepLimits) phys->RegisterPhysics(new G4StepLimiterPhysics());   // charged particles
  const auto& sp = pkg["spin"];
  if ((sp.type == Json::Object) && sp["decay"].truthy(true)) phys->ReplacePhysics(new G4SpinDecayPhysics());   // muon decay with spin
  rm->SetUserInitialization(phys);
  rm->SetUserInitialization(new ActionInitialization(pkg, beam.empty() ? nullptr : &beam, cfg));

  auto* ui = G4UImanager::GetUIpointer();
  for (const char* c : {"/control/verbose 0", "/run/verbose 0", "/event/verbose 0", "/tracking/verbose 0"}) ui->ApplyCommand(c);
  const auto t0 = std::chrono::steady_clock::now();
  try {
    rm->Initialize();
  } catch (const std::exception& e) {
    std::cerr << "accrun: error while building the geometry: " << e.what() << std::endl;
    return 3;
  }
  try {
    triggers::resolve();                 // particle names and volumes, now that both exist
    for (const auto& n : cfg.decayNames) {
      const G4ParticleDefinition* d = G4ParticleTable::GetParticleTable()->FindParticle(n);
      if (!d) throw std::runtime_error("output decays: unknown particle '" + n + "' (a Geant4 particle name, 'any' or 'charged')");
      cfg.decayDefs.push_back(d);
    }
  } catch (const std::exception& e) {
    std::cerr << "accrun: error: " << e.what() << std::endl;
    return 2;
  }
  for (const char* c : {"/process/em/verbose 0", "/process/had/verbose 0"}) ui->ApplyCommand(c);
  const double tGeom = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
  long rejected = 0;
  for (const auto& r : det->Meshes()) {
    rejected += r.rejected;
    if (r.rejected) std::cout << "accrun: WARNING mesh " << r.solid << ": " << r.rejected << " of " << r.facets << " facets rejected by Geant4 (degenerate)" << std::endl;
  }
  std::cout << "accrun: geometry built: " << det->Placed().size() << " volumes in " << std::fixed << std::setprecision(2) << tGeom << " s" << std::endl;

  int overlapsAbove = -1;
  if (overlapPoints > 0) {
    std::cout << "accrun: checking overlaps (" << overlapPoints << " points per volume)" << std::endl;
    overlapsAbove = checkOverlaps(*det, static_cast<int>(overlapPoints), overlapTol, cfg.outDir + "/overlaps.json");
    std::cout << std::defaultfloat << "accrun: overlaps deeper than " << overlapTol << " mm: " << overlapsAbove << std::endl;
  }
  if (!dump.empty()) dumpGeometry(*det, dump);
  if (!gdml.empty()) {
    if (!gdmlAvailable()) { std::cerr << "accrun: error: built without GDML support (Xerces-C was missing at build time)" << std::endl; return 4; }
    exportGDML(*det, gdml);
    std::cout << "accrun: GDML written to " << gdml << std::endl;
  }

  double tRun = 0;
  if (!noRun && events > 0) {
    G4Random::setTheSeed(seed);          // (every event reseeds itself from seed and EventID, see eventSeeds)
    // the trajectories of this run replace the previous run's (a geometry check leaves them alone)
    for (const auto& f : std::filesystem::directory_iterator(cfg.outDir + "/tracks")) std::filesystem::remove(f.path());
    ui->ApplyCommand("/run/printProgress " + std::to_string(std::max(1L, events / 50)));
    if (replaying) std::cout << "accrun: re-simulating EventID " << replay << " (" << events << " event(s)), seed " << seed << std::endl;
    else std::cout << "accrun: simulating " << events << " events with " << threads << " thread(s), seed " << seed
                   << (cfg.eventOffset ? ", from event " + std::to_string(cfg.eventOffset) : std::string()) << std::endl;
    const auto t1 = std::chrono::steady_clock::now();
    rm->BeamOn(static_cast<G4int>(events));
    tRun = std::chrono::duration<double>(std::chrono::steady_clock::now() - t1).count();
    std::cout << "accrun: done: " << events << " events in " << tRun << " s" << std::endl;
    for (std::size_t i = 0; i < triggers::count(); ++i) {
      const auto& d = triggers::def(i);
      std::cout << "accrun: trigger " << d.name << ": armed in " << d.armed << " events, fired " << d.fired << ", vetoed " << d.vetoed << std::endl;
    }
    if (cfg.decayOut) std::cout << "accrun: " << decaysRecorded() << " decays recorded" << std::endl;
    if (stuckTracksKilled() > 0)
      std::cout << "accrun: WARNING " << stuckTracksKilled() << " stuck track(s) killed after " << SteppingAction::kMaxZeroSteps
                << " consecutive steps shorter than " << std::defaultfloat << SteppingAction::kZeroLength * 1e6 << " nm (see above)" << std::endl;
  }

  // a run writes metadata.json; a geometry check (no events) check.json, so it never replaces a run's record
  const bool simulated = !noRun && events > 0;
  std::ofstream md(cfg.outDir + (simulated ? "/metadata.json" : "/check.json"));
  md << std::setprecision(10) << "{\n  \"program\": \"accrun\",\n  \"geant4\": \"" << jsonEscape(G4Version) << "\",\n  \"package\": \"" << jsonEscape(dir)
     << "\",\n  \"source\": \"" << jsonEscape(pkg["source"]["acc"].s("")) << "\",\n  \"source_sha256\": \"" << pkg["source"]["sha256"].s("")
     << "\",\n  \"physics\": \"" << jsonEscape(listName) << "\",\n  \"events\": " << (noRun ? 0 : events) << ",\n  \"threads\": " << threads
     << ",\n  \"seed\": " << seed << ",\n  \"seeding\": \"per event: SplitMix64(seed, EventID)\""
     << ",\n  \"event_offset\": " << cfg.eventOffset << ",\n  \"replay_event\": " << (replaying ? std::to_string(replay) : std::string("null"))
     << ",\n  \"tracks\": " << cfg.tracks << ",\n  \"decays_recorded\": " << decaysRecorded()
     << ",\n  \"output\": \"" << jsonEscape(cfg.outDir) << "\"" << ",\n  \"geometry_seconds\": " << tGeom << ",\n  \"run_seconds\": " << tRun
     << ",\n  \"volumes\": " << det->Placed().size() << ",\n  \"facets_rejected\": " << rejected
     << ",\n  \"stuck_tracks_killed\": " << stuckTracksKilled()
     << ",\n  \"overlaps_above_tolerance\": " << overlapsAbove << ",\n  \"fields\": " << fields.size()
     << ",\n  \"spin\": " << (sp.type == Json::Object ? "true" : "false")
     << ",\n  \"eta\": " << (sp.type == Json::Object ? sp["eta"].d(0.0) : 0.0) << ",\n  \"triggers\": [";
  for (std::size_t i = 0; i < triggers::count(); ++i) {
    const auto& d = triggers::def(i);
    md << (i ? ", " : "") << "{\"name\": \"" << jsonEscape(d.name) << "\", \"armed\": " << d.armed << ", \"fired\": " << d.fired
       << ", \"vetoed\": " << d.vetoed << "}";
  }
  md << "]\n}\n";
  delete rm;
  return 0;
}
