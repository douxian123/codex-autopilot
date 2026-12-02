#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
kgctl —— 自动挡的唯一执行入口（stdlib only）

它存在的理由
------------
「一人一 worktree、不许在共享 checkout 提交、按文件声明归属、合并要串行」这些约定
往往早就写进了团队规范；但仓库里仍然会躺着几十个功能分支、几十个 worktree。
原因不是规范写得不好，而是**规范是文字，文字输给顺手**。

所以把最贵的四件事变成命令：

  0. 只有一个总输入框   -> `kgctl intake "…"`（记录+归类+刷真相+给下一步，一步到位）
  1. 输入不再分叉      -> `kgctl inbox` / `kgctl route`  （一个追加式账本，用户无需分类）
  2. 合并推理由系统决定 -> `kgctl queue` / `kgctl land <分支>`
  3. 冲突在写之前可见   -> `kgctl matrix` / `kgctl clash <文件...>`
  4. 冲突不推给人逐条   -> `kgctl converge [--go]`（收成少数 convergence 任务）
  5. 上下文不靠聊天记忆 -> `kgctl context <分支>`（版本化 Context Pack）
  6. 项目状态一眼可见   -> `kgctl dash`（docs/CONTROL_PLANE.html）/ `kgctl status`
  7. 工作区不靠人记忆   -> `kgctl reap --go` / `kgctl sync`
  8. 假冲突不推给人     -> `kgctl supersede --go`（内容已全在 main）/ `kgctl port --go`
                           （只差几个提交，移植到当前 main 后走同一道门禁）
  9. 真冲突拆成单任务   -> `kgctl resolve --auto --go`（每条冲突分支一个独立 worktree，
                            只自动并集 append-only JSONL，其余保留 marker 写任务书；
                           解完 `resolve --finish` 走同一道门禁后自动落盘）
 10. 「缺门禁证据」可自证 -> `kgctl queue --gates`（队列带门禁状态）/ `kgctl gate <分支>`
                            （在分支自己的工作树上真跑门禁，把 command/cwd/exit 写进验收台账，
                             不合并、不动 main；跑过之后该分支才敢被 land）

安全约定（硬编码，不可关）
  * `reap` 默认只预演，必须显式 `--go`。
  * `port` 默认只预演；cherry-pick 冲突即整体放弃并回滚，不留半成品分支。
  * `resolve` 默认只预演；只自动解 .jsonl，其余冲突保留 marker、绝不 ours/theirs；
    落盘走 `land` 的全部门禁，不过就留在工作树里。
  * `land` 任何一步失败都丢弃，main 与源分支都不动；从不 force push、从不改写源分支历史。
  * `matrix/queue/status/sync/clash/inbox 读` 全部只读。
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import unquote, urlparse

# ---- 受控子进程执行器（说明见 ops/proc.py 顶部）---------------------------
# 全仓 130+ 处 `proc_run(["git", ...])` 旧实现既没有 timeout，又用 pipe 收输出。
# 本仓库是 partial clone（remote.origin.promisor=true / filter=blob:none）：git 遇到
# 本地没落的 blob 会派**网络孙进程**懒加载；git 本体退出后孙进程仍攥着 pipe 写端，
# 于是 `communicate()` 永远等不到 EOF —— 2026-10-27 实测 tick 就这样静默挂 30+ 分钟、
# 0.0% CPU、13 分钟只产出 0.42s CPU 时间（sample 栈帧停在 select_poll_poll→read）。
# `proc.run` 换成「输出落临时文件 + 硬超时 + 超时 killpg 整组 + 禁懒加载」。
# 直接覆盖 `subprocess.run`：130 个调用点一行不改，且 `mock.patch(...subprocess.run)`
# 这类既有门禁继续有效（它们 patch 的就是这个属性）。
import proc as _proc  # noqa: E402
proc_run = _proc.run


class KgctlError(Exception):
    """库函数里的「用法/前置条件不满足」错误，由 CLI 边界翻译成退出码。

    这些错误以前写成 `sys.exit(msg)`：`sys.exit` 是进程级终止，不是普通报错，
    任何同进程调用者（selftest、import kgctl 的脚本、守护收尾）都会被它连同自己的
    断言一起截断——2026-11-09 实测 `ops/selftest.py` 就因此只打印 21 条 ok 便静默
    exit 1、stderr 全空，而 selftest 正是 build 与 verify[0] 门禁，land 链路整条被堵。
    库位置只抛这个异常；`__main__` 捕获后按「stderr 打印 + 非零退出」翻译，
    CLI 对外行为与旧的 sys.exit(msg) 完全一致。
    """

    def __init__(self, message: str, code: int = 1):
        super().__init__(message)
        self.code = code


MAIN = os.environ.get("KG_MAIN", "main")

# 编排状态（inbox / 台账 / 泳道 / 看板）只有一处权威目录，见 ops/state_root.py。
# 旧实现取「git 主工作树」当账本家，而 truthctl 取「调用所在 worktree」，于是
# 同一个项目能同时存在两份互不相认的账本。现在两个脚本共用同一个解析器。
sys.path.insert(0, str(Path(__file__).resolve().parent))
import gate_owner  # noqa: E402
from plugin_binding import apply_plugin_env, binding_health, binding_line  # noqa: E402
from ledger_state import latest_ledger_by_id  # noqa: E402
from state_root import main_worktree, looks_like_state_root, resolve_state_root  # noqa: E402
import constraints as constraints_mod  # noqa: E402
import central_config  # noqa: E402
import project_router  # noqa: E402
from daemon_liveness import (daemon_liveness, liveness_line,  # noqa: E402
                             liveness_problem)


# 自包含安装下，绑定的项目写在插件 .mcp.json 里；显式 KG_REPO 优先。
apply_plugin_env()
REPO = resolve_state_root()
# status / doctor 是诊断入口：即使状态根坏了，也必须能说清坏在哪。其它命令继续
# fail-closed，绝不把写操作落到一个未经校验的目录。
_DIAGNOSTIC_CMDS = {"status", "doctor"}
if not looks_like_state_root(REPO):
    _requested = sys.argv[1] if len(sys.argv) > 1 else ""
    if _requested in _DIAGNOSTIC_CMDS:
        _h = binding_health()
        print("=== 自动挡诊断 ===")
        print(binding_line(_h))
        print(f"状态根         {REPO}")
        print("结论           自动挡当前不可用：状态根缺少 ops/tasks 或 ops/truth。")
        print("下一步         请用 ./install.sh <真实 git 仓库根目录> 重新绑定；"
              "不要把它指向安装缓存或空壳目录。")
        sys.exit(1)
    sys.exit(f"找不到编排状态根（{REPO}）；请设 KG_REPO 指到带 ops/tasks + ops/truth 的目录"
             "（自包含插件用 ./install.sh <项目> 初始化，不再要求项目里放运行时代码）")
# 项目相关的旋钮集中在 ops/central.config.json（env 可覆盖），见 ops/central_config.py。
CFG = central_config.load(REPO)
MAIN = CFG["main_branch"]
BRANCH_PREFIX = CFG["branch_prefix"]
# 共享检出（git 主工作树）：只在诊断输出和 node_modules 软链时读，不写。
SHARED = central_config.shared_dir(REPO, CFG)
# 代码入口以「被调用的 worktree」为准；REPO 只负责编排状态。
CODE_ROOT = Path(__file__).resolve().parents[1]
# 运行时代码目录：自包含安装下 = 插件目录里的 ops/，传统布局下 = 项目里的 ops/。
# land / supersede 里的真相写入必须用这份代码，而不是目标项目里可能过期的副本。
RUNTIME_OPS = Path(__file__).resolve().parent
OPS = REPO / "ops" / "tasks"
INBOX = OPS / "inbox.jsonl"
LANES = OPS / "lanes.json"
def _git_common_dir() -> Path:
    out = proc_run(["git", "-C", str(REPO), "rev-parse", "--git-common-dir"],
                         capture_output=True, text=True)
    p = Path(out.stdout.strip()) if out.returncode == 0 and out.stdout.strip() \
        else (REPO / ".git")
    if not p.is_absolute():
        p = (REPO / p).resolve()
    return p


# land 锁放进共享的 .git（所有 worktree 共用），而不是任何检出目录里：放在检出里
# 会被 `git status` 当成脏改动，而 land 要求主干工作树干净，于是命令把自己锁死。
LOCK = _git_common_dir() / "kgctl-land.lock"
# 重验证锁也必须跨 worktree 共用。land 锁只防落盘，不能阻止多个 land 在各自
# worktree 同时跑 tsc/Playwright/build；周末实测多个门禁并发把 Swap 和磁盘一起
# 推满。锁只包住实际命令，不包住队列推进或真相推送。
VERIFY_LOCK = _git_common_dir() / "kgctl-verify.lock"


def _lock_blocked() -> bool:
    """锁文件在 ≠ 有人在做：先探活持有者，僵死锁就地隔离（不删除）。

    land/resolve/supersede/converge 都把锁写在共享 .git 下，正常退出会 unlink；但进程
    被 kill -9（调用方超时把命令掐掉就会这样）会留下僵死锁，而 `LOCK.exists()` 只看文件
    在不在，于是**一条死锁会把整个舰队的落盘全堵住**（2026-10-14 实测堵了 25 分钟）。
    所以读锁里的 pid 用 os.kill(pid, 0) 探活；确认持有者已死就把锁挪到旁边留下证据。
    """
    if not LOCK.exists():
        return False
    pid = None
    try:
        pid = int(LOCK.read_text().split()[0])
    except (OSError, ValueError, IndexError):
        pid = None
    if pid is not None:
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            pass
        except PermissionError:
            return True
    else:
        # 读不出 pid（空文件 / 写坏）：只有老到不可能还在写才当僵死锁。
        try:
            if time.time() - LOCK.stat().st_mtime < 60:
                return True
        except OSError:
            return True
    stale = LOCK.with_name(f"{LOCK.name}.stale-{pid if pid is not None else 'nopid'}")
    try:
        LOCK.replace(stale)
    except OSError:
        return True
    print(f"  [lock] 持有者已不在（pid={pid}），隔离僵死锁 -> {stale}")
    _prune_stale_locks(keep=5)
    return False


def _prune_stale_locks(keep: int = 5) -> None:
    """把隔离出来的僵死锁只留最近几条。

    隔离出来的 `.stale-<pid>` 是证据，不能立刻删；但它们会一直堆：
    本机实测已经堆了 2026-10-16、2026-10-24 两条，每次 kill -9 再多一条。
    留最近几条够复盘，其余清掉 —— 这不是账本，只是现场取证。
    """
    try:
        stale = sorted(LOCK.parent.glob(f"{LOCK.name}.stale-*"),
                       key=lambda f: f.stat().st_mtime, reverse=True)
    except OSError:
        return
    for old in stale[keep:]:
        try:
            old.unlink()
        except OSError:
            pass


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, default))
    except (TypeError, ValueError):
        return float(default)


# git 自己的 index.lock 不带 pid 字段，`_lock_blocked()` 那套「读 pid 探活」用不上。
# 2026-11-17 实测：共享检出里一次被中断的 git 留下 0 字节 `index.lock`，此后每一拍
# tick 的 `[7/8] git add` 都以 "Another git process seems to be running" 失败；而
# `sync_trunk_truth` 当时**不检查 add 的返回码**，于是真相层每一拍都静默空转——
# 新写入的 `constraints.jsonl` 连写几天都进不了 git，守护与面板却全显示「正常」。
# 判据改成：先探活（lsof）确认没人持有、再要求足够老，才把锁隔离留证；否则 loud-fail。
STALE_INDEX_LOCK_SECONDS = _env_float("KG_STALE_INDEX_LOCK_SECONDS", 120.0)


def index_lock_path(wt: Path) -> Path:
    """这个检出自己的 index.lock 路径（worktree 各有各的 index，不能写死 .git/index.lock）。"""
    out = proc_run(["git", "-C", str(wt), "rev-parse", "--git-path", "index.lock"],
                   capture_output=True, text=True)
    text = (out.stdout or "").strip()
    if out.returncode == 0 and text:
        path = Path(text)
        return path if path.is_absolute() else (Path(wt) / path).resolve()
    return Path(wt) / ".git" / "index.lock"


def _index_lock_holders(path: Path):
    """持有 index.lock 的 pid 集合；返回 None 表示「探不清」（工具缺失 / 报错）。

    lsof 无匹配进程时的语义是 rc=1 + 空 stdout —— 那是「没人持有」，不是探不清。
    区分这两者很要紧：把「探不清」当成「没人持有」就会删掉别人正在写的锁。
    """
    if not shutil.which("lsof"):
        return None
    try:
        out = proc_run(["lsof", "-t", str(path)], capture_output=True, text=True)
    except Exception:
        return None
    if (out.stdout or "").strip() == "":
        # 空 stdout：要么没人持有（rc=1），要么 lsof 自己坏了（rc>1）。后者按探不清处理。
        return set() if out.returncode in (0, 1) else None
    pids = set()
    for token in (out.stdout or "").split():
        try:
            pids.add(int(token))
        except ValueError:
            continue
    return pids


def index_lock_state(wt: Path) -> dict:
    """只读地判定这个检出的 index.lock 会不会让下一次 git add 失败。

    返回 {present, path, age, holders, blocked, stale, reason}。`blocked=True` 表示
    调用方现在同步真相层一定会失败；`stale=True` 表示锁无持有者且已够老，可以隔离。
    本函数**不碰任何文件**。
    """
    lock = index_lock_path(wt)
    if not lock.exists():
        return {"present": False, "path": lock, "blocked": False, "stale": False, "reason": ""}
    try:
        st = lock.stat()
    except OSError as exc:
        return {"present": True, "path": lock, "blocked": True, "stale": False, "holders": None,
                "reason": f"index.lock 存在但读不到属性（{exc}）"}
    holders = _index_lock_holders(lock)
    age = time.time() - st.st_mtime
    info = {"present": True, "path": lock, "age": round(age, 1),
            "size": st.st_size, "holders": holders, "stale": False}
    if holders is None:
        info.update({"blocked": True, "reason":
                     f"index.lock 存在（{lock}）且探不清持有者（lsof 不可用）；"
                     "先人工确认没有 git 进程在跑，再删掉它，别让真相同步继续空转"})
        return info
    if holders:
        info.update({"blocked": True, "reason":
                     f"index.lock 正被 git 进程持有（pid "
                     f"{', '.join(map(str, sorted(holders)))}，{lock}）：等它结束"})
        return info
    if age < STALE_INDEX_LOCK_SECONDS:
        info.update({"blocked": True, "reason":
                     f"index.lock 存在且 {age:.0f}s 前才动过（{lock}）："
                     "可能有人正在写，本轮不同步真相层"})
        return info
    info.update({"blocked": False, "stale": True, "reason":
                 f"index.lock 无持有者且已 {age:.0f}s 未动（{lock}）：陈旧，可隔离"})
    return info


def clear_index_lock_if_stale(wt: Path) -> tuple:
    """(ok, reason)：陈旧 index.lock 就地隔离留证；不清楚时 loud-fail，绝不乱删。"""
    state = index_lock_state(wt)
    if not state.get("present"):
        return True, ""
    if state.get("blocked") or not state.get("stale"):
        # 有真实持有者 / 刚动过 / 探不清 / 读不到属性：一律 loud-fail，不动这把锁。
        return False, state["reason"]
    lock = state["path"]
    stamp = time.strftime("%Y%m%d-%H%M%S")
    stale = lock.with_name(f"{lock.name}.stale-{stamp}")
    try:
        lock.replace(stale)
    except OSError as exc:
        return False, f"隔离陈旧 index.lock 失败（{exc}）：{lock}"
    print(f"  [index.lock] 无持有者且已 {state.get('age')}s 未动，隔离 -> {stale}")
    return True, f"已隔离陈旧 index.lock -> {stale.name}"


def _acquire_lock(reason: str) -> bool:
    """原子取得共享发布锁；land 与真相推送只能有一个进入。"""
    if _lock_blocked():
        return False
    try:
        fd = os.open(LOCK, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
    except FileExistsError:
        return False
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(f"{os.getpid()} {reason}\n")
    return True


def _lock_take(reason: str) -> None:
    """原子抢锁并把 pid+用途写进去；抢不到就退出。

    为什么不用 `LOCK.write_text(...)`：那样在「探活 → 写文件」之间没有原子性，
    两个进程可能同时通过探活再互相当成对方是自己的锁；更要紧的是
    `finally: LOCK.unlink()` 会把**别人的**锁删掉（不核对 pid），
    于是锁在真的有人持有时凭空消失，落盘开始互相踩。
    """
    if not _acquire_lock(reason):
        sys.exit(f"已有 land/port/converge/supersede/resolve 在进行（{LOCK}）")


def _lock_drop() -> None:
    """只释放本进程持有的锁（内部核对 pid）。"""
    _release_lock()


def _release_lock() -> None:
    """只释放当前进程持有的锁，避免误删随后接手的另一把锁。"""
    try:
        pid = int(LOCK.read_text(encoding="utf-8").split()[0])
    except (OSError, ValueError, IndexError):
        return
    if pid != os.getpid():
        return
    try:
        LOCK.unlink()
    except FileNotFoundError:
        pass


BOARD = REPO / "docs" / "CONTROL_BOARD.md"
DASHBOARD = REPO / "docs" / "CONTROL_PLANE.html"
CONTEXT_DIR = REPO / "ops" / "context"
CONVERGENCE = OPS / "convergence.json"
# 冲突任务的登记与任务书：JSON 记账 + 每任务一份 Markdown 交给 agent。都在 ops/tasks
# 之下，所以自动随真相层提交/推送，不靠聊天记忆。
RESOLVE = OPS / "resolve.json"
RESOLVE_DIR = OPS / "resolve"


def git(*args, check=False):
    # errors="replace"：仓库里混着图片等二进制，diff/cat-file 命中时不能抛解码异常
    p = proc_run(["git", "-C", str(REPO), *args], capture_output=True, text=True,
                       errors="replace")
    if check and p.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} 失败: {p.stderr.strip()}")
    return p.stdout.strip()


def slugify(text: str, limit: int = 48) -> str:
    """把分支名 / 文件路径变成稳定的短 slug。"""
    text = re.sub(r"[^0-9A-Za-z\u4e00-\u9fff._-]+", "-", text or "")
    text = text.strip("-._") or "task"
    return text[:limit].strip("-._") or "task"


def read_jsonl(path: Path) -> list:
    if not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except Exception:
            pass
    return rows


def latest_by_id(rows: list) -> dict:
    """把 append-only 台账收敛成「每个 id 一条当前状态」。

    同一条记录被改写时会追加一行同 id 的新记录，而不是就地覆盖。只按原始行
    过滤状态，就会把已经关闭的 id 用最早那版 open 重新算成待办——2026-10-14
    实测：L-0012 / L-0023 / L-0026 / L-0029 在 ledger 里已是 done，驾驶舱和
    Context Pack 却仍把它们列为待办。凡是按「当前状态」取用的地方都要先过这一层。
    """
    out = {}
    for r in rows:
        if isinstance(r, dict) and r.get("id"):
            out[r["id"]] = r
    return out


def write_json(path: Path, payload) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n",
                    encoding="utf-8")


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _branch_experience_contract(branch: str):
    """Read a committed contract from the target branch, never from the caller's worktree."""
    raw = git("show", "%s:docs/experience/experience-contract.json" % branch)
    if not raw:
        return None
    try:
        contract = json.loads(raw)
    except ValueError:
        return {"error": "experience contract 不是合法 JSON"}
    try:
        import experience_contract
        experience_contract.validate_contract(contract)
    except (ImportError, ValueError) as exc:
        return {"error": "experience contract 校验失败：%s" % exc}
    return contract


def codex_branches():
    out = git("for-each-ref", "--format=%(refname:short)", "refs/heads")
    return [b for b in out.split("\n") if b.startswith(BRANCH_PREFIX)]


def branch_index():
    """One native Git read for branch age, subject, and ahead/behind counts.

    The long-lived Knowledge Graph checkout currently has 461 codex branches.
    The old scan launched two `rev-list` subprocesses plus `git log` for every
    branch before it even checked merge conflicts. `for-each-ref` computes the
    same ahead/behind pair in one process, so status stays a read-only snapshot
    without weakening any conflict or marker checks.

    Return None when the installed Git lacks the atom or the read fails. Callers
    then use the old per-branch path, keeping compatibility with older hosts.
    """
    fmt = (f"%(refname:short)%00%(ahead-behind:{MAIN})%00"
           "%(committerdate:unix)%00%(subject)")
    p = proc_run(
        ["git", "-C", str(REPO), "for-each-ref", f"--format={fmt}", "refs/heads"],
        capture_output=True, text=True, errors="replace")
    if p.returncode != 0:
        return None
    out = {}
    for line in p.stdout.splitlines():
        parts = line.split("\0", 3)
        if len(parts) != 4:
            continue
        ab = parts[1].split()
        if len(ab) != 2:
            continue
        try:
            out[parts[0]] = {
                "ahead": int(ab[0]),
                "behind": int(ab[1]),
                "ts": int(parts[2] or 0),
                "subject": parts[3][:70],
            }
        except ValueError:
            continue
    return out


def counts(branch, base=MAIN):
    return (int(git("rev-list", "--count", f"{base}..{branch}") or 0),
            int(git("rev-list", "--count", f"{branch}..{base}") or 0))


def repo_of(branch):
    return git("rev-parse", "--show-toplevel") if False else REPO


def changed_files(branch):
    base = git("merge-base", MAIN, branch)
    return [f for f in git("diff", "--name-only", base, branch).split("\n") if f]


def conflict_files(branch, base=MAIN):
    """git merge-tree 模拟：返回冲突文件列表（空 = 能干净合）。

    踩坑记录（别退回去）：
      * 冲突时 rc=1，**冲突路径只打印在 stdout 顶部**（第一行是 tree oid），
        不是在 stderr —— 先前的实现去 stderr 找，于是永远解析不到，退化成占位字符串。
      * `--name-only` 会把 Auto-merging/CONFLICT 进度行混进 stdout，
        所以要用不带 --name-only 的形式：按 `mode oid stage<TAB>path` 取 stage==3 的路径。
      * 解析不出任何路径时**不能**返回占位符当真值 —— 那会让"有冲突"的诊断变成假信号
        （实测：53 个分支全被标成抢同一个不存在的文件）。返回空并让调用方按 rc 判断。
    """
    p = proc_run(["git", "-C", str(REPO), "merge-tree", "--write-tree", base, branch],
                       capture_output=True, text=True)
    if p.returncode == 0:
        return []
    if p.returncode == 124:
        # fail-closed：超时无法确认是否冲突，绝不能返回「空 = 无冲突」，
        # 否则一条算不完的分支会被当成干净分支直接落盘。
        return [f"<merge-tree 超时，无法确认 {branch} 是否冲突>"]
    names, seen = [], set()
    for line in p.stdout.split("\n")[1:]:          # 跳过 tree oid
        parts = line.split("\t")
        if len(parts) >= 2 and parts[0].split() and parts[0].split()[-1] == "3":
            path = parts[-1].strip()
            if path and path not in seen:
                names.append(path); seen.add(path)
    if names:
        return sorted(names)
    # 退化：从 CONFLICT 行里找（不同 git 版本措辞不同）
    return sorted(set(re.findall(r"CONFLICT[^:]*:\s*(?:Merge conflict in )?(\S+)", p.stdout)))


def unresolved_marker_files(branch):
    """分支树里已经提交进去的冲突标记文件。

    `conflict_files()` 只回答“分支和当前 main 能不能自动合”，回答不了“分支自己的树
    是否已经坏了”。convergence 分支会把未解合并保留在提交里，等 agent 继续处理；
    如果不单独拦，它会被当成 CLEAN，守护进程就能把一个满是冲突标记的树推上 main。
    两个行首标记同时出现才算，避免把文档里的单侧示例误判为坏树。
    """
    # First find the union with one read-only git grep. On a 461-branch checkout
    # the old two-grep-per-branch implementation spent most of `status` here.
    p = proc_run(
        ["git", "-C", str(REPO), "grep", "-l", "-I", "-E",
         r"^(<<<<<<< |>>>>>>> )", branch, "--", "."],
        capture_output=True, text=True, errors="replace")
    if p.returncode not in (0, 1):
        # rc=1 才是「没匹配到」；其它 rc（尤其 124 超时）意味着这次没查成，
        # 必须当成「可能有残留标记」阻塞落盘，而不是乐观返回空。
        if p.returncode == 124:
            return [f"<git grep 超时，无法确认 {branch} 是否残留冲突标记>"]
        return []
    candidates = {line.strip() for line in p.stdout.splitlines() if line.strip()}
    broken = []
    for path in candidates:
        blob = proc_run(
            ["git", "-C", str(REPO), "cat-file", "blob", f"{branch}:{path}"],
            capture_output=True)
        if blob.returncode != 0:
            # A candidate we cannot inspect is not evidence of a clean tree.
            broken.append(path)
            continue
        lines = blob.stdout.splitlines()
        if any(line.startswith(b"<<<<<<< ") for line in lines) and \
                any(line.startswith(b">>>>>>> ") for line in lines):
            broken.append(path)
    return sorted(broken)


def branch_meta(branch: str) -> dict:
    """分支的提交者/时间/标题。给收拢计划做归属提示，不做自动裁决。"""
    return {
        "branch": branch,
        "subject": git("log", "-1", "--format=%s", branch)[:90],
        "author": git("log", "-1", "--format=%an <%ae>", branch),
        "ts": git("log", "-1", "--format=%cI", branch),
    }


def _is_convergence_branch(branch: str) -> bool:
    """codex/converge-* 是自动挡自己生成的收拢分支，不是用户的源工作分支。"""
    return bool(branch) and branch.startswith(f"{BRANCH_PREFIX}converge-")


def _is_resolve_branch(branch: str) -> bool:
    """codex/resolve-* 是自动挡为单条冲突分支准备的执行分支，不是用户的源分支。"""
    return bool(branch) and branch.startswith(f"{BRANCH_PREFIX}resolve-")


def _is_generated_branch(branch: str) -> bool:
    """自动挡生成的任务容器（converge / resolve），一律不算待裁决的源分支。"""
    return _is_convergence_branch(branch) or _is_resolve_branch(branch)


def _prune_stale_worktree_registration(branch: str) -> bool:
    """把指定 resolve 容器的失效 worktree 登记挪出 Git 的扫描目录。

    `git worktree list` 里的 `prunable` 登记仍会阻止 `git branch -D`：Git 认为分支
    还被一个 worktree 占用，哪怕目录已经不存在。这里不像 `git worktree prune`
    那样扫描全仓，而是只处理精确命中的注册目录：

      1. 分支必须是自动挡自己生成的 `codex/resolve-*`（绝不碰用户源分支）；
      2. 注册目录的 `HEAD` 必须精确写成 `ref: refs/heads/<branch>`；
      3. `gitdir` 指向的 worktree 目录确实不存在。

    只要有一条命中的 worktree 目录还在，就整批不动，避免把真实执行现场误判成失效。
    登记不是直接删除，而是挪到 `.git/kgctl-stale-worktrees/` 留证：这不是账本，
    只是误删现场的反证，但能保住 index / reflog 供复盘。

    2026-11-25 实测：遗留 resolve 分支 `codex/resolve-reap-identical-tracked-20261027`
    的 worktree 目录早已消失，但注册还在，导致 `kgctl resolve --auto --go` 每次都在
    `git branch -D` 上报 `used by worktree` 而原地卡住。旧登记的路径未必等于当前
    状态根推导出的新路径，所以不能按路径比对，只能按分支精确归属。
    """
    if not _is_resolve_branch(branch):
        return False
    common_dir = _git_common_dir()
    registrations = common_dir / "worktrees"
    if not registrations.is_dir():
        return False
    expected_head = f"ref: refs/heads/{branch}"
    stale: list[tuple[Path, Path]] = []
    for admin in sorted(registrations.iterdir()):
        if not admin.is_dir():
            continue
        try:
            head = (admin / "HEAD").read_text(encoding="utf-8").strip()
            gitdir_text = (admin / "gitdir").read_text(encoding="utf-8").strip()
        except OSError:
            continue
        if head != expected_head or not gitdir_text:
            continue
        gitdir_path = Path(gitdir_text)
        if not gitdir_path.is_absolute():
            gitdir_path = (admin / gitdir_path).resolve()
        worktree_path = gitdir_path.parent
        if worktree_path.is_dir():
            print(f"× {branch} 的 worktree 仍在 {worktree_path}，不清理登记。")
            return False
        stale.append((admin, worktree_path))
    if not stale:
        return False
    archive = common_dir / "kgctl-stale-worktrees"
    try:
        archive.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        print(f"× 清理 {branch} 的失效 worktree 登记失败（建归档目录）：{exc}")
        return False
    stamp = time.strftime("%Y%m%d%H%M%S")
    for admin, worktree_path in stale:
        dest = archive / f"{admin.name}-{stamp}-{secrets.token_hex(3)}"
        try:
            shutil.move(str(admin), str(dest))
        except OSError as exc:
            print(f"× 清理 {branch} 的失效 worktree 登记失败（{admin}）：{exc}")
            return False
        print(f"  归档 {branch} 的失效 worktree 登记 -> {dest}（目录不存在：{worktree_path}）。")
    return True


def _delete_resolve_container(branch: str, why: str):
    """删除自动挡自己的 resolve 容器；失败时返回 git 输出供调用方判定。"""
    _prune_stale_worktree_registration(branch)
    gone = proc_run(["git", "-C", str(REPO), "branch", "-D", branch],
                    capture_output=True, text=True)
    if gone.returncode == 0:
        return None
    text = (gone.stdout + gone.stderr).strip()[:300]
    print(f"× {why} {branch} 撤不掉：{text}")
    return text


def conflict_groups(rows=None) -> list:
    """把冲突分支按「抢同一批文件」收成少数几个冲突族。

    一个文件被多条分支同时改，不代表每条都要单独问人；先把连通的分支收成
    一个 convergence 任务，用户/agent 面对的是「一族冲突」，不是几十个分支。
    """
    rows = rows if rows is not None else scan()
    # 收拢分支本身是派生产物，绝不能再当源分支喂回收拢。否则它一进入成员集，
    # 族规模就自我膨胀、id 被重算，旧记录变孤儿、worktree 永久半合并（实测：
    # codex/converge-055ddd5718 被当成源分支后，族成员 59→60，id 重算成
    # 39836fb2a8，055 卡死）。所以先把 codex/converge-* 从源集合里剔除。
    conflicts = [r for r in rows if r["kind"] == "CONFLICT"
                 and not _is_generated_branch(r["branch"])]
    parent = {r["branch"]: r["branch"] for r in conflicts}

    def find(x):
        parent.setdefault(x, x)
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    by_file = {}
    for r in conflicts:
        for f in r["conflicts"]:
            by_file.setdefault(f, []).append(r["branch"])
    for branches in by_file.values():
        for b in branches[1:]:
            union(branches[0], b)

    grouped = {}
    for r in conflicts:
        grouped.setdefault(find(r["branch"]), []).append(r)
    out = []
    for members in grouped.values():
        members = sorted(members, key=lambda r: r["branch"])
        branches = [r["branch"] for r in members]
        files = sorted({f for r in members for f in r["conflicts"]})
        digest = hashlib.sha1("\n".join(branches).encode("utf-8")).hexdigest()[:10]
        out.append({
            "id": digest,
            "branches": branches,
            "files": files,
            "rows": members,
            "members": [branch_meta(b) for b in branches],
        })
    out.sort(key=lambda g: (-len(g["branches"]), g["id"]))
    return out


def worktree_map():
    """只返回目录仍在的 worktree 注册。

    `git worktree list --porcelain` 会把 `prunable`（gitdir 指向的目录已消失）的
    注册也列出来。旧实现只要看到 `branch refs/heads/x` 就把那条路径当成有效
    工作树，于是 `kgctl gate x` 会坚持在已不存在的路径里跑门禁，三条命令全部
    因 `cwd 不存在` 假红，分支明明能过门禁却被判成失败。这里按真实目录过滤，
    让 gate 自建临时 worktree；不删除注册、不影响真正存在的分支工作树。
    """
    out = git("worktree", "list", "--porcelain")
    m, cur = {}, {}
    for line in out.split("\n"):
        if line.startswith("worktree "):
            path = line.split(" ", 1)[1]
            p = Path(path)
            cur = {"path": path, "valid": p.is_dir() and (p / ".git").exists()}
        elif line.startswith("branch "):
            if cur.get("valid"):
                m[line.split(" ", 1)[1].replace("refs/heads/", "")] = cur["path"]
    return m


_BLOB_SHA_CACHE = {}
_BLOB_LINES_CACHE = {}


def _blob_sha(ref, path):
    key = (ref, path)
    if key not in _BLOB_SHA_CACHE:
        p = proc_run(["git", "-C", str(REPO), "rev-parse", f"{ref}:{path}"],
                           capture_output=True, text=True)
        _BLOB_SHA_CACHE[key] = p.stdout.strip() if p.returncode == 0 else ""
    return _BLOB_SHA_CACHE[key]


def _blob_lines(ref, path):
    """读某个 ref 下的文件行集合；二进制/非 UTF-8 用替换字符兜底，绝不抛异常。

    带缓存：几十个分支改的常常是同一批文件，缓存后整轮扫描从分钟级降到十几秒。
    """
    key = (ref, path)
    if key not in _BLOB_LINES_CACHE:
        p = proc_run(["git", "-C", str(REPO), "show", f"{ref}:{path}"],
                           capture_output=True, text=True, errors="replace")
        _BLOB_LINES_CACHE[key] = ({line.strip() for line in p.stdout.split("\n")}
                                  if p.returncode == 0 else set())
    return _BLOB_LINES_CACHE[key]


def _superseded_truth_records() -> dict:
    """真相台账里已标 superseded 的泳道 → 原始记录（保留 commit/理由）。"""
    path = REPO / "ops" / "truth" / "progress.jsonl"
    out = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                rec = json.loads(line)
            except Exception:
                continue
            if rec.get("status") == "superseded" and rec.get("lane"):
                out[rec["lane"]] = rec
    return out


def already_superseded():
    """真相台账里已经标成 superseded 的泳道，避免重复归档。"""
    return set(_superseded_truth_records())


def _superseded_resolve_records() -> dict:
    """真相台账里已归档的源分支 → superseded 记录。

    `scan()` 早就用 `already_superseded()` 把这类分支隐藏起来，但
    `resolve --list` / `--finish` 只看 `resolve.json`：旧守护写下的
    `needs_agent` 因此会让同一条已经归档的污染分支反复复活。这里把真相层
    的终态投影给冲突任务入口，不改写源分支，也不删 worktree。
    """
    return {lane: rec for lane, rec in _superseded_truth_records().items()
            if lane.startswith(BRANCH_PREFIX)}


def _superseded_resolve_record_for_branch(branch: str, head: str = "",
                                          source_commits: list | None = None) -> dict | None:
    """找到适用于该分支当前 head 的 superseded 记录。

    分支在归档后又有了新提交时，旧记录不再适用；不能把新工作也吞掉。
    """
    rec = _superseded_resolve_records().get(branch)
    if not rec:
        return None
    commit = str(rec.get("commit") or "")
    # 当前 head 是唯一有效判据。source_commits 是旧任务快照，里面当然还含
    # 归档时的 commit；把它并进候选会让「归档后又新增提交」继续被旧裁决吞掉。
    current = str(head) if head else ""
    if not current:
        commits = [str(c) for c in (source_commits or []) if c]
        current = commits[0] if commits else ""
    if commit and current and commit != current:
        return None
    return rec


def _superseded_task_record(task: dict) -> dict | None:
    branch = task.get("branch") if isinstance(task, dict) else None
    if not branch:
        return None
    commits = list(task.get("source_commits") or [])
    if task.get("source_head"):
        commits.append(task["source_head"])
    # 归档只覆盖当时的 head；分支后来又有新提交时必须重新裁决，不能吞掉新工作。
    head = git("rev-parse", "--verify", branch) or ""
    return _superseded_resolve_record_for_branch(
        branch, head, commits)


def _synthetic_superseded_task(branch: str, rec: dict, slug: str = "") -> dict:
    """给已归档分支一个只读终态，供 `resolve --list` 展示与判定使用。"""
    return {
        "slug": slug or _resolve_slug(branch),
        "branch": branch,
        "status": "superseded",
        "superseded_commit": rec.get("commit") or "",
        "superseded_summary": rec.get("summary") or "",
        "updated": str(rec.get("ts") or ""),
    }


def _project_superseded_resolve_task(task: dict) -> dict:
    """把真相层已 superseded 的任务投影成终态，不改写源分支/worktree。"""
    if not isinstance(task, dict):
        return task
    if task.get("status") not in ("needs_agent", "gate_fail", "waiting_human"):
        return task
    rec = _superseded_task_record(task)
    if not rec:
        return task
    out = dict(task)
    out["status"] = "superseded"
    out["superseded_commit"] = rec.get("commit") or ""
    out["superseded_summary"] = rec.get("summary") or ""
    out["updated"] = max(str(task.get("updated") or ""),
                         str(rec.get("ts") or ""))
    return out


def _superseded_record_blocks_branch(branch: str) -> dict | None:
    """显式拆解入口也要认真相层归档；分支有新提交时不误伤。"""
    rec = _superseded_resolve_records().get(branch)
    if not rec:
        return None
    head = git("rev-parse", "--verify", branch) or ""
    commits = [c for c in git("rev-list", f"{MAIN}..{branch}").splitlines() if c]
    return _superseded_resolve_record_for_branch(branch, head, commits)


def cached_conflict_branches():
    """最近一次冲突负担扫描留下的候选分支。

    None 表示缓存不存在或不可读；合法缓存即使筛完为空也返回空列表。调用方必须
    区分这两种情况，否则缓存里的候选全被跳过时会重新触发昂贵的全量 scan()。
    """
    path = OPS / "conflict_burden.json"
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    branches = data.get("branches")
    if not isinstance(branches, list):
        return None
    return [b for b in branches
            if isinstance(b, str) and b.startswith(BRANCH_PREFIX)]


def branch_net_zero(branch):
    """这个分支相对它自己的 merge-base 的**独有内容**，是不是已经全部存在于 main。

    为什么需要它：`merge-tree` 一旦报告冲突，就分不出两种完全不同的情况——
      (a) 分支真的改了别人没改的东西（需要人裁决）；
      (b) 分支的内容早以别的路径进了 main，只是它的基线太旧，于是「冲突」。
    情况 (b) 在 100+ 个历史分支里占大头，把它们全推给用户裁决，就是让用户替
    系统记忆。这个函数把 (b) 判出来，交给 `kgctl supersede --go` 自动归档。

    判据（逐文件、相对该分支 merge-base）：
      * 分支版本 == main 版本            -> 该文件已并入；
      * main 根本没有这个文件            -> 分支独有新增，算「没并入」；
      * 否则取分支相对 base 的增/删行：
          - 每条新增行都能在 main 找到，且分支没有删掉 main 仍在的行 -> 已并入；
          - 否则 -> 没并入（保守判成 UNIQUE，宁可漏判，不可误归档有真改动的分支）。

    返回 (is_net_zero, notes)。只读。
    """
    base = git("merge-base", MAIN, branch)
    if not base:
        return False, ["无法求 merge-base"]
    files = [f for f in git("diff", "--name-only", base, branch).split("\n") if f]
    notes = []
    for f in files:
        bsha, msha = _blob_sha(branch, f), _blob_sha(MAIN, f)
        if bsha and msha and bsha == msha:
            continue
        if not msha:
            notes.append(f"{f}: main 没有该文件（分支独有新增）")
            continue
        diff = git("diff", "--unified=0", base, branch, "--", f)
        added, removed = [], []
        for ln in diff.split("\n"):
            if ln.startswith("+++") or ln.startswith("---"):
                continue
            if ln.startswith("+"):
                added.append(ln[1:].strip())
            elif ln.startswith("-"):
                removed.append(ln[1:].strip())
        added = [x for x in added if x]
        removed = [x for x in removed if x]
        main_lines = _blob_lines(MAIN, f)
        miss = [x for x in added if x not in main_lines]
        kept = [x for x in removed if x in main_lines]
        if miss or kept:
            notes.append(f"{f}: 新增未并入 {len(miss)} 行；分支已删但 main 仍在 {len(kept)} 行")
    return (not notes), notes


def unlanded_commits(branch):
    """分支上「main 里找不到等价改动」的提交（`git cherry` 的 `+` 行）。

    判据是 patch-id，不是 commit sha：同一个改动只要在 main 上以任何形式落过
    （cherry-pick / 手工重打 / squash），patch-id 就对得上，算已落。这正是
    「分支基线太旧、内容其实早进 main」这类假冲突的判别器——它不被基线新旧干扰，
    只看改动本身在不在 main。
    """
    out = git("cherry", MAIN, branch)
    return [parts[1] for line in out.split("\n")
            for parts in [line.split()]
            if len(parts) > 1 and line.startswith("+")]


# 自动移植的体量闸门。commit 数骗人的场景：一个分支只有 1 条未落提交，但那一条
# 是上千行的大改动，cherry-pick 到当前 main 必然文本冲突、白烧一轮 build 门禁。
# 按「未落改动相对 main 的真实规模和文件数」放行，才符合「只差一点点」的本意。
PORT_MAX_FILES = int(os.environ.get("KG_PORT_MAX_FILES", "15"))
PORT_MAX_LINES = int(os.environ.get("KG_PORT_MAX_LINES", "600"))

# 冲突任务执行器的闸门。它把一个「冲突文件数」和「未落改动行数」都比较小的冲突分支
# 拆成单个、可验收、可回退的任务；太大的先收拢（converge）或人工判断，避免一次把
# 几十个文件的语义冲突塞给一个 agent。
RESOLVE_MAX_FILES = int(os.environ.get("KG_RESOLVE_MAX_FILES", "8"))
RESOLVE_MAX_LINES = int(os.environ.get("KG_RESOLVE_MAX_LINES", "1200"))


# 分支规模探测缓存：{branch@head@main: {files, lines}}。
# 和 Context Pack 的 context_probe_cache 同一套路，理由也同一件事：一支分支
# 要跑一次 merge-base + diff --numstat，本机实测约 0.4s；84 条冲突分支全量
# 量一遍 33s，而 `resolve --auto` 在守护里只有 RESOLVE_TIMEOUT 的预算
# （2026-10-27 07:12 实测 rc=124、整拍空转）。head 与 main 都没变时答案不变。
DIFF_CACHE = OPS / "diff_probe_cache.json"


def _diff_cache_key(branch: str, head: str, main_head: str) -> str:
    return f"{branch}@{head}@{main_head}"


def _diff_cache_load() -> dict:
    try:
        data = json.loads(DIFF_CACHE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _diff_cache_save(cache: dict) -> None:
    # 纯缓存，不承担任何账本职责：只留最近 600 条，避免无限增长。
    if len(cache) > 600:
        for stale in list(cache)[:len(cache) - 600]:
            cache.pop(stale, None)
    try:
        write_json(DIFF_CACHE, cache)
    except OSError:
        pass


def unlanded_diff_size_cached(branch, main_head="", cache=None):
    """`unlanded_diff_size` 的缓存版：head/main 没动就不重算。

    返回 (files, lines, cached?)。
    """
    own = cache is None
    cache = _diff_cache_load() if own else cache
    head = git("rev-parse", "--verify", branch) or ""
    main_head = main_head or git("rev-parse", MAIN)
    key = _diff_cache_key(branch, head, main_head)
    hit = cache.get(key)
    if isinstance(hit, dict) and "lines" in hit and "files" in hit:
        return int(hit["files"]), int(hit["lines"]), True
    nf, nl = unlanded_diff_size(branch)
    cache[key] = {"files": nf, "lines": nl}
    if own:
        _diff_cache_save(cache)
    return nf, nl, False


def unlanded_diff_size(branch):
    """分支相对 merge-base(main, branch) 的真实改动规模 (files, changed_lines)。

    用 merge-base 三点差：只数「main 还没有的那部分」，不含分支自己落后的旧基线。
    与 `git cherry`（按 patch-id）互补——cherry 判「在不在」，这里判「有多大」。
    """
    mb = git("merge-base", MAIN, branch).strip()
    if not mb:
        return (0, 0)
    out = git("diff", "--numstat", mb, branch)
    files = 0
    lines = 0
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        files += 1
        for tok in parts[:2]:
            if tok.isdigit():
                lines += int(tok)
    return (files, lines)


def conflict_burden(branch):
    """这条冲突分支真正要面对多少冲突文件。用 merge-tree 预演一次真实合并得到的
    冲突文件数——比 `scan` 的 nfiles（分支改了多少文件）更接近「要解多少」。
    0 表示其实能干净合并（scan 的 CONFLICT 可能只是索引态误判）。"""
    p = proc_run(["git", "-C", str(REPO), "merge-tree", "--write-tree",
                        "--name-only", MAIN, branch], capture_output=True, text=True)
    if p.returncode == 0:
        return 0
    files = []
    for line in p.stdout.splitlines()[1:]:
        if not line.strip():
            break
        files.append(line)
    return len(files)


def conflict_burden_map(rows=None, *, persist=True):
    """{branch: 冲突文件数}，按 main 版本缓存。merge-tree 预演不便宜，一屏状态
    不该每次都重算——只在 main 前进或出现新分支时重算一次，其余读缓存。

    `persist=False` 供 status 这类只读诊断使用：缓存未命中时只在本进程内计算，
    不把被 Git 跟踪的缓存文件改脏。写缓存只由真正执行编排的命令触发。
    """
    rows = rows if rows is not None else scan()
    cons = sorted(r["branch"] for r in rows if r["kind"] == "CONFLICT")
    key = git("rev-parse", MAIN)
    cache = OPS / "conflict_burden.json"
    try:
        data = json.loads(cache.read_text(encoding="utf-8"))
        if data.get("main") == key and data.get("branches") == cons:
            return data.get("burden") or {}
    except (OSError, ValueError):
        pass
    burden = {b: conflict_burden(b) for b in cons}
    if persist:
        try:
            cache.write_text(json.dumps(
                {"main": key, "branches": cons, "burden": burden},
                ensure_ascii=False, indent=1), encoding="utf-8")
        except OSError:
            pass
    return burden


def branch_content_landed(branch):
    """分支想表达的内容，是不是已经全部在 main 里了。

    两条独立判据，命中任意一条都算已落（都只读、都不动任何分支）：
      * patch-id 等价：`git cherry` 里没有 `+` —— 每个提交都在 main 找到等价改动；
      * 逐文件净零：分支相对自身 base 的增删行都能在 main 找到（见 branch_net_zero）。

    第一条对「分支带着旧基线、文件内容整体落后于 main」更稳，第二条对「分支提交
    被重排或拆分」更稳。取并集意味着判据更宽，所以只用于归档（不产生任何代码改动、
    不改任何分支），不参与 land 的放行判断。
    """
    if not changed_files(branch):
        return True, ["净零文件：分支相对自身基线没有文件级改动"]
    if not unlanded_commits(branch):
        return True, ["patch-id 等价：分支的每个提交都能在 main 找到等价改动"]
    return branch_net_zero(branch)


def cmd_supersede(args):
    """把「独有内容已全部在 main」的分支自动归档，不再当作冲突推给用户。

    默认只预演；`kgctl supersede --go` 才写进展台账并推送 main。
    只处理 ahead>0 的分支（ahead==0 的走 `kgctl reap`）。
    `--fast` 只跑 patch-id 判据（秒级），适合守护进程每个周期跑一遍；不带它则额外
    做逐文件比对（分钟级，能多捞出「提交被重排/拆分」的分支）。
    """
    go = "--go" in args
    fast = "--fast" in args
    if os.environ.get("KG_SUPERSEDE_LIGHT") == "1":
        # 自动周期只收口 exec 执行分支；不跑全量 scan()，否则 286 个分支逐个
        # merge-tree/merge-base 又会把一轮拖到超时。land 的 merge-tree 门禁不受影响。
        rows = [r for r in scan(light=True) if r["kind"] != "MERGED"]
    else:
        rows = [r for r in scan() if r["kind"] != "MERGED"]
    mode = "patch-id" if fast else "patch-id + 逐文件比对"
    print(f"扫描「分支独有内容是否已全部在 main」……（{mode}）\n")
    done = already_superseded()
    if done:
        print(f"（真相台账里已有 {len(done)} 条 superseded 记录，将跳过）\n")
    cands = []
    for r in sorted(rows, key=lambda x: (x["nfiles"], x["ahead"])):
        if r["branch"] in done:
            continue
        if r["nfiles"] == 0:
            # 空壳分支可能有几十上百个旧提交，但相对自身 merge-base 的树完全相等。
            # 先判文件净零，避免为每个分支跑昂贵的 `git cherry`；这正是守护进程
            # 每个周期 `supersede --fast` 长期扫不完、空分支又永远不消失的根因。
            ok, notes = True, ["净零文件"]
        elif fast:
            ok = not unlanded_commits(r["branch"])
            notes = ["patch-id 等价"] if ok else []
        else:
            ok, notes = branch_content_landed(r["branch"])
        if ok:
            cands.append(r)
    if not cands:
        print("没有可自动归档的分支：每个有改动的分支都还带着 main 里没有的内容。")
        return
    print(f"— 可自动归档（净贡献为零）共 {len(cands)} 个 —")
    for r in cands:
        print(f'   ahead={r["ahead"]:3d} files={r["nfiles"]:3d} conflicted={len(r["conflicts"]):3d} '
              f'{r["branch"]:46s} {r["subject"]}')
    if not go:
        print("\n（预演结束。加 --go 会逐个写进展台账并推送 main；不产生空合并提交。）")
        return
    OPS.mkdir(parents=True, exist_ok=True)
    _lock_take("supersede")
    try:
        _align_main()
        wt = _trunk_worktree()
        reset_trunk_head(wt)
        head_regenerable = _regenerable_head_paths(wt)
        dirty = [line for line in trunk_status(wt)
                 if not is_truth_path(line)
                 and not _is_zero_loss_noise(line, head_regenerable)]
        if dirty:
            print(f"× 主干工作树有非真相层改动，拒绝 supersede：{wt}")
            print("\n".join(dirty[:20])[:800])
            sys.exit(1)
        sync_trunk_truth(wt, "sync state before supersede")
        for r in cands:
            env = os.environ.copy()
            env.update({
                "KG_REPO": str(wt),
                "KG_TRUTH_LANE": r["branch"],
                "KG_TRUTH_COMMIT": git("rev-parse", r["branch"]),
                "KG_TRUTH_LANDED": "0",
                "KG_TRUTH_STATUS": "superseded",
                "KG_TRUTH_SOURCE": "kgctl supersede",
                "KG_TRUTH_SUMMARY": (
                    f'{r["branch"]} 相对自身基线的独有内容已逐文件确认全部存在于 main，'
                    "属重复分支，不产生空合并提交。"),
            })
            added = proc_run(
                [sys.executable, str(_truthctl_path()), "add", "progress",
                 f'{r["branch"]} 已被 main 完全覆盖（重复分支）'],
                cwd=str(wt), env=env, capture_output=True, text=True)
            if added.returncode != 0:
                raise RuntimeError(f'写进展台账失败: {(added.stdout + added.stderr).strip()[:400]}')
            print(f'  归档 {r["branch"]}: {added.stdout.strip()}')
        proc_run(["git", "-C", str(wt), "add", "ops/truth/progress.jsonl"], check=True)
        committed = proc_run(
            ["git", "-C", str(wt), "commit", "-m",
             f'chore(truth): mark {len(cands)} branches superseded by main'],
            capture_output=True, text=True)
        if committed.returncode != 0:
            raise RuntimeError(f"提交进展台账失败: {committed.stderr.strip()[:400]}")
        pushed = _push_main_with_one_retry(wt)
        if pushed:
            print("  " + pushed.replace("\n", "\n  "))
        new = git("rev-parse", "HEAD")
        _align_main_ref_to_origin(new)
        print(f'  已归档 {len(cands)} 个重复分支并推送 origin/main @ {new[:8]}')
    finally:
        _lock_drop()


# ---------------------------------------------------------------- 输入：唯一入口

def cmd_port(args):
    """把冲突分支的「未落提交」移植到当前 main，能过同一道门禁就直接落盘。

    为什么需要它：分支多起来以后，冲突队列真正的组成是两种——
      (a) 分支只差一两个提交没进 main，但基线太旧，于是 merge-tree 报冲突；
      (b) 分支真的和 main 改了同一处，需要人判断语义。
    (a) 不需要人。把那几条未落提交按序 cherry-pick 到当前 main 上，遇到冲突就停手
    放弃，跑通就交给 land 的同一道门禁。这样冲突队列只留下 (b)，用户要看的条目从
    几十条降到真正需要判断的那几条。

    安全约定：
      * 只在独立 worktree（`<state>-port-<slug>`）里操作，main 与源分支都不动；
      * cherry-pick 任一提交冲突就整体 --abort 并放弃，不猜、不用 ours/theirs；
      * 移植完成仍走 `kgctl land` 的完整门禁（merge-tree 预检 + 真实验证 +
        冲突标记扫描），门禁不过就丢弃，main 一动不动。
    默认只预演，`--go` 才真做。
    """
    if not args:
        sys.exit("用法: kgctl port <分支>|--auto [--max N] [--max-unlanded N] [--go]")
    go = "--go" in args
    auto = "--auto" in args
    limit = 4
    unlanded_max = 2
    for i, a in enumerate(args):
        if a == "--max" and i + 1 < len(args):
            try:
                limit = int(args[i + 1])
            except ValueError:
                pass
        if a == "--max-unlanded" and i + 1 < len(args):
            try:
                unlanded_max = int(args[i + 1])
            except ValueError:
                pass
    if auto:
        # 自动挑一条「只差 1..unlanded_max 个提交」的冲突分支——这是最安全的一类：
        # 改动面小，cherry-pick 若语义撞车会直接文本冲突并整体放弃，不去猜。
        # KG_PORT_SKIP（冒号分隔的分支名）由守护进程传入：上一轮移植失败的分支本轮跳过，
        # 不重复烧一次 cherry-pick + build 门禁。
        skip = {b for b in os.environ.get("KG_PORT_SKIP", "").split(":") if b}
        done = already_superseded()
        cands = []
        oversize = 0
        cached_raw = cached_conflict_branches()
        use_cache = cached_raw is not None
        cached = [b for b in (cached_raw or []) if b not in done and b not in skip]
        rows = ([{"branch": b, "kind": "CONFLICT"} for b in cached]
                if use_cache else scan())
        if use_cache:
            print(f"auto-port：冲突缓存命中 {len(cached)} 条，跳过全量 merge-tree 扫描")
        for r in rows:
            if r["kind"] != "CONFLICT" or r["branch"] in done or r["branch"] in skip:
                continue
            n = len(unlanded_commits(r["branch"]))
            if 1 <= n <= unlanded_max:
                nf, nl = unlanded_diff_size(r["branch"])
                if nf > PORT_MAX_FILES or nl > PORT_MAX_LINES:
                    oversize += 1
                    continue
                cands.append((n, nf, nl, r["branch"]))
        if not cands:
            skipped = f"（已跳过 {len(skip)} 个暂缓分支）" if skip else ""
            extra = f"，另有 {oversize} 条提交数少但改动体量超闸门（需人工/收敛）" if oversize else ""
            print(f"auto-port：没有「只差 1–{unlanded_max} 个提交且体量可控」的冲突分支。{skipped}{extra}")
            return
        n, nf, nl, branch = sorted(cands)[0]
        print(f"auto-port：选中 {branch}（未落 {n} 提交，{nf} 文件，{nl} 行）")
    else:
        branch = args[0]
        if not branch.startswith(BRANCH_PREFIX):
            sys.exit(f"只允许 port {BRANCH_PREFIX}* 分支")
    plus = unlanded_commits(branch)
    if not plus:
        print(f"{branch} 没有未落提交（内容已全部在 main）：用 supersede --go 归档即可。")
        print(f"PORT_RESULT branch={branch} outcome=already")
        return
    nf, nl = unlanded_diff_size(branch)
    if nf > PORT_MAX_FILES or nl > PORT_MAX_LINES:
        print(f"{branch} 未落改动体量 {nf} 文件 / {nl} 行，超过自动移植闸门 "
              f"({PORT_MAX_FILES} 文件 / {PORT_MAX_LINES} 行)。")
        print("  这类「单提交上千行」cherry-pick 到当前 main 必然文本冲突，自动移植会白烧一轮门禁；")
        print("  需要时先 converge 或人工解冲突，再走 land。")
        print(f"PORT_RESULT branch={branch} outcome=too_big")
        return
    print(f"{branch} 未落提交 {len(plus)} 条（main 里没有等价改动）：")
    for sha in plus:
        print(f"  {sha[:10]} {git('log', '-1', '--format=%s', sha)}")
    if len(plus) > limit:
        print(f"超过 --max {limit}：改动面太大，自动移植容易把「并集」猜成「二选一」。")
        print(f"  需要时显式加 --max {len(plus)}，或先用 converge 让它和同族分支一起收口。")
        print(f"PORT_RESULT branch={branch} outcome=too_big")
        return
    if not go:
        print("预演结束。加 --go 会把这些提交移植到当前 main 上的一条新分支，"
              "跑同一道验证门禁，过了才 land。")
        return
    if _lock_blocked():
        sys.exit(f"已有 land/port/converge 在进行（{LOCK}）")
    _align_main()
    base = git("rev-parse", f"origin/{MAIN}") or git("rev-parse", MAIN)
    slug = slugify(branch[len(BRANCH_PREFIX):])
    new_branch = f"{BRANCH_PREFIX}port-{slug}"
    wt = REPO.parent / f"{REPO.name}-port-{slug}"
    if git("rev-parse", "--verify", new_branch):
        print(f"× {new_branch} 已存在（可能是上一次移植留下的）。先确认/清理它再重跑。")
        print(f"PORT_RESULT branch={branch} outcome=blocked")
        return
    if wt.exists():
        print(f"× {wt} 已存在但不是本命令的产出，跳过。")
        print(f"PORT_RESULT branch={branch} outcome=blocked")
        return
    add = proc_run(["git", "-C", str(REPO), "worktree", "add", "-b", new_branch,
                          str(wt), base], capture_output=True, text=True)
    if add.returncode != 0:
        sys.exit(f"建 worktree 失败: {(add.stdout + add.stderr).strip()[:400]}")
    _link_side_dirs(wt)
    picked = 0
    already = 0
    for sha in plus:
        res = proc_run(["git", "-C", str(wt), "cherry-pick", "-x", sha],
                             capture_output=True, text=True)
        if res.returncode != 0:
            blob = res.stdout + res.stderr
            # 分支提交可能已被 hand 落地、或本身就是 `index on main:` / `WIP on`
            # 这类备份提交，cherry-pick 后变成 empty —— 这不是语义冲突，别拿它污染
            # 冲突队列，也不能 abort 掉前面已经 pick 成功的提交。就地 skip 继续。
            if "previous cherry-pick is now empty" in blob or "nothing to commit" in blob:
                proc_run(["git", "-C", str(wt), "cherry-pick", "--skip"],
                               capture_output=True, text=True)
                already += 1
                print(f"  skip  {sha[:10]}（empty，等价改动已在 main）")
                continue
            proc_run(["git", "-C", str(wt), "cherry-pick", "--abort"],
                           capture_output=True, text=True)
            print(f"× 移植 {sha[:10]} 时冲突，已 abort："
                  f"{blob.strip()[:400]}")
            picked = -1
            break
        picked += 1
        print(f"  picked {sha[:10]} {git('log', '-1', '--format=%s', sha)}")
    if picked < 0:
        proc_run(["git", "-C", str(REPO), "worktree", "remove", "--force", str(wt)],
                       capture_output=True, text=True)
        proc_run(["git", "-C", str(REPO), "branch", "-D", new_branch],
                       capture_output=True, text=True)
        print(f"  已回滚：{new_branch} 与它的 worktree 都不留，{branch} 原样不动。")
        print(f"PORT_RESULT branch={branch} outcome=conflict")
        return
    # 移植后树和 base 一致 = 这些改动其实已经在 main 里（只是 patch-id 不同）。
    # 这时不能交给 land：--no-ff 会产生一个空合并提交，污染历史。直接判重复。
    tree_diff = proc_run(["git", "-C", str(wt), "diff", "--stat", base, new_branch],
                               capture_output=True, text=True).stdout.strip()
    if not tree_diff:
        proc_run(["git", "-C", str(REPO), "worktree", "remove", "--force", str(wt)],
                       capture_output=True, text=True)
        proc_run(["git", "-C", str(REPO), "branch", "-D", new_branch],
                       capture_output=True, text=True)
        if picked == 0 and already:
            print(f"  分支全部 {already} 条提交 cherry-pick 后为空：内容已在 main。")
        else:
            print(f"  移植后树与 {base[:8]} 完全一致：改动已在 main（patch-id 不同而已）。")
        print(f"  已回滚 {new_branch}；用 supersede --go 归档 {branch} 即可。")
        print(f"PORT_RESULT branch={branch} outcome=already")
        return
    print(f"→ 移植完成：{new_branch}（{picked} 提交，基于 {base[:8]}）。交给 land 跑门禁。")
    # 用子进程跑 land：门禁失败时 land 会 sys.exit(1)，必须由本函数接住，
    # 才能把移植分支与它的 worktree 一起回滚——不留无人认领的 codex/port-* 残留。
    res = proc_run([sys.executable, str(Path(__file__).resolve()), "land", new_branch],
                         capture_output=True, text=True)
    print((res.stdout or "").rstrip())
    if res.returncode != 0:
        proc_run(["git", "-C", str(REPO), "worktree", "remove", "--force", str(wt)],
                       capture_output=True, text=True)
        proc_run(["git", "-C", str(REPO), "branch", "-D", new_branch],
                       capture_output=True, text=True)
        print(f"  land 未通过，已回滚 {new_branch} 与它的 worktree；{branch} 原样不动，main 未动。")
        print(f"PORT_RESULT branch={branch} outcome=failed")
        return
    print(f"✓ {new_branch} 已通过门禁并落盘。源分支 {branch} 未改动。")
    print(f"PORT_RESULT branch={branch} outcome=landed")

def load_lanes():
    """泳道的物理含义 = 它认领哪些文件（默认实现；把分支换成 PR 后仍成立）。"""
    if LANES.exists():
        return json.loads(LANES.read_text())
    return {"泳道": {}, "规则": []}


def cmd_inbox(args):
    """零散需求不需要用户分类：追加进账本，由自动挡负责路由。

    但「追加进哪个账本」必须先判归属。插件安装时 `.mcp.json` 里写死了一个
    `KG_REPO`，于是不管用户在哪个窗口、说的是哪个项目，记录都会落进那一个账本 ——
    2026-11-16 用户原话：「为什么我在别的窗口说别的东西都会落到另一个账本里…这不
    对呀」。修法是：投稿时按 cwd / 文件路径 / 文本线索现算归属（见
    ops/project_router.py）；**判不清就进全局待路由箱，绝不猜**。
    """
    OPS.mkdir(parents=True, exist_ok=True)
    if not args:
        lines = INBOX.read_text().splitlines() if INBOX.exists() else []
        shown = 0
        for i, line in enumerate(lines, 1):
            try:
                it = json.loads(line)
            except Exception:
                continue
            flag = " " if it.get("routed") else "*"
            print(f"{flag} #{i:03d} [{it['ts'][5:16]}] {it.get('text','')[:110]}")
            shown += 1
        if shown == 0:
            print("inbox 为空（没有待路由项）。新需求直接：kgctl inbox \"…\"")
        _print_routing_backlog()
        return
    if args[0] in ('-h', '--help'):
        print('用法: kgctl inbox "用户原话"')
        return
    text = " ".join(args)
    files = [f for f in os.environ.get("KG_INBOX_FILES", "").split(":") if f]
    declared_kind = os.environ.get("KG_INBOX_KIND", "unknown")
    try:
        import experience_contract
        effective_kind = experience_contract.infer_experience_kind(
            text, files, declared_kind)
    except Exception:
        effective_kind = declared_kind
    rec = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "text": text,
           "source": os.environ.get("KG_INBOX_SOURCE", "user"),
           "files": files,
           "kind": effective_kind,  # visual|ux|bug|arch|gate|unknown
           "routed": False, "lane": None}
    route = _route_record(text, files)
    if route["decision"] == "ambiguous":
        _stash_ambiguous(rec, route)
        return "ambiguous", route, None
    target_root = Path(route["root"]) if route.get("root") else REPO
    target_inbox = _inbox_path(target_root)
    target_inbox.parent.mkdir(parents=True, exist_ok=True)
    if route.get("project"):
        rec["project"] = route["project"]
        rec["project_root"] = str(target_root)
    with target_inbox.open("a") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    where = route.get("project") or target_root.name
    print(f"已记入唯一入口 {rec['ts']}：{text[:80]}", flush=True)
    if target_root.resolve() != REPO.resolve():
        print(f"（归属判定：这条属于「{where}」，已写进 {target_inbox}）", flush=True)
        return "routed-elsewhere", route, target_root
    else:
        print(f"（归属判定：属于「{where}」；无需分类，自动挡按 files 落到既有泳道）",
              flush=True)
    return "ok", route, target_root


def cmd_route_preview(args):
    """只读预演一条输入会落到哪个项目；不写账本，也不补登记注册表。

    这里刻意不复用 `_route_record()` 里的 `ensure_registered` / `_register_from_cwd`：
    面板输入时每敲一个字都会预演，预览若偷偷写注册表，就把只读动作变成了写操作。
    真正提交时 `cmd_inbox()` 仍走原来的登记逻辑；预览在内存里补上同一个 cwd 候选，
    提交前后的判定来源保持一致，但磁盘上的注册表一个字都不动。
    """
    if not args:
        print("用法：kgctl route-preview \"用户原话\"")
        return 0
    text = " ".join(args)
    files = [f for f in os.environ.get("KG_INBOX_FILES", "").split(":") if f]
    hint = os.environ.get("KG_INBOX_PROJECT") or ""
    cwd_hint = os.environ.get("KG_INBOX_CWD") or ""
    registry = project_router.load_registry()

    # 提交路径会把 cwd 指向的状态根自动登记后再匹配。预览不能写注册表，
    # 但必须在内存里放入同一个候选，否则会显示「判不清」而提交却落进该项目。
    def add_implicit_row(root, name):
        nonlocal registry
        root = root.resolve()
        row_id = project_router.identity(str(root))

        def same(row):
            try:
                same_path = Path(str(row.get("root") or "")).expanduser().resolve() == root
            except (OSError, ValueError):
                same_path = False
            return same_path or (bool(row_id) and row.get("identity") == row_id)

        existing = next((row for row in registry if same(row)), None)
        if existing:
            return existing
        row = {"name": str(name), "root": str(root),
               "aliases": [], "clues": [], "identity": row_id}
        registry = list(registry) + [row]
        return row

    # `_route_record()` 先 ensure_registered(REPO)，再从 cwd 登记。预览按同样顺序
    # 在内存里补候选：少一个都会让「预演说判不清、提交却落进某个项目」。
    add_implicit_row(REPO, REPO.name)
    def implicit_root_from_cwd():
        if not cwd_hint:
            return None
        try:
            base = Path(cwd_hint).expanduser()
        except (OSError, ValueError):
            return None
        if not base.is_dir():
            return None
        for cand in _state_root_candidates(base):
            try:
                if looks_like_state_root(cand):
                    return cand.resolve()
            except OSError:
                continue
        return None

    implicit_root = implicit_root_from_cwd()
    if implicit_root:
        add_implicit_row(implicit_root, implicit_root.name)

    if hint:
        detail = []
        pinned = project_router.resolve_hint(hint, registry, detail=detail)
        if pinned:
            route = {"decision": "resolved", "project": pinned["name"],
                     "root": pinned["root"], "score": 1000,
                     "reasons": ["调用方明确指定了「%s」" % hint], "candidates": []}
        else:
            route = {"decision": "ambiguous", "project": None, "root": None,
                     "score": 0, "candidates": [],
                     "reasons": detail or [
                         "调用方指定了「%s」，但注册表里没有这个项目" % hint]}
    else:
        route = project_router.match(text, files, registry, cwd=cwd_hint or None)
        if route["decision"] == "none" and (cwd_hint or len(registry) > 1):
            route = dict(route)
            route["decision"] = "ambiguous"
            route["reasons"] = [
                (f"调用方给的 cwd「{cwd_hint}」不在任何已注册项目里" if cwd_hint
                 else "有多个已注册项目，但这条猜不出属于哪个")]
        elif route["decision"] == "none" and REPO:
            # cmd_inbox 的最终落点是 `route["root"] or REPO`。预览必须说出这个
            # 兜底，不能一边显示「判不清」，一边提交时悄悄写进绑定项目。
            route = dict(route)
            route["decision"] = "none"
            # 真实提交在 route.root 为空时用 target_root.name；这里必须同一口径。
            route["project"] = REPO.name
            route["root"] = str(REPO)
            route["reasons"] = [
                "没有其它线索，默认按当前绑定项目落账；如不是，请在原话里点名项目"]
    reasons = route.get("reasons") or []
    print(json.dumps({
        "decision": route.get("decision"),
        "project": route.get("project"),
        "root": route.get("root"),
        "reasons": reasons,
        "candidates": [r.get("name") for r in (route.get("candidates") or [])
                       if r.get("name")],
        "error": route.get("error"),
    }, ensure_ascii=False))
    return 0


def _inbox_path(root) -> Path:
    """某个状态根对应的输入账本。路由到别的项目时不能再写死模块级 INBOX。"""
    return Path(root) / "ops" / "tasks" / "inbox.jsonl"


def _route_record(text, files):
    """算这条投稿属于哪个项目。只做判定 + 登记当前项目，不写任何账本。"""
    try:
        project_router.ensure_registered(REPO)
        hint = os.environ.get("KG_INBOX_PROJECT") or ""
        cwd_hint = os.environ.get("KG_INBOX_CWD") or ""
        if cwd_hint:
            _register_from_cwd(cwd_hint)
        registry = project_router.load_registry()
        if hint:
            why = []
            pinned = project_router.resolve_hint(hint, registry, detail=why)
            if pinned:
                return {"decision": "resolved", "project": pinned["name"],
                        "root": pinned["root"], "score": 1000,
                        "reasons": [f"调用方明确指定了「{hint}」"], "candidates": []}
            # 两种停法都不许猜：① 指定了名字但重名/匹配到多个（why 里有真实原因）；
            # ② 注册表里根本没有这个名字。绝不回退到安装时写死的那个账本。
            reason = why[0] if why else f"调用方指定了「{hint}」，但注册表里没有这个项目"
            return {"decision": "ambiguous", "project": None, "root": None,
                    "score": 0, "candidates": [],
                    "reasons": [reason]}
        got = project_router.match(text, files, registry, cwd=cwd_hint or None)
        if got["decision"] == "none" and (cwd_hint or registry):
            # 调用方给了 cwd / 已经有多项目注册表，却仍然谁都不像 —— 这时候回退到
            # 安装时写死的账本，就是用户抱怨的那个 bug。宁可停，不许猜。
            if cwd_hint or len(registry) > 1:
                got = dict(got)
                got["decision"] = "ambiguous"
                got["reasons"] = [
                    (f"调用方给的 cwd「{cwd_hint}」不在任何已注册项目里" if cwd_hint
                     else "有多个已注册项目，但这条猜不出属于哪个")]
        return got
    except Exception as exc:  # 归属判定本身不该让投稿失败
        return {"decision": "none", "project": None, "root": None, "score": 0,
                "reasons": [], "candidates": [],
                "error": f"{type(exc).__name__}: {exc}"}


def _register_from_cwd(cwd_hint):
    """cwd 指向一个还没注册过的项目时，顺手把它登记进来。

    这是「在别的项目窗口里说话」能真正工作的那一环：MCP 进程是全局单例，看不到
    用户开的是哪个窗口，只能靠调用方把 cwd 传进来。传进来的 cwd 若指向一个合法的
    状态根（同时有 ops/tasks 和 ops/truth），就说明用户是在那个项目里说话 —— 登记
    它，下一次投稿它就在候选里。

    只在「确实像状态根」时才登记：普通目录、临时目录、插件安装缓存都不算。
    """
    try:
        base = Path(cwd_hint).expanduser()
        if not base.is_dir():
            return None
    except (OSError, ValueError):
        return None
    for cand in _state_root_candidates(base):
        try:
            if looks_like_state_root(cand):
                return project_router.ensure_registered(cand)
        except OSError:
            continue
    return None


def _state_root_candidates(base):
    """从 cwd 往上找可能的项目根：git 顶层、以及同仓库的落盘主干。

    `KG_TRUNK` 只有在和当前 cwd **属于同一个仓库**时才算候选。它是安装时写进
    `.mcp.json` 的、指向某个特定项目的落盘主干；用户换到另一个项目说话时，这个
    环境变量依然存在，照单全收就会把无关项目登记进注册表（2026-11-16 冒烟实测：
    注册表里凭空多出一条 `knowledge-graph-trunk`）。
    """
    cands = []
    out = proc_run(["git", "-C", str(base), "rev-parse", "--show-toplevel"],
                   capture_output=True, text=True)
    if out.returncode == 0 and out.stdout.strip():
        top = Path(out.stdout.strip()).resolve()
        cands.append(top)
        top_ident = project_router.identity(top)
        trunk_env = os.environ.get("KG_TRUNK")
        if trunk_env:
            trunk = Path(trunk_env).expanduser()
            if top_ident and project_router.identity(trunk) == top_ident:
                cands.append(trunk)
        cands.append(top.parent / (top.name + "-trunk"))
    cands.append(base)
    return cands


def cmd_projects(args):
    """多项目注册表：让「万法归一」的入口真的能认出不止一个项目。"""
    sub = args[0] if args else "list"
    if sub in ("-h", "--help"):
        print("用法：kgctl projects [list | register <名字> <状态根> | scan <目录> | forget <名字>]")
        return
    if sub == "list":
        registry = project_router.load_registry()
        print(f"注册表 {project_router.registry_path()}")
        if not registry:
            print("（空。first run：kgctl projects register <项目名> <该项目的状态根>）")
        for p in registry:
            mark = " ← 当前绑定" if Path(p["root"]).resolve() == REPO.resolve() else ""
            print(f"  {p['name']}{mark}")
            print(f"    root  {p['root']}")
            if p.get("clues"):
                print(f"    线索  {'、'.join(p['clues'])}")
        backlog = project_router.routing_inbox_path()
        if backlog.exists():
            pending = project_router.pending_routing_records(backlog)
            print(f"  待路由箱 {backlog}（{len(pending)} 条待复核；原始记录 {len(read_jsonl(backlog))} 条）")
        return
    if sub == "register":
        if len(args) < 3:
            sys.exit('用法：kgctl projects register <项目名> <该项目的状态根>')
        name, root = args[1], Path(args[2]).expanduser()
        if not looks_like_state_root(root):
            sys.exit(f"× {root} 不像状态根（需要同时有 ops/tasks 和 ops/truth）；"
                     "先在该项目跑 install.sh，别把没落账的地方注册进来")
        clues = [c for c in (args[3:] or []) if c.strip()]
        row = project_router.register(name, root, clues=clues)
        print(f"已注册「{row['name']}」→ {row['root']}")
        if clues:
            print(f"  线索 {'、'.join(clues)}")
        return
    if sub == "scan":
        base = Path(args[1]).expanduser() if len(args) > 1 else Path.home() / ".newmax" / "workspace"
        found = project_router.discover(base)
        # 按**仓库身份**判断「已注册」，不能按 root 字符串比：discover 归并后给出的
        # root 是同一仓库里路径最短的那个 worktree，未必等于注册表里存的那一个。
        registered = project_router.load_registry()
        known_roots = {p["root"] for p in registered}
        known_idents = {p.get("identity") for p in registered if p.get("identity")}
        print(f"扫描 {base}（只读，不自动注册）：")
        if not found:
            print("  没找到带 ops/tasks + ops/truth 的项目。")
        for row in found:
            known = (row["root"] in known_roots
                     or (row.get("identity") and row["identity"] in known_idents))
            mark = "已注册" if known else "未注册"
            sites = row.get("sites") or [row["root"]]
            extra = f"（{len(sites)} 个 worktree）" if len(sites) > 1 else ""
            print(f"  [{mark}] {row['name']}  {row['root']}{extra}")
        print("  注册：kgctl projects register <名字> <root>")
        return
    if sub == "forget":
        if len(args) < 2:
            sys.exit('用法：kgctl projects forget <项目名>')
        target = args[1]
        registry = project_router.load_registry()
        kept = [p for p in registry
                if p["name"] != target and Path(p["root"]).name != target]
        if len(kept) == len(registry):
            sys.exit(f"× 注册表里没有「{target}」")
        project_router.save_registry(kept)
        print(f"已从注册表移除「{target}」（不动任何项目文件）")
        return
    sys.exit(f"× 不认识的子命令 {sub}；可用 list / register / scan / forget")


def _stash_ambiguous(rec, route):
    """判不清归属：进全局待路由箱 + 用人话说明，**不写任何项目账本**。"""
    names = "、".join(c["name"] for c in route.get("candidates") or []) or "未知"
    row = dict(rec)
    row["candidates"] = route.get("candidates") or []
    row["reasons"] = route.get("reasons") or []
    path = project_router.stash_ambiguous(row)
    print(f"× 分不清这条属于哪个项目（候选：{names}）", flush=True)
    print(f"  已放全局待路由箱，没写进任何项目账本：{path}", flush=True)
    print("  想直接指派：重发时带上项目名/路径，或设 KG_INBOX_PROJECT=<项目名>。", flush=True)


def _print_routing_backlog():
    """待路由箱里有东西时，列出来 —— 静默堆积等于丢失。"""
    try:
        path = project_router.routing_inbox_path()
        if not path.exists():
            return
        pending = project_router.pending_routing_records(path)
        if pending:
            print(f"\n全局待路由箱 {len(pending)} 条待复核（未写进任何项目账本）：{path}")
            for item in pending[-5:]:
                r = item["record"]
                print(f"  - [{r.get('ts','')[-11:]}] {item['fingerprint']} "
                      f"{str(r.get('text',''))[:70]}")
    except Exception:
        pass


def cmd_route_inbox(args):
    """复核全局待路由箱：只读列出，或把一条明确指派给某个项目。

    自动路由判不清时进全局箱，绝不猜；但人看过一遍之后，原话里的产品名、日志里的
    项目路径往往是明确证据。这里给这条证据一个显式出口：默认只读，必须同时给出
    指纹 + 项目 + `--go` 才写。原始记录不删、不回写，只追加一份复核凭证。
    """
    if args and args[0] in ('-h', '--help'):
        print('用法：kgctl route-inbox '
              '[--fingerprint <指纹> --project <项目名> [--reason "为什么"]] [--go] [--json]')
        print('  kgctl route-inbox                  # 只读列出待复核项')
        print('  kgctl route-inbox --json           # 只读清单，输出机器可解析 JSON')
        print('  kgctl route-inbox --fingerprint a1b2 --project knowledge-graph '
              '--reason "原话点名知识图谱" --go')
        return 0
    go = '--go' in args
    json_out = '--json' in args
    rest = [a for a in args if a not in ('--go', '--json')]
    fingerprint, project_hint, reason = None, None, ''
    i = 0
    while i < len(rest):
        flag = rest[i]
        if flag in ('--fingerprint', '--project', '--reason') and i + 1 < len(rest):
            value = rest[i + 1]
            if flag == '--fingerprint':
                fingerprint = value
            elif flag == '--project':
                project_hint = value
            else:
                reason = value
            i += 2
            continue
        sys.exit(f'× 不认识的参数 {flag}')

    path = project_router.routing_inbox_path()
    pending = project_router.pending_routing_records(path)
    if not project_hint and not fingerprint:
        if not pending:
            if json_out:
                print(json.dumps({"status": "ok", "count": 0, "items": [],
                                  "path": str(path)}, ensure_ascii=False))
                return 0
            print('全局待路由箱为空（没有待复核项）。')
            return 0
        if json_out:
            items = []
            for item in pending:
                row = item["record"]
                candidates = [c.get('name') for c in (row.get('candidates') or [])
                              if isinstance(c, dict) and c.get('name')]
                items.append({
                    "index": item["index"],
                    "fingerprint": item["fingerprint"],
                    "ts": row.get('ts'),
                    "text": str(row.get('text') or ''),
                    "candidates": candidates,
                })
            print(json.dumps({"status": "ok", "count": len(items),
                              "items": items, "path": str(path)},
                             ensure_ascii=False))
            return 0
        print(f'全局待路由箱 {len(pending)} 条待复核：{path}')
        for item in pending:
            row = item["record"]
            text = str(row.get('text') or '')
            candidates = [c.get('name') for c in (row.get('candidates') or [])
                          if isinstance(c, dict) and c.get('name')]
            context = f' 候选：{"、".join(candidates)}' if candidates else ''
            print(f"  #{item['index']:03d} {item['fingerprint']} "
                  f"[{row.get('ts','')[-11:]}] {text[:84]}{context}")
        print('\n指派：kgctl route-inbox --fingerprint <指纹> --project <项目名> '
              '--reason "证据" --go')
        return 0

    if not fingerprint or not project_hint:
        sys.exit('× 指派必须同时给出 --fingerprint 和 --project；'
                 '先跑 kgctl route-inbox 看指纹')
    matches = [item for item in pending if item['fingerprint'] == fingerprint]
    if not matches:
        sys.exit(f'× 待复核箱里没有指纹 {fingerprint}（可能已指派；'
                 '先跑 kgctl route-inbox 刷新）')
    item = matches[0]
    why = []
    pinned = project_router.resolve_hint(project_hint, detail=why)
    if not pinned:
        sys.exit('× 项目指派有歧义或不存在：' + (why[0] if why else project_hint))
    target_root = Path(pinned['root'])
    if not looks_like_state_root(target_root):
        sys.exit(f'× {target_root} 不像状态根；不写入')

    print(f"待复核 #{item['index']:03d} [{item['record'].get('ts','')}] "
          f"{str(item['record'].get('text',''))[:100]}")
    print(f'指派到「{pinned["name"]}」→ {target_root}')
    print(f'理由：{reason or "人工复核确认归属"}')
    if not go:
        print('\n预演：未写任何账本。确认后加 --go。')
        if json_out:
            print(json.dumps({"status": "ok", "written": False,
                              "fingerprint": fingerprint,
                              "project": pinned["name"],
                              "reason": reason or '人工复核确认归属'},
                             ensure_ascii=False))
        return 0

    source = item['record']
    target_row = {k: v for k, v in source.items()
                  if k not in ('status', 'candidates', 'reasons', 'routed')}
    target_row.update({
        'project': pinned['name'],
        'project_root': str(target_root),
        'routed': False,
        'lane': None,
        'routing_review': {
            'fingerprint': fingerprint,
            'reason': reason or '人工复核确认归属',
            'source': str(path),
        },
    })
    target_inbox = _inbox_path(target_root)
    target_inbox.parent.mkdir(parents=True, exist_ok=True)
    with target_inbox.open('a', encoding='utf-8') as fh:
        fh.write(json.dumps(target_row, ensure_ascii=False) + '\n')

    review_path = project_router.record_routing_review(
        item['index'], source, pinned['name'], target_root,
        reason or '人工复核确认归属')
    print(f'已追加到 {target_inbox}')
    print(f'复核凭证已追加（原记录不回写、不删除）：{review_path}')
    print('只追加到目标项目唯一入口；归类由目标项目自己的 tick / route 处理。')
    if json_out:
        print(json.dumps({"status": "ok", "written": True,
                          "fingerprint": fingerprint,
                          "project": pinned["name"],
                          "reason": reason or '人工复核确认归属',
                          "target_inbox": str(target_inbox),
                          "review_path": str(review_path)},
                         ensure_ascii=False))
    return 0


def cmd_intake(args):
    """一句话入口：记录原话 -> 归类 -> 刷新真相 -> 给出下一步。

    这是给 MCP / skill 用的「一次动作走完整条链」入口。`inbox` 仍保留纯追加语义，
    方便脚本或调试；普通对话应该走 `intake`，用户不该记两步命令。
    """
    if not args:
        sys.exit('用法: kgctl intake "用户原话"')
    if args[0] in ('-h', '--help'):
        print('用法: kgctl intake "用户原话"')
        return
    _restore_truth_keep_files_from_origin()
    got = cmd_inbox(args)
    outcome, route, target_root = (got if isinstance(got, tuple) else (got, None, None))
    sys.stdout.flush()
    if outcome == "ambiguous":
        print("\n这条分不清属于哪个项目，已经放进全局待路由箱；"
              "**没有**写进任何项目账本，也没有在这个项目上跑路由/落盘。", flush=True)
        print("指派后再跑一次即可：kgctl intake \"同上，指定 <项目名>\"。", flush=True)
        return
    if outcome == "routed-elsewhere":
        # 只把记录写进目标 inbox 是**半个动作**：没有守护在跑那个项目时，这条需求
        # 会一直停在「待路由」，既不在任何看板上，也没人分类。所以这里把归类这一步
        # 当场在目标项目里跑掉（只写它自己的泳道/问题台账，不 land、不 merge）。
        print("\n[接力] 在目标项目里归类这条投稿", flush=True)
        _relay_route_to_project(target_root, route)
        print("\n这条归「%s」，已写进它的账本并完成归类；落盘仍由那个项目自己决定。"
              % (route.get("project") if route else "?", ), flush=True)
        return
    print("\n[1/5] route inbox", flush=True)
    _truth("route", "--go")
    print("\n[2/5] refresh truth", flush=True)
    _truth("snapshot")
    print("\n[3/5] refresh board / dashboard", flush=True)
    cmd_board([])
    cmd_dash([])
    print("\n[4/5] commit truth state", flush=True)
    sync_and_push_truth_state("sync from intake")
    print("\n[5/5] what to do next", flush=True)
    _truth("next")

def cmd_route(args):
    """权威路由入口：与 `kgctl tick` 完全同一条实现。

    委托给 truthctl 的 route，读写同一份 inbox 与问题台账。旧的「按文件重叠给建议」
    挪到 `kgctl suggest`，避免「两个 route 各读各的文件、各说各话」再次出现。

    `--all` 再多扫一层：除当前绑定项目，把**其他已注册项目**的 inbox 也路由掉。
    守护是全局单例、只认一个 `KG_REPO`，没有这一层，用户在别的项目窗口里提的
    需求会永远停在「待路由」（2026-11-18 实测：`codex-autopilot` 账本里 8 条
    躺了 7~20 天，而守护每 15 分钟都报 rc=0）。
    """
    sweep = "--all" in args
    rest = [a for a in args if a != "--all"]
    rc = _truth("route", *rest)
    if sweep:
        # 绑定项目的退出码以 rc 为准；别的项目各自的失败已在它自己的输出里如实打了
        # 出来，不回滚、也不冒充成绑定项目的成功或失败。
        _route_all_projects(go="--go" in rest)
    return rc


def _registered_roots(exclude=None) -> list:
    """已注册项目里去重后的状态根（按 git 仓库身份去重，不按路径字符串）。"""
    out, seen = [], set()
    skip = {str(Path(exclude).resolve())} if exclude else set()
    try:
        registry = project_router.load_registry()
    except Exception:
        return out
    for row in registry:
        root = Path(str(row.get("root") or "")).expanduser()
        if not str(root):
            continue
        try:
            key = str(root.resolve())
        except OSError:
            continue
        if key in seen or key in skip:
            continue
        if not looks_like_state_root(root):
            continue
        seen.add(key)
        out.append((row.get("name") or root.name, root))
    return out


def _route_all_projects(go=True) -> list:
    """把**其他已注册项目**各自 inbox 里的待路由项，交给它们自己的 truthctl 归类。

    为什么需要（2026-11-18 实测）：守护是全局单例，route pass 只跑当前绑定的
    `KG_REPO`。于是「万法归一」入口只在绑定项目上归一——用户在 `codex-autopilot`
    这类别的项目窗口提的需求写进了它自己的 inbox，却没有任何人在跑它的 route，
    永久停在 `routed=false`：既不在看板上、也不进台账、也不报错。

    这里只跑目标项目自己的 `truthctl route`（写它自己的泳道 + 问题台账 + 回写
    routed），不 land、不 merge、不碰代码，也不动当前绑定项目的账本。某个项目
    失败只如实报出来，不影响其他项目、也不改调用方的退出码。
    """
    targets = _registered_roots(exclude=REPO)
    if not targets:
        return []
    results = []
    for name, root in targets:
        inbox = root / "ops" / "tasks" / "inbox.jsonl"
        try:
            pending = [r for r in read_jsonl(inbox) if not r.get("routed")]
        except OSError:
            pending = []
        if not pending:
            continue
        own = root / "ops" / "truthctl.py"
        path = own if own.is_file() else (RUNTIME_OPS / "truthctl.py")
        if not path.is_file():
            print(f"  ! 跳过「{name}」：找不到 truthctl（{path}）", flush=True)
            results.append({"project": name, "root": str(root), "pending": len(pending),
                            "ok": False, "detail": "找不到 truthctl"})
            continue
        env = os.environ.copy()
        env["KG_REPO"] = str(root)
        env.pop("KG_TRUNK", None)
        argv = [sys.executable, str(path), "route"] + (["--go"] if go else [])
        try:
            res = proc_run(argv, cwd=str(root), env=env,
                           capture_output=True, text=True)
        except OSError as exc:
            print(f"  ! 跳过「{name}」：调不起 truthctl（{exc}）", flush=True)
            results.append({"project": name, "root": str(root), "pending": len(pending),
                            "ok": False, "detail": str(exc)})
            continue
        ok = res.returncode == 0
        print(f"\n[路由接力] 「{name}」待路由 {len(pending)} 条 "
              f"({'已归类' if ok else '失败'}）", flush=True)
        for line in ((res.stdout or "") + (res.stderr or "")).strip().splitlines():
            if line.strip():
                print("  " + line, flush=True)
        results.append({"project": name, "root": str(root), "pending": len(pending),
                        "ok": ok, "detail": (res.stderr or "").strip()[-200:]})
    return results


def cmd_suggest(args):
    """按文件重叠给「该并进哪个既有分支」的建议（只读，不落账）。"""
    lanes = load_lanes()
    if not INBOX.exists():
        print("inbox 为空"); return
    items = []
    for i, line in enumerate(INBOX.read_text().splitlines(), 1):
        try:
            it = json.loads(line)
        except Exception:
            continue
        if not it.get("routed"):
            it["_n"] = i
            items.append(it)
    if not items:
        print("没有待路由项"); return
    rows = [r for r in scan() if r["kind"] != "MERGED"]
    print(f"待路由 {len(items)} 项，按文件落在既有泳道：\n")
    for it in items:
        files = it.get("files") or []
        hits = []
        for r in rows:
            ov = set(files) & set(r["files"])
            if ov:
                hits.append((len(ov), r["branch"], sorted(ov)[:3]))
        hits.sort(reverse=True)
        if hits:
            print(f" #{it['_n']:03d} {it['text'][:70]}")
            for n, b, ov in hits[:3]:
                print(f"      -> {b}（{n} 文件重叠：{', '.join(ov)}）")
        else:
            print(f" #{it['_n']:03d} {it['text'][:70]}")
            print(f"      -> 无匹配泳道，建议开新泳道：kgctl new <名字>")
    print("\n（路由是给自动挡的建议；落地动作是 land 入队或起新泳道）")


# ---------------------------------------------------------------- 分诊

def scan(light=False, check_markers=True):
    # 已裁决的源分支不再算「待裁决冲突」或「可落盘泳道」。resolve.json 里
    # landed/abandoned 的、progress.jsonl 里 superseded 的，git 层还可能显示
    # ahead+conflict 或 ahead+clean（它们本来就是没合进 main 的历史分支），只按
    # ahead/conflict 判定就会把它们反复捞回 C 组或 land 队列：队列数字虚高，
    # 守护进程每轮还重拆同一条已收口的分支。单列一档 SETTLED。
    settled = set()
    if not light:
        settled = _decided_resolve_branches() | already_superseded()
    index = branch_index()
    branches = list(index) if index is not None else codex_branches()
    branches = [
        b for b in branches
        if b.startswith(BRANCH_PREFIX)
        and (not light or b.startswith("codex/exec-"))
        and not _is_generated_branch(b)
    ]

    def branch_row(b):
        # 收拢分支是自动挡生成的任务容器，不是待裁决的用户分支。把它排除在一屏 /
        # matrix / queue 之外，否则它自己带 conflict markers 时会被当成“残留冲突
        # 标记”反复报出来，用户会误以为还有一条工作没收拾。
        meta = index.get(b) if index is not None else None
        if meta:
            ahead, behind = meta["ahead"], meta["behind"]
            ts, subject = meta["ts"], meta["subject"]
        else:
            ahead, behind = counts(b)
            ts = int(git("log", "-1", "--format=%ct", b) or 0)
            subject = git("log", "-1", "--format=%s", b)[:70]
        markers = []
        if ahead == 0:
            kind, conf = "MERGED", []
            files = []
        else:
            files = changed_files(b)
            conf = conflict_files(b)
            markers = unresolved_marker_files(b) if check_markers and not conf else []
            kind = "CONFLICT" if conf else ("UNRESOLVED" if markers else "CLEAN")
            if b in settled:
                kind = "SETTLED"
        return dict(branch=b, ahead=ahead, behind=behind,
                    age=round((time.time() - ts) / 86400, 1) if ts else -1,
                    subject=subject,
                    nfiles=len(files), files=files, kind=kind, conflicts=conf,
                    markers=markers)

    # The 461-branch checkout spends most of its time in independent, read-only
    # Git subprocesses. Run one branch per available core so full status remains
    # an exact snapshot without serializing hundreds of merge/grep checks.
    try:
        workers = int(os.environ.get("KG_SCAN_WORKERS", "0") or 0)
    except ValueError:
        workers = 0
    if workers <= 0:
        # These workers only launch read-only Git subprocesses. Two per core
        # fills the I/O queue without changing the daemon's execution slots.
        workers = max(4, (os.cpu_count() or 1) * 2)
    workers = max(1, min(len(branches), workers))
    if workers == 1:
        return [branch_row(b) for b in branches]
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(branch_row, branches))


def cmd_matrix(args):
    rows = scan()
    json.dump(rows, (OPS / "matrix.json").open("w"), ensure_ascii=False, indent=1)
    g = {"MERGED": [], "CLEAN": [], "CONFLICT": [], "UNRESOLVED": [], "SETTLED": []}
    for r in rows:
        g[r["kind"]].append(r)
    acc = _acceptance_by_lane()
    landable = [r for r in g["CLEAN"] if row_is_landable(r, acc)]
    paused = [r for r in g["CLEAN"] if row_is_gate_paused(r, acc)]
    empty = [r for r in g["CLEAN"] if row_is_empty_candidate(r)]
    print(f"仓库 {REPO}")
    print(f"主干 {MAIN} @ {git('log','-1','--format=%h %s',MAIN)[:60]}\n")
    print(f"codex 分支 {len(rows)} 个 ->  已合并 {len(g['MERGED'])} | "
          f"能干净合且可入队 {len(landable)} | 门禁暂缓 {len(paused)} | "
          f"0 文件空壳 {len(empty)} | "
          f"有冲突 {len(g['CONFLICT'])} | "
          f"残留冲突标记 {len(g['UNRESOLVED'])} | 已裁决 {len(g['SETTLED'])}\n")

    print("— A 已完全合并（可回收）—")
    for r in sorted(g["MERGED"], key=lambda x: -x["behind"]):
        print(f"   behind={r['behind']:4d} age={r['age']:5.1f}d  {r['branch']:44s} {r['subject']}")

    print("\n— B 无冲突·可入队 —")
    for r in sorted(landable, key=lambda x: (x["ahead"], -x["behind"])):
        print(f"   ahead={r['ahead']:3d} behind={r['behind']:4d} {r['nfiles']:3d}文件 "
              f"age={r['age']:4.1f}d  {r['branch']:44s} {r['subject']}")
    if paused:
        print("\n— B2 门禁预跑失败·暂缓自动落盘（等人工签收或修到过门禁）—")
        for r in sorted(paused, key=lambda x: (x["ahead"], -x["behind"])):
            print(f"   ahead={r['ahead']:3d} behind={r['behind']:4d} {r['nfiles']:3d}文件 "
                  f"age={r['age']:4.1f}d  {r['branch']:44s} {r['subject']}")
    if empty:
        print(f"   另有 {len(empty)} 个 0 文件空壳，等待 supersede 归档")

    print("\n— C 有冲突·必须裁决（同族不可并行）—")
    byfile = {}
    for r in g["CONFLICT"]:
        for f in r["conflicts"]:
            byfile.setdefault(f, []).append(r["branch"])
    for f, bs in sorted(byfile.items(), key=lambda kv: -len(kv[1]))[:8]:
        print(f"   {f}")
        for b in bs[:6]:
            print(f"       <- {b}")
        if len(bs) > 6:
            print(f"       ... 共 {len(bs)} 个分支抢这个文件")
    print(f"\n（C 组 {len(g['CONFLICT'])} 个分支 / "
          f"{len({f for r in g['CONFLICT'] for f in r['conflicts']})} 个冲突文件）")

    print("\n— D 残留冲突标记·禁止落盘（先在 convergence worktree 解干净）—")
    for r in sorted(g["UNRESOLVED"], key=lambda x: (x["ahead"], x["branch"])):
        print(f"   {r['branch']:44s} {len(r['markers']):3d}文件 {r['subject']}")
        for f in r["markers"][:3]:
            print(f"       {f}")
        if len(r["markers"]) > 3:
            print(f"       ... 共 {len(r['markers'])} 个文件")
    print("明细：ops/tasks/matrix.json")

    if g["SETTLED"]:
        print("\n— E 已裁决·不再计入冲突队列（landed/abandoned/superseded）—")
        for r in sorted(g["SETTLED"], key=lambda x: (x["ahead"], x["branch"])):
            print(f"   ahead={r['ahead']:3d} behind={r['behind']:4d} "
                  f"{r['branch']:44s} {r['subject']}")


def _acceptance_by_lane() -> dict:
    """lane(=分支名) → 最新一条验收记录（按台账追加顺序取最后一条）。

    存在的理由：队列只报「有几个提交、落后多少」，不报「这个分支的门禁跑了没、过没过」。
    心跳拍因此只能说「队列没有附带门禁证据」而不敢 land —— 空拍的一半原因在这。
    """
    out = {}
    for r in read_jsonl(REPO / "ops" / "truth" / "acceptance.jsonl"):
        lane = r.get("lane")
        if lane:
            out[lane] = r
    return out


def _failed_preflight_gate(rec: dict | None) -> bool:
    """这条 lane 的最后一次门禁预跑是否已经明确失败。

    只认「exit 非0 + 未落盘门禁预跑失败」这类显式失败证据。没有记录、
    老式 todo 记录、或者 exit 0 的 verified 记录都不得误判成暂缓。
    """
    if not isinstance(rec, dict):
        return False
    if rec.get("status") not in ("void", "blocked"):
        return False
    evidence = str(rec.get("evidence") or "")
    note = str(rec.get("note") or "")
    return "exit 非0" in evidence and "门禁预跑失败" in note


def _row_has_clean_changes(row: dict) -> bool:
    return row.get("kind") == "CLEAN" and int(row.get("nfiles") or 0) > 0


def row_is_landable(row: dict, acc: dict | None = None) -> bool:
    """只有真的改了文件的 CLEAN 分支才允许入队落盘。

    `CLEAN` 只说明与 main 不冲突；0 文件分支是历史提交相互抵消或内容已被
    main 覆盖的空壳，应交给 supersede 归档，不能占用自动落盘队列。
    门禁预跑已经明确失败的分支也必须暂缓，不能让守护每拍重复 land 同一批分支。
    """
    if not _row_has_clean_changes(row):
        return False
    if acc is None:
        acc = _acceptance_by_lane()
    return not _failed_preflight_gate(acc.get(row.get("branch")))


def row_is_gate_paused(row: dict, acc: dict | None = None) -> bool:
    """干净且有改动，但最后一次门禁预跑明确失败，暂不自动落盘。"""
    if not _row_has_clean_changes(row):
        return False
    if acc is None:
        acc = _acceptance_by_lane()
    return _failed_preflight_gate(acc.get(row.get("branch")))


def row_is_empty_candidate(row: dict) -> bool:
    """与 main 不冲突、但相对自身基线没有净文件改动的待归档空壳。"""
    return row.get("kind") == "CLEAN" and int(row.get("nfiles") or 0) == 0


def cmd_queue(args):
    show_gates = "--gates" in (args or [])
    light = "--light" in (args or [])
    if light:
        rows = scan(light=True)
    else:
        rows = scan()
    acc = _acceptance_by_lane()
    clean = sorted([r for r in rows if row_is_landable(r, acc)],
                   key=lambda x: (x["ahead"], -x["behind"]))
    paused = [r for r in rows if row_is_gate_paused(r, acc)]
    empty = [r for r in rows if row_is_empty_candidate(r)]
    print("合并队列（一次一个，合完立刻重算）\n")
    for i, r in enumerate(clean, 1):
        print(f"  {i:2d}. kgctl land {r['branch']}   "
              f"（{r['ahead']} 提交 / {r['nfiles']} 文件 / 落后 {r['behind']}）")
        if not show_gates:
            continue
        a = acc.get(r["branch"])
        age = r.get("age")
        age_txt = f"{age} 天前" if isinstance(age, (int, float)) and age >= 0 else "取不到"
        if a:
            ev = (a.get("evidence") or "").replace("\n", " ")[:180]
            print(f"      门禁 {a.get('status')} @ {a.get('ts')} · {a.get('source')}：{ev}")
        else:
            print(f"      门禁 无记录 → 先跑 `python3 ops/kgctl.py gate {r['branch']}` 造证据，再 land")
        print(f"      最后提交 {age_txt}")
    if not clean:
        print("  队列为空")
    settled = sum(1 for r in rows if r["kind"] == "SETTLED")
    unresolved = sum(1 for r in rows if r["kind"] == "UNRESOLVED")
    print(f"\n其余 {len(rows)-len(clean)} 个："
          f"{sum(1 for r in rows if r['kind']=='MERGED')} 个已合并待回收、"
          f"{sum(1 for r in rows if r['kind']=='CONFLICT')} 个有冲突需裁决、"
          f"{settled} 个已裁决/已归档、"
          f"{unresolved} 个残留冲突标记。")
    if paused:
        print(f"另有 {len(paused)} 个门禁预跑失败分支，暂缓自动落盘；"
              "人工签收或修到过门禁后再重新入队。")
        for r in sorted(paused, key=lambda x: (x["ahead"], -x["behind"]))[:10]:
            a = acc.get(r["branch"]) or {}
            print(f"   {r['branch']}  （门禁 {a.get('status') or 'void'}，"
                  f"{str(a.get('ts') or '时间取不到')}）")
    if empty:
        print(f"另有 {len(empty)} 个 0 文件空分支，等待 supersede 归档，不进入 land 队列。")


def cmd_gate(args):
    """kgctl gate <分支> [--keep] —— 在分支自己的工作树上真跑一遍验证门禁，并把结果写进验收台账。

    存在的理由：队列里的分支常常「没有门禁证据」，于是心跳拍只能报「缺证据」而不敢 land，
    一拍就这么空过去了。这个命令把「缺证据」变成「有证据」：不合并、不推送、不动 main、
    不动源分支；跑完把 name/cmd/cwd/exit 写进 ops/truth/acceptance.jsonl（lane=分支,
    source=kgctl gate），随后 `kgctl queue --gates` 就能看到它、`kgctl land` 直接可用。
    退出码：门禁全过 0，任一失败 1（便于看门狗与心跳拍直接判定）。
    """
    import tempfile
    if not args:
        sys.exit("用法: kgctl gate <分支> [--keep]")
    branch, keep = args[0], "--keep" in args
    if not git("rev-parse", "--verify", f"{branch}^{{commit}}"):
        sys.exit(f"× 没有这个分支：{branch}")
    wt_path = worktree_map().get(branch)
    tmp = None
    if wt_path:
        wt = Path(wt_path)
        print(f"用分支已有的工作树：{wt}")
    else:
        # 随机后缀代替「同 pid 同名覆盖」：旧实现先 `worktree remove --force`
        # 一个同路径对象，重启后 pid 复用就可能帮别人清现场。现在每次建树都是
        # 新路径，崩溃残留靠 sidecar 标记交给带判活守卫的回收器处理。
        tmp = (Path(tempfile.gettempdir())
               / f"kg-gate-{slugify(branch, 24)}-{os.getpid()}-{secrets.token_hex(4)}")
        add = proc_run(["git", "-C", str(SHARED), "worktree", "add", "--detach", str(tmp), branch],
                             capture_output=True, text=True, errors="replace")
        if add.returncode != 0:
            sys.exit(f"× 建门禁工作树失败：{(add.stdout or '') + (add.stderr or '')}".strip()[:400])
        try:
            gate_owner.write_marker(tmp, branch)
        except Exception as exc:
            proc_run(["git", "-C", str(SHARED), "worktree", "remove", "--force", str(tmp)],
                     capture_output=True, text=True)
            sys.exit(f"× 写门禁工作树归属标记失败：{type(exc).__name__}: {exc}")
        wt = tmp
        print(f"门禁工作树（临时）：{wt}")
    try:
        _link_side_dirs(wt)
        # `land` 验的是 main..HEAD 的合并结果；旧 gate 不传基准，等于
        # `git diff HEAD HEAD`，UI/体验改动被当成空集，人工体验证据门禁被跳过。
        # 这里改用同一条主线基准，确保 gate 绿灯和 land 门禁是同一口径。
        main_ref = f"refs/remotes/origin/{MAIN}"
        if not git("rev-parse", "--verify", main_ref):
            main_ref = MAIN
        base = git("merge-base", main_ref, branch)
        if not base:
            sys.exit(f"× 找不到 {main_ref} 与 {branch} 的共同祖先，拒绝无基准门禁")
        ok, results, out = _run_verify_gates(wt, base)
        for r in results:
            print(f"  [{r.get('name')}] $ {r.get('cmd')} (cwd={r.get('cwd')}) -> exit "
                  f"{0 if r.get('ok') else 1}")
        if not results:
            print("  (项目没配验证门禁，按通过处理；请在 ops/central.config.json 的 verify 里补上)")
        sha = git("rev-parse", branch)
        # 门禁预跑不是交付验收项：失败时若写成机器 todo，下一轮全量审计会把
        # 它当成未闭环机器项，连其他分支的 land 都被挡住。失败证据留在
        # evidence，状态用 void（明确不等于 verified，也不等于已通过）。
        env = dict(os.environ, KG_REPO=str(REPO), KG_TRUTH_LANE=branch, KG_TRUTH_COMMIT=sha,
                   KG_TRUTH_STATUS="verified" if ok else "void",
                   KG_TRUTH_EVIDENCE=_verify_evidence(results),
                   KG_TRUTH_SOURCE="kgctl gate",
                   KG_TRUTH_SUMMARY=f"{branch} 的门禁预跑（未落盘）",
                   KG_TRUTH_NOTE="" if ok else
                   "未落盘门禁预跑失败，仅保留证据；状态 void 不等于 verified 或门禁通过")
        p = proc_run([sys.executable, str(_truthctl_path()), "add", "acceptance",
                            f"{branch} 门禁预跑（未落盘）"],
                           cwd=str(REPO), env=env, capture_output=True, text=True, errors="replace")
        if p.returncode == 0:
            print(f"  验收台账 {(p.stdout or '').strip()}")
        else:
            print(f"  × 写验收台账失败（门禁结果仍有效）：{((p.stdout or '') + (p.stderr or '')).strip()[:300]}")
        print(f"\n结论：门禁 {'ok → 可以直接 `kgctl land ' + branch + '`' if ok else '× 失败 → 先修再 land'}")
        if not ok:
            print(out[-1200:])
        return 0 if ok else 1
    finally:
        if tmp is not None and not keep:
            cleanup = proc_run(["git", "-C", str(SHARED), "worktree", "remove", "--force", str(tmp)],
                               capture_output=True, text=True)
            if cleanup.returncode == 0:
                gate_owner.remove_marker(tmp)


def cmd_clash(args):
    """写之前先问：这个文件现在有谁在改？"""
    if not args:
        sys.exit("用法: kgctl clash <文件> [文件...]")
    rows = scan()
    for f in args:
        holders = [r for r in rows if f in r["files"]]
        print(f"\n{f}")
        if not holders:
            print("   无人认领，可以动手")
        for r in sorted(holders, key=lambda x: -x["ahead"]):
            mark = "冲突" if f in r["conflicts"] else "可合"
            print(f"   [{mark}] {r['branch']:44s} ahead={r['ahead']:3d} {r['subject']}")



def _link_side_dirs(wt: Path) -> None:
    """给新建的收敛工作树软链 node_modules，避免重复安装。"""
    shared = central_config.shared_dir(REPO, CFG)
    for side in (CFG.get("link_dirs") or []):
        dst = wt / side / "node_modules"
        if dst.exists():
            continue
        for src in (shared / side / "node_modules", REPO / side / "node_modules"):
            if src.exists():
                try:
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    dst.symlink_to(src, target_is_directory=True)
                except OSError:
                    pass
                break


def load_convergence() -> dict:
    if not CONVERGENCE.exists():
        return {"groups": []}
    try:
        data = json.loads(CONVERGENCE.read_text(encoding="utf-8"))
    except Exception:
        return {"groups": []}
    if not isinstance(data, dict):
        return {"groups": []}
    data.setdefault("groups", [])
    return data


def _write_convergence_record(record: dict) -> None:
    data = load_convergence()
    data["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
    groups = [g for g in data.get("groups", []) if g.get("id") != record.get("id")]
    groups.append(record)
    groups.sort(key=lambda g: g.get("created") or "", reverse=True)
    data["groups"] = groups
    write_json(CONVERGENCE, data)


def _merge_jsonl_conflict(wt: Path, rel: str) -> None:
    """冲突 JSONL 用行级并集保住两边记录，顺序保持 ours -> theirs。"""
    def stage(n):
        p = proc_run(["git", "-C", str(wt), "show", f":{n}:{rel}"],
                           capture_output=True, text=True, errors="replace")
        return p.stdout if p.returncode == 0 else ""
    seen, lines = set(), []
    for text in (stage(2), stage(3)):
        for line in text.splitlines():
            if line and line not in seen:
                lines.append(line)
                seen.add(line)
    write_text(wt / rel, "\n".join(lines) + ("\n" if lines else ""))


def _stage_unmerged(wt: Path, paths) -> None:
    """把未合并路径逐个落进索引，避免一个被忽略/已删除的路径让整批 git add 失败。

    单文件冲突时最容易踩的坑：某个未合并路径正好被 .gitignore 忽略（构建产物 / probe
    文件），`git add -- <全部>` 会因该路径返回非零 -> 整批失败 -> 合并卡在 MERGE_HEAD，
    而收敛分支已被登记，后续“已存在则跳过”，这个 worktree 就永久半合并。这里改成
    逐路径处理：文件存在用 add --force（越过 ignore 收口），文件被某侧删除用 rm --force。
    """
    for rel in paths:
        if (wt / rel).exists():
            r = proc_run(["git", "-C", str(wt), "add", "--force", "--", rel],
                               capture_output=True, text=True)
        else:
            r = proc_run(["git", "-C", str(wt), "rm", "--force", "--", rel],
                               capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError(
                f"无法把未合并路径落索引：{rel}：{(r.stdout + r.stderr).strip()[:200]}")


def _commit_conflicted_merge(wt: Path, branch: str, group_id: str) -> dict:
    unresolved = proc_run(
        ["git", "-C", str(wt), "diff", "--name-only", "--diff-filter=U"],
        capture_output=True, text=True).stdout.splitlines()
    if not unresolved:
        return {"branch": branch, "files": [], "auto_resolved_jsonl": []}
    auto = []
    for rel in unresolved:
        if rel.endswith(".jsonl"):
            _merge_jsonl_conflict(wt, rel)
            auto.append(rel)
    _stage_unmerged(wt, unresolved)
    commit = proc_run(
        ["git", "-C", str(wt), "commit", "-m",
         f"wip(converge): merge {branch} into {group_id} with conflict markers"],
        capture_output=True, text=True)
    if commit.returncode != 0:
        raise RuntimeError(f"提交冲突合并失败：{(commit.stdout + commit.stderr).strip()[:500]}")
    return {"branch": branch, "files": unresolved, "auto_resolved_jsonl": auto}


def _convergence_branch(group: dict) -> str:
    return f"{BRANCH_PREFIX}converge-{group['id']}"


def _branch_contained(wt: Path, src: str) -> bool:
    """src 是否已在 wt 当前 HEAD 的历史里（已合入，或 base 本来就有）。"""
    return proc_run(
        ["git", "-C", str(wt), "merge-base", "--is-ancestor", src, "HEAD"],
        capture_output=True, text=True).returncode == 0


def _abort_stale_merge(wt: Path) -> bool:
    """worktree 若停在半合并（MERGE_HEAD 存在），abort 回上一个已提交状态。

    已完成并提交的 merge 都在提交历史里，abort 只丢未提交的中间索引。不清掉的话，
    下一次 converge 会因为“分支已存在”而跳过，这个 worktree 就永久半合并。
    """
    out = proc_run(["git", "-C", str(wt), "rev-parse", "--git-dir"],
                         capture_output=True, text=True)
    gd = out.stdout.strip()
    if out.returncode != 0 or not gd:
        return False
    gd_path = Path(gd) if os.path.isabs(gd) else (wt / gd)
    if not (gd_path / "MERGE_HEAD").exists():
        return False
    r = proc_run(["git", "-C", str(wt), "merge", "--abort"],
                       capture_output=True, text=True)
    return r.returncode == 0


def _adopt_stable_ids(groups, records) -> None:
    """把当前冲突族的 id 粘到既有收拢记录上，别让成员集一漂移就换 id。

    族 id 原本是「成员集 digest」，成员集一变（main 前进、分支新加入/转干净）就
    重算，旧记录连带它的 worktree 变成没人认领的孤儿。这里做粘性匹配：一份既有
    记录只要和当前族有足够重叠（≥ 半数），就沿用它已登记的 id / 收拢分支 / worktree。
    """
    taken = set()
    recs = [r for r in records.values() if r.get("id")]
    for g in groups:
        members = set(g["branches"])
        best, best_key = None, None
        for rec in recs:
            if rec["id"] in taken:
                continue
            rb = set(rec.get("branches") or [])
            ov = len(members & rb)
            if not ov:
                continue
            ratio = ov / max(1, min(len(members), len(rb)))
            if ratio < 0.5:
                continue
            # 同一族被两份记录覆盖时，用「重合度 -> 已完成的合并数」取舍，尽量接着
            # 已经合过大半的那份 worktree 往下走，而不是从只合了几条的那份重来。
            key = (ov, round(ratio, 4), len(rec.get("merges") or []))
            if best_key is None or key > best_key:
                best, best_key = rec, key
        if best is not None:
            g["id"] = best["id"]
            taken.add(best["id"])


def _clean_orphan_convergences(records, used_ids, made) -> list:
    """清理不再对应任何当前冲突族的收拢记录。

    成员集一变，旧 id 就不再被算出来，旧记录连同它的 worktree 变成孤儿——里面若卡着
    半合并就永久残留（实测就是 055ddd5718）。这里只做安全的收尾：清掉残留半合并；
    若它的源分支都已被别的收拢分支或 main 接走，就把记录标成 superseded 指向接管者。
    绝不删源分支、绝不动 main。
    """
    archived = []
    for rid, rec in records.items():
        if rid in used_ids or not rec.get("branch"):
            continue
        if not git("rev-parse", "--verify", rec["branch"]):
            continue
        wt = Path(rec.get("worktree") or (REPO.parent / f"{REPO.name}-converge-{rid}"))
        if wt.exists() and _abort_stale_merge(wt):
            print(f"  ！孤儿收拢 {rec['branch']} 清掉了残留半合并")
        # 判断「内容有没有被接管」时忽略派生的收拢分支，只看真实源分支。
        srcs = [s for s in (rec.get("branches") or [])
                if not _is_convergence_branch(s) and git("rev-parse", "--verify", s)]
        if not srcs:
            continue
        holder = None
        for mrec in made:
            mwt = Path(mrec["worktree"])
            if mwt.exists() and all(_branch_contained(mwt, s) for s in srcs):
                holder = mrec["id"]
                break
        if holder is None and all(counts(s)[0] == 0 for s in srcs):
            holder = "main"
        if holder:
            rec = dict(rec)
            rec["status"] = "superseded"
            rec["superseded_by"] = holder
            rec["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
            _write_convergence_record(rec)
            archived.append(rec["branch"])
            print(f"  已归档孤儿收拢 {rec['branch']}（内容已由 {holder} 接管）")
    return archived


def cmd_replan(args):
    """把过时的 convergence 大组按当前 main 重盘，解散成逐支可执行的工作队列。

    背景：convergence 组是在某个历史 main 上收拢几十个冲突分支生成的超级合并。
    之后 main 不断前进，这个组会和 main 越差越远——一个 218 文件 / 7000+ 冲突标记
    的 worktree，人根本啃不动。但它的成员分支单独相对当前 main 时，很多只差几条提交，
    甚至内容早已落盘。真正的最优解不是解超级合并，而是把它解散，让每支回到
    「supersede / auto-port / land」这套现有流水线里逐支处理。

    只读默认：打印每支在「当前 main」下的分类。
    `--go`：把组标成 replanned（不再出现在 matrix/看板），物理删掉它的 worktree 和
    分支，成员分支重新回到扫描队列，由后续 supersede / port 自动收敛。
    """
    go = "--go" in args
    groups = load_convergence().get("groups", [])
    pending = [g for g in groups
               if g.get("status") not in ("superseded", "replanned")
               and g.get("branches")]
    if not pending:
        print("没有可重盘的 convergence 组（都已被接管或已重盘）。")
        return
    if go:
        _lock_take("replan")
    try:
        _replan_groups(pending, go)
    finally:
        if go:
            _lock_drop()


def _replan_groups(pending, go):
    changed = 0
    for g in pending:
        members = [b for b in g["branches"] if git("rev-parse", "--verify", b)]
        already, port, manual = [], [], []
        for b in members:
            n = len(unlanded_commits(b))
            if n == 0:
                already.append(b)
                continue
            nf, nl = unlanded_diff_size(b)
            if n <= 2 and nf <= PORT_MAX_FILES and nl <= PORT_MAX_LINES:
                port.append((n, nf, nl, b))
            else:
                manual.append((n, nf, nl, b))
        print(f"\n组 {g['id']} ({g.get('branch')}) 状态 {g.get('status')}，成员 {len(members)}：")
        print(f"  已落盘可归档 : {len(already)}")
        print(f"  小而可控可移植: {len(port)}")
        print(f"  需人工/收敛  : {len(manual)}")
        if g.get("status") == "needs_resolution":
            print("  → 建议 replan --go：解散超级合并，成员回到逐支流水线。")
        if not go:
            continue
        # 解散：记录标 replanned，删掉 worktree/分支；成员本来就是分支，回到扫描集。
        rec = dict(g)
        rec["status"] = "replanned"
        rec["replanned"] = time.strftime("%Y-%m-%d %H:%M:%S")
        rec["replan_report"] = {
            "members": len(members), "already": len(already),
            "auto_port": len(port), "manual": len(manual),
        }
        _write_convergence_record(rec)
        wt = rec.get("worktree")
        branch = rec.get("branch")
        if wt and Path(wt).exists():
            proc_run(["git", "-C", str(REPO), "worktree", "remove", "--force", wt],
                           capture_output=True, text=True)
        if branch and git("rev-parse", "--verify", branch):
            proc_run(["git", "-C", str(REPO), "branch", "-D", branch],
                           capture_output=True, text=True)
        print(f"  已解散 {g['id']}：worktree/分支已清理，{len(members)} 个成员回到逐支流水线。")
        changed += 1
    if go and changed:
        print(f"\n共重盘 {changed} 个组。下一轮 supersede / port 会逐支处理成员分支。")
    elif not go:
        print("\n（预演。加 --go 解散这些过时组。）")


def cmd_converge(args):
    """把几十个冲突分支收成少数几个 convergence 任务。

    这一步只新建 WIP 分支，不动 main、不改源分支。冲突内容会原样进入 convergence
    分支（保留 conflict markers；JSONL 走行级并集），随后一个 agent 只需要处理少数
    convergence 分支，而不是逐个回答“这 60 个分支要不要合”。
    """
    go = "--go" in args
    limit = None
    for i, a in enumerate(args):
        if a == "--limit" and i + 1 < len(args):
            try:
                limit = int(args[i + 1])
            except ValueError:
                pass
    rows = scan()
    groups = conflict_groups(rows)
    if limit:
        groups = groups[:limit]
    records = {g.get("id"): g for g in load_convergence().get("groups", [])}
    _adopt_stable_ids(groups, records)
    # 已 replan 过的组不允许再被 tick 自动重建：否则解散过的超级合并每轮复活，
    # 成员分支永远回不到逐支流水线。要让它们重新收拢，得先手动清掉记录。
    dissolved = [g for g in groups
                 if (records.get(g.get("id")) or {}).get("status") == "replanned"]
    if dissolved:
        groups = [g for g in groups if g not in dissolved]
        print(f"跳过 {len(dissolved)} 个已 replan 的组（不重建超级合并）。")
    if not groups:
        print("没有冲突分支，无需收拢。")
        if go:
            _clean_orphan_convergences(records, set(), [])
        return
    print(f"冲突分支 {sum(len(g['branches']) for g in groups)} 个，可收成 "
          f"{len(groups)} 个 convergence 任务：\n")
    for g in groups:
        branch = _convergence_branch(g)
        rec = records.get(g["id"]) or {}
        mark = "已收拢" if rec.get("branch") == branch else "待收拢"
        print(f"  [{mark}] {branch}")
        print(f"      {len(g['branches'])} 分支 / {len(g['files'])} 冲突文件："
              f"{', '.join(g['files'][:4])}{' ...' if len(g['files']) > 4 else ''}")
        for b in g["branches"][:6]:
            print(f"      <- {b}")
        if len(g["branches"]) > 6:
            print(f"      ... 共 {len(g['branches'])} 条")
    if not go:
        print("\n预演结束。加 --go 会新建 convergence 分支（不改 main、不改源分支）。")
        return
    _lock_take("converge")
    made = []
    wt_map = worktree_map()
    try:
        fetch = proc_run(["git", "-C", str(REPO), "fetch", "origin", MAIN],
                               capture_output=True, text=True)
        base_ref = f"origin/{MAIN}" if fetch.returncode == 0 else MAIN
        base_sha = git("rev-parse", base_ref)
        for g in groups:
            branch = _convergence_branch(g)
            existing = dict(records.get(g["id"]) or {})
            branch_exists = bool(git("rev-parse", "--verify", branch))
            default_wt = REPO.parent / f"{REPO.name}-converge-{g['id']}"
            registered_wt = existing.get("worktree")
            actual_wt = wt_map.get(branch)
            if branch_exists:
                # 收敛 worktree 不一定建在默认路径：历史任务可能换过目录，台账也可能
                # 被清掉。只认 Git 真实注册表或本组台账里的有效路径，避免把同名目录
                # 当成别的分支现场。认领后补齐台账并续跑，不再永久跳过。
                if actual_wt and Path(actual_wt).exists():
                    wt = Path(actual_wt)
                elif existing.get("branch") == branch and registered_wt and Path(registered_wt).exists():
                    wt = Path(registered_wt)
                else:
                    print(f"  {branch} 已存在但未登记或 worktree 缺失，跳过")
                    continue
                if existing.get("branch") != branch or existing.get("worktree") != str(wt):
                    print(f"  {branch} 认领既有 worktree {wt}（补齐台账）")
                existing["branch"] = branch
                existing["worktree"] = str(wt)
                # 断点续跑：先清掉可能残留的半合并（已提交的 merge 在历史里，不会丢），
                # 再只补合尚未进入 HEAD 的源分支；已合入的靠 is-ancestor 跳过。
                aborted = _abort_stale_merge(wt)
                print(f"  {branch} 续跑未合入的源分支"
                      + ("（清掉了残留半合并）" if aborted else ""))
            elif default_wt.exists():
                wt = default_wt
                print(f"  × {wt} 已存在但不是已登记分支；跳过 {branch}")
                continue
            else:
                wt = default_wt
                add = proc_run(
                    ["git", "-C", str(REPO), "worktree", "add", "-b", branch, str(wt), base_ref],
                    capture_output=True, text=True)
                if add.returncode != 0:
                    print(f"  × 建 worktree 失败 {branch}: {(add.stdout + add.stderr).strip()[:300]}")
                    continue
                _link_side_dirs(wt)
            merge_notes = list(existing.get("merges") or [])
            merged_now = 0
            for src in g["branches"]:
                if _branch_contained(wt, src):
                    continue
                merged = proc_run(
                    ["git", "-C", str(wt), "merge", "--no-ff", src,
                     "-m", f"converge: merge {src} into {g['id']}"],
                    capture_output=True, text=True)
                if merged.returncode == 0:
                    merge_notes.append({"branch": src, "files": [],
                                        "auto_resolved_jsonl": []})
                    merged_now += 1
                    continue
                try:
                    note = _commit_conflicted_merge(wt, src, g["id"])
                except Exception as exc:
                    proc_run(["git", "-C", str(wt), "merge", "--abort"],
                                   capture_output=True, text=True)
                    print(f"  × {branch} 合并 {src} 失败：{exc}，已 merge --abort 回到干净状态")
                    merge_notes.append({"branch": src, "files": ["(commit failed)"],
                                        "auto_resolved_jsonl": []})
                    continue
                merge_notes.append(note)
                merged_now += 1
            # 半合并兜底：任何路径异常都不许把 MERGE_HEAD 留在 worktree 里，
            # 否则下一次 converge 会误判“已存在，跳过”，worktree 永久半合并。
            if _abort_stale_merge(wt):
                print(f"  ！{branch} 发现并清掉了残留半合并（未提交的中间索引已丢弃）")
            grep = proc_run(
                ["git", "-C", str(wt), "grep", "-l", "-E", "^(<<<<<<<|>>>>>>>)"],
                capture_output=True, text=True)
            unresolved_files = [x for x in grep.stdout.splitlines() if x.strip()]
            head = proc_run(["git", "-C", str(wt), "rev-parse", "HEAD"],
                                  capture_output=True, text=True).stdout.strip()
            record = {
                "id": g["id"], "branch": branch, "worktree": str(wt),
                "base": existing.get("base") or base_sha, "head": head,
                "created": existing.get("created") or time.strftime("%Y-%m-%d %H:%M:%S"),
                "updated": time.strftime("%Y-%m-%d %H:%M:%S"),
                "status": "needs_resolution" if unresolved_files else "ready",
                "branches": g["branches"], "files": g["files"],
                "unresolved_files": unresolved_files, "merges": merge_notes,
            }
            _write_convergence_record(record)
            made.append(record)
            print(f"  已收拢 {len(g['branches'])} 分支 -> {branch}"
                  f"（补合 {merged_now} 条，待解冲突文件 {len(unresolved_files)}，worktree={wt}）")
        if made:
            print(f"\n已生成 {len(made)} 个 convergence 分支。下一步：对每个 needs_resolution "
                  "分支跑 `kgctl context <分支>`，再让一个 agent 在该 convergence worktree 里解冲突。")
        # 孤儿收拢：既有记录已不再对应任何当前族，先清掉它 worktree 里可能卡着的半合并，
        # 内容被别处接走就归档，绝不留下永久半合并。必须等所有当前族都处理完再判断，
        # 否则多族收拢时，尚未轮到的既有记录会被误判成孤儿。
        _clean_orphan_convergences(records, {g["id"] for g in groups}, made)
    finally:
        _lock_drop()


CONTEXT_CACHE = OPS / "context_probe_cache.json"


def _context_probe_cache_key(branch: str, head: str, main_head: str) -> str:
    return f"{branch}@{head}@{main_head}"


def _context_probes(branch: str, head: str, main_head: str) -> dict:
    """拿到 (−−分支相对 main 的冲突文件, 残留 marker)。

    为什么要有这一层：Context Pack 是「给下一个任务看的简报」，每拍给 20 支分支
    各做一次 `merge-tree` + 全树 marker grep，在 load 90+ 的机器上一支 10 秒，
    实测把 tick 阶段 6 拖到 4.5 分钟 —— 这是 2026-10-27「日志静默 7 分钟」背后
    真正的耗时，之前被 communicate() 掩盖了。
    分支没动、main 没动时，答案不会变，直接读缓存。
    """
    key = _context_probe_cache_key(branch, head, main_head)
    try:
        cache = json.loads(CONTEXT_CACHE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cache = {}
    hit = cache.get(key)
    if isinstance(hit, dict) and "conflict_files" in hit:
        return hit
    conf = conflict_files(branch)
    markers = unresolved_marker_files(branch) if not conf else []
    entry = {"conflict_files": conf, "unresolved_marker_files": markers}
    cache[key] = entry
    # 只留最近 200 条：这是一个纯缓存，不承担任何账本职责。
    if len(cache) > 200:
        for stale in list(cache)[:len(cache) - 200]:
            cache.pop(stale, None)
    try:
        write_json(CONTEXT_CACHE, cache)
    except OSError:
        pass
    return entry


def _context_payload(branch: str, head: str = "", main_head: str = "") -> dict:
    ahead, behind = counts(branch)
    files = changed_files(branch)
    probe = _context_probes(branch, head or git("rev-parse", branch),
                            main_head or git("rev-parse", MAIN))
    conf = probe["conflict_files"]
    markers = probe["unresolved_marker_files"]
    rows = latest_ledger_by_id(
        read_jsonl(REPO / "ops" / "truth" / "ledger.jsonl")).values()
    open_rows = [r for r in rows if r.get("status") in ("open", "doing", "todo")]
    overlap = []
    for r in open_rows:
        hit = sorted(set(files) & set(r.get("files") or []))
        if hit:
            overlap.append({"id": r.get("id"), "kind": r.get("kind"),
                            "lane": r.get("lane"), "title": r.get("title"),
                            "files": hit})
    payload = {
        "generated": time.strftime("%Y-%m-%d %H:%M:%S"),
        "branch": branch,
        "head": git("rev-parse", branch),
        "worktree": worktree_map().get(branch, ""),
        "main": MAIN,
        "main_head": git("rev-parse", MAIN),
        "ahead": ahead,
        "behind": behind,
        "mergeable": not conf and not markers,
        "conflict_files": conf,
        "unresolved_marker_files": markers,
        "changed_files": files,
        "mainline": json.loads((REPO / "ops" / "truth" / "mainline.json").read_text(encoding="utf-8"))
        if (REPO / "ops" / "truth" / "mainline.json").exists() else {},
        "active_decisions": [r for r in latest_by_id(read_jsonl(REPO / "ops" / "truth" / "decisions.jsonl")).values()
                             if r.get("status") == "active"],
        "open_issues_overlapping": overlap,
        # 上下文管家：只带和这条分支实际改动文件相关的约束（scope 为空 = 全局，
        # 恒命中）。这是「精准调取」——不是把全部上下文喂进去。
        "constraints": constraints_mod.matching_constraints(
            REPO / "ops" / "truth" / "constraints.jsonl", files),
        "acceptance_todo": [r for r in latest_by_id(read_jsonl(REPO / "ops" / "truth" / "acceptance.jsonl")).values()
                            if r.get("status") in ("todo", "wip", "blocked")],
        "recent_progress": sorted([r for r in latest_by_id(read_jsonl(REPO / "ops" / "truth" / "progress.jsonl")).values()
                                   if (r.get("status") or "active") != "retired"],
                                  key=lambda r: r.get("ts", ""))[-8:],
        "convergence": next((g for g in load_convergence().get("groups", [])
                             if g.get("branch") == branch), None),
        "experience_contract": _branch_experience_contract(branch),
    }
    payload["hash"] = hashlib.sha1(json.dumps(
        payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
    return payload


def cmd_context(args):
    """为一条分支生成版本化 Context Pack：主线/决策/已知问题/归属/验收/DoD。"""
    if not args or args[0] in ("-h", "--help"):
        print("用法: kgctl context <分支> | kgctl context --all")
        return
    branches = []
    if args[0] == "--all":
        branches = [r["branch"] for r in scan() if r["kind"] != "MERGED"]
    else:
        branches = [a for a in args if not a.startswith("--")]
    # 时间预算：Context Pack 是锦上添花，不能拖住一整轮。
    try:
        budget = float(os.environ.get("KG_CONTEXT_BUDGET", "120") or 120)
    except ValueError:
        budget = 120.0
    started = time.monotonic()
    main_head = git("rev-parse", MAIN)
    skipped = []
    for branch in branches:
        spent = time.monotonic() - started
        if spent >= budget:
            skipped.append(branch)
            continue
        head = git("rev-parse", "--verify", branch)
        if not head:
            print(f"  × 找不到分支 {branch}")
            continue
        payload = _context_payload(branch, head=head, main_head=main_head)
        name = slugify(branch.replace("/", "-"), 80)
        write_json(CONTEXT_DIR / f"{name}.json", payload)
        lines = [
            f"# Context Pack: {branch}", "",
            f"- hash: `{payload['hash']}`",
            f"- commit: `{payload['head']}`",
            f"- worktree: `{payload['worktree'] or '(none)'}`",
            f"- main: `{payload['main_head']}`",
            f"- mergeable: `{payload['mergeable']}`",
            f"- changed files: {len(payload['changed_files'])}",
            "",
            "## 产品主线",
            f"- 产品：{payload['mainline'].get('product', '')}",
            f"- 北极星：{payload['mainline'].get('north_star', '')}",
            f"- 当前焦点：{'；'.join(payload['mainline'].get('current_focus') or [])}",
            "",
            "## 必须遵守的决策",
        ]
        lines += [f"- `{d.get('id')}` {d.get('title')}" for d in payload["active_decisions"]] or ["- （无）"]
        lines += ["", "## 相关未决问题"]
        lines += [f"- `{x['id']}` {x['title']}（命中 {', '.join(x['files'])}）"
                  for x in payload["open_issues_overlapping"]] or ["- （无文件重叠）"]
        # 只带和这条分支改动文件相关的约束；这是「说过一次就不再犯」的调取面。
        lines += ["", "## 必须遵守的约束（按改动文件精准调取）"]
        lines += [constraints_mod.render_line(r) for r in payload["constraints"]] or ["- （无）"]
        lines += ["", "## 验收 / DoD"]
        lines += [f"- [{x.get('status')}] {x.get('level','')} {x.get('title','')}"
                  for x in payload["acceptance_todo"]] or ["- （无）"]
        contract = payload.get("experience_contract")
        if contract:
            lines += ["", "## Experience Contract"]
            if contract.get("error"):
                lines.append("- ❌ " + contract["error"])
            else:
                lines += [
                    f"- schema: `{contract.get('schema_version')}`",
                    f"- primary task: {contract.get('primary_task')}",
                    f"- scope: {', '.join(contract.get('scope') or [])}",
                    f"- surfaces: {', '.join(contract.get('surfaces') or [])}",
                    f"- states: {', '.join(x.get('name', '') for x in contract.get('states') or [])}",
                    f"- machine checks: {', '.join(contract.get('machine_checks') or []) or '（无）'}",
                    f"- human checks: {', '.join(contract.get('human_checks') or []) or '（无）'}",
                    "- 交付义务：触及 plugin/ui、docs/experience 或前端界面时，land 前必须生成真实浏览器机器证据；"
                    "体验判断必须由用户确认，不能用 exit 0 或模型自评替代最后一票。",
                ]
        if payload["conflict_files"]:
            lines += ["", "## 冲突文件"]
            lines += [f"- `{f}`" for f in payload["conflict_files"]]
        if payload["unresolved_marker_files"]:
            lines += ["", "## 残留冲突标记（禁止落盘）"]
            lines += [f"- `{f}`" for f in payload["unresolved_marker_files"][:20]]
        if payload["convergence"]:
            lines += ["", "## 收拢任务"]
            lines += [f"- convergence: `{payload['convergence'].get('branch')}`",
                      f"- 待解冲突文件：{len(payload['convergence'].get('unresolved_files') or [])}"]
        write_text(CONTEXT_DIR / f"{name}.md", "\n".join(lines) + "\n")
        print(f"已写 Context Pack：ops/context/{name}.json")
    if skipped:
        print(f"  （超时间预算 {budget:.0f}s，{len(skipped)} 份留到下一拍："
              f"{', '.join(skipped[:3])}{' …' if len(skipped) > 3 else ''}）")
    if branches:
        print(f"共 {len(branches) - len(skipped)} 份；Markdown 在同目录。")


def cmd_dash(args):
    """生成可直接打开的驾驶舱 HTML。

    这是「自动挡」对普通用户的窗口，不是运维控制台：第一屏先说清它是什么、怎么用、
    现在替你做了什么；分支/合并这些工程细节收进默认折叠的「高级视图」，不想看就不用看。
    """
    import html as _html

    rows = scan()
    groups = conflict_groups(rows)
    led = latest_ledger_by_id(
        read_jsonl(REPO / "ops" / "truth" / "ledger.jsonl")).values()
    open_led = [r for r in led if r.get("status") in ("open", "doing", "todo")]
    open_led.sort(key=lambda r: ({"bug": 0, "arch": 1, "ux": 2, "visual": 3}.get(r.get("kind"), 9),
                                 r.get("ts", "")))
    prog = sorted([r for r in latest_by_id(read_jsonl(REPO / "ops" / "truth" / "progress.jsonl")).values()
                   if (r.get("status") or "active") != "retired"],
                  key=lambda r: r.get("ts", ""))[-8:]
    inbox = read_jsonl(INBOX)
    pending = [x for x in inbox if not x.get("routed")]

    def esc(x):
        return _html.escape(str(x or ""), quote=True)

    def jfile(name):
        try:
            return json.loads((REPO / "ops" / "truth" / name).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def latest(records):
        out = {}
        for rec in records:
            if isinstance(rec, dict) and rec.get("id"):
                out[rec["id"]] = rec
        return out

    try:
        import control_state
        ctrl = control_state.load()
    except Exception:
        ctrl = {}

    ml = jfile("mainline.json")
    road = []
    for it in (ml.get("roadmap") or []):
        if isinstance(it, str):
            road.append({"step": it, "expected": "", "status": "todo"})
        elif isinstance(it, dict):
            road.append({"step": it.get("step", ""), "expected": it.get("expected", ""),
                         "status": it.get("status") or "todo"})
    ps = jfile("product_state.json")
    modules = ps.get("modules") if isinstance(ps.get("modules"), list) else []
    acc = latest(read_jsonl(REPO / "ops" / "truth" / "acceptance.jsonl"))
    human = [r for r in acc.values()
             if r.get("needs_human") and r.get("status") in ("todo", "wip", "blocked")]
    machine = [r for r in acc.values()
               if r.get("status") == "verified" and not r.get("needs_human")]

    lane_acc = {rec.get("lane"): rec for rec in latest(read_jsonl(
        REPO / "ops" / "truth" / "acceptance.jsonl")).values()
        if isinstance(rec, dict) and rec.get("lane")}
    clean = [r for r in rows if row_is_landable(r, lane_acc)]
    gate_paused = [r for r in rows if row_is_gate_paused(r, lane_acc)]
    conflict = [r for r in rows if r["kind"] == "CONFLICT"]
    unresolved = [r for r in rows if r["kind"] == "UNRESOLVED"]
    merged = [r for r in rows if r["kind"] == "MERGED"]

    try:
        import exec_status
        exec_now = exec_status.running()
    except Exception:
        exec_now = None
    if exec_now:
        _rec = latest(led).get(exec_now.get("id")) or {}
        exec_now["title"] = _rec.get("title") or exec_now.get("title") or ""

    paused = bool(ctrl.get("paused"))
    state_txt = "已暂停" if paused else "运行中"
    state_cls = "paused" if paused else "live"
    ts_str = time.strftime("%Y-%m-%d %H:%M:%S")
    head = git("log", "-1", "--format=%h %s", MAIN)
    if exec_now:
        _m = int((exec_now.get("elapsed_sec") or 0) // 60)
        _ti = exec_now.get("title") or ""
        _t = f"（{_ti}）" if _ti else ""
        exec_html = (
            '<section class="card execnow"><h2>正在自动实现</h2>'
            f'<p><b>{esc(exec_now.get("id"))}</b>{esc(_t)} · 已跑 {_m} 分钟</p>'
            '<div class="note">它在一个独立工作区里改代码，自测通过后自动合入 main；'
            '这一条跑完，下一条会接着来。</div></section>')
    else:
        exec_html = ""

    KIND_LABEL = {"bug": "bug", "gate": "门禁", "visual": "视觉", "ux": "体验",
                  "arch": "架构", "idea": "想法", "reprocess": "待重排"}
    ROAD_LABEL = {"done": "已完成", "doing": "进行中", "next": "下一步", "todo": "未开始"}
    ROAD_MARK = {"done": "✓", "doing": "●", "next": "●", "todo": "○"}

    def kind_tag(kind):
        warn = " warn" if kind in ("bug", "gate") else ""
        return f'<span class="tag{warn}">{esc(KIND_LABEL.get(kind, kind or "item"))}</span>'

    # 产品路线：有实现级 roadmap 就逐步显示状态，否则如实列出主线声明的阶段。
    if road:
        items = []
        for r in road:
            ex = f'<div class="ex">达到：{esc(r["expected"])}</div>' if r["expected"] else ""
            items.append(
                f'<li class="road-{esc(r["status"])}"><span class="mk">'
                f'{ROAD_MARK.get(r["status"], "○")}</span><div><div class="sb">'
                f'<span class="nm">{esc(r["step"])}</span>'
                f'<span class="st">{esc(ROAD_LABEL.get(r["status"], r["status"]))}</span></div>'
                f'{ex}</div></li>')
        road_html = ('<ul class="road">' + "".join(items) + "</ul>"
                     '<div class="note">这条路线走完，就达到产品预期；每一步到哪了都从项目真相里读出来。</div>')
    elif ml.get("path"):
        items = []
        for p in ml.get("path"):
            step = p if isinstance(p, str) else p.get("step", "")
            items.append('<li class="road-todo"><span class="mk">○</span><div><div class="sb">'
                         f'<span class="nm">{esc(step)}</span></div></div></li>')
        stage = f'<div class="note">当前阶段：{esc(ml.get("stage"))}</div>' if ml.get("stage") else ""
        road_html = (stage + '<ul class="road">' + "".join(items) + "</ul>"
                     '<div class="note">这是主线声明的产品阶段；等自动挡把它拆成带状态的实现路线后，'
                     '每一步到哪了都会显示在这里。</div>')
    else:
        road_html = '<div class="empty">还没拆出产品路线。</div>'

    # 需要你验收：只有必须人拍板的才出现，附复核步骤。
    if human:
        items = []
        for a in human:
            steps = (f'<div class="accsteps">{esc(a.get("steps"))}</div>' if a.get("steps")
                     else '<div class="ex">（还没写明复核步骤）</div>')
            items.append(f'<li><div class="t"><span class="lv">{esc(a.get("level") or "P1")}</span>'
                         f'<span class="grow">{esc(a.get("title"))}</span></div>{steps}</li>')
        human_html = '<ul class="acc">' + "".join(items) + "</ul>"
    else:
        human_html = ('<div class="empty">现在没有需要你亲自验收的项。功能改完后，'
                      '只有必须人看（审美、手感、在真实产品里点一下）的才会出现在这里。</div>')
    if machine:
        items = "".join(f'<li><span class="tag ok">✓</span>'
                        f'<span class="grow">{esc(a.get("title"))}</span></li>' for a in machine)
        machine_html = (f'<div class="note">机器已自证 · 不需要你动手（{len(machine)} 项）</div>'
                        f'<ul class="list">{items}</ul>')
    else:
        machine_html = '<div class="note">机器已自证 · 不需要你动手</div>'

    # 当前在做什么 / 还差什么 / 等你确认
    waiting = [r for r in led if r.get("status") == "awaiting_human"]
    doing = [r for r in open_led if r.get("status") == "doing"]
    todo = [r for r in open_led if r.get("status") not in ("doing", "awaiting_human")]

    def item_ul(items):
        return "".join(
            f'<li>{kind_tag(r.get("kind"))}<span class="grow">{esc(r.get("title"))}</span>'
            f'<span class="when">{esc(r.get("id"))}</span></li>' for r in items)

    if doing or todo or waiting:
        parts = []
        if waiting:
            # 活已经干完，缺的是人这一票。放在「还差这些」之前，避免用户以为
            # 机器还没做，也避免 agent 把这几条当成待办反复重做。
            parts.append('<div class="subhead">等你确认（做完了，缺你看一眼）</div>'
                         '<ul class="list">' + item_ul(waiting) + "</ul>")
        if doing:
            parts.append('<div class="subhead">正在做</div><ul class="list">' + item_ul(doing) + "</ul>")
        if todo:
            more = f"（共 {len(todo)} 条，显示前 {min(len(todo), 20)}）" if len(todo) > 20 else ""
            parts.append(f'<div class="subhead">还差这些{more}</div>'
                         '<ul class="list">' + item_ul(todo[:20]) + "</ul>")
        parts.append('<div class="note">修完、验完的条目会自动从「还差这些」里消失，不用你手动划掉。</div>')
        progress_html = "".join(parts)
    else:
        progress_html = ('<div class="empty">当前没有未决的工作项。你提的需求会先进问题台账，'
                         '再从这里被推进到收口。</div>')

    # 产品主线
    focus = ml.get("current_focus") or []
    focus_html = "".join(f"<li>{esc(f)}</li>" for f in focus) if focus else "<li>（未声明）</li>"
    mainline_html = (
        f'<div class="row"><span class="k">产品</span><span>{esc(ml.get("product"))}</span></div>'
        f'<div class="row"><span class="k">阶段</span><span>{esc(ml.get("stage"))}</span></div>'
        f'<div class="row"><span class="k">北极星</span><span>{esc(ml.get("north_star"))}</span></div>'
        '<div class="subhead">当前焦点</div><ul class="list plain">' + focus_html + "</ul>")

    # 产品状态：它现在为你做什么（按模块读 product_state.json）
    if modules:
        items = []
        for m in modules[:12]:
            items.append(f'<li><span class="tag">{esc(m.get("area") or "模块")}</span>'
                         f'<span class="grow">{esc(m.get("behavior"))}</span>'
                         f'<span class="when">{esc(m.get("updated"))}</span></li>')
        meta_bits = []
        if ps.get("count"):
            meta_bits.append(f"共 {ps['count']} 项")
        if ps.get("updated"):
            meta_bits.append(f"最后更新 {ps['updated']}")
        meta_bits.append("人验收只看这里的变化")
        product_html = ('<ul class="list">' + "".join(items) + "</ul>"
                        f'<div class="note">{" · ".join(meta_bits)}</div>')
    else:
        product_html = ('<div class="empty">还没有记录。改动落盘时会把产品行为写进这里，'
                        '让你不用读代码就知道它现在是什么样。</div>')

    # ---- 高级视图：运维表（保持原有信息，一字不少） ----
    ops_need = "".join(
        f"<tr><td>{esc(r.get('id'))}</td><td>{esc(r.get('kind'))}</td>"
        f"<td>{esc(r.get('lane'))}</td><td>{esc(r.get('title'))}</td></tr>"
        for r in open_led[:20]) or '<tr><td colspan="4">没有未决问题</td></tr>'
    ops_group = "".join(
        f"<tr><td><code>{esc(_convergence_branch(g))}</code></td>"
        f"<td>{len(g['branches'])}</td><td>{len(g['files'])}</td>"
        f"<td>{esc(', '.join(g['files'][:3]))}</td></tr>"
        for g in groups) or '<tr><td colspan="4">没有需要收拢的冲突</td></tr>'
    ops_branch = "".join(
        f"<tr><td>{esc(r['kind'])}</td><td><code>{esc(r['branch'])}</code></td>"
        f"<td>{r['ahead']}</td><td>{r['behind']}</td>"
        f"<td>{len(r['conflicts'])}</td><td>{esc(r['subject'])}</td></tr>"
        for r in sorted(clean + conflict + unresolved, key=lambda x: (x["kind"], -x["ahead"]))[:30]
    ) or '<tr><td colspan="6">没有待处理分支</td></tr>'
    ops_prog = "".join(
        f"<li><code>{esc(r.get('id'))}</code> {esc(r.get('summary') or r.get('title'))}</li>"
        for r in reversed(prog)) or "<li>暂无进展记录</li>"

    css = """
:root{--ink:#1b2330;--ink2:#5b6472;--ink3:#8a93a1;--line:#e4e8ef;--bg:#f6f7f9;--card:#fff;--accent:#0f766e;--accent-soft:#e6f2f0;--warn:#b42318;--warn-soft:#fef3f2}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.65 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC",sans-serif}
main{max-width:900px;margin:0 auto;padding:30px 20px 64px}
.top{display:flex;align-items:center;gap:12px;margin-bottom:6px}
.brand{width:34px;height:34px;border-radius:9px;background:var(--accent);color:#fff;display:flex;align-items:center;justify-content:center;font-weight:700;font-size:16px;flex:none}
.grow{flex:1}
h1{font-size:22px;margin:0;letter-spacing:0}
h2{font-size:15.5px;margin:0 0 12px;letter-spacing:0}
h3{font-size:13px;margin:18px 0 8px;color:var(--ink2)}
.meta{color:var(--ink3);font-size:12.5px;margin-top:3px}
.meta code{background:#eef1f5;padding:1px 5px;border-radius:5px;color:var(--ink2)}
.lede{color:var(--ink2);font-size:14.5px;margin:10px 0 18px;max-width:690px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:18px 20px;margin-bottom:13px}
.card p{margin:0 0 12px}
.pill{display:inline-flex;align-items:center;gap:6px;font-size:12px;padding:2px 9px;border-radius:999px;vertical-align:middle}
.pill.live{background:var(--accent-soft);color:var(--accent)}
.pill.paused{background:var(--warn-soft);color:var(--warn)}
.dot{width:7px;height:7px;border-radius:50%;background:currentColor}
.steps{list-style:none;padding:0;margin:0}
.steps li{display:flex;gap:11px;padding:6px 0;align-items:flex-start}
.stepn{flex:none;width:22px;height:22px;border-radius:50%;background:var(--accent-soft);color:var(--accent);font-size:12.5px;font-weight:600;display:flex;align-items:center;justify-content:center;margin-top:1px}
.callout{background:var(--bg);border:1px solid var(--line);border-radius:10px;padding:12px 14px;margin-top:10px}
.quote{color:var(--ink);font-size:14px}
.hint{color:var(--ink3);font-size:12.5px;margin-top:6px}
.counters{display:grid;grid-template-columns:repeat(3,1fr);gap:10px}
.metric{background:var(--bg);border:1px solid var(--line);border-radius:10px;padding:12px 14px}
.metric .n{font-size:24px;font-weight:650;color:var(--accent);line-height:1.2}
.metric .l{font-size:12.5px;color:var(--ink2)}
.note{color:var(--ink3);font-size:12.5px;margin-top:10px}
.execnow{background:var(--accent-soft);border-color:#bfe0db}
.execnow h2{margin-bottom:6px;color:var(--accent)}
.empty{color:var(--ink2);font-size:13.5px;background:var(--bg);border:1px dashed var(--line);border-radius:10px;padding:12px 14px}
.road{list-style:none;padding:0;margin:0}
.road li{display:flex;gap:10px;padding:7px 0;border-bottom:1px solid var(--line)}
.road li:last-child{border-bottom:none}
.mk{flex:none;width:18px;text-align:center;color:var(--accent);font-size:13px;margin-top:2px}
.road-todo .mk{color:var(--ink3)}
.sb{display:flex;align-items:baseline;gap:8px;flex-wrap:wrap}
.nm{font-weight:550}
.st{font-size:11.5px;color:var(--ink3)}
.road-done .nm{color:var(--ink2)}
.ex{color:var(--ink2);font-size:12.5px;margin-top:2px}
.list{list-style:none;padding:0;margin:0}
.list li{display:flex;gap:10px;align-items:baseline;padding:7px 0;border-bottom:1px solid var(--line)}
.list li:last-child{border-bottom:none}
.list.plain li{border-bottom:none;padding:4px 0;color:var(--ink2);display:list-item;list-style:disc;margin-left:18px}
.tag{flex:none;font-size:11.5px;background:#eef1f5;color:var(--ink2);padding:1px 8px;border-radius:999px}
.tag.warn{background:var(--warn-soft);color:var(--warn)}
.tag.ok{background:var(--accent-soft);color:var(--accent)}
.when{color:var(--ink3);font-size:11.5px;white-space:nowrap}
.subhead{font-size:12.5px;font-weight:600;color:var(--ink2);margin:14px 0 4px}
.subhead:first-child{margin-top:0}
.acc{list-style:none;padding:0;margin:0}
.acc li{padding:9px 0;border-bottom:1px solid var(--line)}
.acc li:last-child{border-bottom:none}
.acc .t{display:flex;gap:8px;align-items:baseline}
.lv{flex:none;font-size:11px;background:var(--accent-soft);color:var(--accent);padding:1px 7px;border-radius:5px}
.accsteps{color:var(--ink2);font-size:12.5px;margin-top:4px;white-space:pre-line}
.row{display:flex;gap:12px;padding:3px 0}
.row .k{flex:none;width:64px;color:var(--ink3);font-size:12.5px}
.adv{margin-top:6px;border:1px solid var(--line);border-radius:12px;background:var(--card)}
.adv>summary{cursor:pointer;padding:14px 20px;font-size:13.5px;font-weight:600;color:var(--ink2);list-style:none}
.adv>summary::-webkit-details-marker{display:none}
.adv>summary:before{content:"\\25B8  "}
.adv[open]>summary:before{content:"\\25BE  "}
.advbody{padding:0 20px 18px}
.stats{display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin-bottom:6px}
.stat{background:var(--bg);border:1px solid var(--line);border-radius:9px;padding:10px 12px}
.stat .num{font-size:20px;font-weight:650;color:var(--accent)}
.stat .lab{font-size:12px;color:var(--ink2)}
table{width:100%;border-collapse:collapse;background:#fff;border:1px solid var(--line);border-radius:9px;overflow:hidden;font-size:12.5px}
th,td{text-align:left;padding:7px 10px;border-bottom:1px solid var(--line);vertical-align:top}
th{background:#eef1f4;font-size:11.5px;color:#475467;font-weight:600}
tr:last-child td{border-bottom:none}
code{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12px}
.foot{color:var(--ink3);font-size:12.5px;text-align:center;margin-top:20px}
@media(max-width:640px){.counters,.stats{grid-template-columns:repeat(2,1fr)}main{padding:20px 14px 48px}table{display:block;overflow:auto}}
"""
    body = f"""<main>
<div class="top">
  <div class="brand">自</div>
  <div class="grow">
    <h1>Codex 自动挡</h1>
    <div class="meta">生成 {ts_str} · 主干 <code>{esc(MAIN)}</code> @ <code>{esc(head)}</code>
      · <span class="pill {state_cls}"><span class="dot"></span>{state_txt}</span></div>
  </div>
</div>
<p class="lede">它接管你零散的需求——归类、记录、追踪，把和主线不冲突、检查通过的改动自己合好；你只在必须拍板时出现。</p>

{exec_html}

<section class="card">
  <h2>怎么用</h2>
  <p>你平时打字的那个 <b>Codex 输入框，就是总输入框</b>。不用新建对话，也不用挑分支、挑角色。</p>
  <ol class="steps">
    <li><span class="stepn">1</span><div>把看到的零散问题<b>原样说出来</b>就行——视觉不对、体验别扭、冒出一个 bug，都可以一起丢过来。</div></li>
    <li><span class="stepn">2</span><div>自动挡负责<b>归类、记录、追踪</b>，并把和主线不冲突、检查通过的改动<b>自己合好</b>。</div></li>
    <li><span class="stepn">3</span><div>只有<b>改产品方向、删数据、发布</b>这类要拍板的事，它才会停下来问你。</div></li>
  </ol>
  <div class="callout">
    <div class="quote">“左边导航排版坏了，顺便这个按钮点着没反应，另外首页有点慢。”</div>
    <div class="hint">就这样一句话全发出去，不用分类，也不用想它该进哪个对话或分支。</div>
  </div>
</section>

<section class="card">
  <h2>它替你做了这些</h2>
  <div class="counters">
    <div class="metric"><div class="n">{len(latest(led))}</div><div class="l">收到的零散反馈</div></div>
    <div class="metric"><div class="n">{len(merged)}</div><div class="l">自动合入的分支</div></div>
    <div class="metric"><div class="n">{len(open_led)}</div><div class="l">未决问题</div></div>
  </div>
  <div class="note">没有让新手去选分支、等合并、一个个点验收——这些由它自己串起来。</div>
</section>

<section class="card"><h2>产品路线 · 现在走到哪了</h2>{road_html}</section>
<section class="card"><h2>需要你验收</h2>{human_html}{machine_html}</section>
<section class="card"><h2>当前在做什么 · 还差什么</h2>{progress_html}</section>
<section class="card"><h2>产品主线</h2>{mainline_html}</section>
<section class="card"><h2>产品状态 · 它现在为你做什么</h2>{product_html}</section>

<details class="adv">
  <summary>高级视图 · 分支与合并（运维）</summary>
  <div class="advbody">
    <div class="stats">
      <div class="stat"><div class="num">{len(pending)}</div><div class="lab">待路由输入</div></div>
      <div class="stat"><div class="num">{len(clean)}</div><div class="lab">可落盘</div></div>
      <div class="stat"><div class="num">{len(gate_paused)}</div><div class="lab">门禁暂缓</div></div>
      <div class="stat"><div class="num">{len(conflict)}</div><div class="lab">冲突分支</div></div>
      <div class="stat"><div class="num">{len(unresolved)}</div><div class="lab">残留冲突标记</div></div>
      <div class="stat"><div class="num">{len(groups)}</div><div class="lab">可收拢冲突族</div></div>
      <div class="stat"><div class="num">{len(open_led)}</div><div class="lab">未决问题</div></div>
    </div>
    <h3>现在最该做什么</h3>
    <table><thead><tr><th>ID</th><th>类型</th><th>泳道</th><th>问题</th></tr></thead><tbody>{ops_need}</tbody></table>
    <h3>冲突收拢</h3>
    <table><thead><tr><th>Convergence 分支</th><th>源分支</th><th>冲突文件</th><th>示例</th></tr></thead><tbody>{ops_group}</tbody></table>
    <h3>分支队列</h3>
    <table><thead><tr><th>状态</th><th>分支</th><th>领先</th><th>落后</th><th>冲突</th><th>标题</th></tr></thead><tbody>{ops_branch}</tbody></table>
    <h3>最近进展</h3><ul class="list plain">{ops_prog}</ul>
  </div>
</details>

<div class="foot">Codex 自动挡 · 平时无感运行，需要时这里能看、能停、能改。</div>
</main>"""
    doc = ('<!doctype html>\n<html lang="zh-CN"><head><meta charset="utf-8">\n'
           '<meta name="viewport" content="width=device-width,initial-scale=1">\n'
           '<title>Codex 自动挡 · 驾驶舱</title>\n<style>\n' + css + '\n</style></head><body>\n'
           + body + '\n</body></html>')
    write_text(DASHBOARD, doc)
    print(f"已写出 {DASHBOARD.relative_to(REPO)}（用户视图：反馈 {len(latest(led))}、"
          f"已合入 {len(merged)}、未决 {len(open_led)}；运维：待路由 {len(pending)}、"
          f"可落盘 {len(clean)}、门禁暂缓 {len(gate_paused)}、冲突 {len(conflict)}、收拢族 {len(groups)}）")
    if "--open" in args and sys.platform == "darwin":
        proc_run(["open", str(DASHBOARD)], check=False)

def _reap_wt_keep_reason(wt: Path) -> str:
    """Return why `cmd_reap` must not remove this worktree right now, or "".

    手工 `kgctl reap --go` 曾经只问一句「ahead==0？」，于是会把**刚创建、另一个
    会话正在里面干活**的树连目录一起删掉。2026-11-13 实测：`/private/tmp/
    kg-t01-binding` 03:37 建好、03:39 被这条命令删掉，而那个会话正拿它当工作目录
    —— 分支指针和 tip 都在 main 里（内容零损失），但那个会话的文件系统现场没了。
    守护进程那条通道（central_daemon._reap_dead_worktrees）早就有判活 + 创建宽限，
    只有这条手工通道漏了。这里补上同一组闸，判据只让它少删，绝不多删：

      1. 创建宽限期（默认 1h，KG_REAP_CREATION_GRACE_H 可调）——刚建好的树不碰；
      2. 有活进程引用它（cwd / 命令行）——正在干活的人不打断；
      3. 有活跃会话把它当工作目录 —— 只读会话的 argv 里没有树路径，只能问内核 + 会话记录。

    任何一条命中都返回原因；读不到证据时**不**返回原因（与旧行为一致：证据不足
    不构成额外保留），因此这条加固不会让回收停摆。既然目录不删，分支指针也不删：
    分支是它在 git 里的名字，删了就等于从别人脚底下抽掉现场。
    """
    try:
        here = Path(__file__).resolve().parent
        if str(here) not in sys.path:
            sys.path.insert(0, str(here))
        import workspace_guard as _wg
    except Exception:
        return ""  # 缺守卫模块绝不阻塞回收：与旧行为一致

    grace_h = float(os.environ.get("KG_REAP_CREATION_GRACE_H", "1"))
    if grace_h > 0:
        try:
            st = wt.stat()
            birth = getattr(st, "st_birthtime", None) or st.st_ctime
            if (time.time() - float(birth)) / 3600 < grace_h:
                return "creation-grace"
        except OSError:
            return "stat-failed"

    try:
        if _wg.process_reference(wt):
            return "live-process"
    except Exception:
        pass
    try:
        if _wg.live_guard_blocker(wt, "all"):
            return "live-session"
    except Exception:
        pass
    return ""


def _reap_protected_name(name: str) -> bool:
    """True when this worktree name is on the shared do-not-touch list.

    Same list the strip channel uses (`workspace_guard.PROTECTED_NAMES` plus
    `PROTECTED_PREFIXES`, e.g. `kg-live-*` serving the running stack). The
    manual reap channel never had this gate; adding it can only make reaping
    more conservative, never less.
    """
    try:
        here = Path(__file__).resolve().parent
        if str(here) not in sys.path:
            sys.path.insert(0, str(here))
        import workspace_guard as _wg
    except Exception:
        return True  # 守卫不在时保守：当保护名处理
    try:
        return name in _wg.PROTECTED_NAMES or name.startswith(_wg.PROTECTED_PREFIXES)
    except Exception:
        return True


def _reap_stripped_only(wt: Path) -> bool:
    """True when a worktree's only dirt is deletions inside regenerable dirs.

    This is exactly what the strip channel leaves behind
    (`strip_regenerable_files` removes tracked copies of `backend/evidence` /
    `evidence` that are byte-identical to HEAD). Those bytes are reproducible
    from HEAD by definition, so such a tree carries zero human work and can be
    reclaimed. Deliberately narrow in the other direction: one untracked file,
    one edit anywhere, or one non-deletion entry returns False and the tree is
    left exactly as it is.

    Delegates to workspace_guard.only_regenerable_deletions so the two reaper
    channels share one predicate instead of drifting apart.
    """
    try:
        here = Path(__file__).resolve().parent
        if str(here) not in sys.path:
            sys.path.insert(0, str(here))
        import workspace_guard as _wg
    except Exception:
        return False
    try:
        return bool(_wg.only_regenerable_deletions(wt))
    except Exception:
        return False


def _reap_remove_worktree(wt: str) -> tuple[bool, str]:
    """Remove a stripped worktree, verifying the directory really disappeared.

    `git worktree remove` refuses a tree that reads dirty; `force_regenerable`
    retries with --force but ONLY when the whole diff is deletions inside the
    regenerable dirs (same predicate as above). After the call we re-check
    `exists()` because git's exit code alone has been observed reporting success
    while the directory stayed on disk.
    """
    try:
        here = Path(__file__).resolve().parent
        if str(here) not in sys.path:
            sys.path.insert(0, str(here))
        import workspace_guard as _wg
    except Exception as exc:
        return False, f"workspace_guard unavailable: {exc}"
    ok, detail = _wg.remove_worktree(REPO, Path(wt), force_regenerable=True)
    if not ok:
        return False, detail
    if Path(wt).exists():
        return False, "git reported success but directory still exists"
    return True, ""


def _pin_branch_ref(branch: str, stamp: str) -> str:
    """把分支 tip 钉到本地 preserve ref —— 必须在 `git branch -D` **之前**。

    为什么必须有这一步（2026-11-16 实测）：`reap` 删的是**分支指针**，不是提交。
    指针一没、远端又没有影子 ref，tip 就成了不可达对象，`git gc`（默认
    gc.pruneExpire 两周）随后可以把它连同整条祖先链静默清掉。本机
    knowledge-graph 仓的历史里正是这样攒下一万多条游离提交。

    插件这份 `kgctl reap` 此前**完全没有**这层保护，而守护拉起第一拍就会在磁盘
    压力下真的执行 `reap --go`（2026-11-16 实测：磁盘 92.8% > 阈值 85%，只读预演
    列出 34 条待删分支），属于「一装就裸删」。

    钉成 `refs/preserve/local/<stamp>/<branch>` 是纯加法：只新增一个本地 ref，
    不改任何已有分支、不改 main、不碰远端。本地 ref 一旦建立，对象就从「无人可达」
    变成「ref 可达」，gc 不会再动它。还原：
    `git branch <branch> refs/preserve/local/<stamp>/<branch>`。

    返回钉成功时用的 ref；取不到 head 或 update-ref 失败时返回 ""，调用方据此
    跳过删除（宁可留着，也不裸删）。
    """
    sha = git("rev-parse", "--verify", f"refs/heads/{branch}")
    if not sha:
        return ""
    ref = f"refs/preserve/local/{stamp}/{branch}"
    pinned = proc_run(["git", "-C", str(REPO), "update-ref", ref, sha],
                      capture_output=True, text=True)
    return ref if pinned.returncode == 0 else ""


def cmd_reap(args):
    go = "--go" in args
    rows = scan()
    merged = [r for r in rows if r["kind"] == "MERGED"]
    wts = worktree_map()
    print("回收预演（ahead=0 的分支 + 它们独占的 worktree）")
    planned = []
    for r in sorted(merged, key=lambda x: -x["behind"]):
        wt = wts.get(r["branch"], "")
        own = wt and Path(wt) != REPO
        dirty = ""
        keep = ""
        if own:
            st = proc_run(["git", "-C", wt, "status", "--porcelain"],
                                capture_output=True, text=True).stdout.strip()
            dirty = f"  脏={len(st.splitlines())} 项，只删分支、不删 worktree" if st else ""
            # 判活/宽限只影响「目录 + 分支」要不要一起留，不影响别的分支。
            keep = _reap_wt_keep_reason(Path(wt))
            if keep:
                dirty = f"  保留：{keep}"
        planned.append((r, wt, own, keep))
        print(f"  {'分支+worktree' if own else '仅分支'}  {r['branch']:44s} {wt}{dirty}")
    print(f"\n共 {len(merged)} 项。删分支前会先在本地钉 refs/preserve/local/<stamp>/<分支>。"
          f"{'【已执行】' if go else '默认只预演；确认后加 --go'}")
    if not go:
        return
    stamp = time.strftime("%Y%m%d-%H%M%S")
    removed = skipped = pinned = 0
    for r, wt, own, keep in planned:
        if own and keep:
            # 现场还在用：目录和它的分支名都留着，这一项本轮跳过。
            continue
        if own and _reap_protected_name(Path(wt).name):
            # 保护名（主仓、kg-trunk、kg-live-* 等正在服务的树）：目录和分支都留。
            # 这条只让回收少删，绝不多删；与 disk_reap 的保护名判据同一份名单。
            continue
        if own:
            st = proc_run(["git", "-C", wt, "status", "--porcelain"],
                                capture_output=True, text=True).stdout.strip()
            if not st:
                proc_run(["git", "-C", str(REPO), "worktree", "remove", wt],
                               capture_output=True, text=True)
            elif _reap_stripped_only(Path(wt)):
                # 剥离态：整棵树的脏项只剩「可再生目录（backend/evidence、
                # evidence 等）里与 HEAD 相同的跟踪文件被删」。那些字节全在
                # git 里，`git checkout -- <dir>` 可逐字节还原，树里没有人的
                # 工作。旧口径只认 st 为空，于是剥离过的树永远显示脏、永远
                # 回收不掉 —— 实测 190 棵树常年压在盘上。判据只认这一种形态：
                # 一个未跟踪文件、一处真实改动、一条非删除，都仍按脏保留。
                removed, detail = _reap_remove_worktree(wt)
                if not removed:
                    print(f"  剥离态回收未生效 {Path(wt).name}：{detail}")
        # 先钉后删：钉不上就跳过这条分支，宁可留着，也不裸删。
        ref = _pin_branch_ref(r["branch"], stamp)
        if not ref:
            print(f"  跳过分支删除（钉 preserve ref 失败，宁可留着）：{r['branch']}")
            skipped += 1
            continue
        pinned += 1
        delr = proc_run(["git", "-C", str(REPO), "branch", "-D", r["branch"]],
                        capture_output=True, text=True)
        if delr.returncode == 0:
            removed += 1
        else:
            print(f"  跳过分支删除失败：{r['branch']}："
                  f"{(delr.stderr or delr.stdout).strip()[:200]}")
            skipped += 1
    print(f"已回收 {removed} 条分支（其中 {pinned} 条删除前已钉到 "
          f"refs/preserve/local/{stamp}/），跳过 {skipped} 项。"
          f"分支只是指针，成果在 main 里；被删分支的 tip 仍可从 preserve ref 还原。")


# ---------------------------------------------------------------- 落盘：merge train

def _trunk_is_foreign_clone(wt: Path) -> bool:
    """主干路径是否属于**另一个 clone**，而不是本仓库的 worktree。

    判据用仓库身份（git common dir），不是路径或目录名——本机有两份 remote 相同的
    clone（`~/.newmax/workspace/codex-autopilot` 与
    `~/Documents/Codex/codex-autopilot-native-autopilot`），路径长得再像也判不出来。

    拿不到身份（不是 git 仓库 / git 报错）时返回 False：那种情况交给下游
    `worktree add` 或 checkout 自己报错，不在这里猜。
    """
    try:
        if not wt.exists():
            return False
    except OSError:
        return False
    # Compare the git object store, not pathnames or remote URLs. A configured
    # trunk may be a separate clone with the same remote and even the same
    # branch name; merge/checkout there would mutate somebody else's checkout.
    mine = git("-C", str(REPO), "rev-parse", "--git-common-dir")
    theirs = git("-C", str(wt), "rev-parse", "--git-common-dir")
    if not mine or not theirs:
        return False
    mine_path = Path(mine)
    if not mine_path.is_absolute():
        mine_path = (REPO / mine_path).resolve()
    theirs_path = Path(theirs)
    if not theirs_path.is_absolute():
        theirs_path = (wt / theirs_path).resolve()
    return mine_path.resolve() != theirs_path.resolve()


def _trunk_can_checkout_main(wt: Path) -> bool:
    """预演切到 main：有会覆盖用户文件的风险时返回 False。

    Apple Git 2.50.1 的 `git checkout --dry-run` 直接报 unknown option，旧实现
    因此把所有候选主干都判成不可安全切换，最后去 checkout 一个还没创建的目录。
    read-tree 的 dry-run 同时检查 index 与工作树；未跟踪文件单独求交集，因为
    read-tree 不负责它们。
    """
    if not wt.exists() or not (wt / ".git").exists():
        return False
    probe = proc_run(["git", "-C", str(wt), "read-tree", "-n", "-m", "-u",
                      "HEAD", MAIN],
                     capture_output=True, text=True)
    if probe.returncode != 0:
        return False
    untracked = proc_run(["git", "-C", str(wt), "ls-files", "--others", "-z"],
                         capture_output=True, text=True)
    target = proc_run(["git", "-C", str(wt), "ls-tree", "-r", "-z",
                       "--name-only", MAIN],
                      capture_output=True, text=True)
    if untracked.returncode != 0 or target.returncode != 0:
        return False
    untracked_paths = set(filter(None, untracked.stdout.split("\0")))
    target_paths = set(filter(None, target.stdout.split("\0")))
    return not (untracked_paths & target_paths)


def _trunk_worktree():
    """落盘必须在**独立主干工作树**里做。

    不能直接在 REPO 里 merge：`main` 通常正被另一个 worktree 检出（它可能正是 main 的常驻检出点），在那里 `git checkout main` 会静默失败，merge 落到当前分支上，
    看起来"合了"而 main 一动不动 —— 实测踩过。train 因此自带工作树，并用 update-ref 推进 main。
    """
    wt = central_config.trunk_dir(REPO, CFG)
    if wt.resolve() == REPO.resolve():
        # KG_TRUNK 被指到了状态根本身：落盘会直接在这个目录里 merge / reset，而账本
        # （ops/tasks、ops/truth）就在这儿。一次 reset 就能把账本打回 main 的旧版本
        # ——实测正是这么丢掉了刚路由好的 7 条 inbox。落盘主干必须是独立 worktree，
        # 所以这里强制改用默认的 `<项目名>-trunk`。
        fallback = REPO.parent / (REPO.name + "-trunk")
        print(f"  !KG_TRUNK 指向状态根本身（{REPO}），已改用独立主干工作树：{fallback}")
        wt = fallback
    if _trunk_is_foreign_clone(wt) or not _trunk_can_checkout_main(wt):
        # 配置里的 trunk_dir 可能是另一个 clone，也可能同一仓库里堆着会挡住
        # checkout 的未跟踪 runtime 文件。land 必须完全避开这类目录，不能
        # stash / reset / 删除他人文件。fallback 本身也要过 checkout 预演；
        # 若默认 trunk 同样不安全，就建一个带时间戳的一次性独立目录。
        fallback = REPO.parent / (REPO.name + "-trunk")
        if fallback.exists() and not _trunk_can_checkout_main(fallback):
            fallback = REPO.parent / (
                REPO.name + f"-land-clean-{int(time.time())}")
        print(f"  !配置的落盘主干不可安全切换（{wt}），"
              f"已改用一次性干净主干：{fallback}")
        wt = fallback
    if not (wt / ".git").exists():
        wt.parent.mkdir(parents=True, exist_ok=True)
        worktree_add = proc_run(
            ["git", "-C", str(REPO), "worktree", "add", "--detach", str(wt), MAIN],
            capture_output=True, text=True)
        if worktree_add.returncode != 0:
            detail = (worktree_add.stderr or worktree_add.stdout or "").strip()
            sys.exit(f"无法创建干净落盘工作树（{wt}）：{detail[-600:]}")
    shared = central_config.shared_dir(REPO, CFG)
    for side in (CFG.get("link_dirs") or []):
        dst = wt / side / "node_modules"
        if dst.exists():
            continue
        for src in (shared / side / "node_modules", REPO / side / "node_modules"):
            if src.exists():
                try:
                    dst.symlink_to(src, target_is_directory=True)
                except OSError:
                    pass
                break
    return wt


def _fetch_origin_main(attempts: int = 5, delay: float = 3.0,
                       timeout: int = 120) -> bool:
    """fetch origin/main，带重试。

    原来的 _align_main() 只 fetch 一次：git 代理（http.https://github.com.proxy）
    抖一下就让整轮 land 抛 RuntimeError 并计入 last_failures，而分支其实早已落盘
    ——是「假失败」。实测 daemon.log 里就有 Failed to connect to 127.0.0.1 port 9674
    导致的误判。网络抖动是暂态，重试能消掉绝大多数；真失败（认证/仓库不存在）
    重试几次后照样抛出，错误信息原样保留。
    """
    last = ""
    for attempt in range(attempts):
        # 超时必须当成一次「可重试的失败」，不能抛出炸掉整条 land/supersede。
        # 2026-10-27 实录：本机 load 167、swap 9GB，fetch 打满 120s 后被
        # TimeoutExpired 掀翻，supersede 直接 traceback 退出，连归档都被带崩。
        try:
            fetched = proc_run(["git", "-C", str(REPO), "fetch", "origin", MAIN],
                               capture_output=True, text=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as exc:
            last = f"fetch origin/{MAIN} 超时/无法启动：{exc}"
            if attempt < attempts - 1:
                print(f"  ! {last}，{delay:g}s 后重试")
                time.sleep(delay)
                continue
            break
        if fetched.returncode == 0:
            if attempt:
                print(f"  fetch origin/{MAIN} 第 {attempt + 1} 次成功（前 {attempt} 次为暂态失败）")
            return True
        last = ((fetched.stdout or "") + (fetched.stderr or "")).strip()
        if attempt < attempts - 1:
            print(f"  ! fetch origin/{MAIN} 第 {attempt + 1} 次失败，{delay:g}s 后重试："
                  f"{last[:200]}")
            time.sleep(delay)
    classifier = getattr(central_config, "is_network_unreachable", None)
    if callable(classifier) and classifier(last):
        print(f"  origin 网络不可达，保留本地 {MAIN} 并继续：{last[:240]}")
        return False
    raise RuntimeError(f"fetch origin/{MAIN} 失败（重试 {attempts} 次后仍失败）: {last}")


def _land_precheck_base() -> tuple:
    """返回 (git 基准, 展示标签)：优先 origin/main，取不到才退回本地 main。

    2026-11-29 现场：本地 main 停在旧提交，origin/main 已前进；旧预检用本地 main
    做 merge-tree，把对远端干净的分支误判成冲突，还没走到 `_align_main()` 就拒绝
    land。这里只做一次有界 fetch，绝不改本地引用，所以 `--dry` 仍然只读。fetch
    失败但有缓存的 origin/main 时继续用它并显式标注「缓存」，比退回滞后本地 main
    更少假冲突；真正的落盘阶段仍会由 `_align_main()` 重新 fetch。
    """
    remote_ref = f"origin/{MAIN}"
    cached = git("rev-parse", "--verify", f"{remote_ref}^{{commit}}")
    try:
        fresh = _fetch_origin_main(attempts=1, delay=0, timeout=15)
    except RuntimeError as exc:
        if cached:
            print(f"  ! 无法刷新 {remote_ref}（{exc}）；land 预检改用已缓存的 {remote_ref}")
            return remote_ref, f"{remote_ref}（缓存）"
        raise RuntimeError(f"land 预检无法确认 {remote_ref}：{exc}") from exc
    if not git("rev-parse", "--verify", f"{remote_ref}^{{commit}}"):
        return MAIN, MAIN
    return remote_ref, remote_ref if fresh else f"{remote_ref}（缓存）"


def _is_network_unreachable(text: str) -> bool:
    """只识别传输层不可达；认证/non-fast-forward/hook 拒绝绝不能降成本地落盘。"""
    lowered = (text or "").lower()
    signals = (
        "couldn't connect to server",
        "could not connect to server",
        "failed to connect",
        "connection refused",
        "connection timed out",
        "operation timed out",
        "http2 framing layer",
        "empty reply from server",
        "network is unreachable",
        "could not resolve host",
        "temporary failure in name resolution",
        "proxy connect",
        "could not read from remote repository",
        "operation too slow",
        "less than 1 bytes/sec",
    )
    return any(s in lowered for s in signals)


def _push_main_with_offline_fallback(wt: Path) -> str:
    """推送 main；网络明确不可达时本地推进，其他失败仍 fail-closed。"""
    try:
        return _push_main_with_one_retry(wt)
    except RuntimeError as exc:
        text = str(exc)
        if not _is_network_unreachable(text):
            raise
        # The merge happened in the trunk worktree. Advance the local main
        # ref only when it is still exactly the pre-merge value; this is a
        # compare-and-swap, so a concurrent writer can never be overwritten.
        new = git("-C", str(wt), "rev-parse", "HEAD")
        pre = git("rev-parse", MAIN)
        if not new or not pre:
            raise
        if not git("rev-parse", "--verify", new):
            raise RuntimeError("离线落盘无法读取合并提交")
        cas = proc_run(
            ["git", "-C", str(REPO), "update-ref", f"refs/heads/{MAIN}", new, pre],
            capture_output=True, text=True)
        if cas.returncode != 0:
            raise RuntimeError(
                f"离线落盘无法安全推进本地 {MAIN}（引用已变化）："
                f"{pre[:10]} -> {new[:10]}；{(cas.stdout + cas.stderr).strip()[:500]}")
        return ("origin 当前网络不可达，已在本地安全推进 main，尚未推送；"
                "联网后 daemon 会继续推送。原始错误：" + text[:300])


def _align_main():
    """落盘前对齐 origin/main；断网时用已知远端引用，并安全处理领先/分叉。"""
    if not _fetch_origin_main():
        print(f"  ! origin 网络不可达，使用已知 origin/{MAIN} 本地收口")
    local = git("rev-parse", MAIN)
    remote = git("rev-parse", f"origin/{MAIN}")
    if local == remote:
        return
    ff = proc_run(["git", "-C", str(REPO), "merge-base", "--is-ancestor",
                         local, remote], capture_output=True, text=True)
    if ff.returncode == 0:
        proc_run(["git", "-C", str(REPO), "update-ref", f"refs/heads/{MAIN}",
                  remote, local], check=True)
        print(f"  {MAIN} 本地引用 {local[:8]} -> {remote[:8]}（同步 origin）")
        return

    # 本地领先：纯真相提交可以快照后安全重置引用；产品提交绝不自动丢弃。
    rev = proc_run(["git", "-C", str(REPO), "merge-base", "--is-ancestor",
                          remote, local], capture_output=True, text=True)
    if rev.returncode == 0:
        if trunk_head_is_truth_only(REPO, remote):
            snap = _snapshot_truth_files(REPO)
            proc_run(
                ["git", "-C", str(REPO), "update-ref", f"refs/heads/{MAIN}",
                 remote, local], check=True)
            _restore_truth_files(REPO, snap)
            print(f"  {MAIN} 本地领先的纯真相提交已安全对齐到已知 origin/{MAIN}")
            return
        raise RuntimeError(
            f"本地 {MAIN} 领先且包含产品提交，拒绝自动对齐："
            f"local={local[:10]} remote={remote[:10]}；先推送或人工合并")

    # 真正的分叉：内容等价只移动引用；否则在临时 worktree 重放，绝不切用户检出。
    local_delta = proc_run(
        ["git", "-C", str(REPO), "diff", "--quiet", local, remote, "--"],
        capture_output=True, text=True)
    if local_delta.returncode == 0:
        proc_run(
            ["git", "-C", str(REPO), "update-ref", f"refs/heads/{MAIN}",
             remote, local], check=True)
        print(f"  {MAIN} 本地分叉内容已在 origin/{MAIN}，引用已安全对齐")
        return
    import tempfile
    wt = _trunk_worktree()
    replay_temp = Path(tempfile.mkdtemp(prefix="kg-replay-", dir="/private/tmp"))
    tmp = f"refs/kgctl/replay/{os.getpid()}"
    proc_run(["git", "-C", str(REPO), "update-ref", tmp, remote],
                   check=True)
    try:
        added = proc_run(
            ["git", "-C", str(REPO), "worktree", "add", "--detach",
             str(replay_temp), tmp],
            capture_output=True, text=True)
        if added.returncode != 0:
            raise RuntimeError(
                "安全重放准备失败，无法创建临时 worktree："
                f"{(added.stdout + added.stderr).strip()[:500]}")
        replayed = proc_run(
            ["git", "-C", str(replay_temp), "merge", "--no-ff", local,
             "-m", f"train: replay local {MAIN} over origin/{MAIN}"],
            capture_output=True, text=True)
        if replayed.returncode != 0:
            proc_run(["git", "-C", str(replay_temp), "merge", "--abort"],
                           capture_output=True, text=True)
            raise RuntimeError(
                f"本地 {MAIN} 与 origin/{MAIN} 分叉且重放冲突，"
                "已放弃并保持 main 不动；需人工裁决")
        replay_head = git("-C", str(replay_temp), "rev-parse", "HEAD")
        proc_run(
            ["git", "-C", str(REPO), "update-ref", f"refs/heads/{MAIN}",
             replay_head, local], check=True)
        print(f"  {MAIN} 本地分叉已安全重放到 origin/{MAIN}："
              f"{local[:8]} + {remote[:8]} -> {replay_head[:8]}（尚未推送）")
    finally:
        proc_run(["git", "-C", str(REPO), "worktree", "remove", "--force",
                        str(replay_temp)], capture_output=True, text=True)
        proc_run(["git", "-C", str(REPO), "update-ref", "-d", tmp],
                       check=False)
        shutil.rmtree(replay_temp, ignore_errors=True)


def _verify_evidence(verify_results: list) -> str:
    """把每一道验证门禁的「真实命令 + cwd + 结果」写成可复现的验收证据。

    不接受「通过构建」这类泛化文案：没有命令名、工作目录和退出结果，证据就不可复核。
    """
    if not verify_results:
        return ("未配置验证门禁：本次只做了合并与推送，没有可复现的验证命令。"
                "请在 ops/central.config.json 的 verify 里补上。")
    lines = []
    for r in verify_results:
        code = "0" if r.get("ok") else "非0"
        lines.append(f"{r.get('name')}: {r.get('cmd')} (cwd={r.get('cwd')}) -> exit {code}")
    return "\n".join(lines)


def _mark_resolve_landed_in_file(path: Path, branch: str, commit: str) -> bool:
    """把一个 resolve 任务标记成 landed；只改同一任务的一条当前记录。

    返回是否真的改动，供调用方决定是否把 `ops/tasks/resolve.json` 一起暂存。
    已裁决（landed/abandoned/superseded）的记录不再改写，避免重复 land 把理由冲掉。
    """
    if not path.exists():
        return False
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return False
    if not isinstance(data, dict):
        return False
    tasks = [t for t in data.get("tasks", []) if isinstance(t, dict)]
    matched = [t for t in tasks
               if t.get("resolve_branch") == branch or t.get("branch") == branch]
    if not matched:
        return False
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    changed = False
    for rec in matched:
        if rec.get("status") in ("landed", "abandoned", "superseded"):
            continue
        rec["status"] = "landed"
        rec["updated"] = stamp
        rec["landed_commit"] = commit
        changed = True
    if not changed:
        return False
    data["tasks"] = _dedupe_resolve_tasks(tasks)
    data["updated"] = max(str(data.get("updated") or ""), stamp)
    write_json(path, data)
    return True


def _mark_resolve_landed_for_land(wt: Path, branch: str, commit: str) -> bool:
    """直接 land resolve 分支时，任务台账必须同步收口。

    2026-11-26 实测：`codex/resolve-reap-identical-tracked-20261027` 通过
    `kgctl land` 落盘后，进展/验收台账都写了，唯独 resolve.json 还停在
    needs_agent，`resolve --list` 每轮继续报同一条待解任务。走
    `resolve --finish` 时由 `_resolve_land` 收口，直接 land 却没有这条出口。
    这里在 land 的真相提交里补上，状态根副本也同步，避免下一拍被旧快照回退。
    """
    candidate = wt / "ops" / "tasks" / "resolve.json"
    changed = _mark_resolve_landed_in_file(candidate, branch, commit)
    try:
        same = candidate.resolve() == RESOLVE.resolve()
    except OSError:
        same = False
    if not same:
        changed = _mark_resolve_landed_in_file(RESOLVE, branch, commit) or changed
    return changed

def _build_only_evidence(verify_results: list) -> bool:
    """Return true when every recorded gate is only a compile/build check."""
    if not verify_results:
        return False
    build_cmd = re.compile(
        r'\b(?:npm(?:\s+--prefix\s+\S+)?\s+run\s+build|npm\s+run\s+build|'
        r'npx\s+tsc|tsc\s+--noEmit|npm\s+run\s+typecheck)\b',
        re.IGNORECASE,
    )
    behavior_cmd = re.compile(
        r'\b(?:node|verify:|test/|assert|python\d?)\b', re.IGNORECASE)
    for result in verify_results:
        cmd = str(result.get("cmd") or "")
        if not build_cmd.search(cmd) or behavior_cmd.search(cmd):
            return False
    return True


def _land_manifest(wt: Path, branch: str, merge_commit: str, pre_main: str) -> dict:
    """落盘清单：这次 land 到底把什么带进了 main。

    为什么要它：用户看到的落盘记录原本只有一句「已通过真实 npm run build，并落盘 main @ xxx」，
    `files: []` 空着。于是「走几步就说合并了、不知道他干了什么、也不知道做完没有」
    ——用户不是错觉，是台账里确实没有这三件验收对象：

      ① 改了什么   -> git diff --stat：文件清单 + 增删行数
      ② 过了什么   -> 每条验证门禁的 name/cmd/cwd/exit
      ③ 推进到哪   -> 这次改动落在哪条泳道、有没有对应的验收项

    只读、幂等：任何一步取不到就留空，绝不让落盘因诊断而失败。
    """
    out: dict = {"branch": branch, "merge_commit": merge_commit,
                 "changed_files": [], "total_stat": "", "gates": [],
                 "acceptance": [], "lane": branch, "probe_failed": False}
    # ① 变更清单：合并提交相对它的第一个父提交（= 合并前的 main）
    # 注意 git() 已内置 `-C REPO`，不能重复传 -C；这里直接用 subprocess 指到工作树。
    # probe_failed 与「空 diff」必须分开：空 diff 是「本次没带进内容」（合法且常见，
    # 例如分支内容已通过别的路径进了主干），取数失败是「不知道」——两者不能同话。
    try:
        base = f"{merge_commit}^1"
        numstat = proc_run(
            ["git", "-C", str(wt), "diff", "--numstat", base, merge_commit],
            capture_output=True, text=True, errors="replace")
        stat = proc_run(
            ["git", "-C", str(wt), "diff", "--stat", base, merge_commit],
            capture_output=True, text=True, errors="replace")
        if numstat.returncode != 0 or stat.returncode != 0:
            out["probe_failed"] = True
        else:
            files = []
            for line in (numstat.stdout or "").splitlines():
                parts = line.split("\t")
                if len(parts) == 3:
                    add, dele, path = parts
                    files.append({"path": path, "added": add, "deleted": dele})
            out["changed_files"] = files[:60]
            out["total_stat"] = (stat.stdout or "").strip().splitlines()[-1].strip() \
                if (stat.stdout or "").strip() else ""
    except Exception:
        out["probe_failed"] = True
    # ③ 泳道对应的验收项（本次 land 前已登记的，用于把「改动」挂到「验收」上）
    try:
        rows = read_jsonl(REPO / "ops" / "truth" / "acceptance.jsonl")
        latest = latest_by_id(rows)
        for rec in latest.values():
            if rec.get("lane") == branch:
                out["acceptance"].append({"id": rec.get("id"), "title": rec.get("title"),
                                          "status": rec.get("status")})
    except Exception:
        pass
    return out


def _manifest_text(m: dict, gates: list) -> str:
    """把落盘清单压成给人读的几行（写进 progress 的 summary，也是终端输出）。

    规则：不带裸标识符，先给人话，再给可核对证据。

    关键：必须分清三种情况，不能都说成「未取到」——
      · 真的带进了改动        → 报文件数与清单
      · 合并是空 diff（分支内容早已在主干） → 明说「没带进新内容」
      · 取数失败              → 明确标 `probe_failed`，别让读者以为是「没有」
    后两者混为一谈就是「把'没有'和'不知道'说成同一句」。
    """
    L = []
    files = m.get("changed_files") or []
    probe_failed = bool(m.get("probe_failed"))
    if probe_failed:
        L.append("改动：清单取数失败（不是「没有改动」，请自行 git show 核对）")
    elif files:
        shown = "、".join(f"{f['path']}（+{f['added']}/-{f['deleted']}）" for f in files[:5])
        more = f"，另有 {len(files) - 5} 个文件" if len(files) > 5 else ""
        L.append(f"改动 {len(files)} 个文件：{shown}{more}")
    else:
        L.append("改动：本次合并未带进新内容（分支内容已在主干，属空合并）")
    if m.get("total_stat"):
        L.append(m["total_stat"])
    if gates:
        gs = "；".join(f"{g.get('name')} exit {0 if g.get('ok') else '非0'}" for g in gates)
        L.append(f"门禁：{gs}")
    if m.get("acceptance"):
        a = "、".join(str(x.get("id")) for x in m["acceptance"][:4])
        L.append(f"对应验收项：{a}")
    return "｜".join(L)


def _record_land_progress(wt: Path, branch: str, commit: str, verify_results: list,
                          manifest: dict = None, pre_main: str = "") -> None:
    """把真实落盘事件和真实验收证据写进台账，并作为同一批 push 的一部分提交。

    写三类东西，缺一不可（用户的验收对象）：
      · progress   —— 这次落盘「做了什么」：变更清单 + 门禁 + 阶段位置
      · acceptance —— 「怎么证明」：逐条门禁的命令/cwd/退出码
      · 变更文件清单 —— 写进 progress 的 files 字段，供面板与 synthesize 直接引用
    """
    manifest = manifest or {}
    # 落盘本身仍要求所有门禁通过；但验收台账是否可记 verified 由 truthctl
    # 按证据内容判定。只有 build 时它应当记 todo，而不是让整次 land 在已经
    # 合并、门禁通过后抛错并留下半提交状态。
    gates_ok = bool(verify_results) and all(r.get("ok") for r in verify_results)
    verified = gates_ok
    gate_note = "验证门禁通过" if verified else "未通过验证门禁"
    human = _manifest_text(manifest, verify_results)
    changed = [f.get("path") for f in (manifest.get("changed_files") or []) if f.get("path")]
    stage_note = _roadmap_touch(manifest, changed)
    env = os.environ.copy()
    env.update({
        "KG_REPO": str(wt),
        "KG_TRUTH_LANE": branch,
        "KG_TRUTH_COMMIT": commit,
        "KG_TRUTH_LANDED": "1",
        "KG_TRUTH_STATUS": "done",
        "KG_TRUTH_FILES": ":".join(changed[:40]),
        "KG_TRUTH_SUMMARY": f"{branch} {gate_note}，已落盘 {MAIN} @ {commit[:10]}；{human}"
                            + (f"；{stage_note}" if stage_note else ""),
        "KG_TRUTH_SOURCE": "kgctl land",
    })

    added = proc_run(
        [sys.executable, str(_truthctl_path()), "add", "progress",
         f"落盘 {branch}"],
        cwd=str(wt), env=env, capture_output=True, text=True)
    if added.returncode != 0:
        raise RuntimeError(f"写进展台账失败: {(added.stdout + added.stderr).strip()[:500]}")

    acc_env = os.environ.copy()
    acc_env.update({
        "KG_REPO": str(wt),
        "KG_TRUTH_LANE": branch,
        "KG_TRUTH_COMMIT": commit,
        "KG_TRUTH_STATUS": "verified" if verified else "todo",
        "KG_TRUTH_EVIDENCE": _verify_evidence(verify_results),
        "KG_TRUTH_SOURCE": "kgctl land",
        "KG_TRUTH_SUMMARY": f"{branch} 的验证门禁结果",
    })
    # build-only 结果必须保留为 todo，不能因为 land 内部先标 verified 而
    # 在真实落盘已经成功后，被更严格的 truthctl 拒绝并留下半提交状态。
    if _build_only_evidence(verify_results):
        acc_env["KG_TRUTH_STATUS"] = "todo"
    accepted = proc_run(
        [sys.executable, str(_truthctl_path()), "add", "acceptance",
         f"{branch} 落盘验收"],
        cwd=str(wt), env=acc_env, capture_output=True, text=True)
    if accepted.returncode != 0:
        raise RuntimeError(f"写验收台账失败: {(accepted.stdout + accepted.stderr).strip()[:500]}")

    # 直接 land codex/resolve-* 时，resolve 任务台账也要跟着收口。否则进展/验收
    # 证明已落盘，resolve --list 却仍把同一条报成 needs_agent，下一拍又被重拆。
    resolve_marked = _mark_resolve_landed_for_land(wt, branch, commit)
    staged_paths = ["ops/truth/progress.jsonl", "ops/truth/acceptance.jsonl"]
    if resolve_marked:
        staged_paths.append("ops/tasks/resolve.json")
    staged = proc_run(
        ["git", "-C", str(wt), "add", *staged_paths],
        capture_output=True, text=True)
    if staged.returncode != 0:
        raise RuntimeError(f"暂存真相信台账失败: {staged.stderr.strip()[:500]}")
    committed = proc_run(
        ["git", "-C", str(wt), "commit", "-m", f"chore(truth): record landing {branch}"],
        capture_output=True, text=True)
    if committed.returncode != 0:
        raise RuntimeError(f"提交真相台账失败: {committed.stderr.strip()[:500]}")
    print(f"  进展台账 {added.stdout.strip()}")
    print(f"  验收台账 {accepted.stdout.strip()}")
    print(f"  本次落盘：{human}")


def _roadmap_touch(manifest: dict, changed: list) -> str:
    """阶段位置：这次落盘的改动碰到产品路线的哪一步。

    判据只取**可核对且足够特异**的东西，避免把 stage 5「入口适配器：Codex 与 Obsidian」
    这种通用词命中（分支名里到处都是 codex/）。顺序：

      1. `ops/truth/mainline.json` 的 roadmap 每步若能给出 `match` 关键词表，就用它；
      2. 否则用**泳道的业务名**（去掉 `codex/` 前缀后的 slug）与每步的 step/expected/
         deliverables 做词交集，且要求命中词长度 >= 5、不是通用词。
      3. 都不命中就返回空串——宁可不说，也不编一句「已推进阶段 1」。
    """
    try:
        ml = json.loads((REPO / "ops" / "truth" / "mainline.json").read_text())
    except Exception:
        return ""

    # 通用词黑名单：这些词在任何一步都会出现，不能作为命中依据。
    GENERIC = {"codex", "stage", "web", "test", "index", "main", "frontend", "backend",
               "src", "docs", "json", "ts", "css", "app", "code", "the", "and"}
    lane = (manifest.get("lane") or "")
    slug = re.sub(r"^codex/", "", lane).lower()
    tokens = {t for t in re.split(r"[^a-z0-9]+", slug + " " + " ".join(changed).lower())
              if len(t) >= 5 and t not in GENERIC}
    if not tokens:
        return ""
    for step in (ml.get("roadmap") or []):
        if not isinstance(step, dict):
            continue
        # ① 显式关键词表（若人在 mainline.json 里给了 match）
        explicit = [str(x).lower() for x in (step.get("match") or [])]
        if explicit and any(e in slug for e in explicit):
            return f"对应产品路线「{step.get('step')}」（当前标 {step.get('status', '?')}）"
        # ② 词交集
        text = " ".join([str(step.get("step", "")), str(step.get("expected", "")),
                         " ".join(step.get("deliverables") or [])]).lower()
        for t in tokens:
            if t in text:
                return (f"对应产品路线「{step.get('step')}」"
                        f"（当前标 {step.get('status', '?')}）")
    return ""


def _mirror_truth_into_trunk(wt: Path) -> None:
    """把状态根的账本镜像进落盘用的主干工作树。

    自包含安装下，账本在项目目录的 `ops/truth` 里，而主干工作树是从 `main` 检出的；
    若 `ops/truth` 没进过版本库，trunk 里连目录都不存在，写进展台账会直接崩。这里只做
    加法镜像：真账本 JSONL 按行并集，不允许状态根的旧副本整文件覆盖 trunk 上已经
    落盘的记录（2026-11-18 实测：状态根的 P-0080 覆盖掉 main 的 P-0079，A-0006
    验收记录也被覆盖）；其它真相文件仍按文件级拷贝，后续 `sync_trunk_truth` 才能把它
    作为真相层提交，与代码一起推回 `main`。
    """
    def mirror_file(src: Path, target: Path) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        rel = target.relative_to(wt).as_posix()
        if (rel.startswith(("ops/truth/", "ops/tasks/"))
                and rel.endswith(".jsonl") and target.exists()):
            try:
                current = target.read_text(encoding="utf-8")
                incoming = src.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                shutil.copy2(src, target)
                return
            target.write_text(_union_jsonl_text(current, incoming), encoding="utf-8")
            return
        shutil.copy2(src, target)

    for rel in TRUTH_PATHS:
        src, dst = REPO / rel, wt / rel
        if not src.exists():
            continue
        if src.resolve() == dst.resolve():
            # 状态根本身就是落盘主干时（配置错误），源与目标同一个文件；
            # 直接跳过，绝不 shutil.copy2 到自己。
            continue
        if src.is_dir():
            for item in src.rglob("*"):
                if not item.is_file():
                    continue
                target = dst / item.relative_to(src)
                mirror_file(item, target)
        elif src.is_file():
            mirror_file(src, dst)


@contextmanager
def _experience_modules_for_tree(wt: Path):
    """Load the experience gate from the tree under validation.

    The runner that happens to execute ``kgctl`` can be an older installed
    version than the branch being landed.  In 2026-11-24 that difference made
    ``land`` fail with ``refresh:no visible focus ring`` while the target
    tree's own runner passed five consecutive real-browser checks.  A gate
    must describe the target tree, so load both modules from ``wt/ops`` and
    keep the caller's imports untouched afterwards.
    """
    ops_dir = Path(wt) / "ops"
    contract_file = ops_dir / "experience_contract.py"
    evidence_file = ops_dir / "experience_evidence.py"
    if not contract_file.is_file():
        # 老项目可能还没有把体验门禁模块提交进目标树。保持旧兼容路径，
        # 但绝不把「目标树宣称有契约」当成新 runner 的绿灯。
        import experience_contract as fallback
        yield fallback
        return

    names = ("experience_contract", "experience_evidence")
    private_names = ("_kgctl_target_experience_contract",
                     "_kgctl_target_experience_evidence")
    previous = {name: sys.modules.get(name) for name in names + private_names}
    path_added = str(ops_dir) not in sys.path
    if path_added:
        sys.path.insert(0, str(ops_dir))
    try:
        evidence_spec = importlib.util.spec_from_file_location(
            private_names[1], evidence_file) if evidence_file.is_file() else None
        evidence_module = None
        if evidence_spec and evidence_spec.loader:
            evidence_module = importlib.util.module_from_spec(evidence_spec)
            sys.modules[private_names[1]] = evidence_module
            evidence_spec.loader.exec_module(evidence_module)

        contract_spec = importlib.util.spec_from_file_location(
            private_names[0], contract_file)
        contract_module = importlib.util.module_from_spec(contract_spec)
        sys.modules[private_names[0]] = contract_module
        contract_spec.loader.exec_module(contract_module)

        if evidence_module is not None:
            sys.modules["experience_evidence"] = evidence_module
        sys.modules["experience_contract"] = contract_module
        yield contract_module
    finally:
        for name, module in previous.items():
            if module is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = module
        if path_added and str(ops_dir) in sys.path:
            sys.path.remove(str(ops_dir))


def _run_verify_gates(wt: Path, pre: str = "") -> tuple:
    """落盘前的验证门禁：逐条真实执行，返回 (ok, results, output)。

    门禁清单来自 ops/central.config.json 的 verify（没配就退化成 build 那一条）。
    verify_by_change 可按本次 merge 的实际 diff 追加相关门禁；没命中规则时仍保留
    build 作为真实验证底线。工作目录不存在时按失败处理，不抛未捕获异常。

    配置必须从**正在被验证的 trunk** 读，而不是从 RESOLVE 出来的状态根读：
    状态根（共享检出）经常被另一个 worktree 占着、甚至停在完全不同历史的分支上，
    里面可能根本没有 `ops/central.config.json`。旧实现用启动时加载的 CFG，于是
    退化成内置默认 `npm run build` + `cwd=frontend`，而本仓没有 frontend ——
    每次 land 都报 `cwd 不存在` 并丢弃合并（2026-11-17 本轮实测，真正原因就是
    配置来源错了，不是门禁本身失败）。门禁要描述的是「这棵树怎么验」，所以它
    必须来自这棵树。
    """
    changed = []
    try:
        base = pre or "HEAD"
        p = proc_run(["git", "-C", str(wt), "diff", "--name-only", base, "HEAD"],
                           capture_output=True, text=True, errors="replace")
        if p.returncode == 0:
            changed = [line for line in (p.stdout or "").splitlines() if line.strip()]
    except Exception:
        changed = []
    # trunk 自带配置就用 trunk 的；缺失才退回启动时那份 CFG，保证老行为不退化。
    gate_cfg = CFG
    if (wt / "ops" / "central.config.json").exists():
        try:
            gate_cfg = central_config.load(wt)
        except Exception as exc:
            print(f"  ! trunk 的 central.config.json 读不了（{exc}），退回状态根配置")
            gate_cfg = CFG
    selector = getattr(central_config, "verify_gates_for_changes", None)
    # Runtime copies can briefly lag the staged source copy. Falling back to the
    # stable gate list keeps landing possible while the change selector is absent.
    gates = (selector(gate_cfg, changed) if callable(selector)
             else central_config.verify_gates(gate_cfg))
    # 约束管家接线：`enforceable=gate` 且写了 cmd 的约束，按本次改动路径转成
    # 真的门禁。旧实现只读 central.config.json，标了 gate 的约束从没被执行过——
    # 面板却渲染成「有门禁」，是实打实的假绿灯（2026-11-17 实测）。
    # 读的是**正在被验证的 trunk** 的约束台账，不是状态根那份。
    constraint_gaps = []
    try:
        cpath = wt / "ops" / "truth" / "constraints.jsonl"
        if cpath.exists():
            gates = list(gates) + constraints_mod.gate_commands(cpath, changed)
            constraint_gaps = constraints_mod.gate_gaps(cpath, changed)
    except Exception as exc:
        print(f"  ! 约束门禁读取失败（{exc}），本轮按未接处理", file=sys.stderr)
    if constraint_gaps:
        # 不因为「声称有门禁但其实没有」就拦下落盘，但也绝不假装它验证过：
        # 名字进结果列表、状态如实标 skipped，面板与验收台账都看得到。
        print("  ! 有 %d 条约束标了 gate 却没写命令，本轮未执行：%s"
              % (len(constraint_gaps),
                 "、".join(str(r.get("id") or "?") for r in constraint_gaps)))
    # Experience is a first-class land gate once the target project declares a
    # contract. Older projects without the file remain compatible, but a
    # malformed declared contract must fail closed before any merge proceeds.
    experience_result = {"name": "experience-contract", "cmd": "committed contract validation",
                         "cwd": ".", "ok": True, "output": "未声明体验契约"}
    try:
        contract_path = wt / "docs" / "experience" / "experience-contract.json"
        with _experience_modules_for_tree(wt) as experience_contract:
            need_live = experience_contract.changes_require_live_experience(changed)
            checked = experience_contract.land_gate(
                contract_path, verify_evidence=need_live, root=wt)
            experience_result.update({
                "ok": bool(checked.get("ok")),
                "output": "%s：%s" % (checked.get("status"), checked.get("reason")),
            })
            if checked.get("machine_checks"):
                experience_result["machine_checks"] = checked["machine_checks"]
            if checked.get("human_checks"):
                experience_result["human_checks"] = checked["human_checks"]
    except Exception as exc:
        experience_result.update({"ok": False, "output": "体验契约门禁异常：%s" % exc})
    if not experience_result["ok"]:
        return False, [experience_result], "[experience-contract] %s" % experience_result["output"]
    if not gates:
        return True, [experience_result], "[experience-contract] %s" % experience_result["output"]
    with _verification_gate_lock():
        results, chunks, all_ok = [experience_result], ["[experience-contract] %s" % experience_result["output"]], True
        for g in gates:
            rel = g.get("cwd") or "."
            cwd = wt / rel
            if not cwd.exists():
                results.append({"name": g.get("name"), "cmd": g.get("cmd"), "cwd": rel,
                                "ok": False, "output": f"工作目录不存在：{cwd}"})
                chunks.append(f"[{g.get('name')}] cwd 不存在：{cwd}")
                all_ok = False
                continue
            p = proc_run(g["cmd"], shell=True, cwd=cwd, capture_output=True, text=True)
            out = (p.stdout or "") + (p.stderr or "")
            results.append({"name": g.get("name"), "cmd": g.get("cmd"), "cwd": rel,
                            "ok": p.returncode == 0, "output": out[-4000:]})
            chunks.append(f"[{g.get('name')}] $ {g.get('cmd')} (cwd={rel}) "
                          f"-> exit {p.returncode}\n{out[-1500:]}")
            if p.returncode != 0:
                all_ok = False
        return all_ok, results, "\n".join(chunks)


def _pm_gate_for_branch(wt: Path, branch: str) -> tuple:
    """合流前检查 PM 产品决策门；旧工作项没有研究挂钩时保持兼容放行。"""
    try:
        import pm_decision
        result = pm_decision.execution_gate_for_branch(wt, branch=branch)
    except Exception as exc:
        return False, {"status": "unknown", "reason": "PM 决策门读取失败：%s" % exc}
    if result.get("status") == "pass":
        return True, result
    return False, result


@contextmanager
def _verification_gate_lock():
    """跨进程串行执行重验证，不让一个坏进程留下永久锁。

    使用 flock 而不是 O_EXCL：进程崩溃、收到 SIGKILL 或调用器超时后，内核会
    自动释放文件锁；不需要猜测多久算“僵死”，也不会因为残留文件堵住后续任务。
    锁失败时 fail-open 并打印告警，保证正常 land 不会因审计设施故障停摆。
    """
    try:
        import fcntl
    except ImportError:
        print("  [verify-lock] 当前平台无 fcntl，重验证锁 fail-open", file=sys.stderr)
        yield
        return
    try:
        VERIFY_LOCK.parent.mkdir(parents=True, exist_ok=True)
        handle = open(VERIFY_LOCK, "a+", encoding="utf-8")
    except OSError as exc:
        print(f"  [verify-lock] 无法打开 {VERIFY_LOCK}，重验证锁 fail-open：{exc}",
              file=sys.stderr)
        yield
        return
    try:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print("  [verify-lock] 另一路自动挡正在跑重验证；等待它结束后继续",
                  flush=True)
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        handle.seek(0)
        handle.truncate()
        handle.write(f"{os.getpid()} verification\n")
        handle.flush()
        yield
    finally:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        handle.close()


def _push_main_with_one_retry(wt: Path) -> str:
    """推送 trunk HEAD 到 main；若远端前进则同步并重跑验证后重试，最多 5 次。

    并发 daemon 会在 land 的 fetch 与 push 之间把 main 推前，第一次 push 收到
    ``(fetch first)`` 并不代表失败：同步 origin/main 后重试通常就成功。早前只
    重试一次，实测同一个分支会先 landed rc=0、几拍后又因第二次被并发 push 顶掉
    而抛 RuntimeError（daemon.log 21:48 source-coverage-map），把已落盘记成
    last_failures。真正的空合并没有新内容要带，若同步后远端已包含 HEAD，等同
    已落盘，不再重跑验证。
    """
    last = ""
    for attempt in range(5):
        pushed = proc_run(["git", "-C", str(wt), "push", "origin", "HEAD:main"],
                                capture_output=True, text=True)
        if pushed.returncode == 0:
            return (pushed.stdout + pushed.stderr).strip()
        last = (pushed.stdout + pushed.stderr).strip()
        if attempt >= 4:
            break
        print(f"× push 被拒（第 {attempt + 1} 次），远端可能前进；同步 origin/main 后重试")
        fetched = proc_run(["git", "-C", str(wt), "fetch", "origin", MAIN],
                                 capture_output=True, text=True)
        if fetched.returncode != 0:
            raise RuntimeError(f"push 后 fetch origin/{MAIN} 失败: {fetched.stderr.strip()[:500]}")
        remote = git("rev-parse", f"origin/{MAIN}")
        # 被验证/落盘的提交在 trunk worktree 的 HEAD，而不一定在 REPO 的共享
        # 检出 HEAD。用 REPO 的 HEAD 比较会把「远端已包含本次提交」误判成还没落盘，
        # 白白再合并一次；干净落盘工作树场景下尤其明显。
        head = git("-C", str(wt), "rev-parse", "HEAD")
        if remote == head:
            print("  远端 origin/main 已包含 trunk HEAD；空合并等同已落盘")
            return ("origin/main 已包含 HEAD（空合并，无需重复推送）")
        synced = proc_run(
            ["git", "-C", str(wt), "merge", "--no-ff", f"origin/{MAIN}",
             "-m", "train: sync origin/main before landing"],
            capture_output=True, text=True)
        if synced.returncode != 0:
            # 并发 tick / supersede 推进 origin/main 时，双方常常只改了真相层的
            # JSON / 生成 Markdown。land 主合并路径早已按台账规则自动解这类冲突；
            # push 重试此前却直接 abort，把已经过完门禁的落盘卡在最后一步。
            if not _resolve_truth_merge(wt):
                raise RuntimeError(
                    f"远端 main 前进且自动同步出现冲突，未推送：{(synced.stdout + synced.stderr).strip()[:500]}")
            print("  并发同步冲突全部属于真相层，已按台账规则合并")
        ok, _results, out = _run_verify_gates(wt, "")
        if not ok:
            raise RuntimeError(f"同步远端 main 后验证门禁失败，未推送：{out[-800:]}")
    raise RuntimeError(f"push origin HEAD:main 失败：{last[:800]}")


def _local_remote_main_worktree_owner(repo: Path) -> str:
    """只读识别「本地路径远端把 main 挂在 worktree 上」的发布阻塞。

    仅在 origin 指向本机路径、远端未显式允许更新当前分支、且 `main` 真被某个
    worktree 检出时返回该 worktree 路径。判断取不到时返回空，交给原有 push 流程；
    这里不切分支、不改配置、不动任何工作副本。
    """
    got = proc_run(["git", "-C", str(repo), "config", "--get",
                    "remote.origin.url"], capture_output=True, text=True)
    if got.returncode != 0:
        return ""
    url = got.stdout.strip()
    if not url or url.startswith(("http://", "https://", "ssh://", "git@")):
        return ""
    if url.startswith("file://"):
        url = unquote(urlparse(url).path)
    elif "://" in url:
        return ""
    remote = Path(url).expanduser()
    if not remote.is_absolute():
        remote = (Path(repo).expanduser().resolve() / remote).resolve()
    else:
        remote = remote.resolve()
    if not remote.exists():
        return ""

    deny = proc_run(["git", "-C", str(remote), "config", "--get",
                     "receive.denyCurrentBranch"],
                    capture_output=True, text=True).stdout.strip().lower()
    if deny in {"ignore", "updateinstead", "warn"}:
        return ""

    listed = proc_run(["git", "-C", str(remote), "worktree", "list", "--porcelain"],
                      capture_output=True, text=True)
    if listed.returncode != 0:
        return ""
    owner = ""
    for line in listed.stdout.splitlines():
        if line.startswith("worktree "):
            owner = line[len("worktree "):]
        elif line == f"branch refs/heads/{MAIN}" and owner:
            return owner
    return ""


def _align_main_ref_to_origin(new: str = "") -> str:
    """把本地 main 引用对齐到 origin/main（push 成功后调用）。

    并发下绝不能用 CAS 从抓取时的旧 `pre` 推进 main：daemon 的 tick / supersede /
    land 都会推 main，任何一次 CAS 都可能撞上「cannot lock ref 'refs/heads/main':
    is at X but expected Y」，把一次已经 push 成功的落盘误判成失败（实测在 kg-trunk
    反复出现）。push 成功后 origin/main 才是真相，本地引用只需对齐它。
    """
    proc_run(["git", "-C", str(REPO), "fetch", "origin", MAIN],
                   capture_output=True, text=True)
    remote = git("rev-parse", f"origin/{MAIN}") or new
    local = git("rev-parse", MAIN)
    if local == remote or not remote:
        return local
    anc = proc_run(["git", "-C", str(REPO), "merge-base", "--is-ancestor",
                          local, remote], capture_output=True, text=True)
    if anc.returncode == 0:
        proc_run(["git", "-C", str(REPO), "update-ref",
                        f"refs/heads/{MAIN}", remote], check=False)
        return remote
    # 本地领先或分叉：保留本地引用，绝不因为一次引用竞争回退或丢提交。
    return local


def _origin_contains(commit: str) -> bool:
    """确认发布提交已经进入 origin/main，而不是只存在于本地发布工作树。"""
    contained = proc_run(
        ["git", "-C", str(REPO), "merge-base", "--is-ancestor", commit,
         f"origin/{MAIN}"],
        capture_output=True, text=True)
    return contained.returncode == 0


# 真相层与生成视图：它们本来就该落在主干工作树上，所以不算「污染」。land /
# supersede 先提交它们再落盘，而不是因为「主干有未提交改动」直接拒绝执行——
# 后者曾经让每一次 `kgctl tick` 都顺手把 land 锁死。
# 心跳窗口每拍都要写 docs/COCKPIT_BRIEF.md 与 docs/AGENT_SYNC.md。这两份文件不在
# TRUTH_PATHS 里时，tick 的 sync_trunk_truth 不会提交它们——心跳每写一次，共享检出就
# 多一份无人认领的在途改动（正是 PARALLEL_WORKFLOW「禁止制造在途改动」要禁止的形态）。
TRUTH_PATHS = ("ops/truth", "ops/tasks", "ops/context", "docs/PROJECT_STATUS.md",
               "docs/CONTROL_BOARD.md", "docs/CONTROL_PLANE.html",
               "docs/PRODUCT_MAINLINE.md", "docs/PROJECT_CONSTITUTION.md",
               "docs/COCKPIT_BRIEF.md",
               "docs/AGENT_SYNC.md", "docs/OCT29_PROGRESS_RADAR.generated.md")
TRUTH_COMMIT_RE = re.compile(r"^(chore\(truth\)|train: (sync|merge))")

# 追加型台账：每拍追加 `## ` 条目，绝不能因为工作副本落后于 HEAD 而删掉已落盘章节。
APPEND_ONLY_MARKDOWN = ("docs/COCKPIT_BRIEF.md", "docs/AGENT_SYNC.md")

# 从台账/真相综合出来的 Markdown 视图。它们有稳定的「生成时间」行，恢复主干工作树
# 时不能用旧快照覆盖 main 已经综合好的新视图；否则 PRODUCT_MAINLINE 会退回几个月前。
GENERATED_MARKDOWN_VIEWS = ("docs/PRODUCT_MAINLINE.md", "docs/PROJECT_STATUS.md",
                            "docs/PROJECT_CONSTITUTION.md",
                            "docs/CONTROL_BOARD.md", "docs/OCT29_PROGRESS_RADAR.generated.md")

# 产品真相证据：这些文件由真实质量/运维命令生成，不能由旧真相同步或冲突合并覆盖。
TRUTH_KEEP_IF_BASELINE_MISSING = ("ops/truth/benchmark-contract-report.json",
                                  "ops/truth/stability-alerts.jsonl",
                                  "ops/truth/backup-restore-receipt.json")

# 36 题真实评分基线（2026-10-20 已恢复并验证）:
#   itemCount=36, averageScore=78.1, verifiedCount=27,
#   fabricatedCount=2, fabricatedSources=4, missingProvenanceCount=7,
#   claimUpgradeViolations=0, terminalSubstanceFailedItems=v1-action-04/v1-action-06
TRUTH_BENCHMARK_REAL_HASH = "a9e242bff237e3836484776640ce751e9470948e976bc1f4c795401d6767050f"


def trunk_status(wt: Path):
    # 只看已跟踪改动：未跟踪文件（如 ops/__pycache__/）不影响合并，若真要覆盖它们
    # `git merge` 自己会失败并被 land 安全丢弃，不该在这里当成「污染」挡住落盘。
    out = proc_run(["git", "-C", str(wt), "status", "--porcelain",
                          "--untracked-files=no"],
                         capture_output=True, text=True).stdout
    return [line for line in out.splitlines() if line.strip()]


def truth_pending_status(wt: Path):
    """真相层里「有东西要提交吗」——必须**包含未跟踪文件**。

    与 `trunk_status`（只用于「有没有非真相层污染」，故意只看已跟踪）不同，这里
    少看未跟踪文件会漏掉一整类真实改动：`ops/truth/constraints.jsonl` 在新建项目里
    是全新未跟踪文件，如果它是这一拍唯一的真相改动，`pending` 就会是空的，
    `sync_trunk_truth` 直接返回 False —— 表现为「没有改动」，而不是「还没提交」。
    """
    out = proc_run(["git", "-C", str(wt), "status", "--porcelain",
                          "--untracked-files=all"],
                         capture_output=True, text=True).stdout
    return [line for line in out.splitlines()
            if line.strip() and is_truth_path(line)]


def _porcelain_body(line: str) -> str:
    """从一行 `git status --porcelain` 里取出相对路径（重命名取新名）。"""
    body = line[3:].strip() if len(line) > 3 else line.strip()
    if " -> " in body:
        body = body.split(" -> ", 1)[1]
    return body.strip('"')


def _truth_rel(path: str) -> bool:
    path = path.strip().strip('"')
    return any(path == t or path.startswith(t.rstrip("/") + "/") for t in TRUTH_PATHS)


def is_truth_path(line: str) -> bool:
    """judge whether a `git status --porcelain` line belongs to the truth layer."""
    return _truth_rel(_porcelain_body(line))


# SQLite 运行时伴随文件（WAL/SHM/journal）。它们由数据库进程在跑的时候边写边删，
# 谁都没有「改」过它们；历史上被误提交进版本库后，一次 checkpoint 就会在工作区留下
# 一条 ` D`，从此永远挡住真相同步（2026-11-16 实测：两条 wal 把 tick 的 [7/8] 卡死）。
# 这类条目既不是真相层、也不是人造改动，判据里单独豁免，且**绝不**提交它们。
RUNTIME_SIDECAR_RE = re.compile(r"(^|/)[^/]*\.db-(wal|shm|journal)$")


def is_runtime_sidecar(line: str) -> bool:
    return bool(RUNTIME_SIDECAR_RE.search(_porcelain_body(line)))


# 备份/临时产物：`.bak-*`、`*.orig`、`*.rej`、编辑器 `*~`。它们不是账本，是某次
# 操作留下的副本；把副本提交进 main 只会让版本库多一份永远不更新的死重。
TRUTH_NOISE_RE = re.compile(r"(\.bak(-|$)|\.orig$|\.rej$|~$|\.tmp$)")


def is_truth_noise(rel: str) -> bool:
    return bool(TRUTH_NOISE_RE.search(rel.strip().strip('"')))


def _ignored_untracked(wt: Path, rel: str) -> bool:
    """`rel` 是否被 .gitignore 排除、且从未进过版本库。

    `kgctl dash` / `tick` 生成的视图（`docs/PROJECT_STATUS.md`、
    `docs/CONTROL_BOARD.md`、`docs/CONTROL_PLANE.html`、`ops/context/`）在
    .gitignore 里被显式排除，也从未被跟踪。对它们 `git add` 会以
    `The following paths are ignored by one of your .gitignore files` 失败。

    旧实现把这个失败当成真相同步失败：已经 add 成功的台账文件留在索引里不回滚，
    函数返回 False，调用方却继续 merge —— 于是 merge 立刻被这批半暂存的本地改动
    挡住（`Your local changes ... would be overwritten by merge`），main 永久推不动。
    2026-11-17 本轮 land 实测踩到，源分支提交始终进不了 main。

    这些视图由真实命令随时重建，不该也不进版本库；跳过它们是正确的，不是放宽。
    """
    ignored = proc_run(["git", "-C", str(wt), "check-ignore", "-q", "--", rel],
                       capture_output=True, text=True)
    if ignored.returncode != 0:
        return False
    tracked = proc_run(["git", "-C", str(wt), "ls-files", "--error-unmatch", "--", rel],
                       capture_output=True, text=True)
    return tracked.returncode != 0


def _is_regenerable_rel(path: str) -> bool:
    """路径是否落在「内容由 git 完整保存、可 `git checkout --` 原样还原」的再生目录里。"""
    rel = path.strip().strip('"')
    try:
        import workspace_guard as _wg
        dirs = _wg.REGENERABLE_TRACKED_DIRS
    except Exception:
        dirs = ("backend/evidence", "evidence")
    return any(rel == d or rel.startswith(d + "/") for d in dirs)


def _regenerable_head_paths(wt: Path) -> set:
    """HEAD 里再生目录下的全部路径（一次 `ls-tree`，不逐文件问 git）。

    用作「这条删除是否真的零损失」的判据：只有 HEAD 里确实存着这个 blob，
    删掉工作副本才等价于「只是没把副本物化出来」，随时能原样还原。
    """
    try:
        import workspace_guard as _wg
        dirs = _wg.REGENERABLE_TRACKED_DIRS
    except Exception:
        dirs = ("backend/evidence", "evidence")
    out = git("-C", str(wt), "ls-tree", "-r", "--name-only", "HEAD", "--", *dirs)
    return {line.strip() for line in out.splitlines() if line.strip()}


def _is_zero_loss_noise(line: str, head_regenerable: set) -> bool:
    """这条脏记录是否属于「机器噪声」——既不是人造改动，放掉也不丢任何信息。

    两类：
      * 运行时伴随文件（`data/*.db-wal` 等）：数据库自己在写，谁也没「改」过；
      * 再生目录里**且 HEAD 里确有该 blob** 的删除：回收器为省磁盘把与 HEAD 逐字节
        相同的副本剥掉了（`workspace_guard.strip_regenerable_tracked`），留下的
        ` D` 随时 `git checkout --` 即原样还原。

    严格性说明：只豁免「删除」，不豁免修改；且必须 `head_regenerable` 里能查到该路径。
    工作副本里被人改过的再生文件（status 是 ` M`）一律不豁免，照旧 fail-closed。
    """
    if is_runtime_sidecar(line):
        return True
    code = line[:2]
    if "D" not in code:
        return False
    body = _porcelain_body(line)
    return bool(head_regenerable) and _is_regenerable_rel(body) and body in head_regenerable


def _stale_head_matches_origin(wt: Path, line: str) -> bool:
    """这条非真相脏记录是否只是旧 HEAD 造成的假脏。

    共享检出可能还停在一条已合入的 codex 分支，而工作副本已经被落盘流程拉伸到
    `origin/main`。此时 `git status` 会把「与 origin/main 逐字节相同的文件」报成
    修改；它不是在途代码，但也不能被吞进 `chore(truth)`。

    严格判据（三条同时成立才豁免）：
      1. 工作副本内容与 `origin/main` 一致；
      2. 索引要么是 `origin/main` 版本，要么仍是 HEAD 版本（没有第三种暂存内容）；
      3. 调用方已排除真相层与运行时伴随文件。
    """
    if line.startswith("??"):
        return False
    rel = _porcelain_body(line)
    if not rel or is_truth_path(line) or is_runtime_sidecar(line):
        return False
    origin_ref = f"origin/{MAIN}"
    if proc_run(["git", "-C", str(wt), "rev-parse", "--verify", "-q",
                 origin_ref], capture_output=True).returncode != 0:
        return False
    work_path = wt / rel
    if not work_path.is_file():
        return False
    # `git diff --quiet` 把「文件已删除」也当成与 origin 相同；这里必须直接比 blob，
    # 否则真实的删除会被误判成假脏，等下一拍被吞进 chore(truth)。
    work_blob = proc_run(["git", "-C", str(wt), "hash-object", "--", str(work_path)],
                         capture_output=True, text=True)
    origin_blob = proc_run(["git", "-C", str(wt), "rev-parse", f"{origin_ref}:{rel}"],
                           capture_output=True, text=True)
    if (work_blob.returncode != 0 or origin_blob.returncode != 0
            or work_blob.stdout.strip() != origin_blob.stdout.strip()):
        return False
    # 索引允许两种安全形状：已经等于 origin，或还停在旧 HEAD。第三种暂存内容一律拒绝。
    stage = proc_run(["git", "-C", str(wt), "rev-parse", f":{rel}"],
                     capture_output=True, text=True)
    if stage.returncode != 0:
        return False
    head_blob = proc_run(["git", "-C", str(wt), "rev-parse", f"HEAD:{rel}"],
                         capture_output=True, text=True)
    stage_oid = stage.stdout.strip()
    return (stage_oid == origin_blob.stdout.strip()
            or (head_blob.returncode == 0
                and stage_oid == head_blob.stdout.strip()))


def trunk_truth_commits(wt: Path, base: str = None):
    base = base or MAIN
    out = git("-C", str(wt), "log", "--format=%s", f"{base}..HEAD")
    return [line for line in out.split("\n") if line.strip()]


def trunk_head_is_truth_only(wt: Path, base: str = None) -> bool:
    """HEAD 相对 base 是否只动了真相层文件。

    判据必须是「改了什么文件」，不能只看提交信息：`train: merge <分支>` 这类合并提交
    的消息会命中 TRUTH_COMMIT_RE，但它可能把整整一个代码分支并进真相层——一旦混入代码
    提交，真相层就永远推不上去（实测：分支里几十条 fix() 提交混进来后 push 被永久拦死）。
    改成三向 diff 之后，只有「HEAD 侧相对 base 的净改动全是真相层文件」才放行：合并提交
    携带的代码会被正确拦下，纯真相层的 train 合并依旧放行。
    """
    base = base or MAIN
    out = git("-C", str(wt), "diff", "--name-only", f"{base}...HEAD")
    files = [f.strip().strip('"') for f in out.split("\n") if f.strip()]
    if not files:
        return False
    return all(_truth_rel(f) for f in files)


def _union_markdown_sections(base: str, local: str, remote: str) -> str:
    """按二级标题对追加型台账做并集，绝不因为一份陈旧快照而删掉已落盘章节。

    Cockpit 台账每条 `## ` 标题就是一条记录。标题不同的全部保留；同一标题出现多次
    时取更长的那份（保住完整记录，而不是只剩标题的半条）；长度相同时 base 优先，再按
    字典序取一个，保证两个合并方向得到同一个结果。
    """
    def parse(text: str):
        preamble, sections = [], []
        for line in text.splitlines():
            if line.startswith("## "):
                sections.append([line, []])
            elif sections:
                sections[-1][1].append(line)
            else:
                preamble.append(line)
        return preamble, sections

    base_preamble, base_sections = parse(base)
    local_preamble, local_sections = parse(local)
    remote_preamble, remote_sections = parse(remote)
    preamble = next((p for p in (local_preamble, remote_preamble, base_preamble) if p), [])

    def render(section) -> str:
        heading, lines = section
        return "\n".join([heading, *lines]).rstrip()

    base_by_heading = {heading: body for heading, body in base_sections}
    ordered, by_heading = [], {}
    for heading, body in [*base_sections, *local_sections, *remote_sections]:
        text = render((heading, body))
        if heading not in by_heading:
            ordered.append(heading)
            by_heading[heading] = text
            continue
        current = by_heading[heading]
        base_text = render((heading, base_by_heading.get(heading, [])))
        candidates = (base_text, current, text)
        best = max(len(c) for c in candidates)
        longest = [c for c in candidates if len(c) == best]
        by_heading[heading] = longest[0] if base_text in longest else min(longest)

    body = "\n\n".join(by_heading[heading] for heading in ordered)
    prefix = "\n".join(preamble).rstrip()
    if prefix and body:
        return prefix + "\n\n" + body + "\n"
    return (prefix or body) + ("\n" if prefix or body else "")


def _reconcile_append_only_with_head(wt: Path, rel: str) -> bool:
    """暂存前先把追加型台账的陈旧工作副本与 HEAD 版做「只增不减」并集。

    根因（2026-10-27 第四次复现）：这两份文件常年落后于已提交 main，直接 `git add`
    工作副本会把别的窗口已经落盘的整段章节删掉（实测一次删 232 行 + 75 行）。
    """
    head = proc_run(["git", "-C", str(wt), "show", f"HEAD:{rel}"],
                          capture_output=True, text=True, errors="replace")
    if head.returncode != 0:
        return True  # HEAD 里还没有这个文件：没有已提交内容可丢
    target = wt / rel
    if not target.exists():
        return True
    try:
        work_text = target.read_text(encoding="utf-8")
    except OSError:
        return True
    merged = _union_markdown_sections(head.stdout, work_text, head.stdout)
    if merged != work_text:
        target.write_text(merged, encoding="utf-8")
        print(f"  追加型台账 {rel} 已与 HEAD 并集对齐（防陈旧副本删章节）")
    return True


def _hash_blob(ref: str, rel: str) -> str:
    """取 ref 下文件的 Git blob SHA-1；文件不存在时返回空串。"""
    p = proc_run(["git", "-C", str(REPO), "rev-parse", "--verify", "--quiet",
                        f"{ref}:{rel}"], capture_output=True, text=True)
    return p.stdout.strip() if p.returncode == 0 else ""


def _sha256_file(path: Path) -> str:
    """取文件内容 SHA-256，与 TRUTH_BENCHMARK_REAL_HASH 固定常量同口径。"""
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _remote_benchmark_sha() -> str:
    """取 origin/{MAIN} 下 36 题基线的 SHA-256；文件不存在时返回空串。"""
    rel = "ops/truth/benchmark-contract-report.json"
    if not _hash_blob(f"origin/{MAIN}", rel):
        return ""
    blob = proc_run(
        ["git", "-C", str(REPO), "show", f"origin/{MAIN}:{rel}"],
        capture_output=True,
        text=True,
    ).stdout
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _ensure_truth_baselines(wt: Path = None) -> bool:
    """防止真相层把真实评分证据覆盖成旧/伪快照。

    当前唯一带真实运行上下文且保持 RED 的 36 题报告是 ops/truth/
    benchmark-contract-report.json。tick 同步会先恢复保护文件；这里再用固定哈希
    复核它没有被旧状态覆盖。文件缺失时保持旧行为（自包含插件可用于任何项目），
    哈希不符则 fail-closed，不让错误版本继续被后续合并/提交当成事实。
    """
    base = wt or REPO
    rel = "ops/truth/benchmark-contract-report.json"
    target = base / rel
    if not target.exists():
        return True
    local_sha = _sha256_file(target)
    if local_sha == TRUTH_BENCHMARK_REAL_HASH:
        remote_sha = _remote_benchmark_sha()
        if remote_sha and remote_sha != TRUTH_BENCHMARK_REAL_HASH:
            print(
                f"  × 远端保护证据本身已被污染：{rel} "
                f"remote={remote_sha[:10]} != {TRUTH_BENCHMARK_REAL_HASH[:10]}"
            )
            return False
        return True
    remote_sha = _remote_benchmark_sha()
    if remote_sha and remote_sha != TRUTH_BENCHMARK_REAL_HASH:
        print(
            f"  × 稳定性基准被覆盖且远端也不含真实基线：{rel} "
            f"local={local_sha[:10]} remote={remote_sha[:10]}"
        )
        return False
    if remote_sha == TRUTH_BENCHMARK_REAL_HASH:
        print(f"  基准内容被覆盖（{local_sha[:10]} != {TRUTH_BENCHMARK_REAL_HASH[:10]}），从 origin/{MAIN} 恢复真实 36 题报告")
        blob = proc_run(["git", "-C", str(base), "show", f"origin/{MAIN}:{rel}"],
                              capture_output=True, text=True)
        if blob.returncode != 0 or not blob.stdout:
            print(f"  × 恢复失败：origin/{MAIN} 的 {rel} 不可读")
            return False
        target.write_text(blob.stdout, encoding="utf-8")
        return True
    print(
        f"  × 稳定性基准被覆盖且远端也不含真实基线：{rel} "
        f"local={local_sha[:10]} remote={remote_sha[:10] or '(missing)'}"
    )
    return False


def _snapshot_truth_files(wt: Path) -> dict:
    """把主干工作树上真相层文件的内容读进内存（路径 -> bytes）。

    用来在「把 HEAD 切回 main」之前兜底：checkout 会用 main 的版本覆盖工作树里的
    ops/truth、ops/tasks 等文件，若不先抓一份，路由结果、台账追加这些只存在于本地
    的真相改动就永久丢了（实测：一次 `checkout --detach main` 把刚路由好的 inbox 打回
    未路由）。只读，不改任何文件。
    """
    snap = {}
    for rel in TRUTH_PATHS:
        root = wt / rel
        if root.is_dir():
            for item in root.rglob("*"):
                if item.is_file():
                    snap[str(item.relative_to(wt))] = item.read_bytes()
        elif root.is_file():
            snap[rel] = root.read_bytes()
    return snap


def _restore_truth_files(wt: Path, snap: dict) -> None:
    """把 `_snapshot_truth_files` 抓到的真相文件安全写回工作树（只写真相路径）。

    追加型台账（Cockpit / Agent Sync）不能盲写回：快照抓到的常常是**落后于 main 的
    陈旧副本**（实测 2026-11-16：工作副本比 main 少 10318 / 10616 行）。盲写回等于用
    截断版盖掉 main 的完整章节，然后再提交——这正是历史上「一次删 232 行 + 75 行」的
    同一种病。这里改成与切换后（= main）的内容做二级标题并集：main 的章节一个不少，
    快照里独有的条目也保留。

    同一原则扩展到全部真相路径：
      * JSONL 做行级并集，旧快照不许删掉 main 上已经落盘的记录；
      * 结构化 JSON 按 `updated` 选择较新的一侧作为权威，只递归补齐它缺失的键；
      * 生成视图按「生成时间」选择更新的一侧，不让旧视图回退；
      * 其余文件维持原先的快照恢复语义，避免改变未分类真相路径的行为。
    """
    def generated_time(text: str) -> str:
        match = re.search(
            r"(?:生成时间|更新时间)\s+(\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}:\d{2})?)",
            text)
        return match.group(1) if match else ""

    def fill_missing(preferred, supplemental):
        """重叠字段以较新文档为准，只补它缺失的键；字典可递归补缺，列表不拼接。"""
        if isinstance(preferred, dict) and isinstance(supplemental, dict):
            out = dict(preferred)
            for key, value in supplemental.items():
                if key not in out:
                    out[key] = value
                elif isinstance(out[key], dict) and isinstance(value, dict):
                    out[key] = fill_missing(out[key], value)
            return out
        return preferred

    for rel, data in snap.items():
        dst = wt / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        is_text = (
            rel.endswith((".jsonl", ".json"))
            or rel in APPEND_ONLY_MARKDOWN
            or rel in GENERATED_MARKDOWN_VIEWS
        )
        if is_text and dst.exists():
            try:
                snap_text = data.decode("utf-8")
                current = dst.read_text(encoding="utf-8") if dst.exists() else ""
            except (UnicodeDecodeError, OSError):
                dst.write_bytes(data)
                continue
            if rel.endswith(".jsonl"):
                dst.write_text(_union_jsonl_text(current, snap_text), encoding="utf-8")
            elif rel in APPEND_ONLY_MARKDOWN:
                # base = 切换后的内容（main）：同标题冲突时优先保住已落盘的完整章节。
                merged = _union_markdown_sections(current, snap_text, current)
                dst.write_text(merged, encoding="utf-8")
            elif rel in GENERATED_MARKDOWN_VIEWS:
                # 生成视图谁新留谁；同时间戳时 main 已是权威，不让旧工作副本回退。
                if generated_time(snap_text) > generated_time(current):
                    dst.write_text(snap_text, encoding="utf-8")
            elif rel == "ops/tasks/resolve.json":
                # land 切主干前会先恢复快照。resolve.json 的旧快照曾把已经落盘的
                # landed/abandoned 倒退回 needs_agent；按任务终态并集后再写回。
                dst.write_text(_union_resolve_with_head(current, snap_text),
                               encoding="utf-8")
            elif rel.endswith(".json"):
                try:
                    old_json, new_json = json.loads(snap_text), json.loads(current)
                    if isinstance(old_json, dict) and isinstance(new_json, dict):
                        if str(old_json.get("updated", "")) > str(new_json.get("updated", "")):
                            # 快照的时间戳更新：保留它，同时并进 main 新增的键。
                            merged = fill_missing(old_json, new_json)
                        else:
                            # main 更新或同时间：main 胜，仍保留快照独有键。
                            merged = fill_missing(new_json, old_json)
                        dst.write_text(json.dumps(merged, ensure_ascii=False, indent=1) + "\n",
                                       encoding="utf-8")
                    else:
                        dst.write_text(current, encoding="utf-8")
                except (ValueError, TypeError):
                    dst.write_text(current, encoding="utf-8")
            continue
        dst.write_bytes(data)


def _checkout_blockers(stderr: str) -> list:
    """从 `git checkout` 的报错里解析出「挡住切换」的路径。

    git 的两种形态都是「一句 header + 一串 Tab 缩进的路径」：
      error: Your local changes to the following files would be overwritten by checkout:
      error: The following untracked working tree files would be overwritten by checkout:
    只认 header 之后连续的 Tab 行，避免把 "Abort" 之类的尾行当成路径。
    """
    blockers, collecting = [], False
    for raw in (stderr or "").splitlines():
        if "would be overwritten" in raw:
            collecting = True
            continue
        if not collecting:
            continue
        if raw.startswith("\t") or raw.startswith("        "):
            path = raw.strip().strip('"')
            if path:
                blockers.append(path)
            continue
        if raw.strip():
            collecting = False
    return blockers


def _clean_checkout_blockers(wt: Path, blockers: list) -> list:
    """放掉「有备份或可确定性还原」的挡路路径，返回**不能安全放掉**的那些。

    事故（2026-11-16 实测）：trunk 工作树里两份追加型台账相对 HEAD 有改动，
    `git checkout --detach main` 报「local changes would be overwritten」并中止，
    于是 supersede / land 每一拍都失败。那两份改动本身是有价值的真相，不能丢；
    但调用方已经 `_snapshot_truth_files` 抓进内存，切完会原样写回——放掉是安全的。

    只放掉三类，其余原样保留并由调用方 fail-closed（碰了就会丢没提交的代码）：
      * 真相层：已快照到内存，切完写回；
      * 运行时伴随文件：数据库自己生成/删除的，放掉不损失信息；
      * 再生目录（evidence 等）：内容在 git 里按字节保存，`checkout --` 即原样还原。
    """
    unsafe = []
    for rel in blockers:
        if _truth_rel(rel) or is_runtime_sidecar(f" D {rel}") or _is_regenerable_rel(rel):
            proc_run(["git", "-C", str(wt), "checkout", "--", rel],
                           capture_output=True, text=True)
        else:
            unsafe.append(rel)
    return unsafe


def reset_trunk_head(wt: Path) -> None:
    """让主干工作树的 HEAD 对齐 main，但绝不丢真相层。

    失败的 land 会在主干工作树留下一个 merge 提交（main 未动），必须清掉，否则下一次
    land 会把上一次失败的合并一起推上 main。真相层状态（ops/truth、ops/tasks、
    docs/PROJECT_STATUS.md 等）是有价值的本地状态，必须保留。

    两种情形分开处理：
      * HEAD 相对 main 只动了真相层文件 -> 直接把 origin/main 合到真相提交之上，提交
        与文件都保留。
      * HEAD 夹带了非真相内容（例如一次没推成的 `train: merge <分支>`）-> 切回 main，
        但在切换前先把真相文件抓进内存，切完再写回，保证路由结果、台账追加一条不丢。
        被丢弃的代码来自仍存在的源分支，可随时重放；真相层不能丢，因为它没有别处副本。
    """
    if not _ensure_truth_baselines(wt):
        print("  × 稳定性基准保护失败，拒绝重置主干工作树")
        sys.exit(1)
    if trunk_head_is_truth_only(wt):
        merged = proc_run(["git", "-C", str(wt), "merge", "--no-ff", f"origin/{MAIN}",
                                 "-m", "train: sync origin/main over truth state"],
                                capture_output=True, text=True)
        if merged.returncode != 0:
            # 冲突通常全部落在真相层：生成视图（CONTROL_BOARD/CONTROL_PLANE/
            # PROJECT_STATUS）与追加式台账。这些正是 _resolve_truth_merge 会确定性
            # 合并的东西——生成视图以远端为底、JSONL 做行级并集、JSON 递归并集。
            # 不在这里复用，就会把上一次失败 land 留下的真相提交当死结，永久锁死落盘。
            if _resolve_truth_merge(wt):
                print(f"  保留主干工作树上 {len(trunk_truth_commits(wt))} 条真相提交"
                      f"并同步 origin/{MAIN}")
                return
            proc_run(["git", "-C", str(wt), "merge", "--abort"],
                           capture_output=True, text=True)
            print("× 真相层提交与 origin/main 合并冲突，已放弃：", merged.stderr.strip()[:300])
            sys.exit(1)
        print(f"  保留主干工作树上 {len(trunk_truth_commits(wt))} 条真相提交并同步 origin/{MAIN}")
        return
    snap = _snapshot_truth_files(wt)
    ok = None
    for _attempt in range(2):
        ok = proc_run(["git", "-C", str(wt), "checkout", "--detach", MAIN],
                            capture_output=True, text=True)
        if ok.returncode == 0:
            break
        blockers = _checkout_blockers(ok.stderr)
        if not blockers:
            break
        unsafe = _clean_checkout_blockers(wt, blockers)
        if unsafe:
            # 挡路的是代码 / 产品文件：宁可失败，也不静默丢弃别人的在途改动。
            print(f"× 主干工作树切不到 main：{len(unsafe)} 个非真相层改动会被覆盖，"
                  f"拒绝自动丢弃")
            for rel in unsafe[:10]:
                print("    " + rel)
            sys.exit(1)
    if ok is None or ok.returncode != 0:
        print("× 主干工作树切不到 main：", (ok.stderr if ok else "").strip()[:200])
        sys.exit(1)
    _restore_truth_files(wt, snap)
    if snap:
        print(f"  已把 {len(snap)} 个真相层文件从切换前状态写回（路由/台账不丢）")


def sync_trunk_truth(wt: Path, reason: str) -> bool:
    """把主干工作树上真相层 / 生成视图的改动提交掉（只显式列出这些路径）。

    状态根在功能分支时绝不能在这里提交：否则 `chore(truth)` 落到 codex 分支，
    既污染功能分支，又让 `origin/main..HEAD` 出现假 ahead，随后 push 把旧快照
    推上主干（2026-12-03 实测：一次 tick 把已落盘分支重新推进队列，并打算
    删掉 A-0387 的验收行）。tick/intake 应走 `sync_and_push_truth_state()`。

    判据分三类，缺一类就会永久卡死：
      * 真相层 -> 本次要提交；
      * 运行时伴随文件（`data/*.db-wal` 这类）-> 既不是人造改动也不该提交，豁免放行。
        历史上它们被误提交进版本库，之后数据库每 checkpoint 一次就留下一条 ` D`，
        2026-11-16 实测正是这两条 wal 让 tick 的 [7/8] 每拍都被拒、真相层永远推不上 main；
      * 其余（代码 / 产品文件）-> fail-closed，绝不吞进 `chore(truth)`。
    """
    head_branch = proc_run(["git", "-C", str(wt), "symbolic-ref", "-q",
                            "--short", "HEAD"], capture_output=True, text=True)
    if head_branch.returncode == 0 and head_branch.stdout.strip():
        branch = head_branch.stdout.strip()
        if branch != MAIN:
            print(f"  拒绝在功能分支 {branch} 上提交真相层（{wt}），"
                  f"改用独立 trunk worktree 或 sync_and_push_truth_state()")
            return False
    # 判据必须包含未跟踪文件：新建的 `ops/truth/constraints.jsonl` 是未跟踪状态，
    # 用 `trunk_status`（--untracked-files=no）会把它看成「没有改动」，永远不进 git。
    pending = truth_pending_status(wt)
    if not pending:
        return False
    regenerable = _regenerable_head_paths(wt)
    stale_head = []
    dirty = []
    for line in trunk_status(wt):
        if is_truth_path(line) or _is_zero_loss_noise(line, regenerable):
            continue
        if _stale_head_matches_origin(wt, line):
            stale_head.append(_porcelain_body(line))
            continue
        dirty.append(line)
    if dirty:
        # 共享检出里可能有并行任务在写代码/产品文件。只提交真相层会把它们吞进
        # `chore(truth)`，并让本地 main 与 origin/main 分叉，随后 land 永久卡死。
        # 这里必须和 land / supersede 一样 fail-closed：先撤回已暂存的真相层，
        # 不留下半暂存状态；等真正只有真相层改动时再同步。
        proc_run(["git", "-C", str(wt), "reset", "-q", "--", *TRUTH_PATHS],
                       capture_output=True, text=True)
        print(f"  主干工作树有非真相层改动，拒绝同步真相层：{wt}")
        for line in dirty[:20]:
            print("  " + line)
        return False
    # 放宽门禁不等于可以把它写进 chore(truth)。这些文件的工作副本已经等于
    # origin/main；把索引退回 HEAD 只会撤销「被旧 HEAD 拉伸出来的假暂存」，
    # 工作副本一个字节不动，下一拍对齐主干后自然消失。
    if stale_head:
        proc_run(["git", "-C", str(wt), "reset", "-q", "--", *stale_head],
                 capture_output=True, text=True)
        print(f"  跳过 {len(stale_head)} 个旧 HEAD 假脏文件（工作副本保持 origin/main）："
              + "、".join(stale_head[:3]))
    if not _ensure_truth_baselines(wt):
        print("  × 稳定性基准保护失败，拒绝提交真相层")
        return False
    # 陈旧 index.lock 会让后面的 `git add` 全部失败。以前这里不看返回码，于是真相层
    # 每拍静默空转（2026-11-17 实测：0 字节锁堵了 2h45m，constraints.jsonl 进不了 git，
    # 守护与面板却全显示正常）。先隔离陈旧锁；探不清就 loud-fail，不假装同步过。
    lock_ok, lock_note = clear_index_lock_if_stale(wt)
    if not lock_ok:
        print(f"  × 真相同步被 index.lock 挡住：{lock_note}")
        print("    真相同步本轮未完成。上面这条是明确失败，不是「无改动」。")
        return False
    if lock_note:
        print(f"  {lock_note}")
    # 追加型台账暂存前必须与已提交版本做并集：工作副本常常落后于 main，
    # 直接 add 会把别的窗口已经落盘的整段章节删掉（实测一次删 232 + 75 行）。
    for rel in APPEND_ONLY_MARKDOWN:
        _reconcile_append_only_with_head(wt, rel)
    # JSONL 同理。land 在落盘前会先把状态根账本镜像进 trunk；如果状态根是旧
    # 检出，直接 git add 会把 main 已关闭的 L-0002/L-0003 整文件覆盖回 open。
    # 镜像入口已经做过行级并集，但 tick/intake/land 都会走这个提交入口，必须
    # 在暂存前再做一次，保证任何入口都不会丢已落盘记录。
    for rel in truth_pending_status(wt):
        path = _porcelain_body(rel).strip('"')
        if not (path.startswith(("ops/truth/", "ops/tasks/"))
                and (path.endswith(".jsonl") or path == "ops/tasks/resolve.json")):
            continue
        head = proc_run(["git", "-C", str(wt), "show", f"HEAD:{path}"],
                        capture_output=True, text=True, errors="replace")
        if head.returncode != 0:
            continue
        target = wt / path
        try:
            work_text = target.read_text(encoding="utf-8")
        except OSError:
            continue
        if path == "ops/tasks/resolve.json":
            # resolve.json 不是 append-only JSONL：一条源分支只留一条终态。工作副本
            # 若来自旧守护/旧检出，可能把 HEAD 已落盘的 landed/abandoned 倒退回
            # needs_agent；与 HEAD 做任务级并集后再暂存，绝不让旧快照撤回裁决。
            merged_text = _union_resolve_with_head(head.stdout, work_text)
        else:
            merged_text = _union_jsonl_text(head.stdout, work_text)
        merged = merged_text
        if merged != work_text:
            target.write_text(merged, encoding="utf-8")
            print(f"  台账 {path} 已与 HEAD 并集对齐（防旧状态根覆盖）")
    add_failures = []
    for rel in TRUTH_PATHS:
        if not (wt / rel).exists():
            continue
        # 生成视图（PROJECT_STATUS / CONTROL_BOARD / CONTROL_PLANE / ops/context）
        # 被 .gitignore 排除且从未跟踪，随时可重建，不该 add。旧实现照 add，
        # 得到 `paths are ignored` 后当成致命失败返回 False，但索引里已经 add 成功
        # 的台账没被回滚 —— 下一次 merge 就被半暂存挡住，main 永久推不动。
        if _ignored_untracked(wt, rel):
            continue
        added = proc_run(["git", "-C", str(wt), "add", "--", rel],
                         capture_output=True, text=True)
        if added.returncode != 0:
            # add 失败却被忽略，是「静默空转」的成因：没有暂存就没有 staged，
            # 函数就返回 False，调用方看起来像「这拍本来就没改动」。
            add_failures.append((rel, (added.stderr or added.stdout or "").strip()))
    if add_failures:
        # 半暂存是 merge 卡死的直接原因：既然本轮同步失败，就把刚才 add 进去的
        # 真相层撤回索引，别把一份「没提交的改动」留给下一次 land。工作区内容
        # 一分不动（reset 只动索引），台账仍在磁盘上，下一拍重跑即可。
        proc_run(["git", "-C", str(wt), "reset", "-q", "--", *TRUTH_PATHS],
                 capture_output=True, text=True)
        print("  × 暂存真相层失败，本轮不同步（这不是「无改动」）：")
        for rel, err in add_failures[:5]:
            print(f"    {rel}: {err[:160]}")
        return False
    staged = proc_run(["git", "-C", str(wt), "diff", "--cached", "--name-only"],
                            capture_output=True, text=True).stdout.strip()
    if not staged:
        return False
    # 备份/临时副本（`.bak-*` 这类 smoke 测试遗留）不是账本，撤出索引即可：
    # 文件本身留在磁盘上原样不动，只是不进 `chore(truth)`。旧实现会把它们静默
    # 提交进 main（实测 ops/tasks/inbox.jsonl.bak-route-smoke-20261116-235548
    # 就被 staged 成 A 状态），让版本库多一份永远不更新的死重。
    noise = [rel for rel in staged.splitlines() if is_truth_noise(rel)]
    if noise:
        proc_run(["git", "-C", str(wt), "reset", "-q", "--", *noise],
                 capture_output=True, text=True)
        print(f"  跳过 {len(noise)} 个备份/临时副本（留在磁盘，不进版本库）："
              + "、".join(noise[:3]))
        staged = proc_run(["git", "-C", str(wt), "diff", "--cached", "--name-only"],
                          capture_output=True, text=True).stdout.strip()
        if not staged:
            return False
    committed = proc_run(["git", "-C", str(wt), "commit", "-m", f"chore(truth): {reason}"],
                               capture_output=True, text=True)
    if committed.returncode != 0:
        print("  " + (committed.stdout + committed.stderr).strip()[:200])
        return False
    print(f"  真相层 {len(staged.splitlines())} 个文件已提交（chore(truth): {reason}）")
    return True


def _stage_blob(wt: Path, stage: int, rel: str) -> str:
    p = proc_run(["git", "-C", str(wt), "show", f":{stage}:{rel}"],
                       capture_output=True, text=True, errors="replace")
    return p.stdout if p.returncode == 0 else ""


def _union_jsonl_text(a: str, b: str) -> str:
    """JSONL 行级并集：同 id 的不同版本都保留，较新 ts 排在最后。

    truthctl 的 `_latest_by_id` 按出现顺序取最后一条作为当前状态；如果并集把状态根
    的旧副本追加在 main 新记录之后，旧记录会反过来变成「当前」。所以这里只在同一
    id 的记录槽内按 ts 升序重排，不同 id 的首现顺序仍按输入顺序保留。
    """
    seen = set()
    entries = []
    for text in (a, b):
        for line in text.splitlines():
            if not line or line in seen:
                continue
            seen.add(line)
            rid, ts = None, ""
            try:
                row = json.loads(line)
                if isinstance(row, dict):
                    if row.get("id") is not None:
                        rid = str(row["id"])
                    ts = str(row.get("ts") or row.get("closed") or "")
            except (ValueError, TypeError):
                pass
            entries.append({"line": line, "id": rid, "ts": ts})

    by_id = {}
    for entry in entries:
        if entry["id"] is not None:
            by_id.setdefault(entry["id"], []).append(entry)
    for rid, group in by_id.items():
        positions = [i for i, entry in enumerate(entries) if entry["id"] == rid]
        for pos, newest_last in zip(positions, sorted(group, key=lambda e: e["ts"])):
            entries[pos] = newest_last

    lines = [entry["line"] for entry in entries]
    return "\n".join(lines) + ("\n" if lines else "")


def _union_resolve_with_head(head_text: str, work_text: str) -> str:
    """按任务终态合并 `resolve.json`：HEAD 的 landed/abandoned 不能被旧工作副本撤回。

    2026-11-25 实测：共享检出工作副本把 4 条已裁决记录退回 needs_agent，同时新增
    2 条裁决。普通 JSON 的按 `updated` 选一侧在这里不够：两侧各有必须保留的记录。
    这里按 slug/branch 分组，用 `_resolve_record_rank` 选终态优先的当前记录，未冲突
    的任务原样保留；其余顶层键以工作副本为准，但 `updated` 取两者较新值。
    """
    def parse(text: str) -> dict:
        try:
            data = json.loads(text)
        except (ValueError, TypeError):
            return {"tasks": []}
        if not isinstance(data, dict):
            return {"tasks": []}
        return data

    head = parse(head_text)
    work = parse(work_text)
    merged = dict(work)
    tasks = [t for t in (head.get("tasks") or []) + (work.get("tasks") or [])
             if isinstance(t, dict)]
    merged["tasks"] = _dedupe_resolve_tasks(tasks)
    merged["updated"] = max(str(head.get("updated") or ""),
                            str(work.get("updated") or ""))
    return json.dumps(merged, ensure_ascii=False, indent=1) + "\n"


def _merge_json_value(a, b):
    """真相 JSON 合并：字典递归，列表去重保序；冲突键以远端为底、本地覆盖。"""
    if isinstance(a, dict) and isinstance(b, dict):
        out = dict(a)
        for k, v in b.items():
            out[k] = _merge_json_value(out.get(k), v) if k in out else v
        return out
    if isinstance(a, list) and isinstance(b, list):
        out, seen = [], set()
        for item in a + b:
            key = json.dumps(item, ensure_ascii=False, sort_keys=True)
            if key not in seen:
                seen.add(key)
                out.append(item)
        return out
    return b if b is not None else a


def _resolve_truth_merge(wt: Path) -> bool:
    """只在冲突文件全部属于真相层时自动解；任何代码冲突立即放弃。"""
    unmerged = proc_run(
        ["git", "-C", str(wt), "diff", "--name-only", "--diff-filter=U"],
        capture_output=True, text=True).stdout.splitlines()
    if not unmerged:
        return False
    non_truth = [rel for rel in unmerged if not is_truth_path(f" M {rel}")]
    if non_truth:
        proc_run(["git", "-C", str(wt), "merge", "--abort"], capture_output=True, text=True)
        print(f"  真相层同步遇到非真相文件冲突，已放弃：{', '.join(non_truth[:5])}")
        return False
    for rel in unmerged:
        ours, theirs = _stage_blob(wt, 2, rel), _stage_blob(wt, 3, rel)
        target = wt / rel
        if rel.endswith(".jsonl"):
            target.write_text(_union_jsonl_text(ours, theirs), encoding="utf-8")
        elif rel in APPEND_ONLY_MARKDOWN:
            # 追加型台账：stage1 = 共同祖先，stage2 = 本地真相，stage3 = origin/main。
            # 按二级标题做并集，两条链上的每一拍都保留，绝不「远端优先」压掉本地新增。
            base = _stage_blob(wt, 1, rel)
            target.write_text(_union_markdown_sections(base, ours, theirs), encoding="utf-8")
        elif rel.endswith(".json"):
            if rel in TRUTH_KEEP_IF_BASELINE_MISSING:
                # Product evidence snapshots are generated by real repo commands;
                # truth tick must not overwrite newly landed evidence with stale state.
                # stage3 may itself be a polluted truth snapshot, so verify the
                # pinned byte hash before allowing this conflict resolution to land.
                target.write_text(theirs or ours, encoding="utf-8")
                if rel == "ops/truth/benchmark-contract-report.json" and _sha256_file(target) != TRUTH_BENCHMARK_REAL_HASH:
                    print("  × 稳定性基准在真相冲突中被污染，拒绝该次同步")
                    proc_run(["git", "-C", str(wt), "merge", "--abort"],
                                   capture_output=True, text=True)
                    return False
            else:
                try:
                    merged = _merge_json_value(json.loads(theirs), json.loads(ours))
                    write_json(target, merged)
                except Exception:
                    target.write_text(theirs or ours, encoding="utf-8")
        else:
            target.write_text(theirs or ours, encoding="utf-8")
        proc_run(["git", "-C", str(wt), "add", "--", rel], check=True)
    committed = proc_run(
        ["git", "-C", str(wt), "commit", "-m", "chore(truth): merge origin/main into truth state"],
        capture_output=True, text=True)
    if committed.returncode != 0:
        print(f"  真相层合并提交失败：{(committed.stdout + committed.stderr).strip()[:300]}")
        return False
    print("  真相层与 origin/main 已自动合并（JSONL 并集，生成视图以远端为底）")
    return True


def _merge_truth_from_origin() -> bool:
    if not _ensure_truth_baselines(REPO):
        print("  × 稳定性基准保护失败，拒绝合并 origin/main")
        return False
    rc, _out = _git_bounded(["merge", "--no-ff", f"origin/{MAIN}",
                             "-m", "train: merge origin/main into truth state"], 180)
    if rc == 0:
        return True
    if _resolve_truth_merge(REPO):
        return True
    return False


def _merge_truth_from_origin_in_clean_worktree() -> Path | None:
    """分叉的真相提交在干净 worktree 里并回 origin/main，不碰共享检出。

    2026-11-25 现场：状态根 HEAD 还停在已合入的 codex 分支，`origin/main` 已前进；
    工作副本里又有 `ops/disk_reap.py` 这种「旧 HEAD 假脏」和真实未跟踪产物。原地
    `git merge origin/main` 会被这些文件挡住，旧实现随后静默 return，tick 报「真相层
    已提交」但永远不推送。这里制作一份 origin/main 的临时 worktree，只把状态根相对
    merge-base 的真相层净改动镜像进去，再按现有 JSONL/台账并集规则提交。

    非真相层净改动一律不搬运：那属于在途代码，交给 land，绝不混进真相推送。
    """
    base = proc_run(["git", "-C", str(REPO), "merge-base", "HEAD", f"origin/{MAIN}"],
                    capture_output=True, text=True)
    if base.returncode != 0 or not base.stdout.strip():
        print("  × 找不到状态根与 origin/main 的共同祖先，拒绝自动合并真相层")
        return None
    merge_base = base.stdout.strip()
    diff = proc_run(["git", "-C", str(REPO), "diff", "--name-only", merge_base, "HEAD"],
                    capture_output=True, text=True)
    if diff.returncode != 0:
        print("  × 读不出状态根相对 origin/main 的净改动，拒绝自动合并真相层")
        return None
    changed = [line.strip() for line in diff.stdout.splitlines() if line.strip()]
    if not changed:
        return None
    non_truth = [rel for rel in changed if not _truth_rel(rel)]
    if non_truth:
        print(f"  主干工作树有 {len(non_truth)} 个非真相层提交，跳过自动推送（交给 land）："
              + "、".join(non_truth[:3]))
        return None
    tmp_root = tempfile.mkdtemp(prefix="autopilot-truth-push-")
    wt = Path(tmp_root) / "trunk"

    def cleanup_temp():
        proc_run(["git", "-C", str(REPO), "worktree", "remove", "--force",
                  str(wt)], capture_output=True, text=True)
        shutil.rmtree(tmp_root, ignore_errors=True)

    add = proc_run(["git", "-C", str(REPO), "worktree", "add", "-q", "--detach",
                    str(wt), f"origin/{MAIN}"], capture_output=True, text=True)
    if add.returncode != 0:
        cleanup_temp()
        print(f"  × 无法创建真相推送临时主干：{(add.stdout + add.stderr).strip()[:200]}")
        return None
    ok = False
    try:
        snap = {}
        for rel in changed:
            blob = proc_run(["git", "-C", str(REPO), "show", f"HEAD:{rel}"],
                            capture_output=True, text=True, errors="replace")
            if blob.returncode != 0:
                print(f"  × 状态根 HEAD 缺少真相文件 {rel}，拒绝自动推送")
                return None
            # 复用既有恢复规则：JSONL 行级并集、追加台账按章节并集、生成视图按时间，
            # 不让旧状态根把 origin/main 上已落盘的记录整文件覆盖掉。
            snap[rel] = blob.stdout.encode("utf-8")
        _restore_truth_files(wt, snap)
        added = proc_run(["git", "-C", str(wt), "add", "--", *changed],
                         capture_output=True, text=True)
        if added.returncode != 0:
            print(f"  × 真相推送临时主干暂存失败："
                  f"{(added.stdout + added.stderr).strip()[:200]}")
            return None
        staged = proc_run(["git", "-C", str(wt), "diff", "--cached", "--name-only"],
                          capture_output=True, text=True).stdout.strip()
        if not staged:
            print("  × 真相推送临时主干没有可提交的净改动")
            return None
        commit = proc_run(
            ["git", "-C", str(wt), "commit", "-m",
             "chore(truth): merge diverged truth state into origin/main"],
            capture_output=True, text=True)
        if commit.returncode != 0:
            print(f"  × 真相推送临时主干提交失败："
                  f"{(commit.stdout + commit.stderr).strip()[:200]}")
            return None
        ok = True
        print("  真相层已在独立 worktree 中合并到 origin/main（不碰共享检出）")
        return wt
    except Exception as exc:
        print(f"  × 真相推送临时主干异常：{type(exc).__name__}: {exc}")
        return None
    finally:
        if not ok:
            cleanup_temp()


def _git_bounded(args, timeout: int, label: str = "", repo: Path | None = None):
    """有界的 git 调用：超时就杀，返回 (rc, 合并后的输出)，绝不无限期挂着。

    事故（2026-10-15 22:19 那一轮）：tick 挂满 1800s 被守护进程杀掉，日志里只剩
    `[tick] rc=124`，连卡在哪一步都看不出。tick 的网络步骤当时用的是没有 timeout
    的 subprocess.run —— 只要 TCP 卡住，整轮就是黑洞：真相层不提交、不推送，
    共享检出也就停在上一个 commit 上（实测落后 origin/main 20 个 commit）。
    这里给每一步一个上限，把「无限期挂着」变成「一条可见的失败」。
    """
    try:
        p = proc_run(["git", "-C", str(repo or REPO), *args], capture_output=True,
                           text=True, errors="replace", timeout=timeout)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except subprocess.TimeoutExpired:
        return 124, f"git {' '.join(args)} 超时（>{timeout}s）"
    except OSError as exc:  # 解释器/可执行文件问题，也要有明确结果而不是抛穿 tick
        return 125, f"git {' '.join(args)} 起不来：{exc}"


def _push_truth_state_locked(source: Path | None = None) -> None:
    """把 source 上「只有真相层提交」的提交推回 origin/main。

    远端前进不是终止条件：真相层是追加式 JSONL，先合并远端再推送；只有非真相文件冲突
    才放弃。这样「本地 inbox / 台账永远推不上 main」不会再成为暗坑。

    `source` 默认是状态根。tick/intake 在功能分支上会传独立 trunk worktree，
    绝不把功能分支 HEAD 当成真相源推上 main（2026-12-03 污染事故的修正）。
    """
    source = source or REPO
    frc, fout = _git_bounded(["fetch", "origin", MAIN], 120)
    if frc != 0:
        print(f"  fetch origin/{MAIN} 失败：{fout.strip()[:200]}")
        return
    if not _ensure_truth_baselines(source):
        print("  × 稳定性基准保护失败，拒绝推送真相层")
        return
    ahead_out = proc_run(["git", "-C", str(source), "rev-list", "--count",
                          f"origin/{MAIN}..HEAD"], capture_output=True, text=True)
    ahead = int(ahead_out.stdout.strip() or 0) if ahead_out.returncode == 0 else 0
    if ahead == 0:
        return
    if not trunk_head_is_truth_only(source, f"origin/{MAIN}"):
        print(f"  主干工作树有 {ahead} 条提交但不是纯真相层提交，跳过自动推送（交给 land）")
        return
    ff = proc_run(["git", "-C", str(source), "merge-base", "--is-ancestor",
                         f"origin/{MAIN}", "HEAD"], capture_output=True, text=True)
    temp_root = None
    push_repo = source
    if ff.returncode != 0:
        if source.resolve() != REPO.resolve():
            print("  真相层临时主干相对 origin/main 已分叉，跳过本轮推送；下一拍重试")
            return
        push_wt = _merge_truth_from_origin_in_clean_worktree()
        if push_wt is None:
            return
        push_repo = push_wt
        temp_root = push_wt.parent
        ahead = int(git("-C", str(push_repo), "rev-list",
                        "--count", f"origin/{MAIN}..HEAD") or 0)
    pushed_head = ""
    try:
        prc, pout = _git_bounded(["push", "origin", f"HEAD:{MAIN}"], 180,
                                 repo=push_repo)
        if prc == 0:
            got = proc_run(["git", "-C", str(push_repo), "rev-parse", "HEAD"],
                           capture_output=True, text=True)
            pushed_head = got.stdout.strip() if got.returncode == 0 else ""
    finally:
        if temp_root is not None:
            proc_run(["git", "-C", str(REPO), "worktree", "remove", "--force",
                      str(push_repo)], capture_output=True, text=True)
            shutil.rmtree(temp_root, ignore_errors=True)
    if prc != 0:
        print(f"  真相层推送失败，{ahead} 条提交留在本地：{pout.strip()[:200]}")
        return
    if pushed_head:
        proc_run(["git", "-C", str(REPO), "update-ref",
                  f"refs/heads/{MAIN}", pushed_head], check=False)
        proc_run(["git", "-C", str(REPO), "update-ref",
                  f"refs/remotes/origin/{MAIN}", pushed_head], check=False)
    print(f"  真相层 {ahead} 条提交已推送 origin/{MAIN}")


def _sync_truth_in_clean_trunk(reason: str) -> bool:
    """在 origin/main 的临时 worktree 镜像状态根真相层并推送，不碰功能分支 HEAD。

    状态根常驻在 `codex/*` 功能分支里；`tick` 直接在那儿 `sync_trunk_truth` 会生成
    `chore(truth)` 提交，随后 `push_truth_state` 把功能分支当 main 推上去。这里改成
    只把真相层文件镜像到从 `origin/main` 检出的临时 worktree，JSONL 仍按并集规则
    合并，绝不删除已落盘记录（实测曾把 A-0387 从 acceptance.jsonl 删掉）。
    返回是否真的推送了提交；调用方负责释放发布锁。
    """
    frc, fout = _git_bounded(["fetch", "origin", MAIN], 120)
    if frc != 0:
        print(f"  fetch origin/{MAIN} 失败：{fout.strip()[:200]}")
        return False
    if not _ensure_truth_baselines(REPO):
        print("  × 稳定性基准保护失败，拒绝同步真相层")
        return False
    tmp_root = tempfile.mkdtemp(prefix="autopilot-truth-sync-")
    wt = Path(tmp_root) / "trunk"
    added = proc_run(["git", "-C", str(REPO), "worktree", "add", "-q", "--detach",
                      str(wt), f"origin/{MAIN}"], capture_output=True, text=True)
    if added.returncode != 0:
        proc_run(["git", "-C", str(REPO), "worktree", "remove", "--force",
                  str(wt)], capture_output=True, text=True)
        shutil.rmtree(tmp_root, ignore_errors=True)
        print(f"  × 无法创建真相同步临时主干："
              f"{(added.stdout + added.stderr).strip()[:200]}")
        return False
    pushed = False
    try:
        _mirror_truth_into_trunk(wt)
        if not sync_trunk_truth(wt, reason):
            return False
        before = git("-C", str(REPO), "rev-parse", f"origin/{MAIN}")
        _push_truth_state_locked(wt)
        after = git("-C", str(REPO), "rev-parse", f"origin/{MAIN}")
        pushed = after != before
        return pushed
    finally:
        proc_run(["git", "-C", str(REPO), "worktree", "remove", "--force",
                  str(wt)], capture_output=True, text=True)
        shutil.rmtree(tmp_root, ignore_errors=True)


def sync_and_push_truth_state(reason: str) -> None:
    """tick/intake 唯一的真相提交+推送入口；功能分支上绝不污染当前 HEAD。"""
    head = proc_run(["git", "-C", str(REPO), "symbolic-ref", "-q", "--short",
                     "HEAD"], capture_output=True, text=True)
    branch = head.stdout.strip() if head.returncode == 0 else ""
    if branch == MAIN:
        sync_trunk_truth(REPO, reason)
        push_truth_state()
        return
    if not _acquire_lock("truth-push"):
        print("  已有 land/发布在推进，真相层推送推迟到下一拍")
        return
    try:
        _sync_truth_in_clean_trunk(reason)
    finally:
        _release_lock()


def push_truth_state() -> None:
    """真相推送与 land 共用发布锁，模型 worker 并发不受影响。"""
    if not _acquire_lock("truth-push"):
        print("  已有 land/发布在推进，真相层推送推迟到下一拍")
        return
    try:
        _push_truth_state_locked()
    finally:
        _release_lock()


def _resolve_record_rank(task: dict) -> tuple:
    """同一冲突任务多行并存时，选真正代表当前状态的记录。

    landed/abandoned/superseded 是已裁决终态，必须压过早期 needs_agent/gate_fail；
    同优先级再比 updated，最后用完整内容做确定性 tie-break。真相层并集保留历史行时，
    读取层归一化能让队列、派活和收口都看到同一份当前状态。
    """
    status = task.get("status")
    settled = 1 if status in ("landed", "abandoned", "superseded") else 0
    updated = str(task.get("updated") or "")
    content = json.dumps(task, ensure_ascii=False, sort_keys=True)
    return (settled, updated, content)


def _dedupe_resolve_tasks(tasks: list) -> list:
    valid = [t for t in (tasks or []) if isinstance(t, dict)]
    if len(valid) <= 1:
        return valid
    parent = list(range(len(valid)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    by_slug, by_branch = {}, {}
    for i, task in enumerate(valid):
        slug, branch = task.get("slug"), task.get("branch")
        if slug:
            union(i, by_slug.setdefault(slug, i))
        if branch:
            union(i, by_branch.setdefault(branch, i))

    groups = {}
    for i in range(len(valid)):
        groups.setdefault(find(i), []).append(i)
    return [max((valid[i] for i in indices), key=_resolve_record_rank)
            for indices in groups.values()]


def load_resolve() -> dict:
    if not RESOLVE.exists():
        return {"tasks": []}
    try:
        data = json.loads(RESOLVE.read_text(encoding="utf-8"))
    except Exception:
        return {"tasks": []}
    if not isinstance(data, dict):
        return {"tasks": []}
    data["tasks"] = _dedupe_resolve_tasks(data.get("tasks"))
    data["tasks"] = [_project_superseded_resolve_task(t) for t in data["tasks"]]
    return data


def _write_resolve_record(rec: dict) -> None:
    data = load_resolve()
    data["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
    # 一条源分支只保留一条当前记录：按 slug 或源分支去重。否则早期留下的
    # needs_agent 会和后面的 landed 并存，--list 把已收口的分支继续报成待解。
    key = rec.get("slug")
    branch = rec.get("branch")
    tasks = [t for t in data.get("tasks", [])
             if t.get("slug") != key and (not branch or t.get("branch") != branch)]
    tasks.append(rec)
    tasks.sort(key=lambda t: t.get("updated") or "", reverse=True)
    data["tasks"] = tasks
    write_json(RESOLVE, data)


def _landed_resolve_branches() -> set:
    """已经 resolve 落盘过的源分支集合。用来防止同一条冲突被重复拆。"""
    return {t.get("branch") for t in load_resolve().get("tasks", [])
            if t.get("status") == "landed" and t.get("branch")}


def _open_resolve_sources() -> set:
    """仍在进行（未落盘、未放弃）的冲突任务对应的源分支集合。"""
    return {t.get("branch") for t in load_resolve().get("tasks", [])
            if t.get("status") in ("needs_agent", "gate_fail", "waiting_human")
            and t.get("branch")}


def _decided_resolve_branches() -> set:
    """已经给出结论（landed / abandoned / superseded）的源分支集合。

    `abandoned` 也落进这个集合，是为了让「放弃」这个决定留痕：否则守护进程下一轮
    又把它当成候选捡回来重拆，`resolve --list` 里会反复冒出同一条已裁决的分支。
    人工想重拆时仍然可以显式 `kgctl resolve codex/<分支> --go`，自动拆解不再自动回头。
    """
    return {t.get("branch") for t in load_resolve().get("tasks", [])
            if t.get("status") in ("landed", "abandoned", "superseded") and t.get("branch")}


def _committed_settled_resolve_record(branch: str, slug: str) -> dict | None:
    """读 committed `HEAD:ops/tasks/resolve.json`，找出同任务的已裁决终态。

    工作树台账可能被旧守护整文件覆盖回 needs_agent，但已落盘的 landed/abandoned
    仍在 HEAD 里。自动拆解必须以终态为准，否则旧缓存会把已裁决分支重新报成待解。
    """
    try:
        # 固定仓库相对路径：测试环境里 RESOLVE 可能是 /var 而 REPO 是
        # /private/var，relative_to 会被符号路径差异打断，静默丢掉 committed 终态。
        raw = git("show", "HEAD:ops/tasks/resolve.json")
        data = json.loads(raw)
    except (RuntimeError, ValueError, TypeError, OSError):
        return None
    if not isinstance(data, dict):
        return None
    for task in _dedupe_resolve_tasks(data.get("tasks")):
        if task.get("status") not in ("landed", "abandoned", "superseded"):
            continue
        if branch in (task.get("branch"), task.get("resolve_branch")):
            return task
        if slug and slug == task.get("slug"):
            return task
    return None


def _open_resolve_tasks() -> list:
    """还没收口的冲突任务（needs_agent / gate_fail / waiting_human），终态旧记录不算。

    早期留下的 needs_agent 记录会和后来的 landed/abandoned 并存，不去重就会把
    已经收口的分支一直报成「待解」——`--status` 与 `--list` 必须用同一套口径。
    """
    tasks = load_resolve().get("tasks", [])
    settled = {t.get("slug") for t in tasks
               if t.get("status") in ("landed", "abandoned", "superseded")}
    settled |= {t.get("branch") for t in tasks
                if t.get("status") in ("landed", "abandoned", "superseded")}
    return [t for t in tasks
            if t.get("status") in ("needs_agent", "gate_fail", "waiting_human")
            and t.get("slug") not in settled and t.get("branch") not in settled]


def _find_resolve_task(target: str):
    tasks = load_resolve().get("tasks", [])
    settled = {t.get("slug") for t in tasks
               if t.get("status") in ("landed", "abandoned", "superseded")}
    settled |= {t.get("branch") for t in tasks
                if t.get("status") in ("landed", "abandoned", "superseded")}
    for t in tasks:
        if t.get("status") not in ("needs_agent", "gate_fail", "waiting_human"):
            continue
        if t.get("slug") in settled or t.get("branch") in settled:
            continue
        if target in (t.get("slug"), t.get("branch"), t.get("resolve_branch")):
            return t
    return None


def _find_superseded_resolve_task(target: str) -> dict | None:
    for t in load_resolve().get("tasks", []):
        if t.get("status") != "superseded":
            continue
        if target in (t.get("slug"), t.get("branch"), t.get("resolve_branch")):
            return t
    return None


def _resolve_slug(branch: str) -> str:
    return slugify(branch[len(BRANCH_PREFIX):])


def _resolve_worktree_path(slug: str) -> Path:
    return REPO.parent / f"{REPO.name}-resolve-{slug}"


def _resolve_branch_name(slug: str) -> str:
    return f"{BRANCH_PREFIX}resolve-{slug}"


def _adopt_resolve_task(branch: str, resolve_branch: str, wt: Path, conf: list) -> None:
    """把一条「worktree 还在、登记却丢了」的遗留任务登记回 needs_agent。

    为什么需要接管：resolve 的两条出口（--finish / --abandon）都只认 needs_agent
    记录。登记一旦丢（写盘中断、状态根切换、旧版本 bug），worktree 里的冲突证据
    就永远没人接手，而 `resolve --auto` 每拍还会挑中同一条分支再报一次 blocked。
    接管只读 worktree、重算一次待解文件，不改任何内容。
    """
    slug = _resolve_slug(branch)
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    unresolved = proc_run(["git", "-C", str(wt), "diff", "--name-only", "--diff-filter=U"],
                          capture_output=True, text=True).stdout.splitlines()
    rec = {
        "slug": slug, "branch": branch, "resolve_branch": resolve_branch,
        "worktree": str(wt),
        "base_main": git("rev-parse", MAIN),
        "source_head": git("rev-parse", branch),
        "source_commits": unlanded_commits(branch),
        "created": stamp, "updated": stamp,
        "conflict_files": conf, "unresolved_files": unresolved or conf,
        "auto_resolved_jsonl": [],
        "status": "needs_agent",
        "adopted": True,
    }
    _write_resolve_record(rec)
    _write_resolve_task_md(rec)


def _pick_resolve_candidate(max_files: int, max_lines: int):
    """挑一条「冲突文件少、未落改动也小」的冲突分支。返回 (候选, 超体量的)。"""
    # 候选只来自 CONFLICT 行。带 markers 的全量 scan 会为每个 CLEAN 分支跑两次
    # 全树 git grep，实际让 resolve --auto 在第一个候选前就超时；这里跳过与
    # 候选无关的 markers 检查，真正的 land/finish 仍由 unresolved_marker_files 把门。
    rows = scan(check_markers=False)
    open_src = _open_resolve_sources()
    decided_src = _decided_resolve_branches()
    # 守护进程把「拆不动 / 门禁没过」的分支名放进 KG_RESOLVE_SKIP，避免每个周期
    # 反复拆同一条。手动执行不带该环境变量，行为不变。
    skip = {b for b in os.environ.get("KG_RESOLVE_SKIP", "").split(":") if b}
    bmap = conflict_burden_map(rows)
    main_head = git("rev-parse", MAIN)
    diff_cache = _diff_cache_load()
    cands, oversize = [], []
    for r in rows:
        if r["kind"] != "CONFLICT" or _is_generated_branch(r["branch"]):
            continue
        if r["branch"] in open_src or r["branch"] in decided_src or r["branch"] in skip:
            continue
        burden = bmap.get(r["branch"], len(r["conflicts"]))
        # 先过最便宜的闸门再量 diff：burden 来自缓存的 merge-tree 计数，几乎免费；
        # unlanded_diff_size 每支要跑 merge-base + diff，本机实测 84 条冲突分支
        # 全量量一遍 33s，会把 `resolve --auto` 顶到守护的 RESOLVE_TIMEOUT
        # （2026-10-27 07:12 实测 rc=124、整拍空转）。所以闸门之后量，且带缓存。
        if burden > max_files:
            continue
        nf, nl, _cached = unlanded_diff_size_cached(
            r["branch"], main_head=main_head, cache=diff_cache)
        row = (burden, nl, nf, r["branch"])
        (cands if nl <= max_lines else oversize).append(row)
    _diff_cache_save(diff_cache)
    cands.sort()
    oversize.sort()
    return cands, oversize


def _write_resolve_task_md(rec: dict) -> None:
    RESOLVE_DIR.mkdir(parents=True, exist_ok=True)
    lines = [
        f"# 冲突任务：{rec['slug']}", "",
        f"- 源分支：`{rec['branch']}`",
        f"- 执行分支：`{rec['resolve_branch']}`",
        f"- 工作树：`{rec['worktree']}`",
        f"- 基于：`{rec['base_main'][:12]}`（origin/{MAIN}）",
        f"- 状态：`{rec.get('status')}`",
        "",
        "## 要解的冲突文件（保留的 marker）",
    ]
    uf = rec.get("unresolved_files") or []
    lines += [f"- `{f}`" for f in uf] or ["- （无）"]
    if rec.get("auto_resolved_jsonl"):
        lines += ["", "## 已自动并集的 JSONL（行级并集）",
                  *[f"- `{f}`" for f in rec["auto_resolved_jsonl"]]]
    lines += [
        "", "## 怎么做",
        f"1. 进 `{rec['worktree']}`，逐个打开上面列出的文件，把 `<<<<<<<` / `=======` / "
        "`>>>>>>>` 改成正确的最终代码——想清楚两边意图，不是机械二选一。",
        "2. 显式 `git add <文件>`（不要 `-A`），`git commit -m \"resolve: ...\"`。",
        f"3. `python3 ops/kgctl.py resolve --finish {rec['slug']} --go`：无 marker 且过了 "
        "build 门禁才会落盘。",
        "",
        "## 硬约束",
        "- 不 `git add -A`、不 `checkout .`、不 `stash`、不 `reset --hard`；只动本工作树里自己的文件。",
        "- 不用 `--ours`/`--theirs` 强行盖掉一侧；两边意图都要保住，或明确取舍并写进提交信息。",
        "- main 与源分支都不动；落盘统一交给 `resolve --finish`。",
    ]
    write_text(RESOLVE_DIR / f"{rec['slug']}.md", "\n".join(lines) + "\n")


def _resolve_land(rec: dict, wt: Path) -> int:
    """把 resolve 分支交给 land 走完整门禁；过了落盘并回收 worktree，不过则留作任务。

    返回进程退出码（0=已落盘，非 0=门禁未过），由 CLI 入口翻译成退出码。
    这里以前用 `sys.exit(res.returncode or 1)` 报失败，等于直接把整个解释器干掉：
    任何同进程调用者（selftest、import kgctl 的脚本）都会被它截断，连自己的断言
    都来不及跑完——门禁于是变成「静默红」，land 链路跟着一起堵死。失败靠返回值加
    打印表达，不靠杀进程。
    """
    resolve_branch = rec["resolve_branch"]
    res = proc_run([sys.executable, str(Path(__file__).resolve()), "land", resolve_branch],
                         capture_output=True, text=True)
    # land 的失败原因可能只写 stderr（例如写台账时抛错）。旧实现只打印 stdout，
    # 调用方既看不到根因，又会因为本函数正常返回而把失败误报成 resolve rc=0。
    out = "\n".join(
        part.rstrip() for part in (res.stdout or "", res.stderr or "") if part.strip())
    print(out)
    rec["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
    # land 在写门禁之前可能因分支已被合入而短路（"已完全合并，无需 land"）。那同样是
    # 「内容已进 main」的收口信号，不能因为少了落盘字样就把已落盘的分支退回 gate_fail。
    already_merged = "已完全合并" in out
    if res.returncode == 0 and ("已落盘并推送 origin" in out or already_merged):
        rec["status"] = "landed"
        _write_resolve_record(rec)
        proc_run(["git", "-C", str(REPO), "worktree", "remove", "--force", str(wt)],
                       capture_output=True, text=True)
        if already_merged:
            print(f"✓ {resolve_branch} 内容已全在 {MAIN}（无未落提交）；标记 landed，worktree 已回收。")
        else:
            print(f"✓ {resolve_branch} 已通过门禁并落盘；worktree 已回收，源分支 {rec['branch']} 未改动。")
        print(f"RESOLVE_RESULT branch={rec['branch']} outcome=landed")
        return 0
    # 人工验收未签不是可重试的瞬时门禁失败。写 waiting_human，让 daemon 停在
    # 人工闸口；worktree 保留，人签收后仍可显式 `resolve --finish <slug> --go`。
    waiting_human = "人工验收项未由人确认" in out
    rec["status"] = "waiting_human" if waiting_human else "gate_fail"
    rec["gate_output"] = out[-1500:]
    _write_resolve_record(rec)
    _write_resolve_task_md(rec)
    outcome = "waiting_human" if waiting_human else "gate_fail"
    print(f"× 门禁未通过：{resolve_branch} 留在 {wt}，已登记任务 {rec['slug']}（{outcome}）。")
    if waiting_human:
        print("  人工验收项未由人确认：机器不再重试；人签收后显式 resolve --finish --go。")
    else:
        print(f"  在该工作树修到过门禁，再 kgctl resolve --finish {rec['slug']} --go。")
    print(f"RESOLVE_RESULT branch={rec['branch']} outcome={outcome}")
    return res.returncode or 1


def _resolve_prepare(args) -> None:
    go = "--go" in args
    auto = "--auto" in args
    max_files, max_lines = RESOLVE_MAX_FILES, RESOLVE_MAX_LINES
    for i, a in enumerate(args):
        if a == "--max-files" and i + 1 < len(args):
            try:
                max_files = int(args[i + 1])
            except ValueError:
                pass
        if a == "--max-lines" and i + 1 < len(args):
            try:
                max_lines = int(args[i + 1])
            except ValueError:
                pass
    branch = None if auto else next((a for a in args if not a.startswith("--")), None)
    if branch and not branch.startswith(BRANCH_PREFIX):
        raise KgctlError(f"只允许 resolve {BRANCH_PREFIX}* 分支")
    oversize = []
    if branch:
        if not git("rev-parse", "--verify", branch):
            raise KgctlError(f"找不到分支 {branch}")
        if branch in _landed_resolve_branches():
            print(f"{branch} 已经 resolve 落盘过（见 ops/tasks/resolve.json），不重复拆。")
            return
        archived = _superseded_record_blocks_branch(branch)
        if archived:
            print(f"× {branch} 已在真相层归档为 superseded（{archived.get('commit') or 'commit 未记录'}），禁止重开。")
            if archived.get("summary"):
                print(f"  理由：{archived['summary']}")
            print(f"RESOLVE_RESULT branch={branch} outcome=settled")
            return
        burden = conflict_burden(branch)
        nf, nl = unlanded_diff_size(branch)
        if burden == 0:
            print(f"{branch} 其实能干净合并（merge-tree 无冲突文件）："
                  f"用 kgctl land {branch} 即可，不需要解冲突。")
            print(f"RESOLVE_RESULT branch={branch} outcome=clean")
            return
    else:
        cands, oversize = _pick_resolve_candidate(max_files, max_lines)
        if not cands:
            extra = f"，另有 {len(oversize)} 条冲突文件少但改动行数超闸门" if oversize else ""
            print(f"没有「冲突文件 <= {max_files} 且未落行数 <= {max_lines}」的冲突分支可拆{extra}。")
            print("  这些分支先 kgctl converge 收拢，或人工判断；不要一次把几十个文件塞给一个 agent。")
            return
        burden, nl, nf, branch = cands[0]
    conf = conflict_files(branch)
    print(f"→ {branch}：冲突文件 {len(conf)} 个（闸门 {max_files}），未落改动 {nl} 行（闸门 {max_lines}）")
    for f in conf[:12]:
        print(f"    {f}")
    if len(conf) > 12:
        print(f"    ... 共 {len(conf)} 个")
    if nl > max_lines:
        print(f"× 未落改动 {nl} 行超过闸门 {max_lines}：先收拢或人工判断，不自动拆。")
        print(f"RESOLVE_RESULT branch={branch} outcome=too_big")
        return
    if not go:
        print("预演结束。加 --go 会在 origin/main 上开一个 resolve worktree，把该分支合进来："
              "append-only JSONL 冲突自动行级并集，其余保留 marker 交给 agent；解完用 "
              "kgctl resolve --finish <slug> --go 走同一道门禁后落盘。")
        return
    if _lock_blocked():
        raise KgctlError(f"已有 land/port/converge/resolve 在进行（{LOCK}）")
    slug = _resolve_slug(branch)
    resolve_branch = _resolve_branch_name(slug)
    wt = _resolve_worktree_path(slug)
    committed_settled = _committed_settled_resolve_record(branch, slug)
    if committed_settled:
        print(f"× {branch} 已裁决（committed status={committed_settled.get('status')}），"
              f"工作树里的旧 needs_agent 不算，禁止重开。")
        print(f"RESOLVE_RESULT branch={branch} outcome=settled")
        return
    if git("rev-parse", "--verify", resolve_branch):
        # 这里曾经是死胡同：只要 codex/resolve-<slug> 存在就 blocked，
        # 而这条路只有两个出口（resolve --finish / --abandon），都需要一条
        # needs_agent 记录。孤儿分支（worktree 被回收、或登记丢了）两条路都进不去，
        # 于是每拍都挑中同一条分支、报同一个 blocked —— 冲突队列的数字永远不减，
        # 守护看起来「有在跑」实际原地踏步（2026-10-27 07:24、07:38 连续两拍实测）。
        # 现在自己接管：有 worktree 就把它登记回 needs_agent；没 worktree 就说明
        # 那份中间产物已经丢了，把自动挡自己生成的容器分支撤掉重来（源分支不动）。
        rec_orphan = _find_resolve_task(resolve_branch) or _find_resolve_task(slug)
        if rec_orphan:
            print(f"× {resolve_branch} 已在任务 {rec_orphan['slug']} 里"
                  f"（status={rec_orphan.get('status')}）。先 resolve --finish/--abandon 收口。")
            print(f"RESOLVE_RESULT branch={branch} outcome=blocked")
            return
        if wt.exists():
            _adopt_resolve_task(branch, resolve_branch, wt, conf)
            print(f"✓ 接管遗留任务：{resolve_branch} 的 worktree 还在，已登记为待解（needs_agent）。")
            print(f"RESOLVE_RESULT branch={branch} outcome=needs_agent")
            return
        orphan_head = git("rev-parse", "--verify", resolve_branch) or ""
        # 只在「这条容器分支里除了一次 wip 合并之外什么都没解」时才敢撤掉：
        # 如果树里已经没有冲突标记，说明有 worker 在里面真的解过（只是没走到
        # --finish），那是不可重建的劳动成果，绝不能被自动重拆抹掉。
        # 容器分支已经整条在 main 里（ahead=0）时，它只是历史残留：内容没有任何
        # 风险，删掉它不丢任何东西。这比「树里没 marker 就交回 land」更准——
        # land 对 ahead=0 的分支会直接说「已完全合并，无需 land」，什么也不会做，
        # 于是又一次卡回同一个 blocked（2026-10-27 实测 codex/resolve-hover-card-info-restore）。
        container_ahead, _cb = counts(resolve_branch)
        if container_ahead == 0:
            if _delete_resolve_container(resolve_branch, "已合入 main 的残留容器分支"):
                print(f"RESOLVE_RESULT branch={branch} outcome=blocked")
                return
            print(f"  撤掉残留容器分支 {resolve_branch}（ahead=0，内容已全在 {MAIN}），重新拆一条。")
            resolve_branch_exists = False
        else:
            resolve_branch_exists = True
        if resolve_branch_exists and not unresolved_marker_files(resolve_branch):
            print(f"× 遗留分支 {resolve_branch}（head={orphan_head[:8]}）树里没有冲突标记，"
                  f"说明已经有人解过但没有 --finish 收口。")
            print(f"  先 `python3 ops/kgctl.py land {resolve_branch}` 走门禁落盘，"
                  f"或确认可弃后手动 `git branch -D {resolve_branch}` 再重跑 resolve。")
            print(f"RESOLVE_RESULT branch={branch} outcome=blocked")
            return
        if resolve_branch_exists:
            if _delete_resolve_container(resolve_branch, "遗留容器分支"):
                print(f"RESOLVE_RESULT branch={branch} outcome=blocked")
                return
            print(f"  撤掉遗留容器分支 {resolve_branch}（原 head={orphan_head[:8]}，worktree 已不在；"
                  f"源分支 {branch} 未改动），重新拆一条。")
    if wt.exists():
        print(f"× {wt} 已存在但不是本命令登记的任务，跳过。")
        print(f"RESOLVE_RESULT branch={branch} outcome=blocked")
        return
    _align_main()
    base = git("rev-parse", f"origin/{MAIN}") or git("rev-parse", MAIN)
    add = proc_run(["git", "-C", str(REPO), "worktree", "add", "-b", resolve_branch,
                          str(wt), base], capture_output=True, text=True)
    if add.returncode != 0:
        raise KgctlError(f"建 worktree 失败：{(add.stdout + add.stderr).strip()[:400]}")
    _link_side_dirs(wt)
    rec = {
        "slug": slug, "branch": branch, "resolve_branch": resolve_branch, "worktree": str(wt),
        "base_main": base, "source_head": git("rev-parse", branch),
        "source_commits": unlanded_commits(branch),
        "created": time.strftime("%Y-%m-%d %H:%M:%S"),
        "updated": time.strftime("%Y-%m-%d %H:%M:%S"),
        "conflict_files": conf, "unresolved_files": [], "auto_resolved_jsonl": [],
        "status": "preparing",
    }
    merged = proc_run(["git", "-C", str(wt), "merge", "--no-ff", branch,
                             "-m", f"resolve: merge {branch}"], capture_output=True, text=True)
    if merged.returncode == 0:
        print("  merge ok：源分支能直接合进 main，进入落盘门禁。")
        return _resolve_land(rec, wt)
    unresolved = proc_run(["git", "-C", str(wt), "diff", "--name-only", "--diff-filter=U"],
                                capture_output=True, text=True).stdout.splitlines()
    auto = []
    for rel in unresolved:
        if rel.endswith(".jsonl"):
            _merge_jsonl_conflict(wt, rel)
            auto.append(rel)
    _stage_unmerged(wt, unresolved)
    commit = proc_run(["git", "-C", str(wt), "commit", "-m",
                             f"wip(resolve): merge {branch} into {resolve_branch}"
                             " (conflict markers kept)"], capture_output=True, text=True)
    if commit.returncode != 0:
        proc_run(["git", "-C", str(REPO), "worktree", "remove", "--force", str(wt)],
                       capture_output=True, text=True)
        proc_run(["git", "-C", str(REPO), "branch", "-D", resolve_branch],
                       capture_output=True, text=True)
        print(f"× 提交冲突合并失败，已回滚 {resolve_branch}："
              f"{(commit.stdout + commit.stderr).strip()[:300]}")
        print(f"RESOLVE_RESULT branch={branch} outcome=blocked")
        return
    remaining = [r for r in unresolved if r not in auto]
    rec.update({"conflict_files": unresolved, "unresolved_files": remaining,
                "auto_resolved_jsonl": auto})
    if remaining:
        rec["status"] = "needs_agent"
        _write_resolve_record(rec)
        _write_resolve_task_md(rec)
        print(f"  自动并集 {len(auto)} 个 JSONL；保留 {len(remaining)} 个 marker 待解。")
        print(f"  已登记任务 {slug}：worktree={wt}")
        print(f"  解完 marker 后跑：kgctl resolve --finish {slug} --go")
        print(f"RESOLVE_RESULT branch={branch} outcome=needs_agent")
        return
    print(f"  全部冲突已确定性解掉（{len(auto)} 个 JSONL 行级并集），进入落盘门禁。")
    return _resolve_land(rec, wt)


def _resolve_finish(target: str, go: bool) -> None:
    rec = _find_resolve_task(target)
    if not rec:
        archived = _find_superseded_resolve_task(target)
        if archived:
            print(f"× {archived.get('branch') or target} 已在真相层归档为 superseded"
                  f"（{archived.get('superseded_commit') or 'commit 未记录'}），"
                  "禁止 finish/落盘。")
            if archived.get("superseded_summary"):
                print(f"  理由：{archived['superseded_summary']}")
            return
        raise KgctlError(f"找不到进行中的 resolve 任务：{target}（用 kgctl resolve --list 看）")
    wt = Path(rec["worktree"])
    resolve_branch = rec["resolve_branch"]
    if not wt.exists():
        raise KgctlError(f"任务 {rec['slug']} 的 worktree 不存在：{wt}")
    unresolved = proc_run(["git", "-C", str(wt), "diff", "--name-only", "--diff-filter=U"],
                                capture_output=True, text=True).stdout.splitlines()
    if unresolved:
        print(f"× {len(unresolved)} 个文件仍是未合并状态，先解干净：{', '.join(unresolved[:6])}")
        return
    grep = proc_run(["git", "-C", str(wt), "grep", "-l", "-E", "^(<<<<<<<|>>>>>>>)"],
                          capture_output=True, text=True)
    markers = [x for x in grep.stdout.splitlines() if x.strip()]
    if markers:
        print(f"× 树里仍有 {len(markers)} 个文件带冲突标记，先解干净："
              f"{', '.join(m.strip() for m in markers[:6])}")
        return
    st = proc_run(["git", "-C", str(wt), "status", "--porcelain"],
                        capture_output=True, text=True).stdout.strip()
    if st:
        print(f"× worktree 还有未提交改动，先显式 add + commit：\n{st[:800]}")
        return
    print(f"→ {rec['slug']}（{resolve_branch}）已解干净，进入落盘门禁。")
    if not go:
        print("  加 --go 走 land 门禁并落盘。")
        return
    return _resolve_land(rec, wt)


def _resolve_abandon(target: str, go: bool, reason: str = "") -> None:
    rec = _find_resolve_task(target)
    if not rec:
        archived = _find_superseded_resolve_task(target)
        if archived:
            print(f"× {archived.get('branch') or target} 已在真相层归档为 superseded，"
                  "源分支保持不动，不再重复裁决。")
            return
        # 没有 open 任务也要能留痕放弃。冲突队列里真正解不动的是「超体量」分支：
        # 它们在 `resolve --go` 的闸门处（未落改动 > RESOLVE_MAX_LINES）就被拒绝，
        # 永远拿不到一条 open 记录，而「这条不该合」依然是必须写下来的决定——否则
        # 队列每轮都把同一条重新报出来，用户看到的是一个永远减不下去的数字。
        # 只接受完整 codex/ 分支名，并拒绝「已合并」「与 main 无冲突」这两种本该走
        # land/reap 的分支，避免把能落地的工作误标成放弃。
        branch = target if target.startswith(BRANCH_PREFIX) else ""
        if not branch:
            raise KgctlError(f"找不到进行中的 resolve 任务：{target}（用 kgctl resolve --list 看）")
        ahead, _behind = counts(branch)
        if ahead == 0:
            raise KgctlError(f"{branch} 已完全合并，无需 abandon（可用 kgctl reap --go 回收）。")
        conf = conflict_files(branch)
        if not conf:
            raise KgctlError(f"{branch} 与 {MAIN} 无冲突文件：应走 kgctl land {branch}，不要 abandon。")
        if not go:
            print(f"{branch}：没有进行中的 resolve 任务（属于「有冲突·未拆解」）。")
            print("  加 --go 会写一条 abandoned 决定：源分支原样不动，只是不再计入冲突队列；")
            print(f"  以后想重拆仍可显式 kgctl resolve {branch} --go。")
            return
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        rec = {
            "slug": _resolve_slug(branch),
            "branch": branch,
            "base_main": git("rev-parse", MAIN),
            "source_head": git("rev-parse", branch),
            "source_commits": [c for c in git("rev-list", f"{MAIN}..{branch}").splitlines() if c][:50],
            "conflict_files": conf,
            "unresolved_files": conf,
            "auto_resolved_jsonl": [],
            "created": stamp,
            "updated": stamp,
            "status": "abandoned",
        }
        if reason:
            rec["reason"] = reason
        _write_resolve_record(rec)
        print(f"已记录放弃决定（未合并）：{branch}，源分支保持不变，不再计入冲突队列。")
        if reason:
            print(f"  理由：{reason}")
        print(f"RESOLVE_RESULT branch={branch} outcome=abandoned")
        return
    wt = Path(rec["worktree"])
    resolve_branch = rec["resolve_branch"]
    print(f"放弃任务 {rec['slug']}：删 {resolve_branch} 与 {wt}，源分支 {rec['branch']} 原样不动。")
    if not go:
        print("  加 --go 执行。")
        return
    if wt.exists():
        proc_run(["git", "-C", str(REPO), "worktree", "remove", "--force", str(wt)],
                       capture_output=True, text=True)
    proc_run(["git", "-C", str(REPO), "branch", "-D", resolve_branch],
                   capture_output=True, text=True)
    rec["status"] = "abandoned"
    rec["updated"] = time.strftime("%Y-%m-%d %H:%M:%S")
    if reason:
        rec["reason"] = reason
    _write_resolve_record(rec)
    print("已放弃。")


def _resolve_list() -> None:
    tasks = load_resolve().get("tasks", [])
    open_tasks = _open_resolve_tasks()
    done = [t for t in tasks if t.get("status") == "landed"]
    archived = [t for t in tasks if t.get("status") == "superseded"]
    print("=== 冲突执行任务 ===")
    if not open_tasks:
        print("  没有进行中的任务。用 kgctl resolve --auto --go 把一条冲突分支拆成单个任务。")
    for t in open_tasks:
        uf = t.get("unresolved_files") or []
        print(f"  [{t.get('status')}] {t.get('slug')}  <- {t.get('branch')}")
        print(f"       worktree: {t.get('worktree')}")
        print(f"       待解 {len(uf)} 个：{', '.join(uf[:5])}{' ...' if len(uf) > 5 else ''}")
    if done:
        print(f"  （已落盘 {len(done)} 个：{', '.join(t.get('slug', '') for t in done[:6])}）")
    if archived:
        print(f"  （已归档/裁决 {len(archived)} 个：{', '.join(t.get('slug', '') for t in archived[:6])}）")


def cmd_resolve(args) -> None:
    """把一条轻冲突分支拆成「单个可执行任务」：直接落盘，或留一个待解工作树给 agent。

    冲突队列真正的堵点不是「要不要合」，而是 merge-tree 报冲突之后没有下一步——要么
    人肉开几十个分支，要么全塞进一个超级收拢。本命令给每条冲突分支一个独立、可验收、
    可回退的执行单元：在 origin/main 上开一个 resolve worktree，把源分支合进来；能被
    确定性解掉的冲突（append-only 的 .jsonl 行级并集）就地解掉，剩下的原样保留 marker
    写成任务书交给 agent。解完用 `kgctl resolve --finish <slug>` 走 land 的同一道门禁。

    安全约定：
      * 只在独立 worktree（`<state>-resolve-<slug>`）里操作，main 与源分支都不动；
      * 只自动解 append-only 的 .jsonl（行级并集），其余冲突一律保留 marker，不猜；
      * 落盘仍走 `kgctl land` 的完整门禁；不过就留在工作树里，绝不半成品进 main。
    """
    if not args or args[0] in ("-h", "--help"):
        print("用法: kgctl resolve --auto [--max-files N] [--max-lines N] [--go]")
        print("      kgctl resolve <分支> [--go]")
        print("      kgctl resolve --list")
        print("      kgctl resolve --finish <slug|分支> [--go]")
        print("      kgctl resolve --abandon <slug|分支> [--reason 理由] [--go]")
        return
    if "--list" in args:
        return _resolve_list()
    if "--finish" in args:
        i = args.index("--finish")
        target = args[i + 1] if i + 1 < len(args) else ""
        if not target:
            sys.exit("用法: kgctl resolve --finish <slug|分支> [--go]")
        return _resolve_finish(target, "--go" in args)
    if "--abandon" in args:
        i = args.index("--abandon")
        target = args[i + 1] if i + 1 < len(args) else ""
        if not target:
            sys.exit("用法: kgctl resolve --abandon <slug|分支> [--reason 理由] [--go]")
        reason = ""
        if "--reason" in args:
            j = args.index("--reason")
            reason = args[j + 1] if j + 1 < len(args) else ""
        return _resolve_abandon(target, "--go" in args, reason)
    return _resolve_prepare(args)


def cmd_land(args):
    if not args:
        sys.exit("用法: kgctl land <分支> [--dry]")
    branch, dry = args[0], "--dry" in args
    if not branch.startswith(BRANCH_PREFIX):
        sys.exit(f"只允许 land {BRANCH_PREFIX}* 分支")

    # 2026-11-29 现场：本地 main 引用滞后于 origin/main，旧预检拿本地 main 做
    # merge-tree，把一条对远端干净、只是与本地旧引用冲突的分支误判成 C 组冲突，
    # 还没走到 _align_main() 就拒绝 land。真实落盘目标是 origin/main，预检基准
    # 必须一致；没有远端引用时才退回本地 main。
    precheck_base, precheck_label = _land_precheck_base()
    ahead, behind = counts(branch, precheck_base)
    if ahead == 0:
        print(f"{branch} 相对 {precheck_label} 已完全合并，无需 land（可 kgctl reap --go）")
        return
    conf = conflict_files(branch, precheck_base)
    if conf:
        print(f"× {branch} 与 {precheck_label} 有 {len(conf)} 个冲突文件，拒绝自动 land：")
        for f in conf[:10]:
            print(f"    {f}")
        print("  这是需要归属裁决的信号（kgctl matrix 的 C 组）。")
        return
    markers = unresolved_marker_files(branch)
    if markers:
        print(f"× {branch} 的树里残留 {len(markers)} 个冲突标记文件，拒绝自动 land：")
        for f in markers[:10]:
            print(f"    {f}")
        print("  先在 convergence worktree 解干净并提交，再重新排队。")
        return

    # 2026-11-28 现场：origin 指向本机另一个非裸仓库，而 main 被那里的 worktree
    # 占着。旧实现要等 merge、门禁、台账都写完，push 五次后才报 checked out branch，
    # 于是留下看似已落盘、实际推不上去的进展/验收记录。这里在任何写操作前只读发现
    # 这个拓扑并 fail-closed；切分支、stash、reset 或改远端配置都必须由人授权。
    occupied = _local_remote_main_worktree_owner(REPO)
    if occupied:
        sys.exit(
            f"× 远端 origin 是本机仓库，且 {MAIN} 正被 worktree 占用：{occupied}\n"
            f"  为保护那里的在途工作，拒绝 land；未执行 merge、门禁或台账写入，"
            f"main 与源分支都未动。\n"
            f"  请先让该 worktree 切离 {MAIN}（在途改动先提交到独立分支），"
            f"或明确授权处理远端拓扑；自动挡不会切分支、reset、stash 或改 "
            f"receive.denyCurrentBranch。")

    print(f"→ {branch}: 相对 {precheck_label} {ahead} 提交、落后 {behind}、无冲突")
    print("  步骤：主干工作树 merge → 验证门禁 → 写进展/验收台账 → push origin/main → 同步 main")
    if dry:
        print("  （--dry：到此为止）")
        return

    if not _acquire_lock("land"):
        sys.exit(f"已有 land 在进行（{LOCK}）")
    OPS.mkdir(parents=True, exist_ok=True)
    clean_wt = None
    try:
        # Check the configured trunk before aligning refs or switching branches.
        # A shared checkout may hold unrelated user edits (for example
        # ops/tasks/conflict_burden.json). The clean one-shot worktree already
        # exists for this case, but _align_main()/reset_trunk_head() used to
        # attempt a checkout first and fail closed on those edits.
        trunk_before = _trunk_worktree()
        dirty_trunk = [line for line in trunk_status(trunk_before)
                       if not is_truth_path(line)
                       and not _is_zero_loss_noise(
                           line, _regenerable_head_paths(trunk_before))]
        if dirty_trunk:
            print(f"  ! 主干工作树有 {len(dirty_trunk)} 项非真相层改动，改用一次性干净落盘工作树")
            print("  " + "\n  ".join(dirty_trunk[:8])[:600])
            _align_main()
            pre = git("rev-parse", MAIN)
            clean_wt = _clean_land_worktree()
            wt = clean_wt
        else:
            _align_main()
            pre = git("rev-parse", MAIN)
            wt = trunk_before
        if not clean_wt:
            reset_trunk_head(wt)
        _mirror_truth_into_trunk(wt)
        head_regenerable = _regenerable_head_paths(wt)
        dirty = [line for line in trunk_status(wt)
                 if not is_truth_path(line)
                 and not _is_zero_loss_noise(line, head_regenerable)]
        if dirty:
            print(f"× 主干工作树有非真相层改动，拒绝 land：{wt}")
            print("\n".join(dirty[:20])[:800])
            sys.exit(1)
        sync_trunk_truth(wt, "sync state before landing")
        pm_ok, pm_result = _pm_gate_for_branch(REPO, branch)
        if not pm_ok:
            print("× PM 产品决策门未通过，未执行主干 merge，源分支与 main 不动：")
            print(json.dumps(pm_result, ensure_ascii=False, indent=2)[:3000])
            sys.exit(1)
        print("  PM 产品决策门 ok")
        m = proc_run(["git", "-C", str(wt), "merge", "--no-ff", branch,
                            "-m", f"train: merge {branch}"], capture_output=True, text=True)
        if m.returncode != 0:
            if not _resolve_truth_merge(wt):
                proc_run(["git", "-C", str(wt), "merge", "--abort"],
                               capture_output=True, text=True)
                print("× 合并失败，已丢弃：", m.stderr.strip()[:300])
                sys.exit(1)
            print("  合并的冲突全部属于真相层，已按台账规则自动解后继续")
        print("  merge ok（main 未动）")
        gate_ok, gate_results, gate_out = _run_verify_gates(wt, pre)
        print(f"  验证门禁 {'ok' if gate_ok else '× 失败 → 丢弃，main 不动'}")
        if not gate_ok:
            # Show the failing gate from the beginning: selftest prints its
            # assertion near the end, but earlier gates/commands and the first
            # error matter when several checks run in one land attempt.
            print(gate_out[:4000])
            if len(gate_out) > 4000:
                print("  ... [门禁输出截断，完整结果见验收台账]")
            print(f"  main 仍是 {pre[:10]}，源分支 {branch} 未受影响")
            sys.exit(1)
        merge_commit = proc_run(["git", "-C", str(wt), "rev-parse", "HEAD"],
                                      capture_output=True, text=True).stdout.strip()
        manifest = _land_manifest(wt, branch, merge_commit, pre)
        _record_land_progress(wt, branch, merge_commit, gate_results, manifest, pre)
        pushed = _push_main_with_offline_fallback(wt)
        if pushed:
            print("  " + pushed.replace("\n", "\n  "))
        new = proc_run(["git", "-C", str(wt), "rev-parse", "HEAD"],
                             capture_output=True, text=True).stdout.strip()
        # 并发下不用 CAS 从旧 pre 推进（会撞 cannot lock ref）；push 已成功，以
        # origin/main 为准对齐本地引用，避免把已落盘误判成失败。
        aligned = _align_main_ref_to_origin(new)
        if not _origin_contains(new):
            raise RuntimeError(
                f"push 返回成功，但 origin/{MAIN} 不包含落盘提交 {new[:10]}；"
                "拒绝输出已落盘，请检查是否有并发强推")
        print(f"  main 推进 {pre[:8]} → {aligned[:8]}"
              f"（{branch} 已落盘并推送 origin，且已确认包含于 origin/{MAIN}）")
    finally:
        _release_lock()


def cmd_sync(args):
    branch = args[0] if args else None
    wts = worktree_map()
    print("前提：先让持有该 worktree 的会话停下；本命令不改运行中的会话，只打动作清单。")
    if not branch:
        stale = [b for b in codex_branches() if counts(b)[1] > 50]
        print(f"落后 main > 50 的分支共 {len(stale)} 个（前 12）：")
        for b in sorted(stale, key=lambda x: -counts(x)[1])[:12]:
            print(f"   behind={counts(b)[1]:4d}  {b:44s} wt={wts.get(b,'')}")
        print("\n用法：kgctl sync <分支>")
        return
    wt = wts.get(branch)
    if not wt:
        sys.exit(f"{branch} 没有 worktree")
    print(f"\n在 {wt} 里依次执行：")
    for cmd in ["git fetch origin",
                "git merge --no-edit origin/main   # 或 git rebase origin/main",
                ((CFG.get("build") or {}).get("cmd") or "npm run build"),
                f"cd {REPO} && python3 ops/kgctl.py land {branch}"]:
        print(f"  {cmd}")


# ---------------------------------------------------------------- 一屏 / 看板

def cmd_status(args):
    rows = scan()
    unrouted = total = 0
    if INBOX.exists():
        for line in INBOX.open():
            total += 1
            try:
                if not json.loads(line).get("routed"):
                    unrouted += 1
            except Exception:
                pass
    print("=== 自动挡一屏 ===")
    health = binding_health()
    print(binding_line(health))
    try:
        import control_state
        _ctrl = control_state.load()
    except Exception:
        _ctrl = {}
    print(liveness_line(daemon_liveness(REPO), _ctrl.get("daemon_enabled")))
    print(f"状态根         {REPO}")
    print(f"共享检出       {SHARED}（只读诊断，不当账本）")
    print(f"主干           {MAIN} @ {git('log','-1','--format=%h %s',MAIN)[:56]}")
    print(f"唯一入口       待路由 {unrouted} / 累计 {total} 条")
    # 判不清归属的投稿不写进任何项目账本，只进全局待路由箱。**必须在这里露面**：
    # 一条需求如果既不在项目账本里、也不在面板上，就等于丢了。
    try:
        _backlog_path = project_router.routing_inbox_path()
        _backlog = (project_router.pending_routing_records(_backlog_path)
                    if _backlog_path.exists() else [])
    except Exception:
        _backlog, _backlog_path = [], None
    if _backlog:
        print(f"全局待路由箱   {len(_backlog)} 条待复核（未写进任何项目账本）：{_backlog_path}")
        for _item in _backlog[-3:]:
            _r = _item["record"]
            print(f"  ├ [{str(_r.get('ts',''))[-11:]}] {str(_r.get('text',''))[:60]}")
        print("  └ 指派：kgctl route-inbox 查看指纹；确认后 --fingerprint <指纹> --project <项目名> --go")
    try:
        _registered = project_router.load_registry()
    except Exception:
        _registered = []
    if _registered:
        _names = "、".join(p["name"] for p in _registered[:6])
        print(f"已注册项目     {len(_registered)} 个（{_names}）")
    print(f"codex 分支     {len(rows)}")
    print(f"  ├ 已合并可回收 {sum(1 for r in rows if r['kind']=='MERGED')}")
    _status_acc = _acceptance_by_lane()
    print(f"  ├ 可入队落盘   {sum(1 for r in rows if row_is_landable(r, _status_acc))}")
    print(f"  ├ 门禁暂缓     {sum(1 for r in rows if row_is_gate_paused(r, _status_acc))}")
    print(f"  ├ 0文件待归档  {sum(1 for r in rows if row_is_empty_candidate(r))}")
    print(f"  ├ 有冲突需裁决 {sum(1 for r in rows if r['kind']=='CONFLICT')}")
    unresolved_count = sum(1 for r in rows if r["kind"] == "UNRESOLVED")
    settled_count = sum(1 for r in rows if r["kind"] == "SETTLED")
    if settled_count:
        print(f"  ├ 残留冲突标记 {unresolved_count}")
        print(f"  └ 已裁决/已归档 {settled_count}（不再计入在途）")
    else:
        print(f"  └ 残留冲突标记 {unresolved_count}")
    groups = conflict_groups(rows)
    print(f"冲突收拢族     {len(groups)} 个（可把冲突分支收成 convergence 任务）")
    conflicts = [r for r in rows if r["kind"] == "CONFLICT"]
    if conflicts:
        bmap = conflict_burden_map(rows, persist=False)
        burden = sorted((bmap.get(r["branch"], r["nfiles"]), r["branch"]) for r in conflicts)
        light = [b for n, b in burden if n <= 8]
        print(f"冲突可解度     {len(light)}/{len(conflicts)} 支只需解 <=8 个冲突文件"
              f"（最轻 {burden[0][0]} 个：{burden[0][1]}）")
    open_tasks = _open_resolve_tasks()
    if open_tasks:
        print(f"冲突执行任务   {len(open_tasks)} 个待解（kgctl resolve --list）")
    wts = worktree_map()
    branch_stats = branch_index()
    if branch_stats is None:
        behind50 = [b for b in codex_branches() if counts(b)[1] > 50]
    else:
        behind50 = [b for b, meta in branch_stats.items()
                    if b.startswith(BRANCH_PREFIX) and meta.get('behind', 0) > 50]
    print(f"worktree       {len(wts)} 个（其中落后 main >50 的分支 {len(behind50)} 条）")
    shared_dirty = [l for l in proc_run(
        ["git", "-C", str(SHARED), "status", "--porcelain", "--untracked-files=no"],
        capture_output=True, text=True).stdout.split("\n") if l.strip()]
    print(f"共享检出脏度   {len(shared_dirty)} 项（已跟踪）")
    pending_truth = int(git("rev-list", "--count", f"origin/{MAIN}..HEAD") or 0)
    print(f"真相层待推送   {pending_truth} 条提交")
    print(f"驾驶舱         {DASHBOARD}（kgctl dash --open）")


def cmd_board(args):
    rows = scan()
    lines = ["# 控制台（自动生成，勿手改）", "",
             f"生成时间 {time.strftime('%Y-%m-%d %H:%M:%S')}",
             f"主干 `{MAIN}` @ `{git('log','-1','--format=%h %s',MAIN)}`", "",
             "| 状态 | 分支 | 领先 | 落后 | 冲突文件 | 标题 |", "|---|---|---:|---:|---:|---|"]
    for r in sorted(rows, key=lambda x: (x["kind"], -x["ahead"])):
        lines.append(f"| {r['kind']} | `{r['branch']}` | {r['ahead']} | {r['behind']} | "
                     f"{len(r['conflicts'])} | {r['subject']} |")
    BOARD.write_text("\n".join(lines) + "\n")
    print(f"已写出 {BOARD.relative_to(REPO)}（{len(rows)} 行）")


def _truthctl_supports(path: Path, command: str) -> bool:
    """只读判断某个 truthctl 是否注册了子命令，不导入它、不执行它。"""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return False
    return ("'%s':" % command) in text or ('"%s":' % command) in text


# `synthesize` 在本版里不只生成 PRODUCT_MAINLINE，还负责刷新 PROJECT_CONSTITUTION。
# 绑定状态根常带着比插件旧的 truthctl；若继续「项目优先」，tick 会静默跳过宪法页。
# 这里只对明确有新增能力的子命令做能力探测，普通 route/snapshot 仍保持项目优先。
_TRUTH_SUBCOMMAND_CAPABILITIES = {
    "synthesize": "constitution",
    "constitution": "constitution",
}


def _truthctl_path(root: Path | None = None, required_command: str | None = None) -> Path:
    """Find the project truthctl first, then fall back to the bundled runtime.

    A project ledger may be newer than the immutable plugin release. Calling the
    bundled copy there can allocate duplicate IDs and miss current repair rules.
    When a caller needs a command the project copy does not register, pick the
    first candidate that actually has it instead of silently losing the page.
    """
    roots = ([root] if root is not None else
             [REPO, CODE_ROOT, central_config.trunk_dir(REPO, CFG), RUNTIME_OPS])
    seen = set()
    candidates = []
    for base in roots:
        if base is None:
            continue
        candidate = Path(base) / "ops" / "truthctl.py"
        key = str(candidate)
        if key in seen:
            continue
        seen.add(key)
        if candidate.is_file():
            candidates.append(candidate)
    if not candidates:
        raise FileNotFoundError("找不到 ops/truthctl.py；请先同步 main 或设置 KG_TRUNK")
    if required_command:
        for candidate in candidates:
            if _truthctl_supports(candidate, required_command):
                return candidate
    return candidates[0]

def _truth(sub, *extra):
    """Delegate a truth-layer subcommand through the same entrypoint.

    KG_REPO 必须显式传给子进程：truthctl 若自己再解析一次状态根，就可能解析到另一个
    worktree，「kgctl 说 10 条待路由、tick 说没有待路由」的分叉又会回来。
    """
    path = _truthctl_path(
        required_command=_TRUTH_SUBCOMMAND_CAPABILITIES.get(sub))
    env = os.environ.copy()
    env["KG_REPO"] = str(REPO)
    res = proc_run([sys.executable, str(path), sub, *extra],
                   cwd=str(path.parent.parent), env=env,
                   capture_output=True, text=True)
    if res.stdout:
        sys.stdout.write(res.stdout)
        sys.stdout.flush()
    if res.stderr:
        sys.stderr.write(res.stderr)
        sys.stderr.flush()
    return res.returncode


def _relay_route_to_project(target_root, route) -> bool:
    """把一条已归属别的项目的投稿，在**那个项目里**当场归类。

    为什么要接力（2026-11-16）：早先 `intake` 遇到「属于别的项目」只把记录写进目标
    `inbox.jsonl` 就返回，指望「那个项目自己的守护」接手分类。但守护是**全局单例**，
    只认一个状态根（`KG_REPO` 或插件 `.mcp.json`），本机也已经停着没跑；于是这条需求
    既不在任何项目的看板上、也没人分类，永远停在「待路由」——路由只做了一半。

    这里只跑 `truthctl route --go`（写目标项目自己的泳道 + 问题台账 + 回写 routed），
    不 land、不 merge、不碰代码，也不动当前绑定项目的任何账本。失败不抛：记录已经
    落进目标 inbox，下轮仍会被接住，但要如实报出来。
    """
    if target_root is None or route is None:
        return False
    target_root = Path(target_root)
    try:
        if target_root.resolve() == REPO.resolve():
            return False
    except OSError:
        pass
    # 目标项目自带 truthctl 就用它那份（可能比插件新），否则回退到插件运行时这一份
    # ——自包含安装下项目里根本没有 ops/ 运行时代码。KG_REPO 显式指到目标项目，
    # 让账本落到它自己的 truth/ 里。
    own = target_root / "ops" / "truthctl.py"
    path = own if own.is_file() else (RUNTIME_OPS / "truthctl.py")
    if not path.is_file():
        print(f"  ! 接力跳过：找不到 truthctl（{path}）", flush=True)
        return False
    env = os.environ.copy()
    env["KG_REPO"] = str(target_root)
    # 目标项目的落盘主干不一定是当前绑定的那个；交给它自己的配置去解析。
    env.pop("KG_TRUNK", None)
    out = proc_run([sys.executable, str(path), "route", "--go"],
                   cwd=str(target_root), env=env,
                   capture_output=True, text=True)
    text = (out.stdout or "") + (out.stderr or "")
    for line in text.strip().splitlines():
        if line.strip():
            print("  " + line, flush=True)
    if out.returncode != 0:
        print(f"  ! 接力归类没跑通（exit {out.returncode}）；记录已在目标 inbox，"
              "下次 tick 会再接一次。", flush=True)
        return False
    return True


def cmd_next(args):
    _truth("next")


def _restore_truth_keep_files_from_origin() -> None:
    """tick/intake 前恢复必须保留的真相证据，并拒绝远端伪快照。

    远端确实不存在时不伪造文件；远端如果本身已被污染成伪快照，也不能把它写回
    本地，必须停止并保留真实字节。
    """
    fetched = proc_run(["git", "-C", str(REPO), "fetch", "origin", MAIN],
                             capture_output=True, text=True)
    if fetched.returncode != 0:
        print(f"  保护证据恢复失败：fetch origin/{MAIN} 失败")
        return
    rel = "ops/truth/benchmark-contract-report.json"
    remote_sha = _remote_benchmark_sha()
    if remote_sha and remote_sha != TRUTH_BENCHMARK_REAL_HASH:
        print(
            f"  × 远端保护证据本身已被污染：{rel} "
            f"remote={remote_sha[:10]} != {TRUTH_BENCHMARK_REAL_HASH[:10]}"
        )
        if _ensure_truth_baselines(REPO):
            print("  已保留本地真实 36 题基线并停止 tick/intake/truth-replay")
        sys.exit("× 稳定性基准远端污染，拒绝 tick/intake/truth-replay，不传播伪快照")
    restored = []
    for rel in TRUTH_KEEP_IF_BASELINE_MISSING:
        blob = proc_run(["git", "-C", str(REPO), "show", f"origin/{MAIN}:{rel}"],
                              capture_output=True, text=True)
        if blob.returncode != 0 or not blob.stdout:
            continue
        target = REPO / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(blob.stdout, encoding="utf-8")
        restored.append(rel)
    if restored:
        print(f"  已从 origin/{MAIN} 恢复 {len(restored)} 个保护证据文件")
    if not _ensure_truth_baselines(REPO):
        sys.exit("× 稳定性基准保护失败，停止 tick/intake/truth-replay，不推送可能被污染的真相层")


def _stage(n: int, label: str) -> None:
    """打印阶段号 + 开始时间。

    tick 被上层超时杀掉时（实测 2026-10-15 22:19 那一轮挂了 1800s 被杀），日志里最后
    一个时间戳就是卡住的位置；旧实现八个阶段共用固定文案，超时后完全无法定位。
    """
    print("\n[%d/8] %s  (%s)" % (n, label, time.strftime("%H:%M:%S")), flush=True)


def cmd_tick(args):
    """自动挡主循环：输入归一 -> 真相刷新 -> 冲突收拢 -> 看板/上下文 -> 落盘状态。"""
    _restore_truth_keep_files_from_origin()
    _stage(1, "route inbox")
    _truth("route", "--go")
    _stage(2, "refresh project status")
    _truth("snapshot")
    _stage(3, "synthesize product mainline")
    # 常驻自追踪每拍都会到这里。内容没变时不重写生成时间，避免共享主干被
    # 「看起来更新了、实际什么都没发生」的假进展反复弄脏。
    _truth("synthesize", "--if-changed")

    if os.environ.get("KG_TICK_LIGHT") == "1":
        rows = []
        print("  (light tick: 跳过全量分支 merge-tree 扫描)")
    else:
        rows = scan()
        acc = _acceptance_by_lane()
        print("  merged=%d clean=%d gate_paused=%d empty=%d conflict=%d unresolved=%d" % (
            sum(1 for r in rows if r["kind"] == "MERGED"),
            sum(1 for r in rows if row_is_landable(r, acc)),
            sum(1 for r in rows if row_is_gate_paused(r, acc)),
            sum(1 for r in rows if row_is_empty_candidate(r)),
            sum(1 for r in rows if r["kind"] == "CONFLICT"),
            sum(1 for r in rows if r["kind"] == "UNRESOLVED")))

    _stage(4, "consolidate conflict families")
    if "--no-converge" not in args:
        cmd_converge(["--go", "--limit", "8"])
    else:
        print("  （--no-converge：跳过）")

    _stage(5, "refresh board + dashboard")
    if os.environ.get("KG_TICK_LIGHT") == "1":
        print("  (light tick: 跳过 CONTROL_BOARD/CONTROL_PLANE 渲染)")
    else:
        cmd_board([])
        cmd_dash([])

    _stage(6, "write context packs for next tasks")
    if os.environ.get("KG_TICK_LIGHT") != "1":
        rows = scan()
    branches = [r["branch"] for r in rows if row_is_landable(r, _acceptance_by_lane())][:20]
    branches += [g.get("branch") for g in load_convergence().get("groups", [])[:20]
                 if g.get("branch")]
    if branches:
        cmd_context(branches)
    else:
        print("  没有待执行分支，跳过")

    _stage(7, "commit + push truth state")
    sync_and_push_truth_state("sync from tick")
    _stage(8, "what to do next")
    _truth("next")


def cmd_doctor(args):
    """体检：把「会悄悄变坏」的东西查出来，而不是等人肉感觉到不对劲。

    三项，全部只读、fail-open（任何一项取不到就打印「取不到」，绝不让体检本身报错）：

      ① automation 漂移 —— 心跳类 config 里 prompt 写的频次与 rrule 是否一致。
         事故：prompt 写「每 30 分钟一拍」，rrule 写 INTERVAL=10，模型拿这个矛盾给自己开脱。
      ② 真相层矛盾   —— 已 verified 的验收项，其关键词是否还出现在方向文件的
         「未跑/未验证/待办」表述里。事故：A-0085 已 exit 0，mainline.json 仍写「网页 live 未跑」。
      ③ 长驻窗口预算 —— 每个挂 automation 的线程的 rollout 体量 / 累计 token /
         最近一轮 input 是否已进入「越长越懒」区间。
    """
    problems: list[str] = []
    INFOS: list[str] = []
    import control_state  # noqa: F401  (doctor ④ 需要用户级开关)

    # ⓪ 安装绑定：装的是一份、账本落在哪是另一份；两者断开时其他检查都可能假绿。
    h = binding_health()
    if h.get("status") == "broken":
        for p in h.get("problems") or ["原因未知"]:
            problems.append("⓪ 安装绑定失效：" + p)
        INFOS.append("⓪ 安装绑定：失效（" + str(h.get("repo") or "未绑定") + "）")
    elif h.get("status") == "ok":
        INFOS.append("⓪ 安装绑定：正常（" + str(h.get("repo")) + "）")
    else:
        INFOS.append("⓪ 安装绑定：传统布局（无 .mcp.json，跳过）")

    # ④ 常驻守护进程：开关可以显示「开」，而进程早就不在了。
    # 这类静默死亡此前只有面板看得到，CLI 诊断面从头到尾不提，用户就
    # 会以为「装了=在跑」。
    try:
        _ctrl = control_state.load()
    except Exception:
        _ctrl = {}
    _live = daemon_liveness(REPO)
    _lp = liveness_problem(_live, _ctrl.get("daemon_enabled"))
    if _lp:
        problems.append(_lp)
    INFOS.append("④ 常驻守护进程：" + {
        "running": "在跑（pid %s）" % _live.get("pid"),
        "loaded_not_running": "未起来（job 在但无 pid）",
        "not_installed": "未安装",
    }.get(_live.get("status"), "看不清"))

    # ⑤ 真相同步闸门：陈旧 index.lock 会让 tick 的 `[7/8] git add` 每拍失败，而
    # 旧实现不看返回码 —— 真相层静默空转、面板全绿。这条只读地把锁的状态说出来。
    try:
        _locks = index_lock_state(REPO)
    except Exception as exc:
        _locks = {"present": True, "blocked": True,
                  "reason": f"索引锁探针失败（{type(exc).__name__}: {exc}）——体检工具自己坏了"}
    if not _locks.get("present"):
        INFOS.append("⑤ 真相同步闸门：无 index.lock，可正常暂存")
    elif _locks.get("holders"):
        INFOS.append("⑤ 真相同步闸门：git 正在持有 index.lock（正常短暂状态）")
    elif _locks.get("blocked"):
        problems.append("⑤ 真相同步被 index.lock 挡住：" + str(_locks.get("reason")))
        INFOS.append("⑤ 真相同步闸门：被陈旧/未知 index.lock 挡住")
    else:
        INFOS.append("⑤ 真相同步闸门：index.lock 陈旧可隔离（"
                     f"{_locks.get('age')}s 未动）")

    # ① automation 漂移
    auto_root = Path.home() / ".codex" / "automations"
    if not auto_root.exists():
        INFOS.append("① automation：取不到 ~/.codex/automations（跳过）")
    else:
        checked = 0
        for cfg in sorted(auto_root.glob("*/automation.toml")):
            try:
                text = cfg.read_text()
            except Exception:
                continue
            checked += 1
            rrule = ""
            m = re.search(r'^rrule\s*=\s*"([^"]+)"', text, re.M)
            if m:
                rrule = m.group(1)
            mins = None
            mm = re.search(r"INTERVAL=(\d+)", rrule)
            if mm and "MINUTELY" in rrule:
                mins = int(mm.group(1))
            elif "DAILY" in rrule:
                mins = -1  # 日级，不做分钟比对
            # prompt 里声明的「每 N 分钟一拍」
            pm = re.search(r"每\s*(\d+)\s*分钟", text)
            if mins and mins > 0 and pm and int(pm.group(1)) != mins:
                problems.append(
                    f"① {cfg.parent.name}：prompt 写「每 {pm.group(1)} 分钟」，"
                    f"rrule 是 {mins} 分钟 —— 文字与字段矛盾，模型会拿它给自己开脱")
        INFOS.append(f"① automation：检查 {checked} 个心跳配置，"
                     f"漂移 {sum(1 for p in problems if p.startswith('①'))} 处")

    # ② 真相层矛盾：verified 的验收项 vs 方向文件里的否定表述
    acc_path = REPO / "ops" / "truth" / "acceptance.jsonl"
    ml_path = REPO / "ops" / "truth" / "mainline.json"
    try:
        acc = list(latest_by_id(read_jsonl(acc_path)).values())
        ml_text = ml_path.read_text()
    except Exception:
        acc, ml_text = [], ""
    if not acc or not ml_text:
        INFOS.append("② 真相层：取不到验收台账或方向文件（跳过）")
    else:
        NEG = ("未跑", "未验证", "未实测", "unverified", "待跑", "尚未")
        conflicts = 0
        verified = [r for r in acc if r.get("status") == "verified"]
        for rec in verified:
            lane = str(rec.get("lane") or "")
            slug = re.sub(r"^codex/", "", lane).lower()
            key = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", slug)
            if len(key) < 6:
                continue
            # 该验收项的关键词是否出现在方向文件的否定句里
            for sent in re.split(r"[。；\n]", ml_text):
                if any(n in sent for n in NEG) and key[:12] in re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", sent.lower()):
                    problems.append(
                        f"② {rec.get('id')} 已 verified（lane={lane}），但方向文件里仍有否定表述："
                        f"「{sent.strip()[:70]}」")
                    conflicts += 1
                    break
        INFOS.append(f"② 真相层：{len(verified)} 条已机器验收，疑似矛盾 {conflicts} 条")

    # ③ 长驻窗口预算
    db = Path.home() / ".codex" / "state_5.sqlite"
    if not auto_root.exists() or not db.exists():
        INFOS.append("③ 窗口预算：取不到 automations 或 codex 状态库（跳过）")
    else:
        targets = {}
        for cfg in sorted(auto_root.glob("*/automation.toml")):
            try:
                t = cfg.read_text()
            except Exception:
                continue
            tm = re.search(r'^target_thread_id\s*=\s*"([^"]+)"', t, re.M)
            if tm:
                targets[cfg.parent.name] = tm.group(1)
        probed = 0
        for name, tid in targets.items():
            # 关键：这里**不能**用 except: continue 静默跳过。
            # 探针自己坏掉时若静默变成「没发现问题」，就是全盘假阴性
            # （本节第一版正是如此：sqlite3 未导入 → NameError 被吞 → 体检报「一切正常」）。
            try:
                c = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
                row = c.execute("select rollout_path, tokens_used from threads where id=?",
                                (tid,)).fetchone()
                c.close()
            except Exception as exc:
                problems.append(f"③ {name}：窗口预算探针失败（{type(exc).__name__}: {exc}）"
                                "——这说明体检工具自己坏了，不是窗口没问题")
                continue
            probed += 1
            if not row:
                INFOS.append(f"③ {name}：线程 {tid[:8]} 在状态库里找不到（可能已归档）")
                continue
            rp, tk = row
            mb = None
            try:
                mb = round(os.path.getsize(rp) / 1e6, 1)
            except Exception:
                pass
            badge = ""
            if mb and mb > 80:
                badge = " ⚠️ 体量已大"
            if (tk or 0) > 150_000_000:
                badge += " ⚠️ 累计 token 已高"
            INFOS.append(f"③ {name}：rollout {mb}MB，累计 {round((tk or 0)/1e6,1)}M token{badge}")
            if badge:
                problems.append(f"③ {name}：窗口 {tid[:8]} 已进入退化区间（{mb}MB / "
                                f"{round((tk or 0)/1e6,1)}M token）→ 建议换新窗口并改 target_thread_id")
        if probed == 0 and targets:
            problems.append("③ 窗口预算：一个线程都没探测成功——探针失效，别把「无输出」当正常")

    print("=== 自动挡体检 ===")
    if not looks_like_state_root(REPO):
        print(f"  × 编排状态根不可用：{REPO}")
        print(f"    （需要 {REPO}/ops/tasks 与 {REPO}/ops/truth 同时存在；"
              "自动挡现在无法落账）")
    for line in INFOS:
        print("  " + line)
    print()
    skipped = sum(1 for line in INFOS if "跳过" in line)
    if not INFOS:
        print("× 三项全部无法执行——不是「没问题」，是体检没跑起来。请检查路径与依赖。")
        return 1
    if skipped == len(INFOS):
        print(f"× {skipped} 项全部跳过（路径或依赖取不到）——这不是「没问题」，"
              "是体检没跑起来。别把它当成绿灯。")
        return 1
    if problems:
        print(f"发现 {len(problems)} 个需要处理的项：")
        for p in problems:
            print("  × " + p)
        print("\n（体检只读。轮换用 ops/cockpit_rotate.py；委派用 ops/DELEGATION_TEMPLATE.md）")
    else:
        note = f"（其中 {skipped} 项因取不到而跳过，结论不完整）" if skipped else ""
        print("没有发现问题：automation 无漂移、真相层无矛盾、窗口预算正常。" + note)
    return 1 if problems else 0


CMDS = {"inbox": cmd_inbox, "intake": cmd_intake, "route": cmd_route,
        "route-preview": cmd_route_preview, "route-inbox": cmd_route_inbox,
        "suggest": cmd_suggest,
        "projects": cmd_projects,
        "matrix": cmd_matrix, "queue": cmd_queue, "gate": cmd_gate, "converge": cmd_converge,
        "replan": cmd_replan,
        "context": cmd_context, "dash": cmd_dash,
        "clash": cmd_clash, "reap": cmd_reap, "land": cmd_land, "supersede": cmd_supersede,
        "port": cmd_port, "resolve": cmd_resolve, "sync": cmd_sync,
        "doctor": cmd_doctor,
        "status": cmd_status, "board": cmd_board, "next": cmd_next, "tick": cmd_tick}

if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in CMDS:
        print(__doc__)
        print("命令：" + " | ".join(CMDS))
        sys.exit(1)
    # doctor 用退出码报告「有待处理项」（便于 cron / 看门狗据此报警）：
    # 只有显式返回 int 才作为进程退出码；返回 None 一律当 0。
    # 注意：命令内部的用法提示（sys.exit("用法: ...")）本来就会以非 0 退出，
    # 这是原有行为，不在这里改写。
    try:
        _rc = CMDS[sys.argv[1]](sys.argv[2:])
    except KgctlError as exc:
        # 库函数不再用 sys.exit 终止进程：错误在 CLI 边界翻译成「stderr + 退出码」，
        # 同进程调用者（selftest 等）因此能跑到自己的断言，CLI 对外行为不变。
        print(str(exc), file=sys.stderr)
        sys.exit(exc.code or 1)
    sys.exit(_rc if isinstance(_rc, int) else 0)
