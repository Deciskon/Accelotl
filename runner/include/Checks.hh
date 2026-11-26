#pragma once

#include "Detector.hh"

#include <string>

namespace acc {

// Samples `points` random points on the surface of every placed volume and looks for them strictly
// INSIDE another volume (or outside the world). Points on a shared surface are not overlaps (Geant4
// tolerance). Each overlapping pair is reported with its largest depth (distance to the other
// volume's surface) and where it occurs. Writes JSON; returns the number of pairs deeper than tol.
int checkOverlaps(const DetectorConstruction& det, int points, double tolMm, const std::string& jsonPath);

// Every placement as Geant4 built it: name, copy number, object rotation, translation, solid type,
// cubic volume (exact for the solids used), material and density. For verification against the model.
void dumpGeometry(const DetectorConstruction& det, const std::string& jsonPath);

// The world as GDML, written by Geant4's own G4GDMLParser.
void exportGDML(const DetectorConstruction& det, const std::string& path);
bool gdmlAvailable();

std::string jsonEscape(const std::string& s);

}  // namespace acc
