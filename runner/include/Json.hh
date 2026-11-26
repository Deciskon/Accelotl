// Minimal JSON reader for the Accelotl geometry package (no external dependency).
// Numbers are parsed with strtod, so they round-trip the exact doubles written by Python's repr.
#pragma once

#include <cstdlib>
#include <stdexcept>
#include <string>
#include <utility>
#include <vector>

namespace acc {

struct Json {
  enum Type { Null, Bool, Number, String, Array, Object };
  Type type = Null;
  bool b = false;
  double num = 0;
  std::string str;
  std::vector<Json> arr;
  std::vector<std::pair<std::string, Json>> obj;

  bool isNull() const { return type == Null; }
  bool has(const std::string& k) const {
    for (const auto& p : obj) if (p.first == k) return p.second.type != Null;
    return false;
  }
  const Json& operator[](const std::string& k) const {
    static const Json null;
    for (const auto& p : obj) if (p.first == k) return p.second;
    return null;
  }
  const Json& operator[](std::size_t i) const { return arr.at(i); }
  std::size_t size() const { return type == Array ? arr.size() : obj.size(); }
  double d() const {
    if (type != Number) throw std::runtime_error("JSON: expected a number");
    return num;
  }
  double d(double def) const { return type == Number ? num : def; }
  long i() const { return static_cast<long>(d()); }
  const std::string& s() const {
    if (type != String) throw std::runtime_error("JSON: expected a string");
    return str;
  }
  std::string s(const std::string& def) const { return type == String ? str : def; }
  bool truthy(bool def) const { return type == Bool ? b : type == Number ? num != 0 : def; }
  std::vector<double> vec() const {
    std::vector<double> v;
    for (const auto& x : arr) v.push_back(x.d());
    return v;
  }

  static Json parse(const std::string& text) {
    std::size_t pos = 0;
    Json j = value(text, pos);
    ws(text, pos);
    if (pos != text.size()) fail(text, pos, "trailing characters");
    return j;
  }

 private:
  [[noreturn]] static void fail(const std::string& t, std::size_t pos, const char* what) {
    throw std::runtime_error(std::string("JSON: ") + what + " at offset " + std::to_string(pos) + " near '" +
                             t.substr(pos, 30) + "'");
  }
  static void ws(const std::string& t, std::size_t& p) {
    while (p < t.size() && (t[p] == ' ' || t[p] == '\n' || t[p] == '\r' || t[p] == '\t')) ++p;
  }
  static Json value(const std::string& t, std::size_t& p) {
    ws(t, p);
    if (p >= t.size()) fail(t, p, "unexpected end");
    Json j;
    char c = t[p];
    if (c == '{') {
      j.type = Object; ++p; ws(t, p);
      if (p < t.size() && t[p] == '}') { ++p; return j; }
      while (true) {
        ws(t, p);
        if (p >= t.size() || t[p] != '"') fail(t, p, "expected a key");
        std::string k = string(t, p);
        ws(t, p);
        if (p >= t.size() || t[p] != ':') fail(t, p, "expected ':'");
        ++p;
        j.obj.emplace_back(std::move(k), value(t, p));
        ws(t, p);
        if (p < t.size() && t[p] == ',') { ++p; continue; }
        if (p < t.size() && t[p] == '}') { ++p; return j; }
        fail(t, p, "expected ',' or '}'");
      }
    }
    if (c == '[') {
      j.type = Array; ++p; ws(t, p);
      if (p < t.size() && t[p] == ']') { ++p; return j; }
      while (true) {
        j.arr.push_back(value(t, p));
        ws(t, p);
        if (p < t.size() && t[p] == ',') { ++p; continue; }
        if (p < t.size() && t[p] == ']') { ++p; return j; }
        fail(t, p, "expected ',' or ']'");
      }
    }
    if (c == '"') { j.type = String; j.str = string(t, p); return j; }
    if (t.compare(p, 4, "true") == 0) { j.type = Bool; j.b = true; p += 4; return j; }
    if (t.compare(p, 5, "false") == 0) { j.type = Bool; j.b = false; p += 5; return j; }
    if (t.compare(p, 4, "null") == 0) { p += 4; return j; }
    const char* start = t.c_str() + p;
    char* end = nullptr;
    j.num = std::strtod(start, &end);
    if (end == start) fail(t, p, "unexpected character");
    j.type = Number;
    p += static_cast<std::size_t>(end - start);
    return j;
  }
  static void utf8(std::string& out, unsigned cp) {
    if (cp < 0x80) out += static_cast<char>(cp);
    else if (cp < 0x800) { out += static_cast<char>(0xC0 | (cp >> 6)); out += static_cast<char>(0x80 | (cp & 0x3F)); }
    else if (cp < 0x10000) { out += static_cast<char>(0xE0 | (cp >> 12)); out += static_cast<char>(0x80 | ((cp >> 6) & 0x3F)); out += static_cast<char>(0x80 | (cp & 0x3F)); }
    else { out += static_cast<char>(0xF0 | (cp >> 18)); out += static_cast<char>(0x80 | ((cp >> 12) & 0x3F)); out += static_cast<char>(0x80 | ((cp >> 6) & 0x3F)); out += static_cast<char>(0x80 | (cp & 0x3F)); }
  }
  static std::string string(const std::string& t, std::size_t& p) {
    std::string out;
    ++p;  // opening quote
    while (p < t.size()) {
      char c = t[p++];
      if (c == '"') return out;
      if (c != '\\') { out += c; continue; }
      if (p >= t.size()) break;
      char e = t[p++];
      switch (e) {
        case '"': out += '"'; break;
        case '\\': out += '\\'; break;
        case '/': out += '/'; break;
        case 'b': out += '\b'; break;
        case 'f': out += '\f'; break;
        case 'n': out += '\n'; break;
        case 'r': out += '\r'; break;
        case 't': out += '\t'; break;
        case 'u': {
          if (p + 4 > t.size()) fail(t, p, "bad \\u escape");
          unsigned cp = static_cast<unsigned>(std::stoul(t.substr(p, 4), nullptr, 16));
          p += 4;
          if (cp >= 0xD800 && cp <= 0xDBFF && p + 6 <= t.size() && t[p] == '\\' && t[p + 1] == 'u') {
            unsigned lo = static_cast<unsigned>(std::stoul(t.substr(p + 2, 4), nullptr, 16));
            cp = 0x10000 + ((cp - 0xD800) << 10) + (lo - 0xDC00);
            p += 6;
          }
          utf8(out, cp);
          break;
        }
        default: fail(t, p, "bad escape");
      }
    }
    fail(t, p, "unterminated string");
  }
};

}  // namespace acc
