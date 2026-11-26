// accrun: the generic Geant4 program behind Accelotl. It reads a geometry package written by
// `acc run` (geometry.json + meshes.bin), builds the geometry, optionally checks it, and simulates.
//
//   accrun PACKAGE_DIR [--events N] [--threads N] [--seed N] [--overlaps POINTS] [--overlap-tol MM]
//                      [--dump FILE.json] [--gdml FILE.gdml] [--no-run]
//
// Output (in the package's output directory): DetectorOutput.root (VirtualOutput and
// DetectorOutput trees, docs/acc-format.md), tracks/ (trajectories of the first events, for the GUI),
// overlaps.json, metadata.json. Needs no Python, OpenCASCADE or ROOT: it runs on the cluster as is.
#include "Actions.hh"
#include "Checks.hh"
#include "Detector.hh"
#include "Package.hh"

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
#include <string>

using namespace acc;

static void usage() {
  std::cerr << "usage: accrun PACKAGE_DIR [--events N] [--threads N] [--seed N] [--overlaps POINTS] [--overlap-tol MM]\n"
               "                          [--dump FILE.json] [--gdml FILE.gdml] [--no-run]\n";
}

int main(int argc, char** argv) {
  if (argc < 2) { usage(); return 2; }
  std::string dir = argv[1], dump, gdml;
  long events = -1, threads = -1, overlapPoints = 0;
  long long seed = -1;
  double overlapTol = 0.001;
  bool noRun = false;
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
    else { usage(); return 2; }
  }
  Package pkg;
  std::vector<BeamParticle> beam;
  RunConfig cfg;
  try {
    pkg = Package::load(dir);
    const auto& run = pkg["run"];
    if (events < 0) events = run["events"].i();
    if (threads < 0) threads = run["threads"].i();
    if (seed < 0 && run.has("seed")) seed = static_cast<long long>(run["seed"].d());
    cfg.outDir = pkg["output"]["dir"].s();
    cfg.tracks = static_cast<int>(run["tracks"].d(20));
    cfg.virtualOut = pkg["output"]["virtual"].truthy(true);
    cfg.edepOut = pkg["output"]["edep"].truthy(true);
    const auto h = pkg["world"]["half"].vec();
    for (int i = 0; i < 3; ++i) cfg.worldHalf[i] = h[static_cast<std::size_t>(i)];
    std::filesystem::create_directories(cfg.outDir + "/tracks");
    for (const auto& f : std::filesystem::directory_iterator(cfg.outDir + "/tracks")) std::filesystem::remove(f.path());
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
  auto* det = new DetectorConstruction(pkg);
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
    ui->ApplyCommand("/run/printProgress " + std::to_string(std::max(1L, events / 50)));
    std::cout << "accrun: simulating " << events << " events with " << threads << " thread(s), seed " << seed << std::endl;
    const auto t1 = std::chrono::steady_clock::now();
    rm->BeamOn(static_cast<G4int>(events));
    tRun = std::chrono::duration<double>(std::chrono::steady_clock::now() - t1).count();
    std::cout << "accrun: done: " << events << " events in " << tRun << " s" << std::endl;
  }

  std::ofstream md(cfg.outDir + "/metadata.json");
  md << std::setprecision(10) << "{\n  \"program\": \"accrun\",\n  \"geant4\": \"" << jsonEscape(G4Version) << "\",\n  \"package\": \"" << jsonEscape(dir)
     << "\",\n  \"source\": \"" << jsonEscape(pkg["source"]["acc"].s("")) << "\",\n  \"source_sha256\": \"" << pkg["source"]["sha256"].s("")
     << "\",\n  \"physics\": \"" << jsonEscape(listName) << "\",\n  \"events\": " << (noRun ? 0 : events) << ",\n  \"threads\": " << threads
     << ",\n  \"seed\": " << seed << ",\n  \"geometry_seconds\": " << tGeom << ",\n  \"run_seconds\": " << tRun
     << ",\n  \"volumes\": " << det->Placed().size() << ",\n  \"facets_rejected\": " << rejected
     << ",\n  \"overlaps_above_tolerance\": " << overlapsAbove << "\n}\n";
  delete rm;
  return 0;
}
