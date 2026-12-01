#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""验收管家的交付前预验收闸。

人工验收不是第一道测试。这个模块把「是否已经值得打扰用户」收敛成一份
可审计的质量包：工程闭环、真实前端、用户可理解性、PRD/预期对齐和证据审计
五类基础证据必须明确通过；安全、发布、AI 输出三类专项只在动态范围选中时
追加。任一项失败或取不到，都只能停在 ``blocked``/``unknown``。

模块只读消费已有证据，不替代具体门禁，也不把截图本身当成通过证据。这样
既能复用项目已有的测试和浏览器门禁，也不会因为新增一层投影而制造第二套
真相台账。
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import acceptance_dictionary


CHECKS = (
    {
        "id": "engineering",
        "title": "工程与后端链路",
        "reason": "实现、接口、数据、权限、错误和回滚必须先由机器验收。",
        "required_evidence": ("machine", "backend", "integration", "rollback"),
    },
    {
        "id": "frontend",
        "title": "前端视觉与交互",
        "reason": "真实页面必须完成加载、交互、响应、错误和多视口检查，不能只看源码或 fixture。",
        "required_evidence": ("browser", "screenshot", "interaction", "responsive"),
    },
    {
        "id": "comprehension",
        "title": "小白用户可理解性",
        "reason": "产品负责人、设计师和第一次使用的人都应能从截图和路径看懂发生了什么、下一步是什么。",
        "required_evidence": ("comprehension", "user_walkthrough"),
    },
    {
        "id": "alignment",
        "title": "PRD 与用户预期对齐",
        "reason": "所有需求、反馈、验收标准、人工边界和未决风险必须已对齐并回写。",
        "required_evidence": ("prd", "expectations", "acceptance", "risk"),
    },
    {
        "id": "evidence",
        "title": "证据审计",
        "reason": "每条必检项必须能回到当前版本、真实入口和可复核现场。",
        "required_evidence": ("evidence", "version", "provenance"),
    },
    {
        "id": "security",
        "title": "安全与权限专项",
        "reason": "权限、密钥、敏感数据和越权路径必须有真实命令或入口证据，不能靠基础门禁代替。",
        "required_evidence": ("command", "result", "security_scan", "version"),
    },
    {
        "id": "deployment",
        "title": "发布与恢复专项",
        "reason": "发布、灰度、回滚和生产健康必须有当前版本的可复核证据。",
        "required_evidence": ("command", "result", "deployment", "health_check", "version"),
    },
    {
        "id": "ai_output",
        "title": "AI 输出质量专项",
        "reason": "模型输出必须有结构、事实性、来源和降级证据。",
        "required_evidence": ("command", "result", "source_trace", "ai_output", "version"),
    },
)

_CHECK_IDS = {item["id"] for item in CHECKS}
# 旧项目没有 acceptance_scope.json 时只保留原有五类基础门禁。
# 专项门禁必须由当前任务显式选中，不能因为新增类别就静默加到所有项目上。
_DEFAULT_SCOPE = ("engineering", "frontend", "comprehension", "alignment", "evidence")


def full_scope() -> dict[str, Any]:
    """返回全量审计范围；供需要逐项核对全部 113 条的调用方显式使用。"""
    return {"status": "full", "selected_checks": sorted(_CHECK_IDS)}


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _text(value: Any) -> str:
    return str(value or "").strip()


def _rows(root: Path) -> list[dict[str, Any]]:
    path = root / "ops" / "truth" / "pre_acceptance.jsonl"
    if not path.exists():
        return []
    result = []
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                result.append(json.loads(line))
    except (OSError, json.JSONDecodeError):
        return []
    return [row for row in result if isinstance(row, dict)]


def _scope_path(root: Path) -> Path:
    return Path(root) / "ops" / "truth" / "acceptance_scope.json"


def _read_scope(root: Path) -> dict[str, Any] | None:
    path = _scope_path(root)
    if not path.exists():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"status": "invalid", "reason": "acceptance_scope.json 无法读取或不是合法 JSON"}
    if not isinstance(value, dict):
        return {"status": "invalid", "reason": "acceptance_scope.json 顶层必须是对象"}
    return value


def _selected_ids(root: Path, scope: dict[str, Any] | None = None) -> tuple[set[str], dict[str, Any]]:
    """动态范围必须显式列出 selected_checks，未知项不得静默回退。"""
    selected = scope if scope is not None else _read_scope(root)
    if selected is None:
        return set(_DEFAULT_SCOPE), {"status": "legacy-default", "selected_checks": list(_DEFAULT_SCOPE)}
    if selected.get("status") == "invalid":
        return set(), selected
    ids = selected.get("selected_checks")
    if not isinstance(ids, list):
        return set(), {**selected, "status": "invalid",
                       "reason": "动态验收范围缺少 selected_checks 列表"}
    chosen = {str(item).strip() for item in ids if str(item).strip()}
    unknown = sorted(chosen - _CHECK_IDS)
    if unknown:
        return set(), {**selected, "status": "invalid",
                       "reason": f"动态验收范围包含未知检查项: {', '.join(unknown)}"}
    if chosen:
        # provenance 是所有实际验收包的横切门禁，不能由调用方漏传后降低证据标准。
        chosen.add("evidence")
    return chosen, {**selected, "status": selected.get("status") or "selected_checks"}


def latest(root: Path) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    for row in _rows(root):
        check_id = _text(row.get("check_id"))
        if check_id in _CHECK_IDS:
            result[check_id] = row
    return result


def _evidence_types(row: dict[str, Any]) -> set[str]:
    values = row.get("evidence_types") or row.get("evidence") or []
    if isinstance(values, str):
        values = [values]
    return {_text(value).lower() for value in values if _text(value)}


def _check_view(spec: dict[str, Any], row: dict[str, Any] | None) -> dict[str, Any]:
    row = row or {}
    status = _text(row.get("status")).lower() or "unknown"
    types = _evidence_types(row)
    required = set(spec["required_evidence"])
    missing = sorted(required - types)
    if status == "pass" and not missing:
        state = "pass"
    elif status in ("fail", "blocked"):
        state = "blocked"
    else:
        state = "unknown"
    return {
        "id": spec["id"],
        "title": spec["title"],
        "reason": spec["reason"],
        "state": state,
        "status": status,
        "required_evidence": sorted(required),
        "evidence_types": sorted(types),
        "missing": missing,
        "summary": _text(row.get("summary")) or ("证据齐全" if state == "pass" else "尚未形成可交付证据"),
        "commands": row.get("commands") or [],
        "artifacts": row.get("artifacts") or [],
        "updated_at": _text(row.get("updated_at")),
    }


def evaluate(root: Path, scope: dict[str, Any] | None = None) -> dict[str, Any]:
    """只评估本次适用类别；没有范围文件时兼容旧的全量逐项门禁。"""
    selected_ids, scope_info = _selected_ids(Path(root), scope)
    if scope_info.get("status") == "invalid":
        return {"status": "blocked", "label": "验收管家：动态验收范围无效，先修正范围，不通知你验收",
                "checks": [], "categories": [], "items": [], "passed": 0, "failed": 0,
                "unknown": 0, "not_applicable": 0, "total": 0, "notify_user": False,
                "scope": scope_info,
                "policy": "动态验收范围无法解释时不得静默回退到全量或宣称通过。"}
    rows = latest(Path(root))
    item_rows: dict[str, dict[str, Any]] = {}
    for row in _rows(Path(root)):
        item_id = _text(row.get("item_id"))
        if item_id in acceptance_dictionary.BY_ID:
            item_rows[item_id] = row
    expected_version = _text(scope_info.get("expected_version"))
    all_items = [acceptance_dictionary.evaluate_item(
        spec, item_rows.get(spec["id"]), expected_version=expected_version)
        for spec in acceptance_dictionary.ITEMS]
    items = [item for item in all_items if item["category"] in selected_ids]
    categories = []
    for category in acceptance_dictionary.CATEGORIES:
        subset = [item for item in items if item["category"] == category]
        categories.append({
            "id": category,
            "title": next((c["title"] for c in CHECKS if c["id"] == category), category),
            "required": len([x for x in subset if x["required"]]),
            "passed": len([x for x in subset if x["state"] == "pass"]),
            "failed": len([x for x in subset if x["state"] in ("fail", "blocked")]),
            "unknown": len([x for x in subset if x["state"] == "unknown"]),
            "not_applicable": len([x for x in subset if x["state"] == "not_applicable"]),
        })
    scope_review = scope_info.get("status") == "needs_review"
    unmapped_risks = scope_info.get("unmapped_risks") or []
    unmapped_risk_present = bool(unmapped_risks)
    if not items:
        state = "blocked" if (scope_review or unmapped_risk_present) else "ready"
        label = ("验收管家：动态范围存在未映射风险，先补门禁或明确风险处理"
                 if (scope_review or unmapped_risk_present) else "验收管家：本次没有适用的预验收项")
    elif not item_rows:
        state = "unknown"
        label = "验收管家：逐项自检尚未完成，不通知你验收"
    elif any(item["state"] in ("fail", "blocked") for item in items):
        state = "blocked"
        label = "验收管家：有逐项失败，先返修，不通知你验收"
    elif any(item["state"] == "unknown" for item in items):
        state = "unknown"
        label = "验收管家：有逐项缺证据或未判定，不通知你验收"
    else:
        state = "ready"
        label = "验收管家：所有适用必检项通过，可以通知你验收"
    # 未映射风险是硬阻塞：即使调用方把 scope.status 写成 ready，或逐项证据
    # 只到 unknown，都不能进入用户验收台。N/A 也要有执行证据，不能隐式放行。
    if (scope_review or unmapped_risk_present) and state in ("ready", "unknown"):
        state = "blocked"
        label = "验收管家：动态范围存在未映射风险，先补门禁或明确风险处理"
    passed = sum(item["state"] == "pass" for item in items)
    return {
        "status": state,
        "label": label,
        "checks": categories,
        "categories": categories,
        "items": items,
        "passed": passed,
        "failed": sum(item["state"] in ("fail", "blocked") for item in items),
        "unknown": sum(item["state"] == "unknown" for item in items),
        "not_applicable": sum(item["state"] == "not_applicable" for item in items),
        "total": len(items),
        "notify_user": state == "ready",
        "scope": scope_info,
        "unmapped_risks": unmapped_risks,
        "unmapped_risk_count": len(unmapped_risks),
        "policy": "本次适用的必检项逐条 pass 且没有未映射风险后才进入用户验收；截图是复核附件，不是自检替代品。",
    }


def record(root: Path, check_id: str, status: str, evidence_types: list[str],
           summary: str = "", commands: list[str] | None = None,
           artifacts: list[str] | None = None, *, item_id: str | None = None,
           version: str = "", reason: str = "") -> dict[str, Any]:
    """追加一条逐项预验收证据；旧 check_id 仍保留供迁移期兼容。"""
    check_id = _text(check_id)
    status = _text(status).lower()
    if check_id not in _CHECK_IDS:
        raise ValueError(f"unknown pre-acceptance check: {check_id}")
    if status not in {"pass", "fail", "blocked", "unknown"}:
        raise ValueError(f"invalid pre-acceptance status: {status}")
    row = {
        "check_id": check_id,
        "item_id": item_id or "",
        "status": status,
        "evidence_types": sorted({_text(value).lower() for value in evidence_types if _text(value)}),
        "summary": _text(summary),
        "commands": commands or [],
        "artifacts": artifacts or [],
        "updated_at": _now(),
    }
    if version:
        row["version"] = version
    if reason:
        row["reason"] = reason
    path = Path(root) / "ops" / "truth" / "pre_acceptance.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
    return row


def main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description="验收管家交付前预验收闸")
    parser.add_argument("--repo", default=".")
    parser.add_argument("command", nargs="?", choices=("show", "record"), default="show")
    parser.add_argument("check_id", nargs="?")
    parser.add_argument("status", nargs="?")
    parser.add_argument("evidence_types", nargs="*")
    parser.add_argument("--item-id", default="")
    parser.add_argument("--version", default="")
    parser.add_argument("--reason", default="")
    parser.add_argument("--full", action="store_true",
                        help="审计全部八类必检项，不回退到旧项目五类默认范围")
    args = parser.parse_args()
    root = Path(args.repo).expanduser().resolve()
    if args.command == "record":
        if not args.check_id or not args.status or not args.evidence_types:
            parser.error("record 需要 check_id status evidence_types")
        record(root, args.check_id, args.status, args.evidence_types,
               item_id=args.item_id, version=args.version, reason=args.reason)
    result = evaluate(root, full_scope() if args.full else None)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["status"] == "ready" else 1


if __name__ == "__main__":
    raise SystemExit(main())
