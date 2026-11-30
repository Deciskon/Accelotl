// accrun: the generic Geant4 program behind Accelotl. It reads a geometry package written by
// `acc run` (geometry.json + meshes.bin), builds the geometry, optionally checks it, and simulates.
//
//   accrun PACKAGE_DIR [--events N] [--threads N] [--seed N] [--overlaps POINTS] [--overlap-tol MM]
//                      [--dump FILE.json] [--gdml FILE.gdml] [--no-run]
//   accrun PACKAGE_DIR --probe      field probe without Geant4: stdin lines "x y z t" (mm, ns) ->
//                                   stdout "Bx By Bz Ex Ey Ez" (tesla, kV/mm); "#" lines are echoed
//
// Output (in the package's output directory): DetectorOutput.root (VirtualOutput and
// DetectorOutput trees, docs/acc-format.md), tracks/ (trajectories of the first events, for the GUI),
// overlaps.json, metadata.json. Needs no Python, OpenCASCADE or ROOT: it runs on the cluster as is.
#include "Actions.hh"
#include "Checks.hh"
#include "Detector.hh"
#include "Fields.hh"
#include "Trigger.hh"
#include "Package.hh"

#include "G4SpinDecayPhysics.hh"
#include "G4SystemOfUnits.hh"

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
#include <random>
#include <sstream>
#include <string>

using namespace acc;

static void usage() {
  std::cerr << "usage: accrun PACKAGE_DIR [--events N] [--threads N] [--seed N] [--overlaps POINTS] [--overlap-tol MM]\n"
               "                          [--dump FILE.json] [--gdml FILE.gdml] [--no-run]\n"
               "       accrun PACKAGE_DIR --probe   (stdin: x y z t [mm ns] -> stdout: Bx By Bz [T] Ex Ey Ez [kV/mm])\n";
}

int main(int argc, char** argv) {
  if (argc < 2) { usage(); return 2; }
  std::string dir = argv[1], dump, gdml;
  long events = -1, threads = -1, overlapPoints = 0;
  long long seed = -1;
  double overlapTol = 0.001;
  bool noRun = false, probe = false;
  for (int k = 2; k < argc; ++k) {
    const std::string a = argv[k];
    auto next = [&]() -> std::string { if (k + 1 >= argc) { usage(); std::exit(2); } return argv[++k]; };
    if (a == "--events") events = std::stol(next());
    else if (a == "--threads") threads = std::stol(next());
    else if (a == "--seed") seed = std::stoll(next());
    else if (a == "--overlaps") overlapPoints = std::stol(next());
    else if (a == "--overlap-tol") overlapTol = std::stod(next());
    else if (a == "--dump") dump = next();
    else if (a == "--gdml") gdml = next();
    else if (a == "--no-run") noRun = true;
    else if (a == "--probe") probe = true;
    else { usage(); return 2; }
  }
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
    cfg.outDir = pkg["output"]["dir"].s();
    cfg.tracks = static_cast<int>(run["tracks"].d(20));
    cfg.virtualOut = pkg["output"]["virtual"].truthy(true);
    cfg.edepOut = pkg["output"]["edep"].truthy(true);
    cfg.triggerOut = pkg["output"]["trigger"].truthy(true) && triggers::count() > 0;
    cfg.format = pkg["output"]["format"].s("root");
    const auto h = pkg["world"]["half"].vec();
    for (int i = 0; i < 3; ++i) cfg.worldHalf[i] = h[static_cast<std::size_t>(i)];
    std::filesystem::create_directories(cfg.outDir + "/tracks");   // emptied only when events are simulated (below)
    if (pkg["beam"]["type"].s("") == "file") {
      beam = loadBeamFile(pkg["beam"]);
      std::cout << "accrun: " << beam.size() << " particles in the beam file" << std::endl;
      if (events > static_cast<long>(beam.size())) {
        std::cout << "accrun: only " << beam.size() << " particles: simulating " << beam.size() << " events, not " << events << std::endl;
        events = static_cast<long>(beam.size());
      }
    }
  } catch (const std::exception& e) {
    std::cerr << "accrun: error: " << e.what() << std::endl;
    return 2;
  }
  if (seed < 0) seed = static_cast<long long>(std::random_device{}() & 0x7fffffff);

  const auto type = threads > 1 ? G4RunManagerType::Default : G4RunManagerType::SerialOnly;
  G4RunManager* rm = G4RunManagerFactory::CreateRunManager(type);
  if (threads > 1) rm->SetNumberOfThreads(static_cast<G4int>(threads));
  rm->SetVerboseLevel(0);
  auto* det = new DetectorConstruction(pkg, &fields);
  rm->SetUserInitialization(det);
  G4PhysListFactory factory;
  factory.SetVerbose(0);
  const std::string listName = pkg["physics"]["list"].s("FTFP_BERT");
  G4VModularPhysicsList* phys = factory.GetReferencePhysList(listName);
  if (!phys) {
    std::cerr << "accrun: error: unknown physics list " << listName << "; available:";
    for (const auto& n : factory.AvailablePhysLists()) std::cerr << ' ' << n;
    std::cerr << std::endl;
    return 2;
  }
  phys->SetVerboseLevel(0);
  if (pkg["physics"].has("stepmax")) phys->RegisterPhysics(new G4StepLimiterPhysics());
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
    G4Random::setTheSeed(seed);          // after the overlap check, which also draws random numbers
    // the trajectories of this run replace the previous run's (a geometry check leaves them alone)
    for (const auto& f : std::filesystem::directory_iterator(cfg.outDir + "/tracks")) std::filesystem::remove(f.path());
    ui->ApplyCommand("/run/printProgress " + std::to_string(std::max(1L, events / 50)));
    std::cout << "accrun: simulating " << events << " events with " << threads << " thread(s), seed " << seed << std::endl;
    const auto t1 = std::chrono::steady_clock::now();
    rm->BeamOn(static_cast<G4int>(events));
    tRun = std::chrono::duration<double>(std::chrono::steady_clock::now() - t1).count();
    std::cout << "accrun: done: " << events << " events in " << tRun << " s" << std::endl;
    for (std::size_t i = 0; i < triggers::count(); ++i) {
      const auto& d = triggers::def(i);
      std::cout << "accrun: trigger " << d.name << ": armed in " << d.armed << " events, fired " << d.fired << ", vetoed " << d.vetoed << std::endl;
    }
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
     << ",\n  \"seed\": " << seed << ",\n  \"geometry_seconds\": " << tGeom << ",\n  \"run_seconds\": " << tRun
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
