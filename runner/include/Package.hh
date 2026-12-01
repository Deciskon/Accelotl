// The geometry package written by `acc run` (accelotl/package.py): geometry.json + meshes.bin.
// Lengths mm, angles deg, densities g/cm3, momenta MeV/c, times ns. Rotations are row-major
// local -> global (object) rotations, exactly as in the .acc model.
#pragma once

#include "Json.hh"

#include <string>
#include <vector>

namespace acc {

struct BeamParticle {      // one line of a BLTrackFile
  double x, y, z, px, py, pz, t;
  int pdg;
  long eventId;
  int repeat;            // earlier lines with the same EventID (0 when EventIDs are unique): part of the event's seed
  double sx, sy, sz;
  bool hasSpin;
};

struct Package {
  std::string dir;
  Json root;

  static Package load(const std::string& dir);
  const Json& operator[](const std::string& k) const { return root[k]; }
  std::string path(const std::string& rel) const { return dir + "/" + rel; }
};

// Reads the BLTrackFile named by the package's beam (positions mm, or cm/m after a unit line;
// momenta scaled by beam.scale); keeps EventIDs in [first, last] when given. With beam.rotation/
// position the file's frame is placed: positions R x + T, momenta and spins R p.
std::vector<BeamParticle> loadBeamFile(const Json& beam);

}  // namespace acc
