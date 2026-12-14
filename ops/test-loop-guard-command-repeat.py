#!/usr/bin/env python3
"""Regression: identical successful read-only shell calls are denied at call 4."""

from __future__ import annotations

import importlib.util
import io
import json
import os
import tempfile
from contextlib import redirect_stdout
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GUARD = ROOT / "ops" / "guards" / "loop-guard.py"

_state_fixture = None


def _load_guard():
    """Load the hook unit without requiring development ledgers in the source tree."""
    global _state_fixture
    _state_fixture = tempfile.TemporaryDirectory(prefix="loop-guard-state-")
    root = Path(_state_fixture.name)
    (root / "ops" / "tasks").mkdir(parents=True)
    (root / "ops" / "truth").mkdir(parents=True)
    (root / "ops" / "tasks" / "inbox.jsonl").write_text("", encoding="utf-8")
    (root / "ops" / "truth" / "ledger.jsonl").write_text("", encoding="utf-8")
    previous = {key: os.environ.get(key) for key in ("KG_REPO", "KG_TRUNK")}
    os.environ["KG_REPO"] = str(root)
    os.environ.pop("KG_TRUNK", None)
    try:
        spec = importlib.util.spec_from_file_location("loop_guard_under_test", GUARD)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        return module
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


guard = _load_guard()


def check(cond: bool, msg: str, detail: object = "") -> None:
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        raise SystemExit(f"{msg}: {detail!r}")


def call(kind: str, command: str, *, success: bool = True,
         session: str = "repeat-test", response: str | None = None,
         tool_name: str = "exec_command") -> str:
    event = {
        "session_id": session,
        "turn_id": "turn-1",
        "tool_name": tool_name,
        "tool_input": {"command": command},
        "tool_response": (
            {"success": True, "stdout": response or "ok", "stderr": ""}
            if success else
            {"success": False, "exit_code": 1, "stdout": "", "stderr": response or "boom"}
        ),
    }
    with redirect_stdout(io.StringIO()) as out:
        if kind == "pre":
            guard.handle_pre_tool_use(event)
        else:
            guard.handle_post_tool_use(event)
    return out.getvalue()


def denied(output: str) -> bool:
    if not output.strip():
        return False
    try:
        payload = json.loads(output)
    except json.JSONDecodeError:
        return '"permissionDecision": "deny"' in output or '"permissionDecision":"deny"' in output
    return payload.get("hookSpecificOutput", {}).get("permissionDecision") == "deny"


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="loop-guard-repeat-") as tmp:
        os.environ[guard.STATE_DIR_ENV] = tmp
        command = "git status --short"
        for _ in range(3):
            pre = call("pre", command)
            check(not denied(pre), "前三次相同成功只读命令放行", pre)
            call("post", command)
        pre4 = call("pre", command)
        check(denied(pre4), "第 4 次相同成功只读命令被前置拒绝", pre4)

        other = call("pre", "git diff --check")
        check(not denied(other), "不同命令不误伤", other)

        # 桌面宿主的真实形态：PreToolUse 报 exec_command，PostToolUse 报 Bash。
        # 两者是同一执行通道，计数必须共享，不能因工具名大小写/别名分叉。
        mixed = "printf hook-alias-probe"
        for _ in range(3):
            pre = call("pre", mixed, tool_name="exec_command", session="mixed-alias")
            check(not denied(pre), "桌面混合工具名前三次放行", pre)
            call("post", mixed, tool_name="Bash", session="mixed-alias")
        mixed_pre = call("pre", mixed, tool_name="exec_command", session="mixed-alias")
        check(denied(mixed_pre), "桌面混合工具名第 4 次被拒", mixed_pre)

        write = call("pre", "touch /tmp/loop-guard-write-probe")
        check(not denied(write), "写操作不误伤", write)

        failing = "git show missing-ref"
        for _ in range(3):
            call("pre", failing)
            call("post", failing, success=False)
        failing_pre = call("pre", failing)
        check(not denied(failing_pre), "失败命令不进入成功重复计数", failing_pre)

        different_session = call("pre", command, session="other-session")
        check(not denied(different_session), "不同会话状态隔离", different_session)

    print("loop-guard command repeat unit: PASS")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    finally:
        _state_fixture.cleanup()
