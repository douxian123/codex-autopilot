#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""回归：失败门禁预跑不能变成机器 todo。

根因（2026-12-03 实测）：`kgctl gate <分支>` 在体验契约人工证据未确认时
返回 1，却把「门禁预跑（未落盘）」写成 needs_human=false + status=todo。
下一轮 `test-full-prd-audit.py` 把它当成未闭环机器项，连其他分支的
`kgctl land` 也被同一条审计挡住——失败预跑自己把自己变成了全局阻塞。

本门禁锁住修复：失败预跑必须写 void，证据保留；note 明说 void 不等于
verified；`truthctl add acceptance` 必须接住这条 note，不能把约束写一半。
"""

from __future__ import annotations

from pathlib import Path

OPS = Path(__file__).resolve().parent


def check(label: str, cond: bool, detail: str = "") -> None:
    if cond:
        print(f"  PASS  {label}")
    else:
        raise AssertionError(f"{label}: {detail}")


def function_body(path: Path, name: str) -> str:
    src = path.read_text(encoding="utf-8")
    start = src.index(f"def {name}(")
    end = src.index("\ndef ", start + 1)
    return src[start:end]


gate = function_body(OPS / "kgctl.py", "cmd_gate")
truth = function_body(OPS / "truthctl.py", "cmd_add")

check("失败门禁预跑写 void 而不是机器 todo",
      'KG_TRUTH_STATUS="verified" if ok else "void"' in gate
      and 'KG_TRUTH_STATUS="verified" if ok else "todo"' not in gate)
check("失败预跑保留 void 不等于 verified 的说明",
      "KG_TRUTH_NOTE" in gate and "void 不等于 verified" in gate)

acceptance_branch = truth[
    truth.index("elif t == 'acceptance':"):truth.index("elif t == 'judgment':")
]
check("truthctl 接受 KG_TRUTH_NOTE 并写进验收记录",
      "os.environ.get('KG_TRUTH_NOTE', '')" in acceptance_branch
      and "fields['note'] = note" in acceptance_branch)

print("RESULT PASS")
