#include "Package.hh"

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
  std::vector<BeamParticle> out;
  std::string line;
  int lineNo = 0;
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
    if (hasFirst && b.eventId < first) continue;
    if (hasLast && b.eventId > last) continue;
    out.push_back(b);
  }
  if (out.empty()) throw std::runtime_error("no particles read from " + file + " (12 or 15 columns per line expected)");
  return out;
}

}  // namespace acc
