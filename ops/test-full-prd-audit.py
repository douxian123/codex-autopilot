#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""锁住全量 PRD 审计口径，防止把机器 5/5 冒充全量闭环。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ops"))

import acceptance_evidence  # noqa: E402
import build_full_prd_audit  # noqa: E402


def check(label: str, ok: bool) -> None:
    print(("PASS " if ok else "FAIL ") + label)
    if not ok:
        raise SystemExit(1)


def main() -> int:
    report = build_full_prd_audit.build()
    path = ROOT / "docs" / "FULL_PRD_CLOSURE_AUDIT.md"
    check("审计报告已落盘", path.is_file())
    check("报告包含不能宣称全量闭环的明确结论",
          "不能宣称全量 PRD 100% 闭环生效" in report)
    check("报告使用全量 113 条审计口径",
          '"total_dictionary": 113' in report
          and '"selected": 113' in report
          and '"not_selected": 0' in report)
    check("报告标明证据版本锚点",
          "证据版本锚点" in report
          and bool(acceptance_evidence.expected_version(ROOT))
          and acceptance_evidence.expected_version(ROOT) in report)
    check("产品级首项仍标记未闭环", "P01 | 6.1 产品级验收" in report
          and "未闭环：小白首次现场试用仍为 unknown" in report)
    check("PM 预验收项按当前反证判定", "pre_acceptance=unknown" in report)
    check("预验收反证按真实台账动态表述",
          "逐项证据" in report and "行、通过" in report
          and "无逐项证据，不能按勾选认定闭环" not in report)
    check("复核命令显式使用 113 条全量范围",
          "python3 ops/pre_acceptance.py show --full" in report
          and "python3 ops/pre_acceptance.py show\n" not in report)
    check("预验收 113 条全部列出",
          all(f"{prefix}-{n:03d}" in report
              for prefix, n in (("ENG", 15), ("FE", 34), ("UX", 15),
                                ("PRD", 14), ("EVD", 14), ("SEC", 7),
                                ("DEP", 7), ("AIO", 7))))
    check("逐项报告包含预期、方法、现有证据、缺失证据和责任类型",
          "| 编号 | 预期 | 验收方法 | 当前实现/证据 | 必需证据 | "
          "缺失证据 | 当前状态 | 责任类型 |" in report
          and "按责任类型汇总" in report)
    action_header = ("| 编号 | 预期 | 验收方法 | 当前实现/证据 | 必需证据 | "
                     "缺失证据 | 当前状态 | 责任类型 |")
    item_rows = {
        row.split("|")[1].strip(): row
        for row in report.splitlines()
        if row.startswith("| ") and "-" in row
        and row.split("|")[1].strip().startswith(("ENG-", "FE-", "UX-", "PRD-",
                                                   "EVD-", "SEC-", "DEP-", "AIO-"))
    }
    check("113 条都有可解析的逐项行动行",
          len(item_rows) == 113)
    disk_report = path.read_text(encoding="utf-8")
    disk_item_rows = {
        row.split("|")[1].strip(): row
        for row in disk_report.splitlines()
        if row.startswith("| ") and "-" in row
        and row.split("|")[1].strip().startswith(("ENG-", "FE-", "UX-", "PRD-",
                                                   "EVD-", "SEC-", "DEP-", "AIO-"))
    }
    check("落盘报告与逐项行动生成口径一致",
          action_header in disk_report and len(disk_item_rows) == 113)
    check("unknown 项写明缺失证据而不是只写未知",
          "当前版本无逐项证据" in item_rows["ENG-001"]
          and "command, result, version" in item_rows["ENG-001"]
          and "机器门禁" in item_rows["ENG-001"])
    check("真人判断项不会被归为机器代签",
          "真人走查" in item_rows["UX-001"]
          and "产品负责人对齐" in item_rows["PRD-001"])
    check("专项责任边界逐项可见",
          "安全专项" in item_rows["SEC-001"]
          and "发布专项 / 发布授权" in item_rows["DEP-001"]
          and "AI 专项" in item_rows["AIO-001"])

    acc_path = ROOT / "ops" / "truth" / "acceptance.jsonl"
    rows = [json.loads(line) for line in acc_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    latest = {row["id"]: row for row in rows if isinstance(row, dict) and row.get("id")}
    pending = {"todo", "wip", "blocked"}
    machine_open = [row for row in latest.values()
                    if not row.get("needs_human") and row.get("status") in pending]
    human_open = [row for row in latest.values()
                  if row.get("needs_human") and row.get("status") in pending]
    check("历史探针和未落盘预跑已从现行机器 open 移出", not machine_open)
    check("人工待签仍保留且没有被机器代签", len(human_open) == 9)
    check("误登记项标 void 而不是 verified",
          all(latest[rid].get("status") == "void"
              for rid in ("A-0262", "A-0280", "A-0281", "A-0312",
                          "A-0314", "A-0315", "A-0316") if rid in latest))

    state = json.loads((ROOT / "ops" / "truth" / "product_state.json").read_text(encoding="utf-8"))
    module = next((m for m in state.get("modules", [])
                   if m.get("area") == "发布与守护现场"), None)
    check("产品状态纠正为 9 项人工待签", bool(module)
          and "人工待签 9 项" in str(module.get("behavior", "")))
    check("产品状态保留预验收 unknown 边界", bool(module)
          and "状态 unknown" in str(module.get("behavior", "")))
    print("RESULT PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
