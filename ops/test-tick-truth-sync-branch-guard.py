#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""回归：状态根停在 codex 功能分支时，tick/intake 不得污染该分支。

2026-12-03 现场：`cmd_tick` 直接在状态根 HEAD 上调用 `sync_trunk_truth(REPO, ...)`
并 `push_truth_state()`。状态根当时停在已落盘的
`codex/status-other-project-pending-20261203`，于是一条 `chore(truth): sync from tick`
落到了功能分支，分支重新变成“可落盘”；更糟的是那份旧快照会把 origin/main 上刚
落盘的 A-0387 验收行整文件覆盖掉。

本夹具用本地 bare remote 锁死四件事：
  1. `sync_trunk_truth` 直接作用在功能分支时 fail-closed；
  2. tick/intake 共用的 `sync_and_push_truth_state` 走 origin/main 临时 worktree；
  3. 功能分支 HEAD 不变，`origin/main..HEAD` 不出现假 ahead；
  4. 远端 JSONL 仍做行级并集，已落盘 A-0387 / A-0388 都不丢。
"""

import importlib.util
import os
import subprocess
import sys
import tempfile
from pathlib import Path

OPS = Path(__file__).resolve().parent
failures = []


def check(label, cond, detail=""):
    if cond:
        print(f"  ok   {label}")
    else:
        failures.append(f"{label} {detail}")
        print(f"  FAIL {label} {detail}")


def git(cwd, *args, check_rc=True):
    return subprocess.run(["git", "-C", str(cwd), *args],
                          check=check_rc, capture_output=True, text=True)


def load_kgctl(repo):
    os.environ["KG_REPO"] = str(repo)
    os.environ["KG_TRUNK"] = str(repo.parent / "unused-trunk")
    os.environ["KG_MODEL_PROBE"] = "off"
    sys.path.insert(0, str(OPS))
    spec = importlib.util.spec_from_file_location(
        "kgctl_tick_truth_sync_branch_guard", OPS / "kgctl.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.REPO = repo
    mod.MAIN = "main"
    return mod


def seed(root):
    remote = root / "remote.git"
    repo = root / "state"
    main_wt = root / "main-wt"
    subprocess.run(["git", "init", "-q", "--bare", str(remote)], check=True)
    for d in ("ops/truth", "ops/tasks", "ops/context", "docs"):
        (repo / d).mkdir(parents=True)
    acceptance = repo / "ops" / "truth" / "acceptance.jsonl"
    acceptance.write_text(
        '{"id":"A-0387","ts":"2026-12-03 10:00:00","status":"verified"}\n',
        encoding="utf-8")
    (repo / "ops" / "tasks" / "inbox.jsonl").write_text("", encoding="utf-8")
    (repo / "docs" / "PROJECT_STATUS.md").write_text("# status\n", encoding="utf-8")
    (repo / "ops" / "central.config.json").write_text(
        '{"build":{"cmd":"","cwd":"."}}\n', encoding="utf-8")

    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "guard@example.invalid")
    git(repo, "config", "user.name", "Guard Selftest")
    git(repo, "remote", "add", "origin", str(remote))
    git(repo, "add", "ops/truth/acceptance.jsonl", "ops/tasks/inbox.jsonl",
        "docs/PROJECT_STATUS.md", "ops/central.config.json")
    git(repo, "commit", "-q", "-m", "base")
    git(repo, "push", "-q", "-u", "origin", "main")

    # 状态根停在功能分支，main 才能交给独立 worktree 模拟远端前进。
    git(repo, "checkout", "-q", "-b", "codex/already-landed", "main")

    # origin/main 在独立 worktree 上前进：A-0388 是已经落盘的验收记录。
    git(repo, "worktree", "add", "-q", str(main_wt), "main")
    remote_acceptance = main_wt / "ops" / "truth" / "acceptance.jsonl"
    remote_acceptance.write_text(
        remote_acceptance.read_text(encoding="utf-8")
        + '{"id":"A-0388","ts":"2026-12-03 11:00:00","status":"verified"}\n',
        encoding="utf-8")
    git(main_wt, "add", "ops/truth/acceptance.jsonl")
    git(main_wt, "commit", "-q", "-m", "land A-0388")
    git(main_wt, "push", "-q", "origin", "main")
    git(repo, "worktree", "remove", "--force", str(main_wt))

    # 功能分支工作副本是一份落后的真相快照 + 一条新 inbox。
    acceptance.write_text(
        '{"id":"A-0387","ts":"2026-12-03 10:00:00","status":"verified"}\n',
        encoding="utf-8")
    (repo / "ops" / "tasks" / "inbox.jsonl").write_text(
        '{"id":"INBOX-TICK","text":"新投稿"}\n', encoding="utf-8")
    return repo, remote


def main():
    with tempfile.TemporaryDirectory(prefix="tick-truth-branch-guard-") as raw:
        root = Path(raw)
        repo, remote = seed(root)
        kg = load_kgctl(repo)

        feature_before = git(repo, "rev-parse", "HEAD").stdout.strip()
        remote_before = git(remote, "rev-parse", "main").stdout.strip()

        # 直接入口必须 fail-closed：不能在 codex 分支上生成 chore(truth)。
        direct_ok = kg.sync_trunk_truth(repo, "sync from tick")
        check("功能分支上 sync_trunk_truth fail-closed", direct_ok is False)
        check("直接入口没有改写功能分支 HEAD",
              git(repo, "rev-parse", "HEAD").stdout.strip() == feature_before)

        # tick/intake 真正共用的入口必须在干净 trunk worktree 里完成同步。
        kg.sync_and_push_truth_state("sync from tick")

        feature_after = git(repo, "rev-parse", "HEAD").stdout.strip()
        check("功能分支 HEAD 保持原样", feature_after == feature_before,
              f"({feature_before[:8]} -> {feature_after[:8]})")
        ahead = git(repo, "rev-list", "--count", "origin/main..HEAD").stdout.strip()
        check("功能分支没有假 ahead", ahead == "0", f"(ahead={ahead})")
        feature_only = git(repo, "log", "--format=%s", "origin/main..HEAD").stdout.strip()
        check("功能分支没有 chore(truth) 提交", "chore(truth)" not in feature_only,
              f"(commits={feature_only!r})")

        remote_after = git(remote, "rev-parse", "main").stdout.strip()
        check("真相层仍推送到 origin/main", remote_after != remote_before,
              f"({remote_before[:8]} -> {remote_after[:8]})")
        remote_acceptance = git(remote, "show",
                                "main:ops/truth/acceptance.jsonl").stdout
        check("已落盘 A-0387 没被删除", '"id":"A-0387"' in remote_acceptance)
        check("已落盘 A-0388 没被删除", '"id":"A-0388"' in remote_acceptance)
        remote_inbox = git(remote, "show", "main:ops/tasks/inbox.jsonl").stdout
        check("新 inbox 记录进入 origin/main", '"id":"INBOX-TICK"' in remote_inbox)

        worktrees = git(repo, "worktree", "list", "--porcelain").stdout
        check("临时 worktree 已清理",
              "autopilot-truth-sync-" not in worktrees, f"(worktrees={worktrees[:200]!r})")
        check("发布锁已释放", not (repo / ".git" / "kgctl-land.lock").exists())

    if failures:
        print(f"\ntick truth sync branch guard: FAIL ({len(failures)})")
        return 1
    print("\ntick truth sync branch guard: PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
