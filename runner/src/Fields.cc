#include "Fields.hh"
#include "Trigger.hh"

#include "G4SystemOfUnits.hh"

#include <algorithm>
#include <cctype>
#include <cerrno>
#include <cmath>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <map>
#include <sstream>
#include <stdexcept>

namespace acc {

namespace {

[[noreturn]] void fail(const std::string& file, long line, const std::string& what) {
  throw std::runtime_error(file + (line > 0 ? ":" + std::to_string(line) : std::string()) + ": " + what);
}

double lengthUnit(const std::string& u, const std::string& file, long line) {
  if (u == "mm") return mm;
  if (u == "cm") return cm;
  if (u == "m") return m;
  if (u == "um") return um;
  fail(file, line, "unknown length unit '" + u + "'");
}

// "[-50mm -100mm -500mm]" or "[0.0 mm -550.0mm]" -> values in mm
std::vector<double> bracketValues(const std::string& text, std::size_t from, std::size_t& end, const std::string& file) {
  const std::size_t a = text.find('[', from), b = text.find(']', a);
  if (a == std::string::npos || b == std::string::npos) fail(file, 1, "expected [...] in the grid line");
  end = b + 1;
  std::string s = text.substr(a + 1, b - a - 1);
  std::vector<double> out;
  std::size_t i = 0;
  while (i < s.size()) {
    while (i < s.size() && std::isspace(static_cast<unsigned char>(s[i]))) ++i;
    if (i >= s.size()) break;
    const char* start = s.c_str() + i;
    char* e = nullptr;
    const double v = std::strtod(start, &e);
    if (e == start) fail(file, 1, "bad number in '" + s + "'");
    i += static_cast<std::size_t>(e - start);
    while (i < s.size() && std::isspace(static_cast<unsigned char>(s[i]))) ++i;
    std::string unit;
    while (i < s.size() && std::isalpha(static_cast<unsigned char>(s[i]))) unit += s[i++];
    out.push_back(v * (unit.empty() ? mm : lengthUnit(unit, file, 1)) / mm);
  }
  return out;
}

double fieldUnit(const std::string& u, bool electric, const std::string& file) {
  static const std::map<std::string, double> B = {{"T", tesla}, {"tesla", tesla}, {"mT", 1e-3 * tesla}, {"gauss", gauss}, {"G", gauss}};
  static const std::map<std::string, double> E = {{"V/m", volt / m}, {"kV/m", kilovolt / m}, {"MV/m", megavolt / m},
                                                  {"V/mm", volt / mm}, {"kV/mm", kilovolt / mm}, {"kV/cm", kilovolt / cm}, {"V/cm", volt / cm}};
  const auto& table = electric ? E : B;
  auto it = table.find(u);
  if (it == table.end()) fail(file, 2, "unknown " + std::string(electric ? "electric" : "magnetic") + " field unit '" + u + "'");
  return it->second;
}

// reads one file into a Grid; header placement returned through rot/trans
Grid readGrid(const std::string& file, bool& electric, bool& radial, G4RotationMatrix& rot, G4ThreeVector& trans, bool& hasPlacement) {
  std::ifstream in(file);
  if (!in) fail(file, 0, "cannot open");
  std::string l1, l2;
  std::getline(in, l1);
  std::getline(in, l2);
  if (l1.find("Grid Output Min:") == std::string::npos) fail(file, 1, "not a grid field map (no 'Grid Output Min:')");
  std::size_t e = 0;
  const auto lo = bracketValues(l1, l1.find("Min:"), e, file);
  const auto hi = bracketValues(l1, l1.find("Max:"), e, file);
  std::size_t sp = l1.find("Grid Size:");
  if (sp == std::string::npos) sp = l1.find("Step:");
  if (sp == std::string::npos) fail(file, 1, "no 'Grid Size:' or 'Step:'");
  const auto st = bracketValues(l1, sp, e, file);
  // line 2: kind, options
  electric = l2.find("E_Vector") != std::string::npos;
  if (!electric && l2.find("B_Vector") == std::string::npos) fail(file, 2, "neither B_Vector nor E_Vector");
  std::string clean;
  for (char c : l2) clean += (c == '#' ? ' ' : c);
  std::istringstream w(clean);
  std::vector<std::string> words;
  for (std::string x; w >> x;) words.push_back(x);
  double dataLength = 0, fieldU = electric ? volt / m : tesla;
  radial = false;
  hasPlacement = false;
  rot = G4RotationMatrix();
  trans = G4ThreeVector();
  for (std::size_t i = 0; i < words.size(); ++i) {
    const std::string& k = words[i];
    auto next = [&](const char* what) -> std::string { if (i + 1 >= words.size()) fail(file, 2, std::string("missing value after ") + what); return words[++i]; };
    if (k == "Length:") dataLength = lengthUnit(next("Length:"), file, 2);
    else if (k == "Field:") fieldU = fieldUnit(next("Field:"), electric, file);
    else if (k == "Radial:") { const std::string v = next("Radial:"); if (v == "True" || v == "true") radial = true; else if (v != "False" && v != "false") fail(file, 2, "Radial: True or False"); }
    else if (k == "Rotation:" || k == "Translation:") {
      const bool isRot = k == "Rotation:";
      double v[3] = {0, 0, 0};
      for (int a = 0; a < 3; ++a) {
        const std::string axis = next(k.c_str());
        if (axis.size() != 1 || axis[0] != "xyz"[a]) fail(file, 2, k + " expects x <a> y <b> z <c>");
        v[a] = std::stod(next(k.c_str()));
      }
      double unit = isRot ? deg : mm;
      if (i + 1 < words.size()) {
        const std::string u = words[i + 1];
        if (isRot && (u == "deg" || u == "rad")) { unit = u == "deg" ? deg : rad; ++i; }
        else if (!isRot && (u == "mm" || u == "cm" || u == "m")) { unit = lengthUnit(u, file, 2); ++i; }
      }
      hasPlacement = true;
      if (isRot) { rot = G4RotationMatrix(); rot.rotateX(v[0] * unit); rot.rotateY(v[1] * unit); rot.rotateZ(v[2] * unit); }   // R = Rz Ry Rx
      else trans = G4ThreeVector(v[0], v[1], v[2]) * unit;
    }
  }
  const std::size_t dim = radial ? 2 : 3;
  if (lo.size() != dim || hi.size() != dim || st.size() != dim)
    fail(file, 1, "the grid line needs " + std::to_string(dim) + " values per bracket" + (radial ? " (radial map)" : " (3D map; a 2D map needs 'Radial: True')"));
  Grid g;
  g.radial = radial;
  const int axes[3] = {0, radial ? -1 : 1, radial ? 1 : 2};   // file column -> grid axis (radial: r, z)
  for (int a = 0; a < 3; ++a) {
    if (axes[a] < 0) { g.n[a] = 1; g.lo[a] = 0; g.step[a] = 1; continue; }
    const std::size_t c = static_cast<std::size_t>(axes[a]);
    if (st[c] <= 0) fail(file, 1, "grid size must be > 0");
    const double cnt = (hi[c] - lo[c]) / st[c];
    if (std::abs(cnt - std::round(cnt)) > 1e-6 * std::max(1.0, cnt)) fail(file, 1, "(max - min) is not a multiple of the grid size");
    g.n[a] = static_cast<int>(std::llround(cnt)) + 1;
    g.lo[a] = lo[c];
    g.step[a] = st[c];
  }
  const long nodes = static_cast<long>(g.n[0]) * g.n[1] * g.n[2];
  const std::size_t ncomp = radial ? 2 : 3;
  g.v.assign(static_cast<std::size_t>(nodes) * ncomp, 0.f);
  // data lines: x (y) z F...; z runs fastest
  std::string line;
  long lineNo = 2, k = 0;
  double posUnit = dataLength;
  std::vector<double> vals;
  while (std::getline(in, line)) {
    ++lineNo;
    vals.clear();
    const char* p = line.c_str();
    while (true) {
      while (*p == ' ' || *p == '\t' || *p == ',' || *p == '\r') ++p;
      if (!*p) break;
      char* end = nullptr;
      const double v = std::strtod(p, &end);
      if (end == p) fail(file, lineNo, "cannot read a number");
      vals.push_back(v);
      p = end;
    }
    if (vals.empty()) continue;
    if (vals.size() != dim * 2) fail(file, lineNo, "expected " + std::to_string(dim * 2) + " numbers");
    if (k >= nodes) fail(file, lineNo, "more data lines than grid nodes");
    const long iz = k % g.n[2], iy = (k / g.n[2]) % g.n[1], ix = k / (static_cast<long>(g.n[2]) * g.n[1]);
    const double expect[3] = {g.lo[0] + ix * g.step[0], g.lo[1] + iy * g.step[1], g.lo[2] + iz * g.step[2]};
    const double got[3] = {vals[0], radial ? 0. : vals[1], vals[radial ? 1 : 2]};
    // no "Length:": the unit that puts the first line with a non-zero position on its node
    // (a node at the origin fits every unit, so it decides nothing)
    const bool zero = got[0] == 0 && got[1] == 0 && got[2] == 0;
    if (posUnit == 0 && !zero) {
      for (double u : {mm, cm, m}) {
        bool ok = true;
        for (int a = 0; a < 3; ++a) if (std::abs(got[a] * u / mm - expect[a]) > 1e-6 * std::max(1.0, std::abs(expect[a]))) ok = false;
        if (ok) { posUnit = u; break; }
      }
      if (posUnit == 0) fail(file, lineNo, "data positions match the grid in none of mm, cm, m; give '# Length:'");
    }
    for (int a = 0; a < 3 && posUnit != 0; ++a) {
      const double x = got[a] * posUnit / mm;
      if (std::abs(x - expect[a]) > 1e-6 * std::max(1.0, std::abs(expect[a])) + 1e-9)
        fail(file, lineNo, "position is not the grid node of this line (expected " + std::to_string(expect[a]) + " mm); wrong '# Length:' or order?");
    }
    if (posUnit == 0 && !(expect[0] == 0 && expect[1] == 0 && expect[2] == 0)) fail(file, lineNo, "position is not the grid node of this line");
    for (std::size_t c = 0; c < ncomp; ++c) g.v[static_cast<std::size_t>(k) * ncomp + c] = static_cast<float>(vals[dim + c] * fieldU);
    ++k;
  }
  if (k != nodes) fail(file, lineNo, std::to_string(k) + " data lines for " + std::to_string(nodes) + " grid nodes");
  return g;
}

// A control point of one axis, as a combination of REAL nodes (index, weight, mirrored).
struct ControlPoint {
  int n = 0;
  int idx[3];
  double w[3];
  bool mirrored[3];
  void add(int i, double wt, bool m = false) { idx[n] = i; w[n] = wt; mirrored[n] = m; ++n; }
};

// The control points of one axis around u (the position in grid steps) and the position t in the
// cell. Linear interpolation, or an axis with only two nodes: the two nodes of the cell. Splines:
// nodes i-1 .. i+2 of cell i. Nodes beyond the grid are ghost nodes: by quadratic extrapolation
// from the three nearest nodes (so the uniform spline stays exact for quadratic fields up to the
// border), or, on the axis of a radial map that starts at r = 0, by symmetry: the node at -r has
// (Fr, Fz) = (-Fr(r), Fz(r)) ("mirrored").
struct AxisControl {
  int m = 0;               // control points: 1 (a single node), 2 (linear) or 4 (spline)
  double t = 0;
  ControlPoint p[4];
};

AxisControl axisControl(int nodes, double u, bool spline, bool mirrorAtZero) {
  AxisControl a;
  if (nodes == 1) { a.m = 1; a.p[0].add(0, 1.0); return a; }
  u = std::clamp(u, 0.0, static_cast<double>(nodes - 1));
  int i = static_cast<int>(std::floor(u));
  if (i >= nodes - 1) i = nodes - 2;
  a.t = u - i;
  if (!spline || nodes < 3) { a.m = 2; a.p[0].add(i, 1.0); a.p[1].add(i + 1, 1.0); return a; }
  a.m = 4;
  for (int k = 0; k < 4; ++k) {
    const int j = i - 1 + k;
    ControlPoint& c = a.p[k];
    if (j >= 0 && j < nodes) c.add(j, 1.0);
    else if (j < 0 && mirrorAtZero) c.add(1, 1.0, true);
    else if (j < 0) { c.add(0, 3.0); c.add(1, -3.0); c.add(2, 1.0); }
    else { c.add(nodes - 1, 3.0); c.add(nodes - 2, -3.0); c.add(nodes - 3, 1.0); }
  }
  return a;
}

// The weights of the control points: linear, or the uniform Catmull-Rom spline (the cubic through
// p1 and p2 with the slopes (p2 - p0)/2 and (p3 - p1)/2), which is exact for quadratic fields.
void uniformWeights(const AxisControl& a, double c[4]) {
  const double t = a.t, t2 = t * t, t3 = t2 * t;
  if (a.m == 1) {
    c[0] = 1;
  } else if (a.m == 2) {
    c[0] = 1 - t; c[1] = t;
  } else {
    c[0] = 0.5 * (-t + 2 * t2 - t3);
    c[1] = 0.5 * (2 - 5 * t2 + 3 * t3);
    c[2] = 0.5 * (t + 4 * t2 - 3 * t3);
    c[3] = 0.5 * (-t2 + t3);
  }
}

// The centripetal Catmull-Rom spline through the field vectors p0 .. p3 (nc components) at t in
// the cell between p1 and p2: the knots are spaced by sqrt(|p(k+1) - p(k)|), and the curve is
// evaluated with the Barry-Goldman pyramid. It overshoots less than the uniform spline where a map
// changes abruptly, but is exact only for linear fields, and the knots couple the components. A zero
// knot interval (two equal neighbouring vectors, e.g. in a field-free region) gives 0/0; there the
// cell is interpolated linearly between p1 and p2 instead.
void centripetal(const double* p0, const double* p1, const double* p2, const double* p3, double t, int nc, double* out) {
  auto interval = [nc](const double* a, const double* b) {
    double s = 0;
    for (int c = 0; c < nc; ++c) s += (b[c] - a[c]) * (b[c] - a[c]);
    return std::pow(s, 0.25);
  };
  const double t0 = 0, t1 = t0 + interval(p0, p1), t2 = t1 + interval(p1, p2), t3 = t2 + interval(p2, p3);
  if (t1 == t0 || t2 == t1 || t3 == t2) {
    for (int c = 0; c < nc; ++c) out[c] = (1 - t) * p1[c] + t * p2[c];
    return;
  }
  const double s = t1 + (t2 - t1) * t;
  for (int c = 0; c < nc; ++c) {
    const double a1 = ((t1 - s) * p0[c] + (s - t0) * p1[c]) / (t1 - t0);
    const double a2 = ((t2 - s) * p1[c] + (s - t1) * p2[c]) / (t2 - t1);
    const double a3 = ((t3 - s) * p2[c] + (s - t2) * p3[c]) / (t3 - t2);
    const double b1 = ((t2 - s) * a1 + (s - t0) * a2) / (t2 - t0);
    const double b2 = ((t3 - s) * a2 + (s - t1) * a3) / (t3 - t1);
    out[c] = ((t2 - s) * b1 + (s - t1) * b2) / (t2 - t1);
  }
}

// one axis of the centripetal interpolation: v[k] are the values at the control points
void alongAxis(const AxisControl& a, const double* const v[4], int nc, double* out) {
  if (a.m == 1) for (int c = 0; c < nc; ++c) out[c] = v[0][c];
  else if (a.m == 2) for (int c = 0; c < nc; ++c) out[c] = (1 - a.t) * v[0][c] + a.t * v[1][c];
  else centripetal(v[0], v[1], v[2], v[3], a.t, nc, out);
}

}  // namespace

bool Grid::inside(const G4ThreeVector& p) const {
  const double c[3] = {radial ? std::hypot(p.x(), p.y()) / mm : p.x() / mm, radial ? 0. : p.y() / mm, p.z() / mm};
  for (int a = 0; a < 3; ++a) {
    if (n[a] == 1) continue;
    const double u = (c[a] - lo[a]) / step[a];
    if (u < -1e-9 || u > n[a] - 1 + 1e-9) return false;
  }
  return true;
}

// spline and linear: tensor products of the uniform weights of the three axes. centripetal: one
// axis after the other, x (or r) first, then y, then z, each with the centripetal spline of the
// vectors interpolated so far.
G4ThreeVector Grid::value(const G4ThreeVector& p, Interp interp) const {
  const double r = std::hypot(p.x(), p.y());
  const double c[3] = {radial ? r / mm : p.x() / mm, radial ? 0. : p.y() / mm, p.z() / mm};
  const int nc = radial ? 2 : 3;
  AxisControl A[3];
  for (int a = 0; a < 3; ++a)
    A[a] = axisControl(n[a], n[a] == 1 ? 0. : (c[a] - lo[a]) / step[a], interp != Interp::Linear, radial && a == 0 && std::abs(lo[0]) < 1e-12);
  auto at = [&](int ix, int iy, int iz, int comp) {
    return static_cast<double>(v[(static_cast<std::size_t>(ix) * n[1] * n[2] + static_cast<std::size_t>(iy) * n[2] + static_cast<std::size_t>(iz)) * nc + comp]);
  };
  double P[4][4][4][3] = {};                                   // the field at the control points
  for (int a = 0; a < A[0].m; ++a)
    for (int b = 0; b < A[1].m; ++b)
      for (int k = 0; k < A[2].m; ++k) {
        const ControlPoint &X = A[0].p[a], &Y = A[1].p[b], &Z = A[2].p[k];
        for (int i = 0; i < X.n; ++i)
          for (int j = 0; j < Y.n; ++j)
            for (int l = 0; l < Z.n; ++l) {
              const double w = X.w[i] * Y.w[j] * Z.w[l];
              for (int comp = 0; comp < nc; ++comp) {
                double val = at(X.idx[i], Y.idx[j], Z.idx[l], comp);
                if (X.mirrored[i] && comp == 0) val = -val;      // Fr is odd in r
                P[a][b][k][comp] += w * val;
              }
            }
      }
  double out[3] = {0, 0, 0};
  if (interp == Interp::Centripetal) {
    double Q[4][4][3] = {}, S[4][3] = {};
    for (int b = 0; b < A[1].m; ++b)
      for (int k = 0; k < A[2].m; ++k) {
        const double* const vx[4] = {P[0][b][k], P[1][b][k], P[2][b][k], P[3][b][k]};
        alongAxis(A[0], vx, nc, Q[b][k]);
      }
    for (int k = 0; k < A[2].m; ++k) {
      const double* const vy[4] = {Q[0][k], Q[1][k], Q[2][k], Q[3][k]};
      alongAxis(A[1], vy, nc, S[k]);
    }
    const double* const vz[4] = {S[0], S[1], S[2], S[3]};
    alongAxis(A[2], vz, nc, out);
  } else {
    double W[3][4];
    for (int a = 0; a < 3; ++a) uniformWeights(A[a], W[a]);
    for (int a = 0; a < A[0].m; ++a)
      for (int b = 0; b < A[1].m; ++b)
        for (int k = 0; k < A[2].m; ++k) {
          const double w = W[0][a] * W[1][b] * W[2][k];
          for (int comp = 0; comp < nc; ++comp) out[comp] += w * P[a][b][k][comp];
        }
  }
  if (!radial) return G4ThreeVector(out[0], out[1], out[2]);
  const double fr = out[0], fz = out[1];
  return r > 0 ? G4ThreeVector(fr * p.x() / r, fr * p.y() / r, fz) : G4ThreeVector(0, 0, fz);
}

std::shared_ptr<const FieldMap> FieldMap::load(const std::string& path) {
  namespace fs = std::filesystem;
  auto fm = std::make_shared<FieldMap>();
  fm->path = path;
  std::vector<std::string> files;
  if (fs::is_directory(path)) {
    for (const auto& e : fs::directory_iterator(path)) {
      const std::string name = e.path().filename().string();
      if (e.is_regular_file() && !name.empty() && name[0] != '.') files.push_back(e.path().string());
    }
    std::sort(files.begin(), files.end());
    if (files.empty()) fail(path, 0, "empty field-map folder");
  } else {
    files.push_back(path);
  }
  bool first = true, el0 = false, rad0 = false, hasP0 = false;
  G4RotationMatrix rot0;
  G4ThreeVector tr0;
  for (const auto& f : files) {
    bool el, rad, hasP;
    G4RotationMatrix r;
    G4ThreeVector t;
    Grid g = readGrid(f, el, rad, r, t, hasP);
    if (first) { el0 = el; rad0 = rad; rot0 = r; tr0 = t; hasP0 = hasP; first = false; }
    else if (el != el0 || rad != rad0 || hasP != hasP0 || !(r == rot0) || (t - tr0).mag() > 1e-9)
      fail(f, 2, "the slices of a folder map must agree in kind (B/E), radial and Rotation/Translation");
    fm->slices.push_back(std::move(g));
  }
  std::sort(fm->slices.begin(), fm->slices.end(), [](const Grid& a, const Grid& b) { return a.lo[2] < b.lo[2]; });
  fm->electric = el0;
  fm->radial = rad0;
  fm->rot = rot0;
  fm->trans = tr0;
  fm->zlo = fm->slices.front().lo[2];
  const Grid& last = fm->slices.back();
  fm->zhi = last.lo[2] + (last.n[2] - 1) * last.step[2];
  return fm;
}

void FieldMap::bounds(double lo[3], double hi[3]) const {
  const Grid& g = slices.front();
  if (radial) {
    const double rmax = g.lo[0] + (g.n[0] - 1) * g.step[0];
    lo[0] = lo[1] = -rmax; hi[0] = hi[1] = rmax;
  } else {
    for (int a = 0; a < 2; ++a) { lo[a] = g.lo[a]; hi[a] = g.lo[a] + (g.n[a] - 1) * g.step[a]; }
  }
  lo[2] = zlo; hi[2] = zhi;
}

G4ThreeVector FieldMap::value(const G4ThreeVector& x, Interp interp) const {
  const G4ThreeVector local = rot.inverse() * (x - trans);
  const double zmm = local.z() / mm;
  if (zmm < zlo - 1e-9 || zmm > zhi + 1e-9) return G4ThreeVector();
  const Grid* g = &slices.front();
  for (const auto& s : slices) if (zmm >= s.lo[2] - 1e-9) g = &s;   // the last slice starting at or below z
  if (!g->inside(local)) return G4ThreeVector();
  return rot * g->value(local, interp);
}

std::shared_ptr<const TimeProfile> TimeProfile::load(const std::string& path) {
  std::ifstream in(path);
  if (!in) fail(path, 0, "cannot open");
  auto p = std::make_shared<TimeProfile>();
  std::string line;
  long lineNo = 0;
  bool head = true;
  while (std::getline(in, line)) {
    ++lineNo;
    std::istringstream s(line);
    std::vector<double> v;
    for (double x; s >> x;) v.push_back(x);
    if (v.empty() || (!line.empty() && line[0] == '#')) continue;
    if (head) {
      if (v.size() != 3) fail(path, lineNo, "the first line must be 't_min t_max t_step' (ns)");
      p->tmin = v[0] * ns; p->tmax = v[1] * ns; head = false; continue;
    }
    if (v.size() != 2) fail(path, lineNo, "expected 't I'");
    if (!p->t.empty() && v[0] * ns <= p->t.back()) fail(path, lineNo, "times must increase");
    p->t.push_back(v[0] * ns);
    p->v.push_back(v[1]);
  }
  if (p->t.size() < 2) fail(path, 0, "a time profile needs at least two points");
  return p;
}

double TimeProfile::at(double time) const {
  if (time < tmin || time > tmax || time < t.front() || time > t.back()) return 0.;   // no field outside the profile
  const auto it = std::upper_bound(t.begin(), t.end(), time);
  if (it == t.end()) return v.back();
  const std::size_t i = static_cast<std::size_t>(it - t.begin()) - 1;
  const double f = (time - t[i]) / (t[i + 1] - t[i]);
  return v[i] + f * (v[i + 1] - v[i]);
}

TotalField::TotalField(const std::vector<FieldTerm>* terms) : fTerms(terms) {
  for (const auto& t : *terms) if ((t.map && t.map->electric) || t.uniformE.mag2() > 0) fElectric = true;
}

void TotalField::GetFieldValue(const G4double point[4], G4double* field) const {
  const G4ThreeVector x(point[0], point[1], point[2]);
  G4ThreeVector B, E;
  for (const auto& t : *fTerms) {
    double s = t.scale;
    double time = point[3];
    if (t.trigger >= 0 && !triggers::fieldTime(t.trigger, time)) continue;   // off, or time since the trigger
    if (t.profile) { s *= t.profile->at(time - t.t0); if (s == 0) continue; }
    else if (t.trigger >= 0 && time < t.t0) continue;                       // a triggered constant field: on from t0
    const G4ThreeVector local = t.rot.inverse() * (x - t.pos);
    if (t.map) {
      const G4ThreeVector v = t.rot * t.map->value(local, t.interp) * s;
      if (t.map->electric) E += v; else B += v;
    } else {
      if (t.hasRegion && (std::abs(local.x()) > t.half.x() || std::abs(local.y()) > t.half.y() || std::abs(local.z()) > t.half.z())) continue;
      B += t.uniformB * s;
      E += t.uniformE * s;
    }
  }
  field[0] = B.x(); field[1] = B.y(); field[2] = B.z();
  field[3] = E.x(); field[4] = E.y(); field[5] = E.z();
}

std::vector<FieldTerm> loadFields(const Json& fields, std::string& report) {
  std::vector<FieldTerm> out;
  std::map<std::string, std::shared_ptr<const FieldMap>> maps;          // a file used twice is read once
  std::map<std::string, std::shared_ptr<const TimeProfile>> profiles;
  std::ostringstream rep;
  for (const auto& f : fields.arr) {
    FieldTerm t;
    t.name = f["name"].s();
    const auto R = f["rotation"].vec(), P = f["position"].vec();
    CLHEP::HepRep3x3 r3(R[0], R[1], R[2], R[3], R[4], R[5], R[6], R[7], R[8]);
    t.rot = G4RotationMatrix(r3);
    t.rot.rectify();
    t.pos = G4ThreeVector(P[0], P[1], P[2]) * mm;
    t.scale = f["scale"].d(1.0);
    const std::string interp = f["interpolation"].s("spline");
    if (interp == "spline") t.interp = Interp::Spline;
    else if (interp == "centripetal") t.interp = Interp::Centripetal;
    else if (interp == "linear") t.interp = Interp::Linear;
    else throw std::runtime_error("field " + t.name + ": unknown interpolation '" + interp + "' (spline, centripetal or linear)");
    t.t0 = f["t0"].d(0.0) * ns;
    t.trigger = f.has("trigger") ? static_cast<int>(f["trigger"].i()) : -1;
    if (f.has("time")) {
      const std::string tp = f["time"].s();
      if (!profiles.count(tp)) profiles[tp] = TimeProfile::load(tp);
      t.profile = profiles[tp];
    }
    if (f["kind"].s() == "map") {
      const std::string path = f["path"].s();
      if (!maps.count(path)) {
        maps[path] = FieldMap::load(path);
        long nodes = 0;
        for (const auto& g : maps[path]->slices) nodes += static_cast<long>(g.n[0]) * g.n[1] * g.n[2];
        rep << "accrun: field map " << t.name << ": " << (maps[path]->electric ? "E" : "B") << (maps[path]->radial ? ", radial" : ", 3D")
            << ", " << maps[path]->slices.size() << " file(s), " << nodes << " nodes\n";
      }
      t.map = maps[path];
    } else {
      const auto b = f["B"].vec(), e = f["E"].vec();
      t.uniformB = G4ThreeVector(b[0], b[1], b[2]) * tesla;
      t.uniformE = G4ThreeVector(e[0], e[1], e[2]) * kilovolt / mm;
      if (f.has("half")) { const auto h = f["half"].vec(); t.hasRegion = true; t.half = G4ThreeVector(h[0], h[1], h[2]) * mm; }
    }
    out.push_back(std::move(t));
  }
  report = rep.str();
  return out;
}

}  // namespace acc
