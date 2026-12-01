#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""证据采集器回归：只绑定显式标准，并保留 provenance。"""

import json
import subprocess
import sys
import tempfile
from pathlib import Path

OPS = Path(__file__).resolve().parent
sys.path.insert(0, str(OPS))
import acceptance_evidence
import pre_acceptance


def check(label, condition):
    if not condition:
        raise AssertionError(label)
    print("  PASS", label)


def main():
    with tempfile.TemporaryDirectory(prefix="autopilot-evidence-") as tmp:
        root = Path(tmp)
        (root / ".git").mkdir()
        result = acceptance_evidence.run_check(
            root, ["FE-012"], [sys.executable, "-c", "print('real gate')"])
        row = result["items"][0]
        check("真实命令通过才记录 pass", row["status"] == "pass")
        check("记录当前 cwd", row["cwd"] == str(root.resolve()))
        check("记录退出码", row["exit_code"] == 0)
        check("记录标准编号", row["item_id"] == "FE-012")
        check("不会伪造截图和浏览器证据", row["evidence_types"] == ["command", "result", "version"])
        check("无 git commit 时不伪造版本", row["version"] == "")
        check("没有版本不能被判定为 pass", pre_acceptance.evaluate(root)["status"] == "unknown")
        failed = acceptance_evidence.run_check(
            root, ["FE-012"], [sys.executable, "-c", "raise SystemExit(7)"])
        check("失败命令追加 fail", failed["items"][0]["status"] == "fail")
        rows = [json.loads(x) for x in (root / "ops" / "truth" / "pre_acceptance.jsonl").read_text().splitlines()]
        check("失败证据没有覆盖历史", len(rows) == 2)
        check("未知状态仍阻断用户", pre_acceptance.evaluate(root)["notify_user"] is False)

    with tempfile.TemporaryDirectory(prefix="autopilot-version-") as tmp:
        root = Path(tmp)
        git = ["git", "-C", str(root)]
        subprocess.run(git + ["init", "-q"], check=True)
        subprocess.run(git + ["config", "user.name", "test"], check=True)
        subprocess.run(git + ["config", "user.email", "test@example.com"], check=True)
        (root / "delivery.py").write_text("print('delivery')\n", encoding="utf-8")
        subprocess.run(git + ["add", "delivery.py"], check=True)
        subprocess.run(git + ["commit", "-qm", "delivery"], check=True)

        explicit = acceptance_evidence.record_result(
            root, "FE-001", status="pass", command=["true"], returncode=0,
            evidence_types=["command", "result", "version"], version="anchor-commit")
        check("显式版本覆盖 HEAD 读取", explicit["version"] == "anchor-commit")

        head = subprocess.run(
            git + ["rev-parse", "HEAD"],
            capture_output=True, text=True, check=True).stdout.strip()
        check("显式空版本不会读取 HEAD", acceptance_evidence.record_result(
            root, "FE-001", status="pass", command=["true"], returncode=0,
            version="")["version"] == "")
        check("默认版本读取 HEAD", acceptance_evidence.record_result(
            root, "FE-001", status="pass", command=["true"], returncode=0)["version"] == head)

        delivery_commit = acceptance_evidence.expected_version(root)
        check("交付代码提交成为版本锚点", delivery_commit == head)

        ledger = root / "ops" / "truth" / "pre_acceptance.jsonl"
        ledger.parent.mkdir(parents=True, exist_ok=True)
        ledger.write_text(ledger.read_text(encoding="utf-8") + "# chore(truth)\n",
                          encoding="utf-8")
        subprocess.run(git + ["add", "ops/truth/pre_acceptance.jsonl"], check=True)
        subprocess.run(git + ["commit", "-qm", "chore(truth)"], check=True)
        check("台账提交不前进证据版本",
              acceptance_evidence.expected_version(root) == delivery_commit)
        check("台账提交确实改变了 HEAD",
              subprocess.run(git + ["rev-parse", "HEAD"],
                             capture_output=True, text=True, check=True).stdout.strip() != head)
    print("acceptance-evidence: PASS")


if __name__ == "__main__":
    main()
