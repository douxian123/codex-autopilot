#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""回归：逐项证据采集器只能绑定真实覆盖的证据类型。"""

import hashlib
import json
import shutil
import sys
import tempfile
from pathlib import Path

OPS = Path(__file__).resolve().parent
ROOT = OPS.parent
sys.path.insert(0, str(OPS))

import acceptance_evidence  # noqa: E402
import collect_pre_acceptance_evidence as collector  # noqa: E402
import pre_acceptance  # noqa: E402


def check(label, condition, detail=""):
    if not condition:
        raise AssertionError(f"{label}: {detail}")
    print("  PASS", label)


def write_browser_fixture(root: Path, source_panel: Path) -> dict:
    """Create contract-shaped browser evidence without shipping dev screenshots."""
    evidence_dir = root / "docs" / "experience"
    evidence_dir.mkdir(parents=True)
    panel_dir = root / "plugin" / "ui"
    panel_dir.mkdir(parents=True)
    panel = panel_dir / "panel.html"
    shutil.copy2(source_panel, panel)
    shutil.copy2(ROOT / "docs" / "experience" / "experience-contract.json",
                 evidence_dir / "experience-contract.json")

    screenshots = []
    for name in ("host_panel-default.png", "host_panel-focus.png",
                 "minimum_viewport-default.png", "minimum_viewport-focus.png"):
        rel = f"experience-screenshots/{name}"
        target = evidence_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        data = ("fixture:" + name).encode("ascii")
        target.write_bytes(data)
        screenshots.append({
            "path": rel,
            "sha256": hashlib.sha256(data).hexdigest(),
            "bytes": len(data),
        })

    contract = json.loads(
        (evidence_dir / "experience-contract.json").read_text(encoding="utf-8"))
    checks = []
    for surface in contract.get("surfaces") or []:
        for state in contract.get("states") or []:
            if not (state.get("applicable") and state.get("evidence_required")):
                continue
            for name in contract.get("machine_checks") or []:
                checks.append({
                    "viewport": surface,
                    "state": state["name"],
                    "name": name,
                    "status": "pass",
                    "details": None,
                    "text_length": 500,
                    "source": "chrome-cdp-rendered-panel",
                })
            checks.append({
                "viewport": surface,
                "state": state["name"],
                "name": "console-clean",
                "status": "pass",
                "details": None,
                "text_length": 500,
                "source": "chrome-cdp-runtime-log-network",
            })

    evidence = {
        "schema_version": "1",
        "source": "chrome-cdp",
        "browser": "Chrome/140.0.0.0",
        "panel_sha256": hashlib.sha256(panel.read_bytes()).hexdigest(),
        "contract_sha256": hashlib.sha256(
            (evidence_dir / "experience-contract.json").read_bytes()).hexdigest(),
        "checks": checks,
        "screenshots": screenshots,
        "browser_findings": [],
        "summary": {"ok": True, "passed": len(checks), "expected": len(checks)},
    }
    (evidence_dir / "experience-evidence.json").write_text(
        json.dumps(evidence, ensure_ascii=False), encoding="utf-8")
    return evidence


def main():
    rows = collector.plan()
    check("每条绑定都有字典标准", all(row["category"] for row in rows))
    check("每条绑定的证据类型覆盖字典要求",
          all(not row["missing_evidence"] for row in rows),
          [row for row in rows if row["missing_evidence"]])

    signed = {row["item_id"] for row in rows}
    check("不代签小白走查", not any(item.startswith("UX-") for item in signed))
    check("不代签 PRD 对齐", not any(item.startswith("PRD-") for item in signed))
    check("不代签安全专项", not any(item.startswith("SEC-") for item in signed))
    check("不代签发布专项", not any(item.startswith("DEP-") for item in signed))
    check("不代签 AI 输出专项", not any(item.startswith("AIO-") for item in signed))
    check("浏览器只绑定真实覆盖的少量 FE 项",
          signed & {row["item_id"] for row in rows if row["category"] == "frontend"}
          == {"FE-001", "FE-003", "FE-004", "FE-025", "FE-026"})

    current_version = collector._expected_version(ROOT)
    check("采集器读取交付版本锚点",
          current_version == acceptance_evidence.expected_version(ROOT)
          and bool(current_version) and len(current_version) >= 7,
          current_version)
    scope = collector._acceptance_scope("current-commit")
    check("采集 scope 绑定当前验收版本",
          scope.get("expected_version") == "current-commit"
          and set(scope.get("selected_checks") or []) == set(pre_acceptance._CHECK_IDS),
          scope)

    with tempfile.TemporaryDirectory(prefix="collect-pre-acceptance-") as tmp:
        root = Path(tmp)
        spec = pre_acceptance.acceptance_dictionary.BY_ID["ENG-004"]
        pre_acceptance.record(root, "engineering", "pass",
                              list(spec["evidence_required"]),
                              item_id=spec["id"], version="old-commit",
                              summary="旧版本总闸证据")
        stale = pre_acceptance.evaluate(root, scope)
        stale_item = next(item for item in stale["items"] if item["id"] == spec["id"])
        check("旧版本证据在采集 scope 下不算通过", stale_item["state"] == "unknown",
              stale_item)
        source_panel = ROOT / "plugin" / "ui" / "panel.html"
        if not source_panel.is_file():
            source_panel = ROOT / "ui" / "panel.html"
        source_evidence = write_browser_fixture(root, source_panel)
        evidence_path = root / "docs" / "experience" / "experience-evidence.json"
        valid = collector.validate_browser_evidence(root)
        check("当前真实浏览器证据可验证", bool(valid.get("summary", {}).get("ok")))

        broken = json.loads(json.dumps(source_evidence))
        target = next(item for item in broken["checks"] if item.get("name") == "console-clean")
        target["details"] = ["fake console error"]
        evidence_path.write_text(json.dumps(broken, ensure_ascii=False), encoding="utf-8")
        try:
            collector.validate_browser_evidence(root)
            raise AssertionError("console-clean 有错误时不能通过")
        except RuntimeError as exc:
            check("console-clean 发现错误时拒绝绑定 FE 项", "console-clean" in str(exc))

    with tempfile.TemporaryDirectory(prefix="collect-version-") as tmp:
        root = Path(tmp)
        scope = collector._acceptance_scope("anchor-commit")
        original_run = collector._run
        original_validate = collector.validate_browser_evidence
        collector._run = lambda _root, _command: (0, "", "")
        collector.validate_browser_evidence = lambda _root: {
            "summary": {"passed": 1, "expected": 1},
            "screenshots": [],
        }
        try:
            result = collector._collect_with_scope(root, scope, [], None)
        finally:
            collector._run = original_run
            collector.validate_browser_evidence = original_validate
        check("采集 scope 执行成功", bool(result.get("ok")), result)
        rows = [json.loads(line) for line in
                (root / "ops" / "truth" / "pre_acceptance.jsonl").read_text(encoding="utf-8").splitlines()
                if line.strip()]
        check("每条采集证据使用同一版本锚点",
              bool(rows) and all(row.get("version") == "anchor-commit" for row in rows),
              [row.get("version") for row in rows])

    print("collect-pre-acceptance-evidence: PASS")


if __name__ == "__main__":
    main()
