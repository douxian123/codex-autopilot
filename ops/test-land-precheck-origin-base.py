#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""回归：land 预检必须以 origin/main 为基准，而不是滞后的本地 main。

2026-11-29 现场：本地 main 停在旧提交，origin/main 已前进。旧实现先用本地 main
跑 merge-tree，把一条对远端干净的 .152 候选误判成 C 组冲突，还没走到
_align_main() 就拒绝 land。这里用真实临时仓库锁住两种边界：假冲突必须放行到
「无冲突」预检结论，真冲突仍必须拒绝。
"""

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

OPS = Path(__file__).resolve().parent
KGCTL = OPS / "kgctl.py"


def run(cmd, cwd=None, env=None, check=True):
    proc = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True)
    if check and proc.returncode != 0:
        raise AssertionError(
            f"命令失败: {' '.join(map(str, cmd))}\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}")
    return proc


def git(repo, *args):
    return run(["git", "-C", str(repo), *args])


def kgctl(repo, trunk, *args):
    env = os.environ.copy()
    env["KG_REPO"] = str(repo)
    env["KG_TRUNK"] = str(trunk)
    env["KG_TRUTH_ID_STATE_ROOT"] = str(repo.parent / "truth-ids")
    env["KG_MODEL_PROBE"] = "off"
    return run([sys.executable, str(KGCTL), *args], cwd=str(OPS.parent),
               env=env, check=False)


def main():
    with tempfile.TemporaryDirectory(prefix="codex-autopilot-land-precheck-") as tmp:
        root = Path(tmp)
        seed = root / "seed"
        origin = root / "origin.git"
        state = root / "state"
        trunk = root / "state-trunk"
        origin_work = root / "origin-work"

        seed.mkdir()
        (seed / "ops" / "tasks").mkdir(parents=True)
        (seed / "ops" / "truth").mkdir(parents=True)
        for name in ("ledger.jsonl", "progress.jsonl", "acceptance.jsonl"):
            (seed / "ops" / "truth" / name).write_text("", encoding="utf-8")
        (seed / "ops" / "tasks" / "inbox.jsonl").write_text("", encoding="utf-8")
        (seed / "ops" / "truth" / "mainline.json").write_text("{}\n", encoding="utf-8")
        (seed / "ops" / "central.config.json").write_text(
            json.dumps({"main_branch": "main", "branch_prefix": "codex/",
                        "build": {"cmd": "", "cwd": "."}, "verify": []},
                       ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        (seed / "shared.txt").write_text("base\n", encoding="utf-8")
        git(seed, "init", "-q", "-b", "main")
        git(seed, "config", "user.email", "selftest@example.invalid")
        git(seed, "config", "user.name", "Autopilot Selftest")
        git(seed, "add", ".")
        git(seed, "commit", "-q", "-m", "base")

        run(["git", "clone", "-q", "--bare", str(seed), str(origin)])
        run(["git", "clone", "-q", str(origin), str(state)])
        git(state, "config", "user.email", "selftest@example.invalid")
        git(state, "config", "user.name", "Autopilot Selftest")
        base_sha = git(state, "rev-parse", "origin/main").stdout.strip()

        # 分支相对 origin/main 干净；本地 main 故意改成同一文件的另一版本。
        git(state, "checkout", "-q", "-b", "codex/false-conflict")
        (state / "shared.txt").write_text("branch\n", encoding="utf-8")
        (state / "good.txt").write_text("clean\n", encoding="utf-8")
        git(state, "add", "shared.txt", "good.txt")
        git(state, "commit", "-q", "-m", "clean against origin")
        git(state, "checkout", "-q", "main")
        (state / "shared.txt").write_text("local\n", encoding="utf-8")
        git(state, "add", "shared.txt")
        git(state, "commit", "-q", "-m", "diverged local main")

        dry = kgctl(state, trunk, "land", "codex/false-conflict", "--dry")
        out = dry.stdout + dry.stderr
        if dry.returncode != 0 or "相对 origin/main" not in out or "无冲突" not in out:
            raise AssertionError(f"本地 main 滞后造成的假冲突没有被排除:\n{out}")
        if "拒绝自动 land" in out:
            raise AssertionError(f"干净分支仍被误判为冲突:\n{out}")

        # 真正相对 origin/main 冲突的分支仍必须拒绝，避免把预检基准放宽成放行器。
        git(state, "checkout", "-q", "-b", "codex/real-conflict", base_sha)
        (state / "shared.txt").write_text("branch-conflict\n", encoding="utf-8")
        git(state, "add", "shared.txt")
        git(state, "commit", "-q", "-m", "conflict against future origin")

        run(["git", "clone", "-q", str(origin), str(origin_work)])
        git(origin_work, "config", "user.email", "selftest@example.invalid")
        git(origin_work, "config", "user.name", "Autopilot Selftest")
        (origin_work / "shared.txt").write_text("remote\n", encoding="utf-8")
        git(origin_work, "add", "shared.txt")
        git(origin_work, "commit", "-q", "-m", "advance origin main")
        git(origin_work, "push", "-q", "origin", "main")

        # 先验证相对远端已前进分支的真冲突，再把 origin/main 缓存恢复到干净
        # 基准，单独验证离线场景。否则缓存本身就是冲突基准，测不到缓存回退。
        git(state, "fetch", "-q", "origin", "main")
        conflict = kgctl(state, trunk, "land", "codex/real-conflict", "--dry")
        out = conflict.stdout + conflict.stderr
        if conflict.returncode != 0 or "拒绝自动 land" not in out:
            diag = git(state, "log", "--oneline", "--all", "--decorate")
            ab = git(state, "rev-list", "--left-right", "--count",
                     "origin/main...codex/real-conflict")
            refs = git(state, "rev-parse", "origin/main", "codex/real-conflict")
            raise AssertionError(
                f"相对 origin/main 的真冲突没有被拒绝:\n{out}\n"
                f" refs(origin/main branch):\n{refs}\n"
                f" left-right(origin branch): {ab}\n history:\n{diag}")
        if "与 origin/main 有" not in out:
            raise AssertionError(f"真冲突没有按 origin/main 基准报告:\n{out}")

        # fetch 失效时，已有 origin/main 引用仍应作为预检基准，退到旧本地 main 会
        # 重新制造假冲突；这里只改原仓库的 URL，不改任何 git 引用。离线分支用
        # 独立仓库，避免污染上面验证过的 origin/main 缓存。
        offline_root = root / "offline"
        offline_origin = root / "offline-origin.git"
        offline_state = root / "offline-state"
        offline_trunk = root / "offline-state-trunk"
        run(["git", "clone", "-q", "--bare", str(seed), str(offline_origin)])
        run(["git", "clone", "-q", str(offline_origin), str(offline_state)])
        git(offline_state, "config", "user.email", "selftest@example.invalid")
        git(offline_state, "config", "user.name", "Autopilot Selftest")
        git(offline_state, "checkout", "-q", "-b", "codex/offline-clean")
        (offline_state / "shared.txt").write_text("offline-branch\n", encoding="utf-8")
        git(offline_state, "add", "shared.txt")
        git(offline_state, "commit", "-q", "-m", "clean against cached origin")
        git(offline_state, "checkout", "-q", "main")
        (offline_state / "shared.txt").write_text("offline-local\n", encoding="utf-8")
        git(offline_state, "add", "shared.txt")
        git(offline_state, "commit", "-q", "-m", "diverged offline local main")
        git(offline_state, "remote", "set-url", "origin", "/definitely/not/a/git/remote")
        offline = kgctl(offline_state, offline_trunk, "land", "codex/offline-clean", "--dry")
        out = offline.stdout + offline.stderr
        if offline.returncode != 0 or "相对 origin/main（缓存）" not in out or "无冲突" not in out:
            raise AssertionError(f"fetch 失败时缓存 origin/main 没有作为预检基准:\n{out}")
        if "拒绝自动 land" in out:
            raise AssertionError(f"fetch 失败让干净分支误判为冲突:\n{out}")

    print("selftest ok: land 预检以 origin/main 为基准；本地 main 滞后的假冲突不再误拒，"
          "fetch 失败时仍用缓存远端引用，相对远端的真冲突仍 fail-closed。")


if __name__ == "__main__":
    main()
