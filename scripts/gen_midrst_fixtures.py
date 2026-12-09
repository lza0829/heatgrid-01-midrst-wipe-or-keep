#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成 midrst 主题夹具的 reference.csv。

默认权威档为 midrst_wipe（归边净场）：midrst_half / midrst_early 的参考终场
按“清场点归边净场后继续推进”的独立 Python oracle 计算；midrst_full 与
slot_a/slot_b 是从无清场的满程场次，按普通 FTCS 满程计算。

两档行为的完整对调核验由 `python3 -m harness.midrst` 完成，不依赖本脚本。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from harness import midrst as m  # noqa: E402


def main() -> int:
    targets = [
        ("midrst_half", m.WIPE),
        ("midrst_early", m.WIPE),
        ("midrst_full", None),       # 无 mid_event.txt：纯满程
        ("slot_a_baseline", None),
        ("slot_b_neighbor", None),
    ]
    for name, force in targets:
        d = m.FIX / name
        result = m.simulate(d, force_kind=force)
        out = d / "reference.csv"
        m.write_csv(out, result.final, precision=10)
        mid_j = int(m.load_spec(d)["ny"]) // 2
        row = result.final[mid_j]
        print(f"wrote {out.relative_to(ROOT)}  mid-row sample="
              f"[{','.join(f'{v:.4f}' for v in row[::max(1, len(row)//8)][:8])}]"
              f"  events={len(result.records)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
