#include "heatgrid/boundary.hpp"
#include "heatgrid/error_metric.hpp"
#include "heatgrid/grid.hpp"
#include "heatgrid/mid_event.hpp"
#include "heatgrid/source_term.hpp"
#include "heatgrid/stepper.hpp"

#include <cstdlib>
#include <fstream>
#include <iostream>
#include <stdexcept>
#include <string>

using namespace heatgrid;

static GridSpec load_spec(const std::string& path) {
  GridSpec s;
  std::ifstream in(path);
  if (!in) throw std::runtime_error("cannot open spec: " + path);
  std::string key;
  while (in >> key) {
    if (key == "nx") in >> s.nx;
    else if (key == "ny") in >> s.ny;
    else if (key == "dx") in >> s.dx;
    else if (key == "dy") in >> s.dy;
    else if (key == "alpha") in >> s.alpha;
    else if (key == "dt") in >> s.dt;
    else if (key == "steps") in >> s.steps;
    // Unknown keys (e.g. mid_* authority hints) are consumed by the mid-event
    // loader directly from the file; here they simply leave the stream in a
    // resync-able state because their value token is read as the next key.
  }
  return s;
}

int main(int argc, char** argv) {
  try {
    if (argc < 6) {
      std::cerr << "usage: heat_solve <spec> <boundary> <sources> <reference.csv> <out.csv> [err_cap] [mid_policy]\n";
      return 2;
    }
    const std::string spec_path = argv[1];
    const std::string bc_path = argv[2];
    const std::string src_path = argv[3];
    const std::string ref_path = argv[4];
    const std::string out_path = argv[5];
    const double err_cap = argc >= 7 ? std::stod(argv[6]) : 1e-3;
    // Optional per-run authority override: arm token (wipe/keep/midrst_*) or
    // a path to an authority file. Absent for the standard six-arg flow.
    const std::string cli_policy = argc >= 8 ? argv[7] : "";

    GridSpec spec = load_spec(spec_path);
    BoundarySpec bc = load_boundary(bc_path);
    auto sources = load_sources(src_path);

    // Mid-run clear plan (topic 01 / midrst): schedule + listening authority.
    MidPlan mid = load_mid_plan(spec_path, spec, cli_policy);
    const int mid_j = mid_row_index(spec.ny);
    if (mid.active) {
      std::cout << "MID_PLAN=events=" << mid.events.size()
                << " override=" << (mid.override_kind >= 0 ? mid_reset_mode_name(mid.override_kind) : std::string("-"))
                << " authority=" << (mid.authority_kind >= 0 ? mid_reset_mode_name(mid.authority_kind) : std::string("-"))
                << " schedule=" << (mid.schedule_path.empty() ? std::string("spec-keys") : mid.schedule_path)
                << "\n";
      for (const MidEvent& ev : mid.events) {
        const int kind = effective_mid_kind(mid, ev);
        std::cout << "MID_PLAN_EVENT step=" << ev.step
                  << " declared=" << (ev.mode_explicit ? mid_reset_mode_name(ev.kind) : std::string("authority"))
                  << " effective=" << mid_reset_mode_name(kind) << "\n";
      }
    }

    Field cur = make_uniform(spec, 0.0);
    apply_boundary(cur, bc);  // 冷启动开场必须净场：零场 + 边壁约束
    Field nxt = cur;

    // Fire every event scheduled at completed-step count `t`. An event at
    // step k fires after k full updates, before iteration k.
    auto fire_events = [&](int t) {
      for (const MidEvent& ev : mid.events) {
        if (ev.step != t) continue;
        const int kind = effective_mid_kind(mid, ev);
        const std::string before = format_mid_row(cur, mid_j);
        std::cout << "MIDROW_PRE step=" << t << " row=" << mid_j
                  << " values=" << before << "\n";
        apply_mid_event(cur, bc, kind);
        const std::string after = format_mid_row(cur, mid_j);
        std::cout << "MIDROW_POST step=" << t << " row=" << mid_j
                  << " kind=" << kind << " mode=" << mid_reset_mode_name(kind)
                  << " values=" << after << "\n";
        std::cout << "MID_EVENT_FIRED step=" << t << " kind=" << kind
                  << " mode=" << mid_reset_mode_name(kind) << "\n";
        std::cout << "LINE=清场事件@第" << t << "步 听边="
                  << mid_reset_mode_name(kind)
                  << (kind == MID_KIND_WIPE ? " 中行内点归边净场"
                                            : " 中行旧串原样续跑")
                  << "\n";
      }
    };

    for (int t = 0; t < spec.steps; ++t) {
      fire_events(t);
      step_explicit(cur, nxt, spec);
      apply_sources(nxt, sources, spec.dt);
      apply_boundary(nxt, bc);
      cur.data.swap(nxt.data);
    }
    fire_events(spec.steps);  // schedule landing exactly on the final step

    save_csv_field(cur, out_path);
    Field ref = load_csv_field(ref_path, spec.nx, spec.ny);
    SolveReport rep = compare_to_reference(cur, ref, err_cap);

    std::cout << "OK=" << (rep.ok ? 1 : 0) << "\n";
    std::cout << "MAX_ABS_ERR=" << rep.max_abs_err << "\n";
    std::cout << "ERR_CAP=" << rep.err_cap << "\n";
    std::cout << "SUMMARY=" << rep.summary << "\n";
    for (const auto& line : rep.lines) {
      std::cout << "LINE=" << line << "\n";
    }
    return rep.ok ? 0 : 1;
  } catch (const std::exception& e) {
    std::cerr << "error: " << e.what() << "\n";
    return 3;
  }
}
