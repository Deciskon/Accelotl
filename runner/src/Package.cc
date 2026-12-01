#include "Package.hh"

#include <unordered_map>
#include <fstream>
#include <sstream>
#include <stdexcept>

namespace acc {

Package Package::load(const std::string& dir) {
  std::ifstream f(dir + "/geometry.json");
  if (!f) throw std::runtime_error("cannot open " + dir + "/geometry.json");
  std::stringstream ss;
  ss << f.rdbuf();
  Package p;
  p.dir = dir;
  p.root = Json::parse(ss.str());
  if (p.root["format"].s("") != "accelotl-package") throw std::runtime_error(dir + "/geometry.json is not an Accelotl package");
  if (p.root["version"].d(0) != 1) throw std::runtime_error("unsupported package version");
  return p;
}

std::vector<BeamParticle> loadBeamFile(const Json& beam) {
  const std::string file = beam["path"].s();
  std::ifstream in(file);
  if (!in) throw std::runtime_error("cannot open the beam file " + file);
  const double scale = beam["scale"].d(1.0);
  const bool hasFirst = beam.has("first"), hasLast = beam.has("last");
  const long first = hasFirst ? beam["first"].i() : 0, last = hasLast ? beam["last"].i() : 0;
  double lengthUnit = 1.0;   // mm
  // placement of the file's frame (beam position= rotation=): x -> R x + T, p -> R p, s -> R s
  double R[9] = {1, 0, 0, 0, 1, 0, 0, 0, 1}, T[3] = {0, 0, 0};
  if (beam.has("rotation")) { const auto r = beam["rotation"].vec(); for (int i = 0; i < 9; ++i) R[i] = r.at(i); }
  if (beam.has("position")) { const auto p = beam["position"].vec(); for (int i = 0; i < 3; ++i) T[i] = p.at(i); }
  auto place = [&](double& x, double& y, double& z, const double* t) {
    const double a = R[0] * x + R[1] * y + R[2] * z, b = R[3] * x + R[4] * y + R[5] * z, c = R[6] * x + R[7] * y + R[8] * z;
    x = a + t[0]; y = b + t[1]; z = c + t[2];
  };
  const double zero[3] = {0, 0, 0};
  std::vector<BeamParticle> out;
  std::string line;
  int lineNo = 0;
  std::unordered_map<long, int> seen;    // EventID -> lines so far
  while (std::getline(in, line)) {
    ++lineNo;
    if (lineNo <= 3 && !line.empty() && line[0] == '#') {   // a unit line: "#cm cm cm MeV/c ..."
      std::istringstream u(line.substr(1));
      std::string w;
      if (u >> w) { if (w == "cm") lengthUnit = 10.0; else if (w == "m") lengthUnit = 1000.0; }
      continue;
    }
    std::istringstream is(line);
    std::vector<double> v;
    double x;
    while (is >> x) v.push_back(x);
    if (v.size() != 12 && v.size() != 15) continue;        // comments and malformed lines are skipped
    BeamParticle b{};
    b.x = v[0] * lengthUnit; b.y = v[1] * lengthUnit; b.z = v[2] * lengthUnit;
    b.px = v[3] * scale; b.py = v[4] * scale; b.pz = v[5] * scale;
    b.t = v[6];
    b.pdg = static_cast<int>(v[7]);
    b.eventId = static_cast<long>(v[8]);
    b.hasSpin = v.size() == 15;
    if (b.hasSpin) { b.sx = v[12]; b.sy = v[13]; b.sz = v[14]; }
    b.repeat = seen[b.eventId]++;
    if (hasFirst && b.eventId < first) continue;
    if (hasLast && b.eventId > last) continue;
    place(b.x, b.y, b.z, T);
    place(b.px, b.py, b.pz, zero);
    if (b.hasSpin) place(b.sx, b.sy, b.sz, zero);
    out.push_back(b);
  }
  if (out.empty()) throw std::runtime_error("no particles read from " + file + " (12 or 15 columns per line expected)");
  return out;
}

}  // namespace acc
