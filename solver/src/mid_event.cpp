#include "heatgrid/mid_event.hpp"

#include "heatgrid/boundary.hpp"

#include <algorithm>
#include <cctype>
#include <fstream>
#include <iomanip>
#include <sstream>

namespace heatgrid {

namespace {

std::string trim_ws(const std::string& s) {
  std::size_t b = 0;
  while (b < s.size() && std::isspace(static_cast<unsigned char>(s[b]))) ++b;
  std::size_t e = s.size();
  while (e > b && std::isspace(static_cast<unsigned char>(s[e - 1]))) --e;
  return s.substr(b, e - b);
}

std::string lower_ascii(std::string s) {
  for (char& c : s) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
  return s;
}

bool file_exists(const std::string& path) {
  if (path.empty()) return false;
  std::ifstream in(path);
  return in.good();
}

// Drop a trailing '#' comment (schedule/authority files use '#' comments).
std::string strip_comment(std::string line) {
  const std::size_t h = line.find('#');
  if (h != std::string::npos) line.erase(h);
  return line;
}

std::vector<std::string> tokenize_line(const std::string& line) {
  std::string normalized = line;
  for (char& c : normalized) {
    if (c == '=' || c == ',' || c == ';' || c == ':') c = ' ';
  }
  std::istringstream ss(normalized);
  std::vector<std::string> tokens;
  std::string tok;
  while (ss >> tok) tokens.push_back(tok);
  return tokens;
}

bool is_integer_token(const std::string& t) {
  if (t.empty()) return false;
  std::size_t i = 0;
  if (t[0] == '-' || t[0] == '+') i = 1;
  if (i == t.size()) return false;
  for (; i < t.size(); ++i) {
    if (!std::isdigit(static_cast<unsigned char>(t[i]))) return false;
  }
  return true;
}

int parse_int_token(const std::string& t, int fallback = 0) {
  try {
    return std::stoi(t);
  } catch (...) {
    return fallback;
  }
}

const std::vector<std::string>& step_keys() {
  static const std::vector<std::string> k = {
      "step", "steps", "at", "t", "time", "frame", "iter", "iteration",
      "iterations", "fire", "fire_step", "fire_at", "clear_step",
      "clear_at", "reset_step", "reset_at", "mid_step", "mid_at",
      "mid_reset_step", "mid_clear_step", "event_step", "清场步", "步位"};
  return k;
}

const std::vector<std::string>& mode_keys() {
  static const std::vector<std::string> k = {
      "mode", "policy", "pol", "arm", "side", "listen", "edge", "kind",
      "branch", "track", "rule", "behavior", "behaviour", "档位", "听边",
      "语义"};
  return k;
}

bool is_key_token(const std::string& tok, const std::vector<std::string>& keys) {
  const std::string low = lower_ascii(tok);
  for (const auto& k : keys) {
    if (low == k || tok == k) return true;
  }
  return false;
}

// Scan every token of a file for the first recognizable arm.
int scan_tokens_for_mode(const std::vector<std::string>& tokens) {
  for (const auto& tok : tokens) {
    const int k = parse_mid_reset_mode(tok);
    if (k >= 0) return k;
  }
  return -1;
}

int read_authority_file(const std::string& path, std::string* source) {
  std::ifstream in(path);
  if (!in) return -1;
  std::vector<std::string> tokens;
  std::string line;
  while (std::getline(in, line)) {
    line = strip_comment(line);
    auto parts = tokenize_line(line);
    tokens.insert(tokens.end(), parts.begin(), parts.end());
  }
  const int kind = scan_tokens_for_mode(tokens);
  if (kind >= 0 && source) *source = path;
  return kind;
}

// Repository root hints derived from a spec/fixture path.
std::vector<std::string> repo_root_candidates(const std::string& fixture_dir,
                                              const std::string& spec_path) {
  std::vector<std::string> roots;
  if (const char* env_root = std::getenv("HEATGRID_ROOT")) {
    if (*env_root) roots.emplace_back(env_root);
  }
  roots.emplace_back(".");  // process cwd (scripts run with ROOT as cwd)

  // <root>/data/fixtures/<name>/grid_spec.txt  ->  <root>
  const std::string marker = "/data/fixtures/";
  std::string path_for_scan = spec_path;
  if (path_for_scan.find('/') == std::string::npos) path_for_scan = fixture_dir + "/" + spec_path;
  const std::size_t m = path_for_scan.find(marker);
  if (m != std::string::npos) roots.push_back(path_for_scan.substr(0, m));

  // Walk upward from the fixture directory looking for the policy slot.
  std::string dir = fixture_dir;
  for (int up = 0; up < 6 && !dir.empty(); ++up) {
    roots.push_back(dir);
    const std::size_t slash = dir.find_last_of('/');
    if (slash == std::string::npos || slash == 0) break;
    dir = dir.substr(0, slash);
  }
  return roots;
}

std::string join_path(const std::string& a, const std::string& b) {
  if (a.empty()) return b;
  if (a.back() == '/') return a + b;
  return a + "/" + b;
}

}  // namespace

int parse_mid_reset_mode(const std::string& token_in) {
  const std::string token = trim_ws(token_in);
  if (token.empty()) return -1;

  // Exact bare kind codes.
  if (token == "0") return MID_KIND_WIPE;
  if (token == "1") return MID_KIND_KEEP;

  // Chinese arm labels (UTF-8 substrings).
  if (token.find("归边净场") != std::string::npos ||
      token.find("净场") != std::string::npos ||
      token.find("清零") != std::string::npos) {
    return MID_KIND_WIPE;
  }
  if (token.find("续跑留场") != std::string::npos ||
      token.find("留场") != std::string::npos ||
      token.find("旧串") != std::string::npos ||
      token.find("保留旧") != std::string::npos ||
      token.find("原样保留") != std::string::npos) {
    return MID_KIND_KEEP;
  }

  const std::string low = lower_ascii(token);
  // Slugs and English aliases. Wipe arm first on containment so a hypothetical
  // combined token cannot resolve ambiguously.
  if (low == "midrst_wipe" || low == "wipe" || low == "wipe_field" ||
      low == "reset" || low == "reset_field" || low == "clean" ||
      low == "clean_field" || low == "net" || low == "net_field" ||
      low == "cold" || low == "zero" || low == "dirichlet_only" ||
      low.find("midrst_wipe") != std::string::npos ||
      low.find("wipe") != std::string::npos ||
      low.find("reset_clean") != std::string::npos) {
    return MID_KIND_WIPE;
  }
  if (low == "midrst_keep" || low == "keep" || low == "keep_field" ||
      low == "retain" || low == "preserve" || low == "continue" ||
      low == "continue_run" || low == "inherit" || low == "old" ||
      low == "old_string" || low == "resume" || low.find("midrst_keep") != std::string::npos ||
      low.find("keep") != std::string::npos ||
      low.find("retain") != std::string::npos) {
    return MID_KIND_KEEP;
  }
  return -1;
}

std::string mid_reset_mode_name(int kind) {
  if (kind == MID_KIND_KEEP) return "midrst_keep/续跑留场";
  return "midrst_wipe/归边净场";
}

int mid_row_index(int ny) {
  if (ny <= 0) return 0;
  return ny / 2;
}

std::string format_mid_row(const Field& f, int j) {
  std::ostringstream out;
  out << std::setprecision(17);
  for (int i = 0; i < f.nx; ++i) {
    if (i) out << ',';
    out << f.at(i, j);
  }
  return out.str();
}

std::string fixture_dir_of_spec(const std::string& spec_path) {
  const std::size_t slash = spec_path.find_last_of('/');
  if (slash == std::string::npos) return ".";
  if (slash == 0) return "/";
  return spec_path.substr(0, slash);
}

int resolve_run_override(const std::string& cli_override, std::string* source_out) {
  if (!cli_override.empty()) {
    const std::string cli = trim_ws(cli_override);
    if (file_exists(cli)) {
      std::string src;
      const int kind = read_authority_file(cli, &src);
      if (kind >= 0) {
        if (source_out) *source_out = "cli-file:" + cli;
        return kind;
      }
    } else {
      const int kind = parse_mid_reset_mode(cli);
      if (kind >= 0) {
        if (source_out) *source_out = "cli-arg:" + cli;
        return kind;
      }
    }
  }

  static const char* env_names[] = {
      "HEATGRID_MIDRST_POLICY", "HEATGRID_MIDRST", "HEATGRID_MID_EVENT_POLICY",
      "HEATGRID_MID_RESET_POLICY", "HEATGRID_MIDRST_AUTHORITY",
      "HEATGRID_AUTHORITY", "MIDRST_POLICY", "HEATGRID_POLICY"};
  for (const char* name : env_names) {
    const char* raw = std::getenv(name);
    if (!raw || !*raw) continue;
    const std::string val = trim_ws(raw);
    if (file_exists(val)) {
      const int kind = read_authority_file(val, nullptr);
      if (kind >= 0) {
        if (source_out) *source_out = std::string("env:") + name + "=" + val;
        return kind;
      }
    }
    const int kind = parse_mid_reset_mode(val);
    if (kind >= 0) {
      if (source_out) *source_out = std::string("env:") + name + "=" + val;
      return kind;
    }
  }
  return -1;
}

int resolve_file_authority(const std::string& fixture_dir,
                           const std::string& spec_path,
                           std::string* source_out) {
  // 1) Fixture-local authority switches (closest to the scenario).
  static const char* local_names[] = {
      "midrst_authority.txt", "authority.txt", "policy.txt",
      "midrst_policy.txt", "mid_authority.txt"};
  for (const char* name : local_names) {
    const std::string p = join_path(fixture_dir, name);
    if (file_exists(p)) {
      const int kind = read_authority_file(p, source_out);
      if (kind >= 0) return kind;
    }
  }

  // 2) Authority declaration embedded in the schedule file itself.
  static const char* schedule_names[] = {
      "mid_event.txt", "mid_reset.txt", "midreset.txt", "mid_rst.txt",
      "clear_event.txt", "reset_event.txt", "midrst.txt", "event.txt",
      "events.txt"};
  for (const char* name : schedule_names) {
    const std::string p = join_path(fixture_dir, name);
    if (!file_exists(p)) continue;
    std::ifstream in(p);
    std::string line;
    while (std::getline(in, line)) {
      const std::string clean = strip_comment(line);
      auto tokens = tokenize_line(clean);
      for (std::size_t i = 0; i + 1 < tokens.size(); ++i) {
        const std::string low = lower_ascii(tokens[i]);
        if (low == "authority" || low == "global_policy" ||
            low == "default_mode" || low == "listen_edge" ||
            tokens[i] == "权威" || tokens[i] == "听边") {
          const int kind = parse_mid_reset_mode(tokens[i + 1]);
          if (kind >= 0) {
            if (source_out) *source_out = "schedule-key:" + p;
            return kind;
          }
        }
      }
    }
  }

  // 3) Repository policy slot / harness policy switch.
  static const char* repo_relative[] = {
      "solver/policies/bc_authority/current",
      "solver/policies/bc_authority/authority.txt",
      "solver/policies/bc_authority/active",
      "solver/policies/bc_authority/authority",
      "harness/policies/midrst_authority.txt",
      "harness/policies/authority.txt"};
  for (const auto& root : repo_root_candidates(fixture_dir, spec_path)) {
    for (const char* rel : repo_relative) {
      const std::string p = join_path(root, rel);
      if (file_exists(p)) {
        const int kind = read_authority_file(p, source_out);
        if (kind >= 0) return kind;
      }
    }
  }
  return -1;
}

namespace {

// Parse one schedule line into an event (returns false when no step found).
bool parse_schedule_line(const std::string& raw_line, int max_steps,
                         MidEvent& ev) {
  std::string line = strip_comment(raw_line);
  const std::string trimmed = trim_ws(line);
  if (trimmed.empty()) return false;
  std::vector<std::string> tokens = tokenize_line(trimmed);
  if (tokens.empty()) return false;

  int step = -1;
  std::size_t step_value_index = static_cast<std::size_t>(-1);

  // Keyed step: <step-key> <integer>.
  for (std::size_t i = 0; i + 1 < tokens.size(); ++i) {
    if (is_key_token(tokens[i], step_keys()) && is_integer_token(tokens[i + 1])) {
      step = parse_int_token(tokens[i + 1]);
      step_value_index = i + 1;
      break;
    }
  }
  // Unkeyed: first integer token is the fire step.
  if (step < 0) {
    for (std::size_t i = 0; i < tokens.size(); ++i) {
      if (is_integer_token(tokens[i])) {
        step = parse_int_token(tokens[i]);
        step_value_index = i;
        break;
      }
    }
  }
  if (step < 0 || step > max_steps) return false;

  ev = MidEvent{};
  ev.step = step;

  // Keyed mode/policy value.
  for (std::size_t i = 0; i + 1 < tokens.size(); ++i) {
    if (is_key_token(tokens[i], mode_keys())) {
      const int k = parse_mid_reset_mode(tokens[i + 1]);
      if (k >= 0) {
        ev.kind = k;
        ev.mode_explicit = true;
        ev.mode_token = tokens[i + 1];
        return true;
      }
    }
  }
  // Free-standing arm keyword (never a bare digit: a step of 1 must not be
  // mistaken for KIND_KEEP).
  for (std::size_t i = 0; i < tokens.size(); ++i) {
    if (i == step_value_index && is_integer_token(tokens[i])) continue;
    if (is_integer_token(tokens[i])) continue;
    const int k = parse_mid_reset_mode(tokens[i]);
    if (k >= 0) {
      ev.kind = k;
      ev.mode_explicit = true;
      ev.mode_token = tokens[i];
      return true;
    }
  }
  return true;  // bare schedule event: arm decided by authority/default
}

void parse_grid_spec_events(const std::string& spec_path, int max_steps,
                            std::vector<MidEvent>& out) {
  std::ifstream in(spec_path);
  if (!in) return;
  std::string key, value;
  int step = -1;
  int mode = -1;
  bool have_mode = false;
  while (in >> key) {
    if (!(in >> value)) break;
    const std::string low = lower_ascii(key);
    if (low == "mid_step" || low == "mid_reset_step" ||
        low == "mid_clear_step" || low == "clear_step" ||
        low == "reset_step" || low == "mid_at" || low == "fire_step") {
      if (is_integer_token(value)) step = parse_int_token(value);
    } else if (low == "mid_mode" || low == "mid_policy" ||
               low == "mid_kind" || low == "mid_arm" ||
               low == "mid_authority" || low == "reset_mode") {
      const int k = parse_mid_reset_mode(value);
      if (k >= 0) {
        mode = k;
        have_mode = true;
      }
    }
  }
  if (step >= 0 && step <= max_steps) {
    MidEvent ev;
    ev.step = step;
    if (have_mode) {
      ev.kind = mode;
      ev.mode_explicit = true;
      ev.mode_token = std::to_string(mode);
    }
    out.push_back(ev);
  }
}

}  // namespace

MidPlan load_mid_plan(const std::string& spec_path, const GridSpec& spec,
                      const std::string& cli_policy) {
  MidPlan plan;
  const std::string fixture_dir = fixture_dir_of_spec(spec_path);

  plan.override_kind = resolve_run_override(cli_policy, &plan.override_source);
  plan.authority_kind =
      resolve_file_authority(fixture_dir, spec_path, &plan.authority_source);

  // Schedule file discovery.
  static const char* schedule_names[] = {
      "mid_event.txt", "mid_reset.txt", "midreset.txt", "mid_rst.txt",
      "clear_event.txt", "reset_event.txt", "midrst.txt", "event.txt",
      "events.txt"};
  std::string schedule_path;
  for (const char* name : schedule_names) {
    const std::string p = join_path(fixture_dir, name);
    if (file_exists(p)) {
      schedule_path = p;
      break;
    }
  }
  plan.schedule_path = schedule_path;

  // Spec-embedded events first (lowest priority; file events overwrite).
  parse_grid_spec_events(spec_path, spec.steps, plan.events);

  if (!schedule_path.empty()) {
    std::ifstream in(schedule_path);
    std::string line;
    while (std::getline(in, line)) {
      MidEvent ev;
      if (parse_schedule_line(line, spec.steps, ev)) {
        bool replaced = false;
        for (auto& existing : plan.events) {
          if (existing.step == ev.step) {
            existing = ev;
            replaced = true;
            break;
          }
        }
        if (!replaced) plan.events.push_back(ev);
      }
    }
  }

  std::sort(plan.events.begin(), plan.events.end(),
            [](const MidEvent& a, const MidEvent& b) { return a.step < b.step; });
  plan.active = !plan.events.empty();
  return plan;
}

int effective_mid_kind(const MidPlan& plan, const MidEvent& ev) {
  if (plan.override_kind >= 0) return plan.override_kind;
  if (ev.mode_explicit) return ev.kind;
  if (plan.authority_kind >= 0) return plan.authority_kind;
  return MID_KIND_WIPE;  // 冷启动净场规矩照旧：缺省归边净场
}

void apply_mid_event(Field& f, const BoundarySpec& bc, int kind) {
  if (kind == MID_KIND_KEEP) {
    // 续跑留场：清场不得抹没旧内点，字段原样保留，后续推进接着走。
    return;
  }
  // 归边净场：回到冷启动开场的净场——全域归零，再施边壁约束。
  std::fill(f.data.begin(), f.data.end(), 0.0);
  apply_boundary(f, bc);
}

}  // namespace heatgrid
