#pragma once
#include "heatgrid/types.hpp"

#include <string>
#include <vector>

namespace heatgrid {

// Mid-run clear (清场) listening arms — topic 01 / midrst.
//
//   KIND_WIPE (midrst_wipe / 归边净场):
//       the clear erases every pre-clear interior temperature. The field is
//       reset to the same cold-start clean state used at opening: a uniform
//       zero field with the boundary constraints re-applied. The post-clear
//       middle row only carries wall traces.
//
//   KIND_KEEP (midrst_keep / 续跑留场):
//       the clear leaves the field untouched. The post-clear middle row is
//       bit-for-bit the pre-clear set; the remaining steps continue from it.
constexpr int MID_KIND_WIPE = 0;
constexpr int MID_KIND_KEEP = 1;

// Parse an arm token. Accepts slugs, bare kinds and the Chinese axis labels.
// Returns MID_KIND_WIPE / MID_KIND_KEEP, or -1 when the token is not an arm.
int parse_mid_reset_mode(const std::string& token);

// Canonical display name for an arm (ASCII slug + Chinese label).
std::string mid_reset_mode_name(int kind);

// Middle observation row index: ny / 2, same row the harness profiles.
int mid_row_index(int ny);

// High-precision comma-joined row (used for event ledger markers).
std::string format_mid_row(const Field& f, int j);

struct MidEvent {
  int step = -1;          // fire after this many completed steps
  int kind = MID_KIND_WIPE;  // schedule-declared arm (used when explicit)
  bool mode_explicit = false;
  std::string mode_token;
};

struct MidPlan {
  bool active = false;
  std::string schedule_path;
  std::vector<MidEvent> events;
  // Per-run override from CLI argument / HEATGRID_* environment. -1 = absent.
  int override_kind = -1;
  std::string override_source;
  // Persistent authority from authority files (bc_authority/current etc.).
  // -1 = absent; bare schedule events then fall back to MID_KIND_WIPE.
  int authority_kind = -1;
  std::string authority_source;
};

// Directory containing grid_spec.txt for a spec path (handles bare filenames).
std::string fixture_dir_of_spec(const std::string& spec_path);

// Resolve the per-run override (optional CLI token/path, then environment).
int resolve_run_override(const std::string& cli_override,
                         std::string* source_out = nullptr);

// Resolve the persistent file authority for a fixture.
int resolve_file_authority(const std::string& fixture_dir,
                           const std::string& spec_path,
                           std::string* source_out = nullptr);

// Discover the schedule next to grid_spec.txt and build the resolved plan.
MidPlan load_mid_plan(const std::string& spec_path, const GridSpec& spec,
                      const std::string& cli_policy = "");

// Effective arm for one event under the plan.
int effective_mid_kind(const MidPlan& plan, const MidEvent& ev);

// The clear action itself — the wired replacement for the old empty stub.
void apply_mid_event(Field& f, const BoundarySpec& bc, int kind);

}  // namespace heatgrid
