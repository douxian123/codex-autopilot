#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成本项目全量 PRD 与当前实现逐项闭环审计报告。

报告只使用当前仓库中的权威源：产品契约、预验收标准字典、施工计划、
真相台账和当前预验收判定。它不把「文档勾选」等同于「现场生效」；
遇到 unknown、无逐项证据或人工边界未签收，按未闭环记录。
"""

from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "ops"))

import acceptance_dictionary  # noqa: E402
import acceptance_evidence  # noqa: E402
import pre_acceptance  # noqa: E402


def _read_lines(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").splitlines()


def _latest_by_id(path: Path) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    if not path.exists():
        return out
    for line in _read_lines(path):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(row, dict) and row.get("id"):
            out[str(row["id"])] = row
    return out


def _row_counts(path: Path) -> int:
    if not path.exists():
        return 0
    return sum(1 for line in _read_lines(path) if line.strip())


def _contract_checks() -> list[dict[str, Any]]:
    section = ""
    items: list[dict[str, Any]] = []
    for line in _read_lines(ROOT / "docs" / "PRODUCT_CONTRACT.md"):
        if line.startswith("### "):
            section = line[4:].strip()
        match = re.match(r"^- \[([ x])\] (.+)$", line)
        if not match:
            continue
        items.append({
            "section": section,
            "checked": match.group(1) == "x",
            "text": match.group(2).strip(),
        })
    return items


def _key_for_contract(index: int, section: str) -> str:
    if "6.1" in section:
        return f"P{index:02d}"
    if "6.2" in section:
        return f"E{index - 13:02d}"
    return f"M{index - 23:02d}"


def _contract_verdict(key: str, checked: bool, text: str, *,
                      evidence_rows: int, passed: int, pre_status: str) -> str:
    if key == "P01":
        return "未闭环：小白首次现场试用仍为 unknown"
    if "交付前预验收" in text or "逐条" in text:
        return (f"当前反证：pre_acceptance={pre_status}，逐项证据 {evidence_rows} 行、"
                f"通过 {passed} 条，不能按勾选认定闭环")
    if checked:
        return "机器层达成；人工签收/现场层仍受全局缺口约束"
    return "未闭环"


def _md_cell(value: Any) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def _status_label(state: str) -> str:
    return {
        "pass": "通过",
        "fail": "失败",
        "blocked": "阻塞",
        "unknown": "未知（证据不足）",
        "not_applicable": "不适用",
        "not_selected": "未纳入当前范围（非通过）",
    }.get(state, state)


def _responsibility_label(category: str) -> str:
    return {
        "engineering": "机器门禁",
        "frontend": "机器门禁（真实浏览器）",
        "comprehension": "真人走查",
        "alignment": "产品负责人对齐",
        "evidence": "机器门禁（证据审计）",
        "security": "安全专项",
        "deployment": "发布专项 / 发布授权",
        "ai_output": "AI 专项",
    }.get(category, "未分类")


def build() -> str:
    contract = _contract_checks()
    plan = json.loads((ROOT / "docs" / "closure_plan.json").read_text(encoding="utf-8"))
    acc_path = ROOT / "ops" / "truth" / "acceptance.jsonl"
    ledger_path = ROOT / "ops" / "truth" / "ledger.jsonl"
    acc_latest = _latest_by_id(acc_path)
    ledger_latest = _latest_by_id(ledger_path)
    evidence_version = acceptance_evidence.expected_version(ROOT)
    full_scope = {**pre_acceptance.full_scope(), "expected_version": evidence_version}
    pre = pre_acceptance.evaluate(ROOT, full_scope)
    pre_by_id = {item["id"]: item for item in pre["items"]}

    pending = {"todo", "wip", "blocked"}
    human_open = [row for row in acc_latest.values()
                  if row.get("needs_human") and row.get("status") in pending]
    machine_open = [row for row in acc_latest.values()
                    if not row.get("needs_human") and row.get("status") in pending]
    status_counts: dict[str, int] = {}
    for row in acc_latest.values():
        status = str(row.get("status") or "unknown")
        status_counts[status] = status_counts.get(status, 0) + 1
    ledger_open = [row for row in ledger_latest.values()
                   if row.get("status") in {"open", "doing", "awaiting_human"}]

    pre_states: dict[str, int] = {}
    for item in pre["items"]:
        state = item["state"]
        pre_states[state] = pre_states.get(state, 0) + 1
    not_selected = len(acceptance_dictionary.ITEMS) - len(pre["items"])
    evidence_path = ROOT / "ops" / "truth" / "pre_acceptance.jsonl"
    evidence_rows = _row_counts(evidence_path)
    evidence_state = "存在" if evidence_path.exists() else "不存在"

    lines: list[str] = []
    lines.append("# 全量 PRD 逐项实现闭环审计")
    lines.append("")
    lines.append(f"> 生成时间：{time.strftime('%Y-%m-%dT%H:%M:%S%z')}")
    lines.append("> 权威源：`docs/PRODUCT_CONTRACT.md`、`docs/PRE_ACCEPTANCE_STANDARD.md`、"
                 "`docs/closure_plan.json`、`ops/truth/*.jsonl`、当前 `pre_acceptance` 判定。")
    lines.append("")
    lines.append("## 结论先行")
    lines.append("")
    lines.append("- **不能宣称全量 PRD 100% 闭环生效。** 机器发布判据 5/5、九阶段施工计划全 done，"
                 "只证明工程链和发布一致性；不等于逐项预验收通过、人工签收完成或现场可用。")
    lines.append(f"- 产品契约共 {len(contract)} 条：产品级 13 条中第 1 条仍 unknown，"
                 "工程级 10 条与 PM 质量 9 条在文本上勾选，但其中「通知用户前逐项预验收 pass」"
                 f"被当前 `pre_acceptance={pre['status']}` 反证。")
    lines.append(f"- 预验收字典共 {len(acceptance_dictionary.ITEMS)} 条；当前纳入范围 "
                 f"{len(pre['items'])} 条（未纳入 {not_selected} 条），证据版本锚点 "
                 f"`{evidence_version or '空'}`，逐项证据文件 `ops/truth/pre_acceptance.jsonl` {evidence_state}"
                 f"（{evidence_rows} 行），状态为 {pre['status']}：通过 {pre.get('passed', 0)} 条、"
                 f"unknown {pre.get('unknown', 0)} 条。未纳入项不能算通过。")
    lines.append(f"- 验收台账按同 id 收敛：原始 {_row_counts(acc_path)} 行、唯一 id "
                 f"{len(acc_latest)} 条；状态计数 {json.dumps(status_counts, ensure_ascii=False)}。"
                 f"人工待签 {len(human_open)} 条，机器 open {len(machine_open)} 条。")
    lines.append(f"- 问题台账仍开：{len(ledger_open)} 条；其中 L-0020 是「完整可对外顺畅产品」诉求，"
                 "L-0021 是「面板真实运行和信息承载量」诉求，L-0019 是面板自然语言入口人工待确认。")
    lines.append("- 官方 ChatGPT 登录 / 原生 remote-control 配对仍未闭环；当前主档是自有 API key，"
                 "不能替用户切登录或重启常驻服务。小白用户首次现场试用仍 unknown，发布动作未拍板。")
    lines.append("")
    lines.append("## 一、产品契约逐项比对")
    lines.append("")
    lines.append("「契约勾选」是 PRD 文本状态；「当前闭环判定」以本轮权威源为准。"
                 "两者冲突时，本报告按当前证据写未闭环。")
    lines.append("")
    lines.append("| 编号 | 分组 | 契约预期 | 契约勾选 | 当前闭环判定 |")
    lines.append("| --- | --- | --- | --- | --- |")
    for index, item in enumerate(contract, 1):
        key = _key_for_contract(index, item["section"])
        verdict = _contract_verdict(
            key, item["checked"], item["text"],
            evidence_rows=evidence_rows,
            passed=pre.get("passed", 0),
            pre_status=pre["status"])
        lines.append(f"| {key} | {_md_cell(item['section'])} | {_md_cell(item['text'])} | "
                     f"{'是' if item['checked'] else '否'} | {_md_cell(verdict)} |")
    lines.append("")
    lines.append("## 二、九阶段施工计划逐项比对")
    lines.append("")
    lines.append("九阶段 `status=done` 只证明计划内门禁在计划完成时通过。"
                 "阶段 done 不覆盖后续新增的预验收逐项证据缺口、人工签收和发布动作。")
    lines.append("")
    lines.append("| 阶段 | 标题 | 计划状态 | 门禁 | 当前判定 |")
    lines.append("| --- | --- | --- | --- | --- |")
    for stage in plan.get("stages", []):
        lines.append(f"| {_md_cell(stage.get('id'))} | {_md_cell(stage.get('title'))} | "
                     f"{_md_cell(stage.get('status'))} | {_md_cell(stage.get('gate'))} | "
                     "工程层 done；不覆盖逐项预验收/人工签收/发布 |")
    lines.append("")
    lines.append("## 三、预验收字典 113 条逐项判定")
    lines.append("")
    lines.append(f"当前 `pre_acceptance.evaluate()`（全量 113 条，expected_version="
                 f"`{evidence_version or '空'}`）：status=`{pre['status']}`，"
                 f"label=`{pre['label']}`，纳入 {pre['total']} 条，"
                 f"selected categories={', '.join(c['id'] for c in pre['categories'])}。"
                 "专项类别已纳入同一版本判定；未取得对应证据的项仍按 unknown 处理。")
    lines.append("")
    lines.append("逐项统计：" + json.dumps({
        "total_dictionary": len(acceptance_dictionary.ITEMS),
        "selected": len(pre["items"]),
        "not_selected": not_selected,
        "selected_states": pre_states,
    }, ensure_ascii=False))
    lines.append("")
    responsibility_counts: dict[str, dict[str, int]] = {}
    for item in pre["items"]:
        label = _responsibility_label(item["category"])
        counts = responsibility_counts.setdefault(label, {
            "total": 0, "pass": 0, "unknown": 0, "fail": 0, "not_applicable": 0,
        })
        counts["total"] += 1
        state = item["state"]
        if state in ("pass", "unknown", "not_applicable"):
            counts[state] += 1
        elif state in ("fail", "blocked"):
            counts["fail"] += 1
    lines.append("按责任类型汇总：")
    lines.append("")
    lines.append("| 责任类型 | 总数 | 通过 | 未知 | 失败 | 不适用 |")
    lines.append("| --- | ---: | ---: | ---: | ---: | ---: |")
    for label, counts in responsibility_counts.items():
        lines.append(f"| {_md_cell(label)} | {counts['total']} | {counts['pass']} | "
                     f"{counts['unknown']} | {counts['fail']} | {counts['not_applicable']} |")
    lines.append("")
    for category in acceptance_dictionary.CATEGORIES:
        lines.append(f"### {category}")
        lines.append("")
        lines.append("| 编号 | 预期 | 验收方法 | 当前实现/证据 | 必需证据 | "
                     "缺失证据 | 当前状态 | 责任类型 |")
        lines.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
        for spec in acceptance_dictionary.ITEMS:
            if spec["category"] != category:
                continue
            item = pre_by_id.get(spec["id"])
            if item is None:
                state = "not_selected"
                evidence = []
                missing = list(spec["evidence_required"])
                reason = "未纳入当前验收范围"
            else:
                state = item["state"]
                evidence = item.get("evidence") or []
                missing = item.get("missing_evidence") or []
                reason = str(item.get("reason") or "").strip()
            current_version_only = bool(missing) and any(
                gap in {"version", "version_mismatch", "fixture_only"} for gap in missing)
            if current_version_only:
                current = "当前版本无逐项证据"
                if reason:
                    current += "；" + reason
                if evidence:
                    current += "；旧证据：" + ", ".join(evidence)
            else:
                current = (reason + "；" if reason else "") + (
                    "已取得：" + ", ".join(evidence) if evidence else "当前版本无逐项证据")
            lines.append(
                f"| {spec['id']} | {_md_cell(spec['title'])} | "
                f"{_md_cell(spec['method'])} | {_md_cell(current)} | "
                f"{_md_cell(', '.join(spec['evidence_required']))} | "
                f"{_md_cell(', '.join(missing) if missing else '无')} | "
                f"{_md_cell(_status_label(state))} | "
                f"{_md_cell(_responsibility_label(spec['category']))} |")
        lines.append("")
    lines.append("## 四、当前台账开放项")
    lines.append("")
    lines.append("### 验收台账：人工待签")
    lines.append("")
    lines.append("| 编号 | 状态 | 标题 |")
    lines.append("| --- | --- | --- |")
    for row in sorted(human_open, key=lambda r: str(r.get("id"))):
        lines.append(f"| {_md_cell(row.get('id'))} | {_md_cell(row.get('status'))} | "
                     f"{_md_cell(row.get('title'))} |")
    lines.append("")
    lines.append("### 验收台账：机器 open")
    lines.append("")
    if machine_open:
        lines.append("| 编号 | 状态 | 标题 |")
        lines.append("| --- | --- | --- |")
        for row in sorted(machine_open, key=lambda r: str(r.get("id"))):
            lines.append(f"| {_md_cell(row.get('id'))} | {_md_cell(row.get('status'))} | "
                         f"{_md_cell(row.get('title'))} |")
    else:
        lines.append("无。历史门禁预跑/探针项按误登记标为 `void`，不是 `verified`；历史行保留。")
    lines.append("")
    lines.append("### 问题台账开放项")
    lines.append("")
    lines.append("| 编号 | 状态 | 类型 | 标题 |")
    lines.append("| --- | --- | --- | --- |")
    for row in sorted(ledger_open, key=lambda r: str(r.get("id"))):
        lines.append(f"| {_md_cell(row.get('id'))} | {_md_cell(row.get('status'))} | "
                     f"{_md_cell(row.get('kind'))} | {_md_cell(row.get('title'))} |")
    lines.append("")
    lines.append("## 五、本轮现场证据")
    lines.append("")
    lines.append("```text")
    lines.append("python3 /Users/danta/plugins/codex-autopilot/releases/0.6.0-preview.152/ops/product_eval.py")
    lines.append("OK   1 装得上  安装版本 0.6.0-preview.152")
    lines.append("OK   2 跑得起来  常驻守护       OK（pid 16080，绑定 /Users/danta/.newmax/workspace/autopilot-resolve-prepare）")
    lines.append("OK   3 服务对象对  绑定 /Users/danta/.newmax/workspace/autopilot-resolve-prepare；期望 /Users/danta/.newmax/workspace/autopilot-resolve-prepare")
    lines.append("OK   4 有效  首问闭环率 84.2%（16/19 已闭环）")
    lines.append("OK   5 一致可回滚  安装 0.6.0-preview.152 / 缓存 0.6.0-preview.152 / 本地主干 49cc7aed / 远端主干 d5254262")
    lines.append("阴性对照  8/8 条判据确认能变红")
    lines.append("结论  可以对外（5/5 通过）")
    lines.append("```")
    lines.append("")
    lines.append("这条证据只覆盖装得上、跑得起来、服务对象对、有效、一致可回滚；"
                 "它不能替代 113 条逐项预验收、9 条人工待签、官方登录配对和发布决策。")
    lines.append("")
    lines.append("## 六、还差什么工作")
    lines.append("")
    lines.append(f"1. 给 {len(acceptance_dictionary.ITEMS)} 条预验收项补真实逐项证据，并按 `acceptance_dictionary.py` 要求的证据类型绑定当前版本；"
                 "安全、发布、AI 输出专项要么显式纳入并给证据，要么按标准写明不适用的理由和版本证据。")
    lines.append("2. 让用户签收人工待签项：菜单栏 Companion、面板首屏、跨应用入口、真实需求端到端、"
                 "提醒与决策入口、面板注意力/信息密度/完成感、现场短选区断流。")
    lines.append("3. 关闭 L-0020、L-0021，并把 L-0019 的人工入口判断翻牌；这些不能由机器代签。")
    lines.append("4. 完成首次小白用户现场试用：安装一次、新开会话、一句话开始，能看到加载和下一步。")
    lines.append("5. 若需要官方原生派活，由用户决定是否切到 ChatGPT 登录并完成 remote-control 配对；"
                 "当前自有 API key 档保持只读历史，不能派活。")
    lines.append("6. 发布动作单独拍板。机器 5/5 是发布就绪判据，不是实际发布，也不是完整愿景对外 Beta。")
    lines.append("")
    lines.append("## 七、复核命令")
    lines.append("")
    lines.append("```bash")
    lines.append("python3 ops/build_full_prd_audit.py")
    lines.append("python3 ops/pre_acceptance.py show --full")
    lines.append("python3 /Users/danta/plugins/codex-autopilot/releases/0.6.0-preview.152/ops/product_eval.py")
    lines.append("```")
    lines.append("")
    return "\n".join(lines) + "\n"


def main() -> int:
    out = ROOT / "docs" / "FULL_PRD_CLOSURE_AUDIT.md"
    out.write_text(build(), encoding="utf-8")
    print(f"已生成 {out.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
