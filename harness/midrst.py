# -*- coding: utf-8 -*-
"""midrst（清场听边）主题的共享 oracle 与验收检查。

两档语义与 C++ 求解器严格同序：
  WIPE(0) 归边净场：清场点把全场归零并重新施加边壁约束（同冷启动净场）；
  KEEP(1) 续跑留场：清场不动字段，清场后中行与清场前逐值相同。

本模块只依赖标准库，可被 harness.suite 的控制面视图与
`python3 -m harness.midrst` 验收脚本共同使用。
"""
from __future__ import annotations

import hashlib
import math
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
FIX = ROOT / "data" / "fixtures"
RUNS = ROOT / "data" / "runs" / "midrst_check"
AUTHORITY_FILE = ROOT / "solver" / "policies" / "bc_authority" / "current"

WIPE = 0
KEEP = 1
MODE_SLUG = {WIPE: "midrst_wipe", KEEP: "midrst_keep"}
MODE_CN = {WIPE: "归边净场", KEEP: "续跑留场"}

MIDRST_ENV_VARS = [
    "HEATGRID_MIDRST_POLICY",
    "HEATGRID_MIDRST",
    "HEATGRID_MID_EVENT_POLICY",
    "HEATGRID_MID_RESET_POLICY",
    "HEATGRID_MIDRST_AUTHORITY",
    "HEATGRID_AUTHORITY",
    "MIDRST_POLICY",
]


# ---------------------------------------------------------------------------
# Fixture parsing + independent FTCS oracle (operation order mirrors C++)
# ---------------------------------------------------------------------------

def parse_mode_token(token: str) -> int | None:
    t = (token or "").strip()
    if not t:
        return None
    if t == "0":
        return WIPE
    if t == "1":
        return KEEP
    if any(k in t for k in ("归边净场", "净场", "清零")):
        return WIPE
    if any(k in t for k in ("续跑留场", "留场", "旧串", "原样保留")):
        return KEEP
    low = t.lower()
    if "wipe" in low or low in ("reset", "clean", "net", "cold", "zero"):
        return WIPE
    if "keep" in low or low in ("retain", "preserve", "continue", "inherit", "old", "resume"):
        return KEEP
    return None


def load_spec(d: Path) -> dict[str, float | int]:
    spec: dict[str, float | int] = {
        "nx": 16, "ny": 16, "dx": 1.0, "dy": 1.0,
        "alpha": 0.2, "dt": 0.1, "steps": 20,
    }
    for line in (d / "grid_spec.txt").read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0] in spec:
            key = parts[0]
            spec[key] = float(parts[1]) if key in ("dx", "dy", "alpha", "dt") else int(parts[1])
    return spec


def load_boundary(d: Path) -> dict[str, tuple[int, float]]:
    bc: dict[str, tuple[int, float]] = {}
    for raw in (d / "boundary.txt").read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        p = line.split()
        if len(p) < 2:
            continue
        edge, mode = p[0], p[1]
        value = float(p[2]) if len(p) > 2 else 0.0
        if mode in ("fixed", "dirichlet", "定值"):
            m = 0
        elif mode in ("insulate", "neumann0", "绝热"):
            m = 1
        else:
            continue
        bc[edge] = (m, value)
    return bc


def load_sources(d: Path) -> list[tuple[int, int, float]]:
    out: list[tuple[int, int, float]] = []
    for raw in (d / "sources.txt").read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        p = line.split()
        if len(p) >= 3:
            try:
                out.append((int(p[0]), int(p[1]), float(p[2])))
            except ValueError:
                pass
    return out


def parse_schedule(d: Path) -> list[tuple[int, int | None]]:
    """Return [(step, explicit_kind or None)] from the schedule file."""
    path = d / "mid_event.txt"
    if not path.exists():
        return []
    events: list[tuple[int, int | None]] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0]
        tokens = re.split(r"[\s=,;:]+", line.strip())
        tokens = [t for t in tokens if t]
        if not tokens:
            continue
        step = None
        step_idx = -1
        step_keys = {"step", "steps", "at", "t", "time", "frame", "iter",
                     "iteration", "fire", "clear_step", "reset_step",
                     "mid_step", "event_step", "清场步", "步位"}
        mode_keys = {"mode", "policy", "pol", "arm", "side", "listen",
                     "edge", "kind", "branch", "track", "档位", "听边", "语义"}
        for i, tok in enumerate(tokens[:-1]):
            if tok.lower() in step_keys and re.fullmatch(r"[+-]?\d+", tokens[i + 1]):
                step = int(tokens[i + 1])
                step_idx = i + 1
                break
        if step is None:
            for i, tok in enumerate(tokens):
                if re.fullmatch(r"[+-]?\d+", tok):
                    step = int(tok)
                    step_idx = i
                    break
        if step is None:
            continue
        kind: int | None = None
        for i, tok in enumerate(tokens[:-1]):
            if tok.lower() in mode_keys:
                k = parse_mode_token(tokens[i + 1])
                if k is not None:
                    kind = k
                    break
        if kind is None:
            for i, tok in enumerate(tokens):
                if i == step_idx and re.fullmatch(r"[+-]?\d+", tok):
                    continue
                if re.fullmatch(r"[+-]?\d+", tok):
                    continue
                k = parse_mode_token(tok)
                if k is not None:
                    kind = k
                    break
        events.append((step, kind))
    events.sort(key=lambda e: e[0])
    return events


def apply_boundary_py(field: list[list[float]], spec: dict[str, float | int],
                      bc: dict[str, tuple[int, float]]) -> None:
    nx, ny = int(spec["nx"]), int(spec["ny"])
    wm, wv = bc.get("west", (0, 0.0))
    em, ev = bc.get("east", (0, 0.0))
    sm, sv = bc.get("south", (0, 0.0))
    nm, nv = bc.get("north", (0, 0.0))
    for j in range(ny):
        field[j][0] = wv if wm == 0 else field[j][1]
        field[j][nx - 1] = ev if em == 0 else field[j][nx - 2]
    for i in range(nx):
        field[0][i] = sv if sm == 0 else field[1][i]
        field[ny - 1][i] = nv if nm == 0 else field[ny - 2][i]


def _step(cur: list[list[float]], nxt: list[list[float]],
          spec: dict[str, float | int]) -> None:
    nx, ny = int(spec["nx"]), int(spec["ny"])
    rx = float(spec["alpha"]) * float(spec["dt"]) / (float(spec["dx"]) ** 2)
    ry = float(spec["alpha"]) * float(spec["dt"]) / (float(spec["dy"]) ** 2)
    for j in range(1, ny - 1):
        for i in range(1, nx - 1):
            c = cur[j][i]
            lap = (rx * (cur[j][i + 1] - 2.0 * c + cur[j][i - 1])
                   + ry * (cur[j + 1][i] - 2.0 * c + cur[j - 1][i]))
            nxt[j][i] = c + lap
    for j in range(ny):
        nxt[j][0] = cur[j][0]
        nxt[j][nx - 1] = cur[j][nx - 1]
    for i in range(nx):
        nxt[0][i] = cur[0][i]
        nxt[ny - 1][i] = cur[ny - 1][i]


def _apply_sources(field: list[list[float]], sources: list[tuple[int, int, float]],
                   dt: float) -> None:
    for i, j, power in sources:
        if 0 <= i < len(field[0]) and 0 <= j < len(field):
            field[j][i] += power * dt


@dataclass
class FireRecord:
    step: int
    kind: int
    pre: list[float]
    post: list[float]


@dataclass
class OracleResult:
    final: list[list[float]]
    records: list[FireRecord] = field(default_factory=list)


def simulate(fixture: Path, force_kind: int | None = None,
            file_authority: int | None = None) -> OracleResult:
    """Independent oracle. force_kind models the per-run env/CLI override."""
    spec = load_spec(fixture)
    bc = load_boundary(fixture)
    sources = load_sources(fixture)
    schedule = parse_schedule(fixture)
    nx, ny, steps = int(spec["nx"]), int(spec["ny"]), int(spec["steps"])
    mid_j = ny // 2

    cur = [[0.0 for _ in range(nx)] for _ in range(ny)]
    apply_boundary_py(cur, spec, bc)  # 冷启动净场
    nxt = [row[:] for row in cur]
    records: list[FireRecord] = []

    def kind_for(explicit: int | None) -> int:
        if force_kind is not None:
            return force_kind
        if explicit is not None:
            return explicit
        if file_authority is not None:
            return file_authority
        return WIPE

    def fire(t: int) -> None:
        for step, explicit in schedule:
            if step != t:
                continue
            kind = kind_for(explicit)
            pre = cur[mid_j][:]
            if kind == WIPE:
                for row in cur:
                    for i in range(nx):
                        row[i] = 0.0
                apply_boundary_py(cur, spec, bc)
            # KEEP: no mutation — old string survives verbatim.
            post = cur[mid_j][:]
            records.append(FireRecord(step=t, kind=kind, pre=pre, post=post))

    for t in range(steps):
        fire(t)
        _step(cur, nxt, spec)
        _apply_sources(nxt, sources, float(spec["dt"]))
        apply_boundary_py(nxt, spec, bc)
        cur, nxt = nxt, cur
    fire(steps)
    return OracleResult(final=cur, records=records)


def write_csv(path: Path, field: list[list[float]], precision: int = 10) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "\n".join(",".join(f"{v:.{precision}f}" for v in row) for row in field) + "\n",
        encoding="utf-8",
    )


def read_csv_field(path: Path) -> list[list[float]]:
    rows: list[list[float]] = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        rows.append([float(x) for x in line.split(",")])
    return rows


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def rows_close(a: list[float], b: list[float], tol: float = 1e-9) -> bool:
    return len(a) == len(b) and all(math.isclose(x, y, rel_tol=1e-12, abs_tol=tol)
                                    for x, y in zip(a, b))


# ---------------------------------------------------------------------------
# Binary interaction
# ---------------------------------------------------------------------------

def solver_bin() -> Path:
    return Path(os.environ.get("HEATGRID_BIN", ROOT / "build" / "normal" / "heat_solve"))


def clean_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k not in MIDRST_ENV_VARS}
    if extra:
        env.update(extra)
    return env


@dataclass
class RunResult:
    rc: int
    stdout: str
    stderr: str
    ok_flag: int | None
    max_err: float | None
    post_rows: dict[int, tuple[int, str, list[float]]]  # step -> (kind, mode, vals)
    pre_rows: dict[int, list[float]]
    plan_events: list[str]
    out_csv: Path | None


def run_binary(fixture: Path, out_csv: Path, policy_arg: str | None = None,
               env_extra: dict[str, str] | None = None,
               bin_path: Path | None = None) -> RunResult:
    spec = fixture / "grid_spec.txt"
    bc = fixture / "boundary.txt"
    src = fixture / "sources.txt"
    ref = fixture / "reference.csv"
    cap = (fixture / "err_cap.txt").read_text(encoding="utf-8").strip() or "0.001"
    out_csv.parent.mkdir(parents=True, exist_ok=True)
    cmd = [str(bin_path or solver_bin()), str(spec), str(bc), str(src),
           str(ref), str(out_csv), cap]
    if policy_arg is not None:
        cmd.append(policy_arg)
    proc = subprocess.run(cmd, cwd=str(ROOT), env=clean_env(env_extra),
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=120)
    ok_flag: int | None = None
    max_err: float | None = None
    post_rows: dict[int, tuple[int, str, list[float]]] = {}
    pre_rows: dict[int, list[float]] = {}
    plan_events: list[str] = []
    for line in proc.stdout.splitlines():
        if line.startswith("OK="):
            try:
                ok_flag = int(line.split("=", 1)[1].strip())
            except ValueError:
                pass
        elif line.startswith("MAX_ABS_ERR="):
            try:
                max_err = float(line.split("=", 1)[1].strip())
            except ValueError:
                pass
        elif line.startswith("MID_PLAN_EVENT"):
            plan_events.append(line)
        elif line.startswith("MIDROW_PRE "):
            m = re.search(r"step=(\d+).*?values=(.*)$", line)
            if m:
                pre_rows[int(m.group(1))] = [float(x) for x in m.group(2).split(",")]
        elif line.startswith("MIDROW_POST "):
            m = re.search(r"step=(\d+)\s+row=(\d+)\s+kind=(-?\d+)\s+mode=(\S+)\s+values=(.*)$", line)
            if m:
                post_rows[int(m.group(1))] = (
                    int(m.group(3)), m.group(4),
                    [float(x) for x in m.group(5).split(",")],
                )
    return RunResult(proc.returncode, proc.stdout, proc.stderr, ok_flag,
                     max_err, post_rows, pre_rows, plan_events,
                     out_csv if out_csv.exists() else None)


def sample_series(row: list[float]) -> list[float]:
    """Same 8-point sampling the web profile uses for a 16-wide row."""
    step = max(1, len(row) // 8)
    return row[::step][:8]


# ---------------------------------------------------------------------------
# Acceptance checks
# ---------------------------------------------------------------------------

SCENARIOS = [
    ("midrst_half", 10, "半程清场"),
    ("midrst_early", 5, "更早步位清场"),
]


def _snapshot_fixture_inputs() -> dict[str, str]:
    snap: dict[str, str] = {}
    for p in FIX.rglob("*"):
        if p.is_file() and p.suffix in (".txt", ".csv"):
            snap[str(p.relative_to(ROOT))] = sha256(p)
    return snap


def run_checks() -> dict[str, Any]:
    lines: list[str] = []
    table_rows: list[list[str]] = []
    failures: list[str] = []

    def check(name: str, cond: bool, detail: str = "") -> None:
        mark = "过" if cond else "败"
        line = f"[{mark}] {name}"
        if not cond and detail:
            line += f" — {detail}"
        lines.append(line)
        if not cond:
            failures.append(name + (f" ({detail})" if detail else ""))

    bin_path = solver_bin()
    if not bin_path.exists():
        return {
            "title": "清场听边核验",
            "summary": "求解器未编译，无法核验清场听边",
            "lines": [f"缺少 {bin_path}；请先运行 scripts/build_solver.sh"],
            "ok": False,
            "table": None,
        }

    RUNS.mkdir(parents=True, exist_ok=True)
    input_snapshot = _snapshot_fixture_inputs()

    # ---- 1. 默认权威（仓库拨档文件应为 midrst_wipe）：两笔清场夹具 --------
    default_post: dict[str, dict[int, list[float]]] = {}
    for name, step, cn in SCENARIOS:
        d = FIX / name
        oracle = simulate(d, force_kind=WIPE)
        check(f"{name} 调度步位={step}",
              [r.step for r in oracle.records] == [step],
              f"oracle records={[r.step for r in oracle.records]}")

        out_csv = RUNS / f"{name}_default.csv"
        res = run_binary(d, out_csv)
        rec = oracle.records[0]
        brow = res.post_rows.get(step)
        check(f"{name} 默认拨档解析为 wipe",
              any("effective=midrst_wipe" in e for e in res.plan_events),
              "; ".join(res.plan_events) or res.stdout[-200:])
        check(f"{name} 清场后中行=归边净场 oracle",
              brow is not None and rows_close(brow[2], rec.post, 1e-9),
              "C++ MIDROW_POST 与 Python oracle 不一致" if brow else "未见 MIDROW_POST")
        inner = brow[2][1:-1] if brow else []
        clean_ok = all(abs(v) < 1e-12 for v in inner)
        check(f"{name} wipe 内点不保留清场前温度（全 0）", clean_ok,
              f"内点最大绝对值={max((abs(v) for v in inner), default=0.0):.2e}")
        check(f"{name} wipe 中行只剩边壁痕迹",
              brow is not None and abs(brow[2][0] - 1.0) < 1e-9 and abs(brow[2][-1] - 0.0) < 1e-9,
              f"西端={brow[2][0] if brow else '?'} 东端={brow[2][-1] if brow else '?'}")
        check(f"{name} 帽内校核 OK=1 且误差≤帽",
              res.ok_flag == 1 and res.max_err is not None and res.max_err <= 0.001,
              f"OK={res.ok_flag} MAX_ERR={res.max_err} rc={res.rc}")
        if res.out_csv is not None:
            got_final = read_csv_field(res.out_csv)
            final_ok = all(
                math.isclose(got_final[j][i], oracle.final[j][i], abs_tol=2e-6)
                for j in range(len(oracle.final)) for i in range(len(oracle.final[0]))
            )
            check(f"{name} 终场与 wipe oracle 逐格一致（CSV 6 位输出）", final_ok)
        ref = read_csv_field(d / "reference.csv")
        ref_ok = all(
            math.isclose(ref[j][i], oracle.final[j][i], abs_tol=1e-9)
            for j in range(len(oracle.final)) for i in range(len(oracle.final[0]))
        )
        check(f"{name} 入库 reference.csv 贴默认 wipe 档", ref_ok)
        default_post[name] = {step: rec.post}
        table_rows.append([f"{name}@{step} 默认", "wipe 归边净场",
                          "内点全 0，仅西壁 1.0 痕迹", "已核验"])

    # ---- 2. 环境拨档到对面 keep：两笔中行整份换成旧串 ----------------------
    keep_post: dict[str, dict[int, list[float]]] = {}
    wipe_env_post: dict[str, list[float]] = {}
    for name, step, cn in SCENARIOS:
        d = FIX / name
        oracle_keep = simulate(d, force_kind=KEEP)
        rec_k = oracle_keep.records[0]
        out_k = RUNS / f"{name}_env_keep.csv"
        res_k = run_binary(d, out_k, env_extra={"HEATGRID_MIDRST_POLICY": "midrst_keep"})
        bk = res_k.post_rows.get(step)
        check(f"{name} env 拨 keep 后中行=清场前旧串",
              bk is not None and rows_close(bk[2], rec_k.post, 1e-9),
              "keep POST 与 oracle 不符" if bk else "未见 POST")
        pre_raw = res_k.pre_rows.get(step)
        post_raw = bk[2] if bk else None
        # 续跑留场：C++ 打印的 PRE/POST 必须逐值相同（同一字段未被改动）。
        verbatim = pre_raw is not None and post_raw is not None and rows_close(pre_raw, post_raw, 0.0)
        check(f"{name} keep 清场后中行原样等于清场前集合", verbatim,
              "PRE/POST 标记不一致" if not verbatim else "逐值相同")
        has_old = post_raw is not None and max(abs(v) for v in post_raw[1:-1]) > 1e-6
        check(f"{name} keep 旧内点确实保留（存在非零温度串）", has_old,
              f"内点最大={max((abs(v) for v in (post_raw[1:-1] if post_raw else [])), default=0):.6f}")
        keep_post[name] = {step: rec_k.post}
        table_rows.append([f"{name}@{step} 拨对面", "keep 续跑留场",
                          "旧串非零，PRE=POST 逐值", "一致"])

        oracle_w = simulate(d, force_kind=WIPE)
        out_w = RUNS / f"{name}_env_wipe.csv"
        res_w = run_binary(d, out_w, env_extra={"HEATGRID_MIDRST_POLICY": "wipe"})
        bw = res_w.post_rows.get(step)
        wipe_env_post[name] = bw[2] if bw else []
        check(f"{name} env 显式 wipe 仍回净场",
              bw is not None and rows_close(bw[2], oracle_w.records[0].post, 1e-9))

        # 对调：同一夹具两档中行必须是两套不同集合，且拨档后整份换过去。
        swapped = (bk is not None and bw is not None
                   and not rows_close(bk[2], bw[2], 1e-6))
        check(f"{name} 两档中行集合确实对调（净场≠旧串）", swapped)

    # 跨夹具“整份对调”的可见样本（UI/报告用）
    def fmt_sample(row: list[float]) -> str:
        return "[" + ",".join(f"{v:.3f}" for v in sample_series(row)) + "]"

    lines.append("")
    lines.append("中行抽样(列 1,3,5,7,9,11,13,15) 对调矩阵：")
    for name, step, cn in SCENARIOS:
        lines.append(f"  {name}@{step} wipe: {fmt_sample(default_post[name][step])}")
        lines.append(f"  {name}@{step} keep: {fmt_sample(keep_post[name][step])}")

    # ---- 3. 命令行第 8 参拨档（高于仓库文件权威） ---------------------------
    name, step = "midrst_half", 10
    d = FIX / name
    res_cli = run_binary(d, RUNS / "half_cli_keep.csv", policy_arg="keep")
    oracle_keep = simulate(d, force_kind=KEEP)
    bcli = res_cli.post_rows.get(step)
    check("CLI 第8参 keep 压过仓库 wipe 权威",
          bcli is not None and rows_close(bcli[2], oracle_keep.records[0].post, 1e-9),
          f"rc={res_cli.rc} stderr={res_cli.stderr[:200]}")
    res_cli_w = run_binary(d, RUNS / "half_cli_wipe.csv", policy_arg="midrst_wipe")
    oracle_wipe = simulate(d, force_kind=WIPE)
    bcli_w = res_cli_w.post_rows.get(step)
    check("CLI 第8参 midrst_wipe 回到净场",
          bcli_w is not None and rows_close(bcli_w[2], oracle_wipe.records[0].post, 1e-9))

    # ---- 4. 持久权威文件拨档 + 冷启重读（改文件、跑新进程、再拨回） ----------
    backup = AUTHORITY_FILE.read_bytes() if AUTHORITY_FILE.exists() else None
    try:
        AUTHORITY_FILE.parent.mkdir(parents=True, exist_ok=True)
        AUTHORITY_FILE.write_text("# checker flip -> keep\nmidrst_keep\n", encoding="utf-8")
        res_fk = run_binary(FIX / "midrst_half", RUNS / "half_file_keep.csv")
        bfk = res_fk.post_rows.get(10)
        check("权威文件拨 keep 后新进程读到 keep（持久/冷启贴边）",
              bfk is not None and any("effective=midrst_keep" in e for e in res_fk.plan_events)
              and rows_close(bfk[2], simulate(FIX / "midrst_half", file_authority=KEEP).records[0].post, 1e-9),
              "文件拨档未生效；" + " | ".join(res_fk.plan_events))
        res_ek = run_binary(FIX / "midrst_early", RUNS / "early_file_keep.csv")
        bek = res_ek.post_rows.get(5)
        check("权威文件拨 keep 后更早步位样本同听一边",
              bek is not None and rows_close(bek[2], simulate(FIX / "midrst_early", file_authority=KEEP).records[0].post, 1e-9))

        AUTHORITY_FILE.write_text("# checker flip -> wipe\nmidrst_wipe\n", encoding="utf-8")
        res_fw = run_binary(FIX / "midrst_half", RUNS / "half_file_wipe.csv")
        bfw = res_fw.post_rows.get(10)
        check("权威文件拨回 wipe 后新进程回到净场",
              bfw is not None and rows_close(bfw[2], simulate(FIX / "midrst_half", file_authority=WIPE).records[0].post, 1e-9))
    finally:
        if backup is not None:
            AUTHORITY_FILE.write_bytes(backup)
        else:
            AUTHORITY_FILE.unlink(missing_ok=True)
    res_restore = run_binary(FIX / "midrst_half", RUNS / "half_restored.csv")
    br = res_restore.post_rows.get(10)
    check("权威文件恢复默认 midrst_wipe 且复跑一致",
          br is not None and rows_close(br[2], simulate(FIX / "midrst_half", force_kind=WIPE).records[0].post, 1e-9))

    # ---- 5. 从未清场的满程样本：任何拨档都不得凭空造出清场 ------------------
    full = FIX / "midrst_full"
    ofull = simulate(full)  # 无 schedule -> records 为空，纯满程
    check("midrst_full 无调度即无清场记录", ofull.records == [])
    rf0 = run_binary(full, RUNS / "full_default.csv")
    rf_k = run_binary(full, RUNS / "full_env_keep.csv", env_extra={"HEATGRID_MIDRST_POLICY": "keep"})
    rf_w = run_binary(full, RUNS / "full_env_wipe.csv", env_extra={"HEATGRID_MIDRST_POLICY": "wipe"})
    check("midrst_full 默认帽内 OK=1", rf0.ok_flag == 1 and rf0.max_err is not None and rf0.max_err <= 0.001,
          f"OK={rf0.ok_flag} ERR={rf0.max_err}")
    h0 = sha256(rf0.out_csv) if rf0.out_csv else ""
    hk = sha256(rf_k.out_csv) if rf_k.out_csv else ""
    hw = sha256(rf_w.out_csv) if rf_w.out_csv else ""
    check("midrst_full 三档终场逐字节相同（无清场不受权威影响）", h0 == hk == hw and bool(h0),
          f"{h0[:8]} {hk[:8]} {hw[:8]}")
    check("midrst_full 输出贴满程 oracle",
          rf0.out_csv is not None and all(
              math.isclose(read_csv_field(rf0.out_csv)[j][i], ofull.final[j][i], abs_tol=2e-6)
              for j in range(16) for i in range(16)))
    # 根基准夹具（观测页默认场次）同样不受影响。
    root_res = run_binary(FIX, RUNS / "root_baseline.csv")
    check("根基准场次（无清场）仍 OK=1 贴帽",
          root_res.ok_flag == 1 and root_res.max_err is not None and root_res.max_err <= 0.001,
          f"OK={root_res.ok_flag} ERR={root_res.max_err}")

    # ---- 6. 邻签双槽隔离：各自帽内、输出不被本场清场改写 --------------------
    slot_hashes_before: dict[str, str] = {}
    for slot in ("slot_a_baseline", "slot_b_neighbor"):
        sd = FIX / slot
        rs = run_binary(sd, RUNS / f"{slot}_direct.csv")
        check(f"{slot} 独立帽内 OK=1", rs.ok_flag == 1 and rs.rc in (0, 1),
              f"OK={rs.ok_flag} rc={rs.rc} stderr={rs.stderr[:160]}")
        osim = simulate(sd)
        check(f"{slot} 截面贴本槽满程 oracle",
              rs.out_csv is not None and all(
                  math.isclose(read_csv_field(rs.out_csv)[j][i], osim.final[j][i], abs_tol=2e-6)
                  for j in range(int(load_spec(sd)["ny"])) for i in range(int(load_spec(sd)["nx"]))))
        # run_dual_slot.sh writes data/runs/slot_a.csv / slot_b.csv
        dual_csv = ROOT / "data" / "runs" / ("slot_a.csv" if slot == "slot_a_baseline" else "slot_b.csv")
        if dual_csv.exists():
            slot_hashes_before[slot] = sha256(dual_csv)

    dual_proc = subprocess.run(["bash", str(ROOT / "scripts" / "run_dual_slot.sh")],
                               cwd=str(ROOT), env=clean_env(), capture_output=True,
                               text=True, encoding="utf-8", errors="replace", timeout=300)
    check("run_dual_slot.sh 退出 0 且打印 DUAL_SLOT_DONE",
          dual_proc.returncode == 0 and "DUAL_SLOT_DONE" in (dual_proc.stdout + dual_proc.stderr),
          (dual_proc.stdout + dual_proc.stderr)[-300:])
    for slot, csv_name in (("slot_a_baseline", "slot_a.csv"),
                           ("slot_b_neighbor", "slot_b.csv")):
        p = ROOT / "data" / "runs" / csv_name
        check(f"邻签槽 {csv_name} 已产出且贴本槽 oracle",
              p.exists() and all(
                  math.isclose(read_csv_field(p)[j][i], simulate(FIX / slot).final[j][i], abs_tol=2e-6)
                  for j in range(16) for i in range(16)))
        h_after = sha256(p)
        if slot in slot_hashes_before:
            check(f"邻签槽 {csv_name} 重跑哈希稳定（无串写）", h_after == slot_hashes_before[slot])

    # 跑一场 midrst_half 到独立输出，邻签槽文件不得变化。
    a_hash = sha256(ROOT / "data" / "runs" / "slot_a.csv")
    b_hash = sha256(ROOT / "data" / "runs" / "slot_b.csv")
    run_binary(FIX / "midrst_half", RUNS / "half_crosscheck.csv",
               env_extra={"HEATGRID_MIDRST_POLICY": "keep"})
    check("本场清场后槽甲截面哈希不变", sha256(ROOT / "data" / "runs" / "slot_a.csv") == a_hash)
    check("本场清场后槽乙截面哈希不变", sha256(ROOT / "data" / "runs" / "slot_b.csv") == b_hash)

    # ---- 7. 夹具输入文件零改写（求解器只读） --------------------------------
    end_snapshot = _snapshot_fixture_inputs()
    changed = [k for k, v in input_snapshot.items() if end_snapshot.get(k) != v]
    check("data/fixtures 下全部输入文件未被运行改写", not changed, f"changed={changed[:5]}")

    ok = not failures
    summary = ("清场听边两档契约全部通过：半程/更早两笔整份对调，满程对照与双槽隔离一致"
               if ok else f"清场听边核验有 {len(failures)} 项未过")
    return {
        "title": "清场听边核验",
        "summary": summary,
        "lines": lines,
        "ok": ok,
        "table": {
            "headers": ["样本", "听边档位", "清场后中行特征", "裁定"],
            "rows": table_rows,
        },
        "failures": failures,
    }


def main() -> int:
    report = run_checks()
    for ln in report["lines"]:
        print(ln)
    print("SUMMARY=" + report["summary"])
    print("MIDRST_CHECK_OK=" + ("1" if report["ok"] else "0"))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
