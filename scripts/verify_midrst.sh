#!/usr/bin/env bash
# -*- coding: utf-8 -*-
# 清场听边（midrst）端到端总验脚本。
#
# 依次拉齐任务要求的全部对外面：
#   0. 求解器二进制（normal + asan），缺失时才构建
#   1. harness.midrst 49 项契约：半程/更早两笔 wipe↔keep 整份对调、
#      CLI/env/权威文件三级拨档与冷启持久、midrst_full 满程不变、
#      slot_a/slot_b 邻签双槽隔离、夹具输入零改写
#   2. scripts/run_asan.sh            根基准访存巡检（ASAN_CLEAN=1）
#   3. scripts/run_asan_matrix.sh     多夹具访存矩阵（含 midrst_* / slot_*）
#   4. scripts/run_dual_slot.sh        邻签双槽各出截面
#   5. scripts/run_batch_fields.sh     多场次批跑
#
# 任一步失败立即非零退出；全部通过打印 VERIFY_MIDRST_ALL_GREEN=1。
# 本脚本不写死任何机器路径：在装有 g++/cmake/python3 的 grading 镜像里直接
# `bash scripts/verify_midrst.sh` 即可。
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

export PYTHONPATH="$ROOT${PYTHONPATH:+:$PYTHONPATH}"
mkdir -p "$ROOT/data/runs"

if [[ ! -x "$ROOT/build/normal/heat_solve" || ! -x "$ROOT/build/asan/heat_solve" ]]; then
  echo "== [0/5] 缺少二进制，调用 build_solver.sh 构建 normal + asan =="
  bash "$ROOT/scripts/build_solver.sh"
else
  echo "== [0/5] 求解器二进制已就绪（build/normal、build/asan），跳过构建 =="
  echo "       如需用当前源码强制重编：bash scripts/build_solver.sh"
fi

echo
echo "== [1/5] 清场听边契约核验：python3 -m harness.midrst =="
python3 -m harness.midrst 2>&1 | tee "$ROOT/data/runs/midrst_check.log"
# pipefail 下 python 非零会直接中断；这里再显式确认标记。
grep -q "MIDRST_CHECK_OK=1" "$ROOT/data/runs/midrst_check.log"

echo
echo "== [2/5] 根基准访存巡检：run_asan.sh =="
bash "$ROOT/scripts/run_asan.sh"

echo
echo "== [3/5] 多夹具访存矩阵：run_asan_matrix.sh =="
bash "$ROOT/scripts/run_asan_matrix.sh"

echo
echo "== [4/5] 邻签双槽串跑：run_dual_slot.sh =="
bash "$ROOT/scripts/run_dual_slot.sh"

echo
echo "== [5/5] 多场次批跑：run_batch_fields.sh =="
bash "$ROOT/scripts/run_batch_fields.sh"

echo
echo "VERIFY_MIDRST_ALL_GREEN=1"
