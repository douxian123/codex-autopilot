#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把真实门禁结果绑定到逐项预验收台账。

这里刻意不做“全量通过”的推断：每条标准只绑定它能真正证明的证据类型。
人工走查（UX）、产品对齐（PRD）、安全/发布/AI 输出专项都不在本采集器里
代签；真实浏览器证据只绑定它确实覆盖的首屏、布局、pageerror、console error
和失败请求，不把注入的代表性状态冒充实时后端数据。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

OPS = Path(__file__).resolve().parent
ROOT = OPS.parent
sys.path.insert(0, str(OPS))

import acceptance_dictionary  # noqa: E402
import acceptance_evidence  # noqa: E402
import experience_contract  # noqa: E402
import pre_acceptance  # noqa: E402


ENGINE_TYPES = ["command", "result", "version"]
BROWSER_TYPES = ["browser_assertion", "screenshot", "console_clean", "version"]
EVIDENCE_TYPES = ["evidence", "version", "provenance"]

COMMANDS: dict[str, list[str]] = {
    "selftest": [sys.executable, "ops/selftest.py"],
    "e2e": [sys.executable, "ops/test-e2e-ten-real-inputs.py"],
    "preacceptance_unit": [sys.executable, "ops/test-pre-acceptance.py"],
    "acceptance_append": [sys.executable, "ops/test-acceptance-evidence.py"],
    "acceptance_selfcheck": [sys.executable, "ops/test-acceptance-selfcheck.py"],
    "acceptance_reopen": [sys.executable, "ops/test-acceptance-close-reopen.py"],
    "experience": [sys.executable, "ops/experience_evidence.py"],
}

# (命令键, 标准编号, 证据类型, 产物, 说明)
BINDINGS: tuple[tuple[str, tuple[str, ...], list[str], list[str], str], ...] = (
    ("selftest", ("ENG-004",), ENGINE_TYPES, [],
     "总闸真实执行并通过，相关测试已跑"),
    ("e2e", ("ENG-005", "ENG-009", "ENG-011"), ENGINE_TYPES, [],
     "十条真实输入端到端：集成、写入回读、唤醒幂等"),
    ("preacceptance_unit", ("EVD-008",), EVIDENCE_TYPES, [],
     "预验收单测证明 unknown 不会被改判 pass"),
    ("acceptance_append", ("EVD-007",), EVIDENCE_TYPES, [],
     "失败证据追加保留，不被后续成功覆盖"),
    ("acceptance_selfcheck", ("EVD-013",), EVIDENCE_TYPES, [],
     "人工验收必须先有机器自验证据"),
    ("acceptance_reopen", ("EVD-014",), EVIDENCE_TYPES, [],
     "重开保留历史，不覆盖旧证据"),
    ("experience", ("FE-001", "FE-003", "FE-004", "FE-025", "FE-026"),
     BROWSER_TYPES,
     ["docs/experience/experience-evidence.json", "docs/experience/experience-screenshots"],
     "真实 Chrome CDP 首屏、布局、pageerror、console error 和失败请求检查"),
    ("experience", ("EVD-005",), EVIDENCE_TYPES,
     ["docs/experience/experience-evidence.json", "docs/experience/experience-screenshots"],
     "截图哈希与当前面板一致"),
)

SELF_BINDINGS: tuple[tuple[str, list[str]], ...] = (
    ("ENG-015", ENGINE_TYPES),
    ("EVD-003", EVIDENCE_TYPES),
    ("EVD-004", EVIDENCE_TYPES),
)


def plan() -> list[dict[str, Any]]:
    """只读预演：每条绑定都必须有字典标准且证据类型覆盖要求。"""
    rows = []
    for command_key, item_ids, evidence_types, artifacts, reason in BINDINGS:
        for item_id in item_ids:
            spec = acceptance_dictionary.BY_ID[item_id]
            missing = sorted(set(spec["evidence_required"]) - set(evidence_types))
            rows.append({
                "command_key": command_key,
                "item_id": item_id,
                "category": spec["category"],
                "evidence_types": list(evidence_types),
                "missing_evidence": missing,
                "artifacts": list(artifacts),
                "reason": reason,
            })
    for item_id, evidence_types in SELF_BINDINGS:
        spec = acceptance_dictionary.BY_ID[item_id]
        rows.append({
            "command_key": "self",
            "item_id": item_id,
            "category": spec["category"],
            "evidence_types": list(evidence_types),
            "missing_evidence": sorted(set(spec["evidence_required"]) - set(evidence_types)),
            "artifacts": ["ops/truth/pre_acceptance.jsonl"],
            "reason": "采集器把真实命令结果逐项写入台账",
        })
    return rows


def validate_browser_evidence(root: Path) -> dict[str, Any]:
    """只有真实浏览器证据完整时才允许绑定 FE 项。"""
    evidence_dir = root / "docs" / "experience"
    evidence_path = evidence_dir / "experience-evidence.json"
    contract_path = evidence_dir / "experience-contract.json"
    panel_path = root / "plugin" / "ui" / "panel.html"
    if not panel_path.exists():
        panel_path = root / "ui" / "panel.html"
    evidence = json.loads(evidence_path.read_text(encoding="utf-8"))
    contract = json.loads(contract_path.read_text(encoding="utf-8"))
    reasons = experience_contract.evaluate_machine_evidence(
        contract, evidence, root, evidence_dir)
    if reasons:
        raise RuntimeError("体验契约判定不通过：" + "; ".join(reasons))
    summary = evidence.get("summary") or {}
    if not summary.get("ok") or summary.get("passed") != summary.get("expected"):
        raise RuntimeError("浏览器证据不是完整通过：%s" % json.dumps(summary, ensure_ascii=False))
    if evidence.get("browser_findings"):
        raise RuntimeError("浏览器发现真实错误：%s" % json.dumps(
            evidence["browser_findings"][:5], ensure_ascii=False))
    screenshots = evidence.get("screenshots") or []
    if len(screenshots) < 2:
        raise RuntimeError("截图不足，不能绑定截图证据")
    for shot in screenshots:
        target = evidence_dir / str(shot.get("path") or "")
        if not target.is_file():
            raise RuntimeError("截图文件不存在：%s" % target)
        digest = hashlib.sha256(target.read_bytes()).hexdigest()
        if digest != shot.get("sha256"):
            raise RuntimeError("截图哈希不一致：%s" % target)
    if str(evidence.get("panel_sha256") or "") != experience_contract._sha256(panel_path):
        raise RuntimeError("浏览器证据的面板哈希与当前树不一致")

    checks = evidence.get("checks") or []
    for surface in contract.get("surfaces") or []:
        viewport = experience_contract.SURFACE_TO_VIEWPORT.get(surface)
        if not viewport:
            raise RuntimeError("不支持的 surface：%s" % surface)
        for state in contract.get("states") or []:
            if not (state.get("applicable") and state.get("evidence_required")):
                continue
            rows = [item for item in checks
                    if item.get("viewport") == viewport
                    and item.get("state") == state["name"]
                    and item.get("name") == "console-clean"]
            if not rows or any(item.get("status") != "pass" or item.get("details")
                               for item in rows):
                raise RuntimeError("console-clean 未覆盖 %s/%s" % (viewport, state["name"]))
    return evidence


def _record(root: Path, item_id: str, *, status: str, command: list[str],
            returncode: int, evidence_types: list[str], artifacts: list[str],
            stdout: str = "", stderr: str = "", reason: str = "") -> dict[str, Any]:
    return acceptance_evidence.record_result(
        root, item_id, status=status, command=command, returncode=returncode,
        stdout=stdout, stderr=stderr, evidence_types=evidence_types,
        artifacts=artifacts, reason=reason)


def _expected_version(root: Path) -> str:
    """绑定当前树的 HEAD，避免旧提交证据被算作当前版本通过。"""
    try:
        result = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"],
                                capture_output=True, text=True, check=False)
    except OSError:
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


def _acceptance_scope(expected_version: str) -> dict[str, Any]:
    """采集时按当前 HEAD 判定所有检查项，不修改用户范围文件。"""
    return {
        "status": "selected_checks",
        "selected_checks": sorted(pre_acceptance._CHECK_IDS),
        "expected_version": expected_version,
    }


def _run(root: Path, command: list[str]) -> tuple[int, str, str]:
    try:
        completed = subprocess.run(command, cwd=str(root), capture_output=True,
                                   text=True, check=False, timeout=1800)
        return completed.returncode, completed.stdout, completed.stderr
    except subprocess.TimeoutExpired as exc:
        return 124, str(exc.stdout or ""), str(exc.stderr or "") + "\ncommand timed out"


def collect(root: Path) -> dict[str, Any]:
    root = root.resolve()
    expected_version = _expected_version(root)
    executed: list[dict[str, Any]] = []
    valid_browser: dict[str, Any] | None = None
    if not expected_version:
        return {
            "ok": False,
            "failed_command": "version",
            "executed": executed,
            "pre_acceptance": pre_acceptance.evaluate(root),
        }
    # 采集结果必须按当前 HEAD 判定；不把旧版本证据混进本次验收。
    return _collect_with_scope(
        root, _acceptance_scope(expected_version), executed, valid_browser)


def _collect_with_scope(root: Path, scope: dict[str, Any],
                        executed: list[dict[str, Any]],
                        valid_browser: dict[str, Any] | None) -> dict[str, Any]:
    for command_key, item_ids, evidence_types, artifacts, reason in BINDINGS:
        command = COMMANDS[command_key]
        returncode, stdout, stderr = _run(root, command)
        ok = returncode == 0
        if command_key == "experience" and ok:
            try:
                valid_browser = validate_browser_evidence(root)
            except Exception as exc:  # 证据不可信时必须记成失败
                ok = False
                stderr = (stderr + "\n" + str(exc)).strip()
        effective_rc = 0 if ok else (returncode or 1)
        effective_reason = reason
        if command_key == "experience" and ok and valid_browser is not None:
            summary = valid_browser.get("summary") or {}
            effective_reason = (
                "%s；%s/%s 断言，截图 %d 张，零浏览器错误" % (
                    reason, summary.get("passed"), summary.get("expected"),
                    len(valid_browser.get("screenshots") or [])))
        for item_id in item_ids:
            _record(root, item_id,
                    status="pass" if ok else "fail",
                    command=command, returncode=effective_rc,
                    evidence_types=evidence_types, artifacts=artifacts,
                    stdout=stdout, stderr=stderr, reason=effective_reason)
        executed.append({"command_key": command_key, "ok": ok, "returncode": effective_rc})
        if not ok:
            return {
                "ok": False,
                "failed_command": command_key,
                "executed": executed,
                "pre_acceptance": pre_acceptance.evaluate(root, scope),
            }

    self_command = [sys.executable, "ops/collect_pre_acceptance_evidence.py"]
    for item_id, evidence_types in SELF_BINDINGS:
        _record(root, item_id, status="pass", command=self_command, returncode=0,
                evidence_types=evidence_types,
                artifacts=["ops/truth/pre_acceptance.jsonl"],
                reason="采集器把真实命令结果逐项写入台账，含版本、命令、cwd 和退出码")

    result = pre_acceptance.evaluate(root, scope)
    return {
        "ok": True,
        "executed": executed,
        "pre_acceptance": {
            "status": result["status"],
            "label": result["label"],
            "passed": result["passed"],
            "unknown": result["unknown"],
            "not_applicable": result["not_applicable"],
            "total": result["total"],
        },
        "signed_item_ids": [row["item_id"] for row in plan()],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="采集真实证据并逐项写入预验收台账")
    parser.add_argument("--repo", default=os.environ.get("KG_REPO", "."))
    parser.add_argument("--plan", action="store_true", help="只预演绑定，不跑门禁、不写台账")
    args = parser.parse_args(argv)
    root = Path(args.repo).expanduser().resolve()
    if args.plan:
        rows = plan()
        bad = [row for row in rows if row["missing_evidence"]]
        print(json.dumps({"rows": rows, "invalid": bad}, ensure_ascii=False, indent=2))
        return 1 if bad else 0
    result = collect(root)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
