#!/usr/bin/env python3
"""Install local hook executables and their PreToolUse matchers."""

from __future__ import annotations

import json
import os
import shutil
import time
import copy
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[2]
SOURCE_HOOK = ROOT / "ops" / "guards" / "resource-admission.py"
SOURCE_FRAGMENT = ROOT / "ops" / "guards" / "resource-hooks.json"
SOURCE_LOOP_GUARD = ROOT / "ops" / "guards" / "loop-guard.py"
EVENTS = ("PreToolUse", "PostToolUse", "PostToolUseFailure")
LOOP_GUARD_COMMAND = (
    f"/usr/bin/env python3 {Path.home()}/.codex/hooks/loop-guard.py pre-tool-use"
)


def _is_our_entry(entry: Any) -> bool:
    return isinstance(entry, dict) and any(
        "resource-admission.py" in str(hook.get("command", ""))
        for hook in entry.get("hooks", [])
        if isinstance(hook, dict)
    )


def _is_loop_guard_entry(entry: Any) -> bool:
    return isinstance(entry, dict) and any(
        "loop-guard.py" in str(hook.get("command", ""))
        for hook in entry.get("hooks", [])
        if isinstance(hook, dict)
    )


def _tool_loop_guard_group() -> dict[str, Any]:
    return {
        # 桌面宿主实测不会把命令工具送进精确别名 matcher，但 PostToolUse
        # 的 `.*` 能稳定收到同一事件。处理器仍只认 patch / shell 工具，
        # 因此这里是“宽接收、窄处理”，不是扩大拦截范围。
        "matcher": ".*",
        "hooks": [{
            "type": "command",
            "command": LOOP_GUARD_COMMAND,
            "timeout": 3,
            "statusMessage": "Checking tool guardrails",
        }],
    }


def _normalize_pre_loop_guards(groups: list[dict[str, Any]]) -> bool:
    """收敛成一条全工具入口，避免别名 matcher 漏事件或重复执行。"""
    locations = [
        index for index, entry in enumerate(groups) if _is_loop_guard_entry(entry)
    ]
    if len(locations) == 1:
        entry = groups[locations[0]]
        if entry == _tool_loop_guard_group():
            return False
    insert_at = locations[0] if locations else len(groups)
    groups[:] = [entry for entry in groups if not _is_loop_guard_entry(entry)]
    groups.insert(min(insert_at, len(groups)), _tool_loop_guard_group())
    return True


def _installed_groups(home: Path | None = None) -> dict[str, list[dict[str, Any]]]:
    raw = SOURCE_FRAGMENT.read_text(encoding="utf-8")
    # 模板里的 HOME 必须在安装时展开到 ~/.codex；展开成 ~/ 会让 hook 指向
    # ~/hooks/resource-admission.py，而文件实际在 ~/.codex/hooks/ 下。
    codex_home = (home or Path.home()) / ".codex"
    raw = raw.replace("__CODEX_HOOK_HOME__", str(codex_home))
    fragment = json.loads(raw)
    hooks = fragment.get("hooks")
    if not isinstance(hooks, dict):
        raise SystemExit("resource hook fragment is missing hooks")
    result: dict[str, list[dict[str, Any]]] = {}
    for event in EVENTS:
        groups = hooks.get(event)
        if not isinstance(groups, list) or len(groups) != 1:
            raise SystemExit(f"resource hook fragment must contain one {event} group")
        result[event] = groups
    return result


def _load_config(path: Path) -> dict[str, Any]:
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        config = {"hooks": {}}
    except json.JSONDecodeError as exc:
        raise SystemExit(f"hooks.json is not valid JSON: {exc}") from exc
    if not isinstance(config, dict):
        raise SystemExit("hooks.json is not a JSON object")
    hooks = config.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise SystemExit("hooks.json hooks field is not an object")
    return config


def _atomic_install(source: Path, target: Path) -> None:
    """Replace a hook executable without exposing a partially written file."""
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    try:
        shutil.copy2(source, temp)
        temp.chmod(0o755)
        os.replace(temp, target)
    finally:
        if temp.exists():
            temp.unlink()


def _same_bytes(path: Path, source: Path) -> bool:
    try:
        return path.is_file() and path.read_bytes() == source.read_bytes()
    except OSError:
        return False


def _backup(path: Path, suffix: str, stamp: str) -> Path:
    backup = path.with_name(f"{path.name}.bak-{stamp}-{suffix}")
    shutil.copy2(path, backup)
    return backup


def main() -> int:
    if not all(path.is_file() for path in (
            SOURCE_HOOK, SOURCE_FRAGMENT, SOURCE_LOOP_GUARD)):
        raise SystemExit("hook source files are missing")
    home = Path.home()
    codex_home = home / ".codex"
    hooks_json = codex_home / "hooks.json"
    target_hook = codex_home / "hooks" / "resource-admission.py"
    target_loop_guard = codex_home / "hooks" / "loop-guard.py"
    source_groups = _installed_groups(home)
    config = _load_config(hooks_json)
    original_config = copy.deepcopy(config)
    hooks = config["hooks"]
    # Keep "existed before this run" separate from "is a regular file now".
    # A broken symlink or directory must not turn an unchanged check into an
    # exception, and it must not be silently treated as an installed file.
    loop_guard_existed = target_loop_guard.is_file()
    loop_guard_changed = not _same_bytes(target_loop_guard, SOURCE_LOOP_GUARD)
    hook_changed = not _same_bytes(target_hook, SOURCE_HOOK)

    for event in EVENTS:
        groups = hooks.setdefault(event, [])
        if not isinstance(groups, list):
            raise SystemExit(f"hooks.json {event} field is not an array")
    pre_groups = hooks["PreToolUse"]
    loop_guard_changed = _normalize_pre_loop_guards(pre_groups)

    for event in EVENTS:
        groups = hooks[event]
        groups[:] = [entry for entry in groups if not _is_our_entry(entry)]
        groups.extend(source_groups[event])

    # Compare parsed data, not formatting. The config must only be rewritten
    # when its semantics changed; otherwise every watchdog run creates a
    # backup and an atomic replacement that the host can observe as drift.
    config_changed = config != original_config
    stamp = time.strftime("%Y%m%d-%H%M%S")
    if config_changed and hooks_json.exists():
        _backup(hooks_json, "resource-admission", stamp)
    if hook_changed and target_hook.is_file():
        _backup(target_hook, "install", stamp)
    if loop_guard_changed and loop_guard_existed:
        _backup(target_loop_guard, "install", stamp)

    if hook_changed:
        _atomic_install(SOURCE_HOOK, target_hook)
    if loop_guard_changed:
        _atomic_install(SOURCE_LOOP_GUARD, target_loop_guard)

    if config_changed:
        hooks_json.parent.mkdir(parents=True, exist_ok=True)
        temp = hooks_json.with_name(f".{hooks_json.name}.{os.getpid()}.tmp")
        try:
            temp.write_text(
                json.dumps(config, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            os.replace(temp, hooks_json)
        finally:
            if temp.exists():
                temp.unlink()

    if config_changed:
        print(f"installed resource admission hooks -> {target_hook}")
        print(
            "hook trust reload required: restart Codex and confirm hook trust "
            "before PreToolUse guardrails can run"
        )
    else:
        print("hook config unchanged")
    if loop_guard_changed:
        print("normalized loop-guard PreToolUse hook to matcher .*")
    if hook_changed:
        print(f"installed resource admission executable -> {target_hook}")
    else:
        print(f"resource admission executable unchanged -> {target_hook}")
    if loop_guard_changed:
        print(f"installed loop guard executable -> {target_loop_guard}")
    else:
        print(f"loop guard executable unchanged -> {target_loop_guard}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
