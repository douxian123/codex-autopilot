#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""central_daemon —— 自动挡的常驻执行器（安全子集 v1，stdlib only）。

为什么需要它
------------
`kgctl tick` / `kgctl land` 已经把「路由散需求 + 串行落盘」变成命令，但它们只在
有人敲、有会话开着的时候才跑。关掉 Codex，能干净合并的分支不会自己往前走，散落的
需求也不会自己归位 —— 每一步都还得人肉 check。常驻版解决的就是这一件事：没有会话
时也按固定节奏把**安全的工作**推进掉，只在真正需要人拍板时才打扰用户。

安全子集（硬编码，不可关）
  * 只 land `kgctl queue` 列出的 CLEAN 分支（与 main 无冲突，且树里没有残留
    conflict markers）。真正的语义冲突**不自动合**：冲突不丢给你逐条裁决，而是由
    `tick` 里的 `kgctl converge` 收拢成少数几个 convergence 任务（保留 markers），
    交给一个 agent 逐族解干净。
  * 归档与移植（`auto_port`，默认关闭）：`supersede` 只把「独有内容已全部在
    main」的分支标记为重复（只写台账、不动代码、不动源分支）；`port` 只把「只差
    1..N 个提交」的冲突分支 cherry-pick 到当前 main，任何文本冲突即整体 abort，
    成功也仍走同一道 build 门禁。两者都不猜语义、都不删数据；移植失败的分支记进
    `port_blocked`，之后不再重复尝试。要在项目里打开，写
    `ops/central.config.json` 的 `{"auto_port": {"enabled": true, "max_unlanded": 2}}`。
  * 冲突拆分（`auto_resolve`，默认开启）：每周期挑一条「冲突文件少、未落改动小」的
    冲突分支，在独立 worktree 里合并；append-only 的 `.jsonl` 冲突就地做行级并集，
    其余保留 marker 写成任务书（`ops/tasks/resolve/<slug>.md`），交给 agent 解开后走
    同一道 land 门禁。不改 main、不改源分支；拆不动 / 门禁没过的分支记进
    `resolve_blocked`，之后不再重复拆。要关就写
    `{"auto_resolve": {"enabled": false}}`，或用 `max_files` / `max_lines` 收紧闸门。
  * 每个分支仍走 `kgctl land` 的全部护栏：真实 build 门禁、origin/main 对齐、
    失败即丢弃、从不 force push。
  * 单实例锁 + 复用 kgctl 自己的 land 锁：不会和手动 land 抢。
  * 一次只 land 一个，落一个重算一次队列；每轮有上限，不让守护进程长时间持锁。
  * 通知去重：状态没变化就静默。

常驻 vs 非常驻
--------------
非常驻（原来的形态）：有会话时由 agent 触发 tick / land，关掉会话就停。
常驻（本进程）：launchd 守护，`--interval` 分钟一个周期，无人值守。

边界
----
本进程不做冲突的最终裁决（只把冲突收拢成族、不替谁决定对错）、不删数据、不改产品
方向、不发布。这些仍然要停下来问人。
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import hashlib
import json
import os
import plistlib
import re
import shlex
import signal
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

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

HERE = Path(__file__).resolve().parent
CODE_ROOT = HERE.parent


from plugin_binding import apply_plugin_env, binding_path, current_ops  # noqa: E402


def _live_ops() -> Path:
    """这一次子进程调用当下「真正装好的那份 ops/」。

    守护是 launchd 常驻进程，形态和 MCP 一样：它在某个版本目录还健在时启动，之后
    那份目录若被删掉（手清 / 外部回收），任何在 import 时算死的路径都会让每一拍
    `kgctl` / `truthctl` 静默失败 —— 不抛异常、只是不干活（见 2026-11-16 的
    central_mcp 同类事故）。所以子进程路径必须在那一次调用的当下解析。

    注意 HERE 保留给 plist 身份判定用：那问的是「装的是哪一份、launchd 指着谁」，
    和「这一拍该拿哪份代码干活」是两件事，不能混。
    """
    return current_ops()

import central_config  # noqa: E402
import control_state  # noqa: E402
import project_autonomy  # noqa: E402
import codex_native  # noqa: E402
import pass_registry  # noqa: E402
from pass_registry import (
    AUTH_EXPLICIT,
    EFFECT_DESTRUCTIVE,
    EFFECT_REVERSIBLE,
    MODE_AUTO,
    Pass,
    Registry,
)  # noqa: E402
from ledger_state import latest_ledger_by_id  # noqa: E402
import constraints as constraints_mod  # noqa: E402
import acceptance_criteria_compiler  # noqa: E402
import closure_package  # noqa: E402
import prd_evolution  # noqa: E402
import exec_overlap  # noqa: E402
import exec_lifecycle  # noqa: E402
import route_health_runtime  # noqa: E402
import route_review  # noqa: E402
import wake_resume  # noqa: E402
import authorized_followup  # noqa: E402
import daemon_liveness  # noqa: E402
import live_guard  # noqa: E402
import workspace_guard  # noqa: E402

# KG_REPO（账本）/ KG_TRUNK（落盘主干）优先取显式环境变量，其次读插件 .mcp.json。
apply_plugin_env()

RUNTIME = Path(os.environ.get("KG_DAEMON_HOME",
                              str(Path.home() / ".codex-autopilot"))).expanduser()
LOG = RUNTIME / "daemon.log"
STATE = RUNTIME / "state.json"
DAEMON_LOCK = RUNTIME / "daemon.lock"
NOTIFICATIONS = RUNTIME / "notifications.log"
MAX_LOG_BYTES = 5 * 1024 * 1024

PLIST_LABEL = os.environ.get("KG_DAEMON_LABEL", "com.codex-autopilot.daemon")
PLIST_PATH = Path.home() / "Library" / "LaunchAgents" / f"{PLIST_LABEL}.plist"

DEFAULT_INTERVAL_MIN = 15
DEFAULT_MAX_LAND = 3
LAND_TIMEOUT = 600
# 单步 git 类调用的上限。tick 实测 38 秒，1800 秒等于「允许它静默卡半小时」——
# 那正是用户看到「跑着跑着就卡住」的形态。降到 600 秒：超过它就是真的坏，
# 早失败早暴露，别让一拍吃掉整个心跳周期。
TICK_TIMEOUT = int(os.environ.get("KG_TICK_TIMEOUT", "600"))
SUPERSEDE_TIMEOUT = int(os.environ.get("KG_SUPERSEDE_TIMEOUT", "300"))
# 一整拍的硬预算。它是「跑着跑着又不响了」的最后一道闸：单步都有超时，
# 但多步叠加仍可能吃掉半小时。超预算就不再开新步骤，把剩余工作留给下一拍，
# 并如实写一行日志说明掐在哪 —— 静默是最贵的那种失败。
CYCLE_BUDGET = int(os.environ.get("KG_CYCLE_BUDGET", "900"))
PORT_TIMEOUT = 90
# 没有候选的全量 port 扫描结果冷却多久；防止每 5 分钟周期都跑一次慢 git 扫描。
PORT_SCAN_COOLDOWN = 600
RESOLVE_TIMEOUT = 240
# 一个周期里最多尝试移植几条候选。每条候选要么落盘（走完整 build 门禁），要么撞
# 冲突被记进 port_blocked 后跳过；两种都会让下一轮候选集变小，所以循环会自然收敛。
PORT_MAX_ATTEMPTS = 6
# 一个周期最多拆几条冲突分支。每条先做确定性并集（只 jsonl）或留下一个可执行
# 任务书；拆不动 / 门禁没过记进 resolve_blocked，后续周期跳过，不再反复骚扰。
RESOLVE_MAX_ATTEMPTS = 1
# Disk pressure triggers a conservative lifecycle pass. The pass only removes
# merged worktrees and sufficiently old clean worktrees after a remote backup.
# It is low-frequency because scanning hundreds of Git worktrees is expensive.
REAP_MIN_INTERVAL_SECONDS = 6 * 60 * 60
REAP_DISK_PERCENT = 85
REAP_OLD_WORKTREE_DAYS = 2
# 自动实现（auto_exec）：把台账里还没做的待办派给真实 codex 会话，在独立 worktree
# 里并发实现 -> 串行门禁落盘 -> 收口。默认关闭；打开后按 max_workers 填满空闲槽位。
EXEC_DEFAULT_TIMEOUT = 3600
EXEC_MAX_PER_CYCLE = 1
EXEC_NO_CHANGE_RETRIES = 2
EXEC_DEFAULT_MAX_WORKERS = 10
# 自动派发必须有磁盘准入：停止线以下不启动新 worker，恢复线以上才放行。
# 双阈值避免磁盘余量在边界附近抖动时反复停开；在途 worker 不会被终止。
EXEC_DISK_STOP_FREE_GB = float(
    os.environ.get("KG_EXEC_DISK_STOP_FREE_GB", "20"))
EXEC_DISK_RESUME_FREE_GB = float(
    os.environ.get("KG_EXEC_DISK_RESUME_FREE_GB", "24"))
if EXEC_DISK_RESUME_FREE_GB < EXEC_DISK_STOP_FREE_GB:
    EXEC_DISK_RESUME_FREE_GB = EXEC_DISK_STOP_FREE_GB
EXEC_DISK_HOLD_IN_MEMORY = False
# The existing disk gate controls Codex workers. This second gate controls the
# source of the expensive artifact itself: a Git worktree. A machine can have
# adequate free space and still be unable to support another checkout. The cap
# includes the main worktree, and the same lock file is used by the project's
# new-task helper so two processes cannot both take the last slot.
EXEC_WORKTREE_CAP = int(os.environ.get("KG_EXEC_WORKTREE_CAP", "160"))
# 基础设施抖动 vs 需求真做不出来：底层模型代理（127.0.0.1:15721）偶发 502 /
# Transport channel closed，会让 codex 进程以非 0 退出，但需求本身没问题。同一
# worktree 上指数退避重跑即可，默认 3 次；重试仍失败记 codex_infra_fail，与
# codex_exit_N 一眼区分开（L-0055 就是这么被误记成「做不出来」的）。
EXEC_INFRA_RETRIES = 3
EXEC_INFRA_BACKOFF = 20.0
# 只认这几种环境抖动特征；只看日志尾部若干字节，不把大日志整份读进来。
EXEC_INFRA_PATTERN = re.compile(
    r"502 Bad Gateway|Transport channel closed|ECONNRESET|connection refused"
    r"|429 Too Many Requests|exceeded retry limit, last status: 429",
    re.IGNORECASE)
EXEC_INFRA_TAIL_BYTES = 8192
# 面板暴露给用户的是三档任务模型，不是 raw model slug。配置留空时继续沿用
# 下面已有的 fast_model / slow_model 通道，避免新配置把旧项目的派活路径改掉。
MODEL_ROUTE_LEVELS = ("quick", "standard", "deep")
MODEL_ROUTE_EFFORTS = ("low", "medium", "high")
MODEL_ROUTE_DEFAULTS = {
    "quick": {"model": None, "reasoning_effort": "low"},
    "standard": {"model": None, "reasoning_effort": "medium"},
    "deep": {"model": None, "reasoning_effort": "high"},
}
# 模型通道预扣费/额度失败不是“需求做不出来”，也不适合在 fast 通道上反复退避。
# 检测到后再派一次慢通道（config 的 slow_model），仍失败才按基础设施失败保留现场。
EXEC_MODEL_FALLBACK_PATTERN = re.compile(
    r"403 Forbidden|insufficient balance|quota|额度|余额",
    re.IGNORECASE)
# 网关限流（429）是瞬时的：同一请求稍后重试即可。它必须和“额度耗尽”分开判，
# 否则一次限流就能把一批健康需求永久标成做不出来。
EXEC_THROTTLE_PATTERN = re.compile(
    r"429 Too Many Requests|exceeded retry limit, last status: 429",
    re.IGNORECASE)
# A gateway 429 is transient. Delay only that task before restarting it; this
# must never reduce the global worker limit or make the supervisor sleep while
# other workers could still be started/reaped.
EXEC_CHANNEL_RETRY_SECONDS = float(
    os.environ.get("KG_EXEC_CHANNEL_RETRY_SECONDS", "20"))

_stop = False


# ------------------------------------------------------------------ 基础设施

def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _rotate_log() -> None:
    try:
        if LOG.exists() and LOG.stat().st_size > MAX_LOG_BYTES:
            LOG.replace(LOG.with_suffix(".log.1"))
    except OSError:
        pass


def log(msg: str) -> None:
    """写日志。只有交互式终端才回显到 stdout —— launchd 的 StandardOutPath 指向
    同一个文件，若这里再 print 一次，每一行都会被写两遍（实测踩过）。"""
    RUNTIME.mkdir(parents=True, exist_ok=True)
    _rotate_log()
    line = f"{_now()} {msg}"
    if sys.stdout.isatty():
        print(line, flush=True)
    try:
        with LOG.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def log_block(title: str, rc: int, out: str, streamed: bool = True) -> None:
    """补一行表头。

    streamed=True（默认）：run_kgctl 已经把每一行带时间戳实时写进日志了，
    这里只补表头，不再重复整段输出 —— 否则同一个 tick 的 8 个阶段会被打两遍，
    日志翻起来更糊。
    """
    log(f"[{title}] rc={rc}")
    if streamed:
        return
    for line in out.splitlines():
        log("    " + line)


def run_kgctl(args, timeout=TICK_TIMEOUT, env_extra=None, stream=True):
    """调用 kgctl，返回 (rc, 合并后的 stdout+stderr)。

    超时不能只说一句「超时」：旧实现在 TimeoutExpired 分支里**把子进程已经产出的输出
    整段丢掉**（subprocess.run 抛异常时不给 output），于是 2026-10-15 22:49 那次 tick
    挂满 1800s 之后，日志里只剩一行 `[tick] rc=124`，卡在哪一步无从判断。

    2026-10-27 又修第二层：输出必须**边跑边进日志**（stream=True），不能攒到最后。
    实测 tick 本身只要 60 秒，但 `communicate()` 把 8 个阶段的输出全攒到退出才吐，
    于是 daemon.log 里出现 7 分钟一片空白的「静默挂起」 —— 用户看到的就是
    「它卡住了 / 又得清一轮」。现在每个阶段行到一条写一条（带时间戳），
    卡在哪一阶段一眼可见。

    超时一律 killpg 收整个进程组（只 kill 直接子进程会留下 git 孙进程，
    就是历史上那类「僵尸服务存活几小时」的形态）。
    """
    ops = _live_ops()
    cmd = [sys.executable, str(ops / "kgctl.py"), *args]
    env = {**os.environ, **env_extra} if env_extra else None
    started = time.monotonic()
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, errors="replace", cwd=str(ops.parent),
                                env=env, start_new_session=True)
    except OSError as exc:
        return 125, f"调用 kgctl 失败: {exc}"

    collected = []
    deadline = started + float(timeout)
    timed_out = False
    if not stream:
        try:
            out, _ = proc.communicate(timeout=timeout)
            return proc.returncode, out or ""
        except subprocess.TimeoutExpired:
            timed_out = True
    else:
        # 边读边写：读线程结束就代表 stdout 关了（子进程及其所有继承者都退了）。
        import threading as _threading

        def _pump():
            try:
                for line in proc.stdout:
                    collected.append(line)
                    text = line.rstrip("\n")
                    if text:
                        log("    " + text)
            except (OSError, ValueError):
                pass

        reader = _threading.Thread(target=_pump, daemon=True)
        reader.start()
        while reader.is_alive():
            if time.monotonic() >= deadline:
                timed_out = True
                break
            reader.join(timeout=min(5.0, max(0.05, deadline - time.monotonic())))

    if timed_out:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except OSError:
            proc.kill()
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            pass
        tail = "".join(collected).strip()
        msg = f"kgctl {' '.join(args)} 超时（>{timeout}s，进程组已收掉）"
        if tail:
            msg += "\n超时前已产出的输出如下（最后一行即卡住的位置）：\n" + tail
        else:
            msg += "\n（超时前一行输出都没有——卡在第一个阶段之前，见 kgctl tick 的阶段编号）"
        return 124, msg

    try:
        rc = proc.wait(timeout=30)
    except subprocess.TimeoutExpired:
        rc = 124
    return rc, "".join(collected)


def load_state() -> dict:
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_state(state: dict) -> None:
    RUNTIME.mkdir(parents=True, exist_ok=True)
    tmp = STATE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(STATE)


def _disk_percent(path: Path) -> float:
    try:
        usage = shutil.disk_usage(path)
    except OSError:
        return 0.0
    return 100.0 * usage.used / usage.total if usage.total else 0.0


def maybe_reap(dry: bool = False) -> bool:
    """Run the conservative worktree lifecycle pass under disk pressure."""
    if os.environ.get("KG_AUTO_REAP", "1").lower() in ("0", "false", "off", "no"):
        return False
    state = load_state()
    now = time.time()
    last = float(state.get("last_reap_ts") or 0)
    if now - last < REAP_MIN_INTERVAL_SECONDS:
        return False
    if _disk_percent(RUNTIME) < REAP_DISK_PERCENT:
        return False
    if dry:
        log(f"[reap] disk {_disk_percent(RUNTIME):.1f}% exceeds threshold; dry-run")
        return True
    log(f"[reap] disk {_disk_percent(RUNTIME):.1f}% exceeds threshold; reaping")
    state["last_reap_ts"] = now
    save_state(state)
    rc, out = run_kgctl(
        ["reap", "--go", "--backup-unique", "--min-age-days",
         str(REAP_OLD_WORKTREE_DAYS)],
        timeout=TICK_TIMEOUT,
    )
    log_block("reap", rc, out)
    return rc == 0


def _state_repo():
    """守护要读哪个项目的 ops/central.config.json：显式 KG_REPO 优先，其次插件 .mcp.json。"""
    repo = os.environ.get("KG_REPO")
    if repo:
        return Path(repo).expanduser()
    try:
        # 走 binding_path()：本目录被删掉时它会去当前安装版本读那份 .mcp.json，
        # 而不是拿着一个已经不存在的路径空手而归。
        data = json.loads(binding_path().read_text(encoding="utf-8"))
        env = (data.get("mcpServers") or {}).get("codex-autopilot", {}).get("env") or {}
        if env.get("KG_REPO"):
            return Path(env["KG_REPO"]).expanduser()
    except (OSError, ValueError):
        pass
    return None


def _project_autonomy_summary(repo=None) -> dict:
    """Return project mode without making a missing setup look like running."""
    repo = repo or _state_repo()
    if not repo:
        return {"configured": False, "mode": "enabled", "reason": "未绑定项目"}
    try:
        return project_autonomy.summary(repo)
    except Exception as exc:
        log(f"[autonomy] 读取项目运行状态失败（按停止处理）：{exc!r}")
        return {"configured": True, "mode": "paused", "reason": "状态读取失败，已安全暂停"}


def _renew_project_leases(repo, workers) -> None:
    """Keep durable task leases alive while the daemon still owns live workers."""
    if not repo:
        return
    for rid, job in (workers.get("exec_jobs") or {}).items():
        if job.get("recover") or not _worker_alive(job.get("pid")):
            continue
        worker = job.get("autonomy_worker") or ("daemon:%s" % os.getpid())
        try:
            project_autonomy.heartbeat(repo, rid, worker)
        except Exception as exc:
            log(f"[autonomy] {rid} 续租失败（保留 worker，不重复派发）：{exc!r}")


def _record_project_results(results, workers) -> None:
    """Mirror worker outcomes into the scheduling queue, never into project truth."""
    for result in results or []:
        rid = result.get("id")
        if not rid:
            continue
        job = (workers.get("exec_jobs") or {}).get(rid) or {}
        repo = Path(job.get("repo") or "")
        if not repo:
            continue
        outcome = result.get("outcome")
        try:
            if outcome == "landed":
                project_autonomy.finish(repo, rid, "done")
            elif outcome in ("channel_unavailable", "land_locked", "relaunched"):
                project_autonomy.finish(repo, rid, "queued", outcome)
            elif outcome == "resolve_waiting_human":
                project_autonomy.finish(repo, rid, "waiting_human", outcome)
            elif outcome in ("resolve_gate_fail", "land_gate_fail", "land_conflict",
                             "land_error", "codex_fail", "codex_fail_preserved",
                             "nested_clone_preserved", "landed_close_fail"):
                project_autonomy.finish(repo, rid, "blocked", outcome)
        except Exception as exc:
            log(f"[autonomy] {rid} 更新任务队列失败（不影响已完成代码）：{exc!r}")


def auto_port_config() -> dict:
    """状态根 ops/central.config.json 的 auto_port 段。

    默认**关闭**：把「只差几个提交」的冲突分支自动 cherry-pick 到 main 属于契约扩展，
    必须由项目在配置里显式打开。打开后一个周期把候选逐条试一遍（上限见
    PORT_MAX_ATTEMPTS），任何文本冲突即整体放弃并记进 port_blocked。
    """
    out = {"enabled": False, "max_unlanded": 2}
    repo = _state_repo()
    if not repo:
        out["enabled"] = bool(control_state.load().get("auto_port", False))
        return out
    ctrl_port = control_state.load().get("auto_port", False)
    try:
        data = json.loads((repo / "ops" / "central.config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        out["enabled"] = bool(ctrl_port)
        return out
    cfg = data.get("auto_port")
    if isinstance(cfg, bool):
        out["enabled"] = cfg
    elif isinstance(cfg, dict):
        out["enabled"] = bool(cfg.get("enabled", False))
        try:
            out["max_unlanded"] = max(1, int(cfg.get("max_unlanded", 2)))
        except (TypeError, ValueError):
            pass
    # 用户级开关拥有最终否决权：面板上关掉 auto_port，项目配置打开也不生效。
    if not control_state.load().get("auto_port", False):
        out["enabled"] = False
    return out


def auto_resolve_config() -> dict:
    """状态根 ops/central.config.json 的 auto_resolve 段。

    默认**开启**：冲突分支不再推给用户逐条裁决，而是每周期挑一条「文件少、未落
    改动小」的，拆成确定性并集或一个可执行任务书。它只在独立 worktree 里动，
    不改 main、不改源分支，落盘仍走完整门禁。项目可用
    `{"auto_resolve": {"enabled": false}}` 关掉，或调 max_files / max_lines 收紧闸门。
    """
    out = {"enabled": True, "max_files": 8, "max_lines": 1200}
    repo = _state_repo()
    if not repo:
        out["enabled"] = bool(control_state.load().get("auto_resolve", True))
        return out
    try:
        data = json.loads((repo / "ops" / "central.config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        out["enabled"] = bool(control_state.load().get("auto_resolve", True))
        return out
    cfg = data.get("auto_resolve")
    if isinstance(cfg, bool):
        out["enabled"] = cfg
    elif isinstance(cfg, dict):
        out["enabled"] = bool(cfg.get("enabled", True))
        for key in ("max_files", "max_lines"):
            try:
                out[key] = max(1, int(cfg.get(key, out[key])))
            except (TypeError, ValueError):
                pass
    # 用户级开关拥有最终否决权：面板上关掉 auto_resolve，项目配置打开也不生效。
    if not control_state.load().get("auto_resolve", True):
        out["enabled"] = False
    return out


# ------------------------------------------------------------------ 通知

def _osa_string(s: str) -> str:
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') \
                   .replace("\n", " ").replace("\r", " ") + '"'


def notify(title: str, body: str) -> None:
    """一条通知，两个落点：始终写 notifications.log，桌面弹一个（可关）。"""
    RUNTIME.mkdir(parents=True, exist_ok=True)
    try:
        with NOTIFICATIONS.open("a", encoding="utf-8") as fh:
            fh.write(f"{_now()} {title} | {body}\n")
    except OSError:
        pass
    log(f"NOTIFY {title} | {body}")
    custom = os.environ.get("KG_DAEMON_NOTIFY_CMD")
    if custom:
        try:
            proc_run(shlex.split(custom) + [title, body],
                           capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            pass
        return
    if sys.platform == "darwin" and not os.environ.get("KG_DAEMON_SILENT"):
        try:
            proc_run(["osascript", "-e",
                            f"display notification {_osa_string(body)} "
                            f"with title {_osa_string(title)}"],
                           capture_output=True, text=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            pass


def _sig(payload) -> str:
    return hashlib.sha1(json.dumps(payload, ensure_ascii=False,
                                   sort_keys=True).encode("utf-8")).hexdigest()[:16]


# ------------------------------------------------------------------ 落盘编排

QUEUE_RE = re.compile(r"^\s*\d+\.\s+kgctl land (\S+).*files=(\d+)")
SUMMARY_RE = re.compile(r"其余 (\d+) 个：(\d+) 个已合并待回收、(\d+) 个有冲突需裁决")
UNRESOLVED_RE = re.compile(r"另有 (\d+) 个分支残留冲突标记")
CONVERGE_PLAN_RE = re.compile(r"可收成 (\d+) 个 convergence 任务")
CONVERGE_MADE_RE = re.compile(r"已生成 (\d+) 个 convergence 分支")
SUPERSEDE_DONE_RE = re.compile(r"已归档 (\d+) 个重复分支")
PORT_RESULT_RE = re.compile(r"PORT_RESULT branch=(\S+) outcome=(\w+)")
RESOLVE_RESULT_RE = re.compile(r"RESOLVE_RESULT branch=(\S+) outcome=(\w+)")


def parse_queue(out: str):
    """从 `kgctl queue` 输出里取可落盘分支列表和三类计数。"""
    branches = []
    for line in out.splitlines():
        m = QUEUE_RE.match(line)
        if m:
            branches.append(m.group(1))
    files_by_branch = {}
    for line in out.splitlines():
        m = QUEUE_RE.match(line)
        if m:
            files_by_branch[m.group(1)] = int(m.group(2) or 0)
    summary = {"other": 0, "merged": 0, "conflict": 0, "unresolved": 0}
    m = SUMMARY_RE.search(out)
    if m:
        summary = {"other": int(m.group(1)), "merged": int(m.group(2)),
                   "conflict": int(m.group(3)), "unresolved": 0}
    m = UNRESOLVED_RE.search(out)
    if m:
        summary["unresolved"] = int(m.group(1))
    return branches, summary, files_by_branch


def parse_convergence(tick_out: str) -> dict:
    """从 `kgctl tick` 输出里取冲突收拢情况：可收拢族数 / 本轮新建族数。"""
    plan = CONVERGE_PLAN_RE.search(tick_out or "")
    made = CONVERGE_MADE_RE.search(tick_out or "")
    return {"families": int(plan.group(1)) if plan else 0,
            "made": int(made.group(1)) if made else 0}


def classify_land(out: str, rc: int) -> str:
    """把 `kgctl land` 的输出归类。cmd_land 多数分支是 print+return（rc=0），
    所以必须按文案判，不能只看 rc。"""
    if "已落盘并推送 origin" in out:
        return "landed"
    if "已完全合并" in out:
        return "already"
    if "已有 land 在进行" in out:
        return "locked"
    if "拒绝自动 land" in out:
        if "残留" in out or "冲突标记" in out:
            return "unresolved_markers"
        return "conflict"
    if ("× 失败 → 丢弃" in out or "build × 失败" in out
            or "构建门禁 × 失败" in out or "验证门禁 × 失败" in out):
        return "gate_fail"
    if "合并失败，已丢弃" in out:
        return "merge_fail"
    if "主干工作树有非真相层改动" in out:
        return "trunk_dirty"
    if "与 origin/已分叉" in out or "已分叉" in out:
        return "diverged"
    if rc != 0:
        return "error"
    return "noop"


# ------------------------------------------------------------------ 自动实现（auto_exec）

def auto_exec_config() -> dict:
    """状态根 ops/central.config.json 的 auto_exec 段。

    默认「代码层开启、用户层关闭」——真正开关是面板 / `control.json` 里的 `auto_exec`，
    默认 False。派真实 codex 会话改代码比自动合分支风险高，所以必须由用户显式打开；
    项目配置可以关掉、收紧沙箱或换模型，但用户开关拥有最终否决权。

    `retries` 是「基础设施抖动」在同一 worktree 上的重跑上限（默认 3 次，指数退避），
    与「需求真做不出来」区分开；只在日志尾部命中抖动特征时才生效。
    """
    out = {"enabled": True, "max_per_cycle": EXEC_MAX_PER_CYCLE,
           "no_change_retries": EXEC_NO_CHANGE_RETRIES,
           "max_workers": EXEC_DEFAULT_MAX_WORKERS,
           "timeout": EXEC_DEFAULT_TIMEOUT, "sandbox": "workspace-write",
           "add_dirs": [],
           "model": None, "fast_model": None, "slow_model": None,
           "reasoning_effort": "medium",
           "model_routes": {k: dict(v) for k, v in MODEL_ROUTE_DEFAULTS.items()},
           "retries": EXEC_INFRA_RETRIES}
    repo = _state_repo()
    if repo:
        try:
            data = json.loads((repo / "ops" / "central.config.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        cfg = data.get("auto_exec")
        if isinstance(cfg, bool):
            out["enabled"] = cfg
        elif isinstance(cfg, dict):
            out["enabled"] = bool(cfg.get("enabled", True))
            for key in ("max_per_cycle", "max_workers", "timeout"):
                try:
                    out[key] = max(1, int(cfg.get(key, out[key])))
                except (TypeError, ValueError):
                    pass
            try:
                out["retries"] = max(0, int(cfg.get("retries", out["retries"])))
            except (TypeError, ValueError):
                pass
            try:
                out["no_change_retries"] = max(0, int(
                    cfg.get("no_change_retries", out["no_change_retries"])))
            except (TypeError, ValueError):
                pass
            if cfg.get("sandbox"):
                out["sandbox"] = str(cfg["sandbox"])
            if isinstance(cfg.get("add_dirs"), list):
                out["add_dirs"] = [str(x) for x in cfg.get("add_dirs") if str(x).strip()]
            elif isinstance(cfg.get("add_dirs"), str):
                out["add_dirs"] = [x for x in cfg["add_dirs"].split(":") if x.strip()]
            if cfg.get("model"):
                out["model"] = str(cfg["model"])
            if cfg.get("fast_model"):
                out["fast_model"] = str(cfg["fast_model"])
            if cfg.get("slow_model"):
                out["slow_model"] = str(cfg["slow_model"])
            if cfg.get("reasoning_effort"):
                out["reasoning_effort"] = str(cfg["reasoning_effort"])
            routes = cfg.get("model_routes")
            if isinstance(routes, dict):
                for key in MODEL_ROUTE_LEVELS:
                    row = routes.get(key)
                    if not isinstance(row, dict):
                        continue
                    model = str(row.get("model") or "").strip()
                    effort = str(row.get("reasoning_effort") or row.get("effort") or "").strip()
                    if effort not in MODEL_ROUTE_EFFORTS:
                        effort = MODEL_ROUTE_DEFAULTS[key]["reasoning_effort"]
                    out["model_routes"][key] = {
                        "model": model or None,
                        "reasoning_effort": effort,
                    }
    # The launchd environment is the last-resort model override. Keeping it
    # here as well as in central.config.json makes an old installed config
    # unable to silently fall back to the general Codex model.
    if os.environ.get("KG_EXEC_FAST_MODEL"):
        out["fast_model"] = os.environ["KG_EXEC_FAST_MODEL"]
    if os.environ.get("KG_EXEC_MODEL"):
        out["slow_model"] = os.environ["KG_EXEC_MODEL"]
    # 新项目的 running 是项目级显式授权；未配置自主运行状态的旧项目继续
    # 服从历史 auto_exec 开关。这样打开一个项目不会误伤其它项目。
    autonomy = _project_autonomy_summary(repo)
    if (not autonomy.get("configured")
            and not control_state.load().get("auto_exec", False)):
        out["enabled"] = False
    # 预算熔断（fail-open）：用量越过硬上限时只停「派活」（auto_exec），
    # 不停 tick / land / resolve —— 不丢在途工作，降回来自动恢复。
    # 任何异常都当作「没有这道闸门」，不影响原行为。
    try:
        import budget_gate
        paused, why = budget_gate.dispatch_paused()
        if paused:
            out["enabled"] = False
            out["_paused_by_budget"] = why
    except Exception:
        pass
    return out


def _git(repo, *args, timeout=300):
    """跑一条 git 命令，返回 (rc, stdout, stderr)。"""
    try:
        r = proc_run(["git", "-C", str(repo), *args], capture_output=True,
                           text=True, errors="replace", timeout=timeout)
        return r.returncode, (r.stdout or "").strip(), (r.stderr or "").strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, "", str(exc)


def _worktree_for_branch(repo, branch: str):
    """返回某个分支当前登记的 worktree 路径；没有则 None。

    分支可能挂在任何 worktree 上（老版本留下的是 kg-trunk-exec-*，新版本是
    kg-<状态根>-exec-*）。只按命名规则推算会漏掉老目录里的在途成果。
    """
    rc, out, _ = _git(repo, "worktree", "list", "--porcelain", timeout=30)
    if rc != 0:
        return None
    def _norm(ref: str) -> str:
        ref = (ref or "").strip()
        for pfx in ("refs/heads/", "refs/"):
            if ref.startswith(pfx):
                return ref[len(pfx):]
        return ref
    want = _norm(branch)
    current = None
    for line in (out or "").splitlines():
        if line.startswith("worktree "):
            current = line[len("worktree "):].strip()
        elif line.startswith("branch ") and current:
            # `git worktree list --porcelain` 给的是 refs/heads/<name>，
            # 直接和 codex/<name> 比永远不会相等 —— 老目录里的在途成果因此
            # 全被判成「不存在」，只能等 6 小时派发上限过期。
            if _norm(line[len("branch "):]) == want:
                return Path(current)
    return None


def _exec_slug(text: str, limit: int = 40) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (text or "").strip().lower()).strip("-")
    return (slug or "item")[:limit].strip("-") or "item"


def _codex_bin():
    """找到 codex 可执行文件。KG_EXEC_CMD 可整体覆盖（如带 wrapper 的场景）。"""
    custom = os.environ.get("KG_EXEC_CMD")
    if custom:
        return shlex.split(custom)
    found = shutil.which("codex")
    if found:
        return [found]
    for cand in (Path.home() / ".local/bin/codex",
                 Path("/opt/homebrew/bin/codex"), Path("/usr/local/bin/codex")):
        if cand.exists():
            return [str(cand)]
    return None


def _truth_dir():
    repo = _state_repo()
    return (Path(repo) / "ops" / "truth") if repo else None


def _ledger_latest():
    """台账里每个 id 按时间收敛后的当前记录。目录/文件不可读时返回 None。

    返回 None 与返回 {} 语义不同：None 表示「读不到真相」，调用方不应据此清理
    任何暂缓记录；{} 表示「台账确实为空」。
    """
    tdir = _truth_dir()
    if not tdir:
        return None
    try:
        raw = (tdir / "ledger.jsonl").read_text(encoding="utf-8")
    except OSError:
        return None
    rows = []
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if isinstance(rec, dict):
            rows.append(rec)
    return latest_ledger_by_id(rows)


def _ledger_open_items(limit=20):
    """台账里还没关闭、也还没派过的待办。排序：bug / gate 优先，其次按时间。"""
    latest = _ledger_latest() or {}
    opens = [r for r in latest.values() if r.get("status") in ("open", "doing")]
    opens.sort(key=lambda r: (0 if r.get("kind") in ("bug", "gate") else 1, r.get("ts", "")))
    return opens[:limit]


def _resolve_tasks_path(repo=None):
    repo = repo or _state_repo()
    if not repo:
        return None
    return Path(repo) / "ops" / "tasks" / "resolve.json"


def _resolve_task(slug):
    p = _resolve_tasks_path()
    if not p or not p.exists():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    for rec in data.get("tasks") or []:
        if rec.get("slug") == slug:
            return rec
    return None


def _set_resolve_status(repo, slug, status):
    p = _resolve_tasks_path(repo)
    if not p or not p.exists():
        return
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    for rec in data.get("tasks") or []:
        if rec.get("slug") == slug:
            rec["status"] = status
            rec["updated"] = _now()
            break
    tmp = p.with_suffix(".json.tmp")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(p)
    except OSError:
        pass


def _resolve_worktree_dirty(wt: Path) -> bool:
    if not wt or not wt.exists():
        return True
    try:
        out = proc_run(
            ["git", "-C", str(wt), "status", "--porcelain"],
            capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return True
    return bool((out.stdout or "").strip())


def _resolve_worktree_clean_for_finish(item: dict) -> bool:
    """True when a resolve row has committed work that only needs the finish gate.

    A resolve worker may commit the resolved files and leave the worktree
    clean while the ledger row is still needs_agent/gate_fail. Starting a new
    Codex session then redoes the same conflict; the finish path reuses the
    committed branch and goes through the normal land gate instead.
    """
    if not item or item.get("kind") != "resolve":
        return False
    repo = _state_repo()
    if not repo:
        return False
    rec = _resolve_task(item.get("slug") or "")
    if not rec:
        return False
    if _resolve_worktree_has_markers(rec):
        return False
    wt = Path(rec.get("worktree") or "")
    branch = rec.get("resolve_branch") or ""
    if not wt.exists() or not branch:
        return False
    if _resolve_worktree_dirty(wt) or _resolve_worktree_owned(wt):
        return False
    main_branch = (central_config.load(repo) or {}).get("main_branch", "main")
    return _branch_pending_commits(repo, branch, main_branch)


def _resolve_worktree_owned(wt: Path) -> bool:
    """Has an external agent process already opened this resolve worktree?"""
    if not wt or not wt.exists():
        return True
    target = str(wt.resolve())
    try:
        out = proc_run(
            ["ps", "-axo", "pid=,command="],
            capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired):
        return True
    for line in (out.stdout or "").splitlines():
        if target in line:
            return True
    return False


def _resolve_auto_allowed(item: dict) -> bool:
    """Resolve tasks explicitly awaiting a product decision must stay untouched."""
    slug = item.get("slug") or ""
    rec = _resolve_task(slug) if slug else None
    if not rec:
        return True
    # 人工验收未签已经由 kgctl 写成 waiting_human；这是人工闸口，不是派给
    # 另一个 worker 的信号。没有这道闸口，下一拍会把同一条任务重新派活，
    # 形成一个永远跑不完的循环（2026-12-03 L0021 实测）。
    if rec.get("status") == "waiting_human":
        return False
    reason = rec.get("blocked_reason") or ""
    return ("do NOT auto-resolve" not in reason
            and "awaiting product decision" not in reason)


def _resolve_task_item(slug):
    rec = _resolve_task(slug)
    if not rec or rec.get("status") not in ("needs_agent", "gate_fail", "waiting_human"):
        return None
    wt = rec.get("worktree") or ""
    if not wt or not Path(wt).exists():
        return None
    files = rec.get("unresolved_files") or []
    return {
        "id": f"resolve:{slug}",
        "kind": "resolve",
        "slug": slug,
        "title": f"解决冲突任务 {slug}",
        "detail": (
            f"源分支：{rec.get('branch')}；执行分支：{rec.get('resolve_branch')}；"
            f"工作树：{wt}；待解文件：{chr(44).join(files) or '无'}。保留冲突两侧的真实意图，不要机械二选一。"
        ),
        "files": files,
        "resolve_branch": rec.get("resolve_branch"),
        "worktree": wt,
        "branch": rec.get("resolve_branch"),
        "repo": str(_state_repo() or ""),
    }


def _resolve_open_items(limit=10):
    repo = _state_repo()
    if not repo:
        return []
    p = _resolve_tasks_path(repo)
    if not p or not p.exists():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    settled = {t.get("slug") for t in data.get("tasks") or []
               if t.get("status") in ("landed", "abandoned")}
    settled |= {t.get("branch") for t in data.get("tasks") or []
                if t.get("status") in ("landed", "abandoned")}
    out = []
    for rec in data.get("tasks") or []:
        if rec.get("status") not in ("needs_agent", "gate_fail", "waiting_human"):
            continue
        wt = Path(rec.get("worktree") or "")
        if not wt.exists():
            continue
        if _resolve_worktree_owned(wt):
            continue
        # A merge conflict leaves the resolve worktree dirty by definition.
        # If the previous worker died, treating every dirty worktree as owned
        # strands the task forever even though its conflict markers are still
        # present. Re-dispatch marker-bearing work, but leave dirty tasks whose
        # markers are gone to the finish gate so we do not overwrite a solved
        # worktree with another model run.
        if _resolve_worktree_dirty(wt) and not _resolve_worktree_has_markers(rec):
            continue
        if rec.get("slug") in settled or rec.get("branch") in settled:
            continue
        item = _resolve_task_item(rec.get("slug"))
        if item:
            out.append(item)
        if len(out) >= limit:
            break
    return out


def _resolve_ready_items(limit=10):
    """Resolve worktrees with markers removed are ready to finish.

    Codex resolve workers are told to leave changes uncommitted; the daemon
    normally skips dirty worktrees, so those finished works never enter the
    finish gate. Re-admit dirty worktrees whose unresolved files no longer
    contain markers, and let the normal commit + resolve finish path land them.
    """
    repo = _state_repo()
    if not repo:
        return []
    p = _resolve_tasks_path(repo)
    if not p or not p.exists():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    out = []
    settled = {t.get("slug") for t in data.get("tasks") or []
               if t.get("status") in ("landed", "abandoned")}
    settled |= {t.get("branch") for t in data.get("tasks") or []
                if t.get("status") in ("landed", "abandoned")}
    for rec in data.get("tasks") or []:
        if rec.get("status") not in ("needs_agent", "gate_fail", "waiting_human"):
            continue
        if rec.get("slug") in settled or rec.get("branch") in settled:
            continue
        wt = Path(rec.get("worktree") or "")
        if not wt.exists():
            continue
        if _resolve_worktree_owned(wt):
            continue
        files = rec.get("unresolved_files") or []
        if any(_has_conflict_markers(wt, f) for f in files):
            continue
        if not files:
            continue
        unresolved = proc_run(
            ["git", "-C", str(wt), "diff", "--name-only", "--diff-filter=U"],
            capture_output=True, text=True, timeout=15)
        if (unresolved.stdout or "").strip():
            continue
        item = _resolve_task_item(rec.get("slug"))
        if item:
            out.append(item)
        if len(out) >= limit:
            break
    return out


def _has_conflict_markers(wt: Path, relative_path: str) -> bool:
    if not wt or not relative_path:
        return False
    path = Path(wt) / relative_path
    if not path.exists():
        return False
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return True
    return any(marker in text for marker in ("<<<<<<< ", ">>>>>>> ", "======="))


def _resolve_worktree_has_markers(rec: dict) -> bool:
    """True when a resolve task's worktree still contains conflict markers.

    Markers may be committed as a WIP step before an agent resolves them, so
    runnable state is not the same as resolved state.
    """
    if not rec:
        return False
    wt = Path(rec.get("worktree") or "")
    files = rec.get("unresolved_files") or []
    return any(_has_conflict_markers(wt, f) for f in files)


def _exec_open_items(limit=20):
    seen = set()
    for item in _ledger_open_items(limit):
        seen.add(item.get("id"))
        yield item
    for item in _resolve_open_items(limit):
        if item.get("id") not in seen:
            seen.add(item["id"])
            yield item
    for item in _resolve_ready_items(limit):
        if item.get("id") not in seen:
            seen.add(item["id"])
            yield item


def _main_contains(commit: str) -> bool:
    """Read-only ancestry check used to detect false 'land failed' records."""
    repo = _state_repo()
    if not repo:
        return False
    try:
        return proc_run(
            ["git", "-C", str(repo), "merge-base", "--is-ancestor", commit, "main"],
            capture_output=True, text=True, timeout=10).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _prune_exec_blocked(blocked: dict) -> list:
    """丢掉已经不在台账 open/doing 里的「实现暂缓」。

    一条需求被实现并收口（done/superseded）后，它的 blocked 记录就不再代表任何
    真实阻塞；留着只会让面板一直显示一条不存在的暂缓。这里按台账真实状态自愈。
    台账读不到（None）时直接返回空，绝不误清真实的暂缓记录。
    """
    if not blocked:
        return []
    latest = _ledger_latest()
    if latest is None:
        return []
    open_ids = {i for i, r in latest.items() if r.get("status") in ("open", "doing")}
    # Resolve tasks live in resolve_tasks.json, not always in the ordinary
    # ledger while they are gate_fail/needs_agent. Treating them as stale would
    # erase a 6h human-decision hold on every daemon restart.
    try:
        open_ids |= {
            f"resolve:{rec.get('slug')}" for rec in _resolve_records_all()
            if rec.get("slug") and rec.get("status") in ("needs_agent", "gate_fail", "waiting_human")
        }
    except Exception as exc:
        log(f"[exec] 读取未决 resolve 任务失败（保留现有暂缓）：{exc!r}")
    stale = [k for k in list(blocked) if k not in open_ids]
    for k in stale:
        blocked.pop(k, None)
    # 派发计数在窗口内回落后，旧 retry_cap 不再代表真实阻塞。之前计数被人为
    # 清掉（或 6 小时自然过期）后 blocked 仍会从旧 state 写回，导致任务永远
    # 不再派发。这里让 blocked 跟随 exec_attempts.json 的真实计数自愈。
    try:
        attempts_path = RUNTIME / "exec_attempts.json"
        if attempts_path.exists():
            attempts = json.loads(attempts_path.read_text(encoding="utf-8"))
            now = time.time()
            for rid, rec in list(blocked.items()):
                if not isinstance(rec, dict) or rec.get("reason") != "exec_retry_cap":
                    continue
                rec_ts = (attempts.get(rid) or [])
                window = [t for t in rec_ts if now - float(t) < EXEC_REPEAT_WINDOW]
                if len(window) < EXEC_REPEAT_CAP:
                    blocked.pop(rid, None)
                    stale.append(rid)
                    log(f"[exec] {rid} 派发计数已回落（{len(window)}/{EXEC_REPEAT_CAP}），"
                        f"清掉旧的自动重派上限")
    except Exception as exc:
        log(f"[exec] 清理旧 retry_cap 失败（忽略）：{exc!r}")
    # 已经留下在途成果的需求不需要新会话，只走收口门禁。旧版本会把这类
    # 「会话跑完了、但收口时守护崩了」的情况也算成一次失败派发，于是
    # 做完的活被 exec_retry_cap 永久锁住。这里按真实现场自愈放行。
    try:
        _repo = _state_repo()
        if _repo:
            _cfg = auto_exec_config()
            for rid, rec in list(blocked.items()):
                if not isinstance(rec, dict):
                    continue
                if rec.get("reason") not in ("exec_retry_cap", "worktree_fail",
                                             "worktree_preserved", "start_fail"):
                    continue
                _item = (latest.get(rid) or {})
                if not _item:
                    continue
                if _exec_has_inflight_work(_item, _cfg, _repo):
                    blocked.pop(rid, None)
                    stale.append(rid)
                    log(f"[exec] {rid} 已有在途成果，清掉旧的派发上限/建现场失败，走收口门禁")
    except Exception as exc:
        log(f"[exec] 在途成果放行失败（忽略）：{exc!r}")
    # land_locked / land_error 是瞬时状态（前一条落盘还在跑、或 fetch 抖了一下）。
    # 它们不代表「这活做不成」，留在 blocked 里会让已完成的分支永远不再进落盘。
    try:
        _repo2 = _state_repo()
        if _repo2:
            for rid, rec in list(blocked.items()):
                if not isinstance(rec, dict):
                    continue
                if str(rec.get("reason") or "") not in ("land_locked", "land_error",
                                                        "no_changes"):
                    continue
                _reason = str(rec.get("reason") or "")
                if _reason == "no_changes":
                    blocked.pop(rid, None)
                    stale.append(rid)
                    log(f"[exec] {rid} 上一拍没有产出（{_reason}），放行重试")
                    continue
                _b = str(rec.get("branch") or "")
                if _b and _branch_pending_commits(_repo2, _b, "main"):
                    blocked.pop(rid, None)
                    stale.append(rid)
                    log(f"[exec] {rid} 先前的落盘锁/网络抖动已过，分支仍有未落提交，放行重试")
    except Exception as exc:
        log(f"[exec] 清理瞬时落盘阻塞失败（忽略）：{exc!r}")
    # overlap_hold 是「这一拍谁在改同一批文件」的调度结论，不是需求的固有属性。
    # 持有者一旦收口、被卡住或文件线索变了，这条排队就必须消失；否则一条本来
    # 只该等十分钟的需求会被永久钉在原地。这里一律清掉，下一拍按当时现场重算。
    try:
        for rid, rec in list(blocked.items()):
            if isinstance(rec, dict) and rec.get("reason") == exec_overlap.REASON_OVERLAP_HOLD:
                blocked.pop(rid, None)
                stale.append(rid)
                log(f"[exec] {rid} 的文件占地每拍重算，清掉上一拍的排队结论")
    except Exception as exc:
        log(f"[exec] 清理文件占地排队失败（忽略）：{exc!r}")
    # 「同一组冲突需人工裁决」的停手有期限：到期放行一次，免得改完代码也永远不动。
    now_ts = time.time()
    for rid, rec in list(blocked.items()):
        if not isinstance(rec, dict) or rec.get("reason") != "resolve_conflict_needs_decision":
            continue
        try:
            ts = time.mktime(time.strptime(str(rec.get("ts") or ""), "%Y-%m-%d %H:%M:%S"))
        except Exception:
            continue
        if now_ts - ts >= RESOLVE_CONFLICT_BLOCK_H * 3600:
            blocked.pop(rid, None)
            log(f"[safety] {rid} 冲突停手已满 {RESOLVE_CONFLICT_BLOCK_H}h，允许再试一次")
    for rid, rec in list(blocked.items()):
        if not isinstance(rec, dict) or rec.get("reason") != "worktree_preserved":
            continue
        wt = str(rec.get("worktree") or "").strip()
        if wt and not Path(wt).exists():
            blocked.pop(rid, None)
            stale.append(rid)
            log(f"[exec] {rid} worktree gone, branch kept, clearing stale block")
    # A previous land may have reached main while close/network failed. Once the
    # commit is an ancestor of main, the work is landed and the stale block would
    # otherwise suppress that item forever.
    repo = _state_repo()
    if repo:
        for rid, rec in list(blocked.items()):
            if rid not in open_ids or not isinstance(rec, dict):
                continue
            commit = str(rec.get("commit") or "").strip()
            if not commit:
                continue
            allowed, reason = _auto_close_allowed(repo, rid, commit)
            if not allowed:
                blocked[rid] = {"reason": reason, "commit": commit, "ts": _now()}
                log(f"[exec] {rid} auto-close blocked ({reason}, commit={commit[:12]})")
                continue
            rc, _, _ = _git(repo, "merge-base", "--is-ancestor", commit, "main")
            if rc != 0:
                continue
            close_rc, _ = _run_truthctl(
                ["close", rid, "auto-close: commit already in main"],
                extra_env={"KG_TRUTH_COMMIT": commit})
            if close_rc == 0:
                blocked.pop(rid, None)
                stale.append(rid)
    return stale


def _run_truthctl(args, extra_env=None, timeout=120):
    ops = _live_ops()
    cmd = [sys.executable, str(ops / "truthctl.py"), *args]
    env = {**os.environ, **extra_env} if extra_env else None
    try:
        r = proc_run(cmd, capture_output=True, text=True, errors="replace",
                           cwd=str(ops.parent), timeout=timeout, env=env)
        return r.returncode, (r.stdout or "") + (r.stderr or "")
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 124, f"调用 truthctl 失败/超时: {exc}"


def _ledger_identity(rid: str) -> dict:
    """Ask truthctl whether one ledger id still names one issue."""
    rc, out = _run_truthctl(["identity", rid])
    if rc != 0:
        return {"check_failed": True, "error": out.strip()[-500:]}
    try:
        return json.loads(out.strip().splitlines()[-1])
    except (IndexError, ValueError):
        return {"check_failed": True, "error": out.strip()[-500:]}


def _commit_touched_files(repo, commit: str):
    """Files changed by a commit; None means the check itself failed."""
    rc, out, _ = _git(repo, "show", "--name-only", "--pretty=format:", commit)
    if rc != 0:
        return None
    return [line.strip() for line in out.splitlines() if line.strip()]


def _files_overlap(files, touched) -> bool:
    """Whether a commit touched files declared by the ledger item."""
    if not files or not touched:
        return True

    def norm(path):
        return str(path).replace("\\", "/").strip().lstrip("./")

    touched_n = [norm(t) for t in touched]
    for f in files:
        fn = norm(f)
        if not fn:
            continue
        for t in touched_n:
            if fn == t or fn.endswith("/" + t) or t.endswith("/" + fn):
                return True
    return False


def _auto_close_allowed(repo, rid: str, commit: str) -> tuple[bool, str]:
    """Guard auto-close against reused ids and mismatched commit evidence."""
    identity = _ledger_identity(rid)
    if identity.get("collision"):
        return False, "identity_collision"
    if identity.get("check_failed"):
        return False, "identity_check_failed"
    if not commit:
        return True, ""
    item = (_ledger_latest() or {}).get(rid) or {}
    touched = _commit_touched_files(repo, commit)
    if not _files_overlap(item.get("files"), touched):
        return False, "evidence_mismatch"
    return True, ""


def _link_side_dirs(wt: Path, cfg: dict) -> None:
    """给执行 worktree 软链 node_modules，省掉重复安装。"""
    repo = _state_repo()
    shared = None
    if cfg.get("shared_dir"):
        shared = Path(cfg["shared_dir"]).expanduser()
    elif repo:
        try:
            main_wt = proc_run(["git", "-C", str(repo), "worktree", "list", "--porcelain"],
                                     capture_output=True, text=True, timeout=30)
            for line in (main_wt.stdout or "").splitlines():
                if line.startswith("worktree "):
                    shared = Path(line[len("worktree "):].strip())
                    break
        except (OSError, subprocess.TimeoutExpired):
            shared = None
    for side in (cfg.get("link_dirs") or ["frontend", "backend"]):
        dst = wt / side / "node_modules"
        if dst.exists():
            continue
        for src in ([shared / side / "node_modules"] if shared else []) + \
                   ([repo / side / "node_modules"] if repo else []):
            if src and src.exists():
                try:
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    dst.symlink_to(src, target_is_directory=True)
                except OSError:
                    pass
                break


def _resolve_exec_prompt(item: dict) -> str:
    slug = item.get("slug") or ""
    files = item.get("files") or []
    lines = [
        "你是 Codex 自动挡的冲突执行者。下面是一条已经拆好的冲突任务，请在当前 worktree 里把它解干净。",
        "",
        f"冲突任务 [{item.get('id')}]：{item.get('title') or ''}",
        "",
        "目标：保留冲突两侧的真实意图，不要机械二选一；除非能证明一侧能力已被另一侧同义替代，否则不删任何一方独有语义。",
    ]
    if item.get("detail"):
        lines += ["", "任务说明：", str(item["detail"])]
    if files:
        lines += ["", "待解文件：" + "、".join(str(f) for f in files)]
    lines += [
        "",
        "硬规则（必须遵守）：",
        "- 只改当前 worktree 里自己的文件；不 `git checkout .` / `git reset --hard` / `git stash` / `git add -A`。",
        "- 不要 `git commit`、不要 `git push`、不要合并分支：把改动留在工作区即可，落盘由自动挡统一走门禁。",
        "- 如果 `apply_patch` 报 `The first line of the patch must be '*** Begin Patch'`，不要反复重试；改用 `apply_patch` heredoc 的标准文本形式，或做带 `count == 1` 断言的精确字符串替换，然后立刻 `git diff --check` 与相关编译验证。",
        "- 解完 marker 后跑与改动相关的验证（如 `npx tsc --noEmit`、`npm run build`、相关 `verify:*` 脚本）；",
        "  失败就继续修，直到通过或有明确的外部阻塞。",
        "- 做完用一句话总结：改了哪些文件、跑了什么验证、结果如何。",
    ]
    return "\n".join(lines)


def _constraints_for(files) -> list:
    """按改动文件挑出相关约束；读不到台账就返回空表，绝不假装「没有约束」。

    约束台账在状态根下（`_state_repo()`），和 truthctl 写的是同一份文件。
    取不到（状态根没解析出来、文件不存在、读失败）时返回空表——调用方据此
    不写「无约束」那一句，避免把「取不到」说成「没有」。
    """
    try:
        repo = _state_repo()
        if not repo:
            return []
        path = Path(repo) / "ops" / "truth" / "constraints.jsonl"
        return constraints_mod.matching_constraints(path, files or [])
    except Exception:
        return []


def _exec_prompt(item: dict) -> str:
    if item.get("kind") == "resolve":
        return _resolve_exec_prompt(item)
    files = item.get("files") or []
    lines = [
        "你是 Codex 自动挡的执行者。下面是一条用户抛出的零散需求，已经在唯一入口归好类、",
        "排好序。请在这个工作区里把它实现掉，并自证做完。",
        "",
        f"需求 [{item.get('id')}]（{item.get('kind') or 'item'}）：{item.get('title') or ''}",
    ]
    if item.get("detail"):
        lines += ["", "补充说明：", str(item["detail"])]
    if files:
        lines += ["", "相关文件线索：" + "、".join(str(f) for f in files)]
    # 上下文管家：把用户说过的、和这次改动相关的约束直接给到执行者，不让它自己
    # 想起来。scope 为空的约束是全局红线（恒命中）；取不到台账时这一段为空，
    # 不阻断派活——但不能假装「没有约束」，所以取不到时不写「无约束」这句。
    _constraints = _constraints_for(files)
    if _constraints:
        lines += ["", "本项目已确认的约束（用户说过一次，必须遵守）："]
        lines += [constraints_mod.render_line(r) for r in _constraints]
    # 规划层已经在路由时把验收标准编译进 ledger；执行器只读这份结果，不在这里
    # 重新编译，避免 worker 自己解释「怎么算完成」。没有 plan 时不写「无标准」，
    # 因为取不到不等于没有。
    _acceptance_plan = item.get("acceptance_plan")
    if isinstance(_acceptance_plan, dict):
        lines += acceptance_criteria_compiler.render_for_prompt(_acceptance_plan)
    lines += [
        "",
        "硬规则（必须遵守）：",
        "- 只做非破坏性、正向的改动：不要 `git checkout .` / `git reset --hard` / `git stash` / `git add -A`。",
        "- 目标只有两个：(1) 击穿产品预期——前后端真正闭环生效；(2) 保证现有体验——功能、",
        "  性能不能因为这次改动变差或更难用。不达标的实现不如不做。",
        "- 动手前先读仓库里的 AGENTS.md 和相关上下文（如 AI_SESSION_CONTEXT.md、产品决策文件）。",
        "- 成本纪律（不得牺牲交付）：上下文按 scope + 文件指纹精准召回，先摘要与缓存，未命中才增量读取；"
        "成本优化以流程通畅、可用性、交付质量、现有体验无损为前提，不得为省 token 做负向工程或负向交互修改；"
        "不得删除目标、必留上下文、可判定验收、人工边界、回滚或真实入口证据。"
        "预算不足只停新派活并报告，不静默截断、不跳验收、不中断在途收尾。",
        "- 对直接、可验证的小任务（写文件、修文本、补配置等），第一步就要在当前 worktree 产出改动：",
        "  先执行实际命令（如 `printf '...' > 文件`、修改文本、补配置），再用命令自证；",
        "  只读检查不算完成，不能以“先看看 / 我先确认 / 发现已有”结束。",
        "- 如果该需求确实无需改动（例如功能已存在），必须用一条命令或读取结果证明现状满足需求，",
        "  并在总结里写清“无需改动 + 证明命令 + 现状”，否则一律按未完成处理。",
        "- 如果 `apply_patch` 报 `The first line of the patch must be '*** Begin Patch'`，不要反复重试；改用 `apply_patch` heredoc 的标准文本形式，或做带 `count == 1` 断言的精确字符串替换，然后立刻 `git diff --check` 与相关编译验证。",
        "- 改完跑与改动相关的验证（如 `npx tsc --noEmit`、`npm run build`、相关 `verify:*` 脚本）；",
        "  失败就继续修，直到通过或有明确的外部阻塞。",
        "- 不要 `git commit`、不要 `git push`、不要合并分支：把改动留在工作区即可，落盘由自动挡统一走门禁。",
        "- 做完用一句话总结：改了什么、跑了什么验证、结果如何。",
    ]
    return "\n".join(lines)


def _changed_paths(wt: Path) -> list:
    """列出 worktree 里非忽略的改动路径，供显式 git add，绝不使用 git add -A。

    这里刻意不走 _git()：_git 会对 stdout 整体 strip，把 porcelain 首行的前导空格
    （X/Y 状态占位）吃掉，于是 line[3:] 对第一行少切一个字符——backend/package.json
    解析成 ackend/package.json，git add 必然 fatal，现场只能落进 add_fail 永不收口。
    L-0016 的 ackend/package.json、早期 L-0029 的 ackend/test/… 与 L-0030 的
    rontend/scripts/… 都是同一个 bug。所以这里保留原始 stdout，只按行切。
    """
    try:
        r = proc_run(["git", "-C", str(wt), "status", "--porcelain"],
                           capture_output=True, text=True, errors="replace", timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return []
    if r.returncode != 0:
        return []
    changed = []
    for line in (r.stdout or "").splitlines():
        if len(line) < 4:
            continue
        path = line[3:].strip()
        if " -> " in path:          # 重命名：两边都要 add
            for part in path.split(" -> "):
                changed.append(part.strip())
        else:
            changed.append(path)
    return changed


def _nested_exec_worktrees(wt: Path) -> list:
    if not wt.is_dir():
        return []
    out = []
    try:
        for child in sorted(wt.iterdir()):
            if not child.is_dir() or child.name.startswith("."):
                continue
            if not (child / ".git").is_dir():
                continue
            rc, changed, _ = _git(child, "status", "--porcelain")
            if rc == 0 and changed.strip():
                out.append(str(child))
    except OSError:
        pass
    return out


def _git_add_retry(wt: Path, paths: list, attempts: int = 3, delay: float = 2.0):
    """显式 git add；对 index.lock / 瞬时锁竞争重试几次，并返回最后一次 stderr。

    2026-10-13 出现过一次「codex 退出码=0，git add 却失败」的落盘丢弃：
    当时 add_fail 没留下任何 stderr，事后无法诊断（重跑又正常）。这里加上
    重试 + 保留 stderr：既扛住瞬时锁竞争，也让下次真失败有据可查。
    """
    err = ""
    for i in range(attempts):
        rc, _, err = _git(wt, "add", "--", *paths)
        if rc == 0:
            return 0, ""
        if i < attempts - 1:
            log(f"[exec] git add 第 {i+1} 次失败（{(err or '')[:160]}），{delay:.0f}s 后重试")
            time.sleep(delay)
    return 1, err


def _branch_pending_commits(repo, branch: str, main_branch: str) -> int:
    """分支上还没进 main 的提交数；分支不存在或读不到一律按 0 算。"""
    rc, out, _ = _git(repo, "rev-list", "--count", f"{main_branch}..{branch}")
    if rc != 0:
        return 0
    try:
        return int((out or "0").strip() or 0)
    except ValueError:
        return 0


def _exec_log_tail(log_path, limit: int = EXEC_INFRA_TAIL_BYTES) -> str:
    """只读执行日志尾部若干字节，用于判断失败是不是基础设施抖动。"""
    try:
        with Path(log_path).open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - limit))
            return fh.read().decode("utf-8", errors="replace")
    except OSError:
        return ""


def classify_exec_infra_failure(log_path) -> bool:
    """日志尾部命中基础设施抖动特征 -> 这次失败可重试，不是需求做不出来。

    底层模型代理（127.0.0.1:15721）偶发 502 Bad Gateway / Transport channel
    closed / ECONNRESET / connection refused 会让 codex 进程以非 0 退出，但需求
    本身没问题（L-0055 实测：代理 16:00:52 已恢复 200）。这类失败在同一 worktree 上
    重跑就能过，不该被记成 codex_exit_1 永久暂缓。

    只看日志尾部，宁可漏判（当普通失败处理）也不整份读大日志。
    """
    return bool(EXEC_INFRA_PATTERN.search(_exec_log_tail(log_path)))


def classify_exec_model_fallback(log_path) -> bool:
    """日志尾部是否命中预扣费 / 额度失败文案。"""
    text = _exec_log_tail(log_path)
    marker = "===== auto_exec 模型通道额度失败"
    marker_at = text.rfind(marker)
    if marker_at >= 0:
        text = text[marker_at + len(marker):]
    return bool(EXEC_MODEL_FALLBACK_PATTERN.search(text))


# ------------------------------------------------------------------ 模型通道
#
# 2026-10-27 事故（用户主诉「跑着跑着就要清一轮」的第二个结构性根因）：
# `ops/central.config.json` 里 fast_model 与 slow_model 被填成了**同一条**通道
# （ok8888@deepseek-v4.1-flash，后台订阅已到期）。旧判据用「model 字符串是否不同」
# 决定要不要降级，两者同名 → 降级永远不成立 → 每条任务都撞 403
# SUBSCRIPTION_NOT_FOUND，被记成 codex_exit_1「这需求做不出来」永久封死。
# 机器看上去在跑心跳，实际上一张图、一行代码都没产出，用户体感就是「又卡死了」。
#
# 修法不是再改一次配置（共享检出只读，且配置随时会再被改坏），而是让执行器自己
# 具备三个能力：
#   1) `_channel_key()`：按 `@` 前的 provider 认「通道」，而不是按模型名；
#   2) `_probe_model()`：派活前对候选通道发一次极小请求探活（结果带 TTL 缓存，
#      探不到就当「未知」放行，绝不因为探活失败而停摆）；
#   3) `_pick_live_model()`：想要的那条通道死了，就按 `KG_MODEL_FALLBACK_ORDER`
#      换一条同族活通道；全死则本拍不派活并如实留痕，而不是派一个必死的会话。
MODEL_PROBE_TTL = float(os.environ.get("KG_MODEL_PROBE_TTL", "300"))
MODEL_PROBE_TIMEOUT = float(os.environ.get("KG_MODEL_PROBE_TIMEOUT", "12"))
DEFAULT_MODEL_FALLBACK_ORDER = "aibvv,go,keke-daycard,keketoken"
# 探活结果缓存：{model: (ts, alive|None)}，进程内即可，重启重探。
_MODEL_PROBE_CACHE: dict = {}
_MODEL_PROBE_STATS = {"probed": 0, "dead": 0, "unknown": 0}


def _channel_key(model) -> str:
    """`aibvv@deepseek-v4.1-flash` -> `aibvv`；没有 `@` 时整串当通道名。"""
    text = str(model or "").strip().lower()
    return text.split("@", 1)[0].strip() if "@" in text else text


def _model_family(model) -> str:
    """`aibvv@deepseek-v4.1-flash` -> `deepseek-v4.1-flash`（便于同族换通道）。"""
    text = str(model or "").strip().lower()
    return text.split("@", 1)[1].strip() if "@" in text else ""


def _codex_config_path() -> Path:
    return Path(os.environ.get("CODEX_HOME") or (Path.home() / ".codex")) / "config.toml"


def _codex_provider_base_url() -> str:
    """从 ~/.codex/config.toml 读 model_providers.*.base_url（探活着陆点）。"""
    try:
        text = _codex_config_path().read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    match = re.search(r'^\s*base_url\s*=\s*"([^"]+)"', text, re.MULTILINE)
    return (match.group(1).strip() if match else "")


def _model_catalog_slugs() -> list:
    """模型目录里的全部 slug；读不到返回空列表（调用方据此退化为配置值）。"""
    candidates = []
    env_path = os.environ.get("KG_MODEL_CATALOG")
    if env_path:
        candidates.append(Path(env_path).expanduser())
    try:
        text = _codex_config_path().read_text(encoding="utf-8", errors="replace")
        match = re.search(r'^\s*model_catalog_json\s*=\s*"([^"]+)"',
                          text, re.MULTILINE)
        if match:
            candidates.append(Path(match.group(1)).expanduser())
    except OSError:
        pass
    for path in candidates:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        models = data.get("models") if isinstance(data, dict) else data
        if not isinstance(models, list):
            continue
        slugs = [str(m.get("slug") or m.get("id") or "").strip()
                 for m in models if isinstance(m, dict)]
        slugs = [s for s in slugs if s]
        if slugs:
            return slugs
    return []


def _model_probe_enabled() -> bool:
    """探活开关：默认开；离线门禁/断网环境用 KG_MODEL_PROBE=off 关掉（关掉=未知=放行）。"""
    return str(os.environ.get("KG_MODEL_PROBE", "on")).strip().lower() not in (
        "0", "off", "false", "no")


def _probe_model(model: str) -> bool | None:
    """对一条通道发一次极小请求探活。

    返回 True=活着 / False=明确不可用（欠费、订阅缺失、鉴权拒绝）/ None=未知
    （没开探活、代理地址未知、网络抖动）。None 必须当成「可以用」——执行器的
    默认姿态是继续干活，不能因为探活这件辅助事情失败就让整台机器停摆。
    """
    slug = str(model or "").strip()
    if not slug or not _model_probe_enabled():
        return None
    now = time.time()
    cached = _MODEL_PROBE_CACHE.get(slug)
    if cached and now - float(cached[0]) < MODEL_PROBE_TTL:
        return cached[1]
    if not _codex_provider_base_url():
        _MODEL_PROBE_CACHE[slug] = (now, None)
        return None
    alive = None
    payload = json.dumps({
        "model": slug,
        "input": "ok",
        "max_output_tokens": 8,
        "stream": False,
    }).encode("utf-8")
    req = urllib.request.Request(
        _codex_provider_base_url().rstrip("/") + "/responses",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST")
    _MODEL_PROBE_STATS["probed"] += 1
    try:
        with urllib.request.urlopen(req, timeout=MODEL_PROBE_TIMEOUT) as resp:
            body = resp.read(4096).decode("utf-8", errors="replace")
            if resp.status >= 400:
                alive = False
            else:
                # 200 但 body 里带非 null error 也算不可用；读不出结构就当可用
                # （宁放行不误杀：探活是辅助手段，不能成为新的单点故障）。
                try:
                    parsed = json.loads(body)
                except ValueError:
                    parsed = None
                if isinstance(parsed, dict) and parsed.get("error"):
                    alive = False
                    _MODEL_PROBE_STATS["dead"] += 1
                else:
                    alive = True
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = exc.read(1024).decode("utf-8", errors="replace")
        except OSError:
            pass
        if exc.code in (401, 402, 403, 429) or EXEC_MODEL_FALLBACK_PATTERN.search(detail):
            # 明确是通道侧没钱/没订阅/被拒 —— 这就是「这条通道不能派活」。
            alive = False
            _MODEL_PROBE_STATS["dead"] += 1
        else:
            alive = None
    except (urllib.error.URLError, TimeoutError, OSError):
        alive = None
    if alive is None:
        _MODEL_PROBE_STATS["unknown"] += 1
    _MODEL_PROBE_CACHE[slug] = (now, alive)
    return alive


def _fallback_order() -> list:
    raw = os.environ.get("KG_MODEL_FALLBACK_ORDER", DEFAULT_MODEL_FALLBACK_ORDER)
    return [p.strip().lower() for p in raw.split(",") if p.strip()]


def _live_model_candidates(family: str = "", extra=()) -> list:
    """按「同族其它通道 → 兜底顺序」给出候选模型，过滤掉探活明确死的。

    顺序先按 provider 优先级，再按模型目录里真实存在的 slug 落地，避免拼出
    `aibvv@gpt-6-astra` 这种目录里根本没有的组合。
    """
    family = str(family or "").strip().lower()
    slugs = _model_catalog_slugs()
    by_provider: dict = {}
    for slug in slugs:
        by_provider.setdefault(_channel_key(slug), []).append(slug)

    def best_for(provider: str) -> str:
        options = by_provider.get(provider) or []
        for slug in options:
            if family and _model_family(slug) == family:
                return slug
        if options:
            return options[0]
        # 读不到模型目录（离线门禁、目录文件被换掉）时，按 provider + 当前族
        # 拼一条候选。这样「配置把 fast/slow 都写死成同一条死通道」时仍有路可走，
        # 而不是因为读不到目录就退化成「无路可走」。
        return f"{provider}@{family}" if family else ""

    ordered = []
    for provider in _fallback_order():
        slug = best_for(provider)
        if slug:
            ordered.append(slug)
    for slug in extra:
        if slug:
            ordered.append(str(slug).strip())
    seen, out = set(), []
    for slug in ordered:
        key = slug.lower()
        if key in seen:
            continue
        seen.add(key)
        if _probe_model(slug) is False:
            log(f"[exec] 通道 {slug} 探活失败（欠费/无订阅/被拒），跳过")
            continue
        out.append(slug)
    return out


def _pick_live_model(want, extra=()) -> str | None:
    """挑一条此刻真的能用的模型；全不可用返回 None（本拍不派活）。

    这是「跑着跑着就卡住」的第二根因的正面修法：派活前先确认通道活着。
    以前是把死通道原样交出去，等 30 分钟后从日志里看到 403
    SUBSCRIPTION_NOT_FOUND，再当成「这需求做不出来」封死。
    """
    want = str(want or "").strip()
    if want and _probe_model(want) is not False:
        return want
    if want:
        log(f"[exec] 目标通道 {want} 探活失败（欠费/无订阅/被拒），改挑同族/兜底活通道")
    for slug in _live_model_candidates(_model_family(want), extra=tuple(extra)):
        if _probe_model(slug) is not False:
            log(f"[exec] 改用活通道 {slug}")
            return slug
    if want:
        log("[exec] 所有模型通道都不可用（欠费/无订阅），本拍不派活；"
            "补上额度或修好代理后下一拍自动继续（不记成需求做不出来）")
    return None


def _disk_holds_restart(rid: str, attempt: int = 0) -> bool:
    """低盘时也不许「重启/重派」worker，不只是不许首次派发。

    重试、无改动重派、通道 fallback 重挂都会新起一个 codex 进程、写同一个
    worktree，占盘方式和首次派发一模一样。准入关闭时如果只拦新派、不拦重启，
    低盘现场会自己把磁盘越写越满。这里拦住重启：worktree/分支原样保留，
    恢复到恢复线后在同一现场续跑；不消耗重试预算。
    """
    if not _disk_pressure():
        return False
    free = _disk_free_gb()
    shown = "读取失败" if free is None else f"{free:.2f}GB"
    log(f"[exec] {rid} 磁盘可用 {shown} 不足，暂不重启 worker；"
        f"保留 worktree/分支，恢复到 {EXEC_DISK_RESUME_FREE_GB:.2f}GB 后在同一现场续跑")
    return True


def _should_fallback_to_slow_model(job: dict, cfg: dict, log_path: Path) -> bool:
    """Return whether a provider-balance failure should retry on another channel.

    判据是「通道不同」，不是「模型字符串不同」。旧判据在 fast_model 与
    slow_model 配成同一条通道时恒为 False —— 于是降级变成空操作，撞上 403
    SUBSCRIPTION_NOT_FOUND 的任务直接被记成做不出来、永久封死。这正是
    2026-10-27 用户看到的「跑着跑着就不动了，只能清一轮」。

    现在要求三件事同时成立：本次失败确实是通道/额度问题；这条任务还没降级过；
    确实存在另一条**可用**通道可切（探活确认；探不到按可用处理）。
    """
    if job.get("model_fallback_used"):
        return False
    if not classify_exec_model_fallback(log_path):
        return False
    return _next_fallback_model(cfg, job.get("model")) is not None


def _fallback_targets(cfg: dict, current_model) -> list:
    """降级时按序尝试的模型列表：配置的慢/快通道在前，其后是兜底顺序里的活通道。"""
    configured = [str(cfg.get("slow_model") or ""), str(cfg.get("fast_model") or "")]
    configured = [c for c in configured if c.strip()]
    targets = list(configured)
    for slug in _live_model_candidates(_model_family(current_model),
                                       extra=tuple(configured)):
        if slug not in targets:
            targets.append(slug)
    return targets


def _next_fallback_model(cfg: dict, current_model) -> str | None:
    """选一条与当前通道不同的可用模型；都没有则返回 None（本拍不派活）。"""
    current = _channel_key(current_model)
    for candidate in _fallback_targets(cfg, current_model):
        if _channel_key(candidate) == current:
            continue
        if _probe_model(candidate) is not False:
            return candidate
    return None


def classify_exec_throttled(log_path) -> bool:
    """日志尾部是否命中网关限流（429）。

    限流和额度耗尽不同：额度耗尽要换通道，限流只要等一会儿重试。
    两者都不能算“这条需求做不出来”，否则健康任务会被限流瞬间封死。
    """
    return bool(EXEC_THROTTLE_PATTERN.search(_exec_log_tail(log_path)))


def _channel_retry_due(rec: dict) -> bool:
    """Return whether a transient channel block may restart its worker."""
    try:
        retry_at = float((rec or {}).get("retry_after_ts") or 0)
    except (TypeError, ValueError):
        retry_at = 0
    return time.time() >= retry_at


def _defer_exec_channel_failure(
        rid: str, blocked: dict, *, branch: str = "", worktree: str = "",
        error: str = "channel_unavailable", detail: str = "") -> dict:
    """Record a provider/channel failure as resumable, not as a dead task."""
    release_attempt_slot(rid)
    rec = {
        "reason": "channel_unavailable",
        "error": error,
        "branch": branch,
        "worktree": worktree,
        "retry_after_ts": time.time() + max(0.0, EXEC_CHANNEL_RETRY_SECONDS),
        "restart_worker": True,
        "detail": (detail or "")[:400],
        "ts": _now(),
    }
    blocked[rid] = rec
    log(f"[exec] {rid} 模型通道暂时不可用（{error}），"
        f"{max(0.0, EXEC_CHANNEL_RETRY_SECONDS):.0f}s 后在同一现场重试；"
        "不记 codex_fail，不压低全局并发")
    return rec


def _preserve_exec(repo, wt: Path, branch: str, rid: str, reason: str, blocked: dict,
                   detail: str = "") -> dict:
    """保留一个执行 worktree：有改动就提交成 WIP，绝不因为失败删掉在途工作。"""
    changed = _changed_paths(wt)
    commit = None
    if changed:
        # add/commit 失败也必须保留 worktree；工作区里的改动本身就是最后的现场。
        if _git_add_retry(wt, changed)[0] == 0:
            git_rc, _, _ = _git(
                wt, "commit", "-m", f"wip({rid}): {reason}, partial work preserved")
            if git_rc == 0:
                _, commit, _ = _git(wt, "rev-parse", "HEAD")
    blocked[rid] = {"reason": reason, "branch": branch, "worktree": str(wt),
                    "commit": commit, "preserve": bool(changed),
                    "detail": (detail or "")[:400], "ts": _now()}
    return {"id": rid, "outcome": reason, "branch": branch,
            "worktree": str(wt), "commit": commit, "preserve": bool(changed)}


def _model_required(cfg: dict) -> bool:
    """配置里到底有没有指定模型通道。

    没指定时返回 False —— 这时应该让 Codex CLI 用它自己的默认模型，执行器不该
    以「没有可用通道」为由拦下派发。只有「配了通道但通道全死」才是本拍不派活。
    """
    return any(str(cfg.get(k) or "").strip()
               for k in ("model", "fast_model", "slow_model"))


def _any_live_channel(cfg: dict) -> bool:
    """这台机器此刻还有没有一条能用的模型通道。

    只在「确实有活要派」时才调用 —— 探活开销小，但没活的时候不该白探。
    全不可用时整轮不派活（而不是派一个 30 分钟后才在日志里报 403 的死会话）。
    """
    wanted = [str(cfg.get("model") or ""), str(cfg.get("fast_model") or ""),
              str(cfg.get("slow_model") or "")]
    for value in wanted:
        if value.strip() and _probe_model(value.strip()) is not False:
            return True
    for slug in _live_model_candidates(""):
        if _probe_model(slug) is not False:
            return True
    return False


def _ensure_live_model(job: dict, blocked: dict) -> bool:
    """派活前确认这条 job 的通道活着；死了就换成同族活通道。

    为什么放在派发口而不是 `_exec_model()` 里：`_exec_model` 是纯路由函数
    （泳道 → fast/slow），门禁要能对它做确定性断言；「这条通道此刻能不能用」
    是要打网络的运行时事实，只应出现在真正派活的那一刻。

    返回 False 表示这台机器此刻一条活通道都没有 —— 调用方记成
    channel_unavailable（可续跑），而不是派一个 30 分钟后才在日志里报
    403 SUBSCRIPTION_NOT_FOUND 的死会话、再把任务记成「做不出来」。
    """
    rid = job.get("id") or "?"
    model = str(job.get("model") or "").strip()
    if model and _probe_model(model) is not False:
        return True
    if not model:
        return True  # 用默认模型，交给 CLI 自己决定；不在这一层拦。
    cfg = job.get("cfg") or {}
    replacement = _pick_live_model(model, extra=(
        str(cfg.get("slow_model") or ""), str(cfg.get("fast_model") or "")))
    if replacement and replacement != model:
        log(f"[exec] {rid} 通道 {model} 不可用，改派 {replacement}")
        job["model"] = replacement
        return True
    _defer_exec_channel_failure(
        rid, blocked, branch=str(job.get("branch") or ""),
        worktree=str(job.get("worktree") or ""), error="no_live_channel",
        detail="所有候选模型通道探活均失败（欠费/无订阅/被拒）")
    return False


def _exec_model(item: dict, cfg: dict) -> str | None:
    """Pick a predictable model per task: quick bug/gate work uses the fast lane.

    The old configuration only had one model and left it empty; the launchd
    process therefore fell back to the general Codex model. That made worker
    behaviour impossible to reason about and caused the wrong latency budget.
    """
    if cfg.get("model"):
        return str(cfg["model"])
    # 面板的三档任务模型先于 legacy fast/slow。配置留空时这里不返回，继续走
    # 下面已验证过的离线/交互分类，老项目不需要迁移配置。
    level = _exec_route_level(item)
    routes = cfg.get("model_routes") if isinstance(cfg.get("model_routes"), dict) else {}
    route = routes.get(level) if isinstance(routes.get(level), dict) else {}
    route_model = str(route.get("model") or "").strip()
    if route_model:
        return route_model
    # 29 号离线批次把「文档、审计、只读盘点」这类不赶交互的任务放到慢通道，
    # 避免把 aibvv 快速额度烧在低时敏任务上。命中关键词才走慢卡，否则保持
    # 原有行为：bug/gate/resolve 走 fast_model，其它走 slow_model。
    title = str(item.get("title") or "")
    slug = str(item.get("slug") or item.get("id") or "")
    hay = f"{title}\n{slug}".lower()
    offline_markers = (
        "29号离线", "离线可并行", "只读", "审计", "盘点", "草案",
        "官网结构", "marketing", "docs/29-oct", "source 失败账本",
        "失败账本", "统计", "不依赖", "不发布",
    )
    if any(m in hay for m in offline_markers) and cfg.get("slow_model"):
        return str(cfg["slow_model"])
    # visual 也是「要跟用户来回几轮」的活：界面改一版就被退回重改一次，
    # 卡在慢通道上时每一轮都要重新排队，比 bug 类更吃交互延迟。
    # 2026-10-23 实测 L-0030 / L-0031 两条移动端视觉任务被分到慢卡，
    # 用户当场看到的现象就是「UI 改动半天没反应」。
    # ux 与 visual 是同一类「界面体验」活，都要跟用户来回改稿，一并走快卡。
    fast_kinds = ("bug", "gate", "resolve", "visual", "ux")
    if (item.get("kind") or "") in fast_kinds and cfg.get("fast_model"):
        return str(cfg["fast_model"])
    return str(cfg.get("slow_model") or cfg.get("fast_model") or "") or None


def _exec_route_level(item: dict) -> str:
    """把工程项映射到用户能理解的三档，而不是把 raw model slug 搬上面板。"""
    value = " ".join(str(item.get(key) or "") for key in ("kind", "lane", "type")).lower()
    quick = ("bug", "gate", "resolve", "visual", "ux")
    deep = ("arch", "prd", "research", "decision", "plan")
    if any(word in value for word in quick):
        return "quick"
    if any(word in value for word in deep):
        return "deep"
    return "standard"


def _exec_route_effort(item: dict, cfg: dict) -> str:
    routes = cfg.get("model_routes") if isinstance(cfg.get("model_routes"), dict) else {}
    level = _exec_route_level(item)
    route = routes.get(level) if isinstance(routes.get(level), dict) else {}
    effort = str(route.get("reasoning_effort") or "").strip()
    if effort in MODEL_ROUTE_EFFORTS:
        return effort
    legacy = str(cfg.get("reasoning_effort") or "").strip()
    if legacy in MODEL_ROUTE_EFFORTS:
        return legacy
    return "medium"


def _prepare_resolve_exec(item: dict, cfg: dict, blocked: dict) -> dict:
    """Prepare a Codex worker inside the resolve worktree already registered by kgctl."""
    slug = item.get("slug") or ""
    rec = _resolve_task(slug)
    if not rec:
        blocked[item["id"]] = {"reason": "resolve_missing", "ts": _now()}
        return {"id": item["id"], "outcome": "resolve_missing"}
    wt = Path(rec.get("worktree") or "")
    branch = rec.get("resolve_branch") or ""
    if not wt.exists() or not branch:
        blocked[item["id"]] = {"reason": "resolve_missing", "ts": _now()}
        return {"id": item["id"], "outcome": "resolve_missing"}
    codex = _codex_bin()
    if not codex:
        blocked[item["id"]] = {"reason": "no_codex", "ts": _now()}
        return {"id": item["id"], "outcome": "no_codex"}
    log_path = _exec_dir() / f"resolve-{_exec_slug(slug)}.log"
    model = _exec_model(item, cfg)
    if not model and _model_required(cfg):
        # resolve 现场是 kgctl 建好、可能带在途成果的，绝不删；只不派会话。
        log(f"[exec] {item['id']} 没有可用模型通道，resolve 现场保留，本拍不派会话")
        _defer_exec_channel_failure(
            item["id"], blocked, branch=branch, worktree=str(wt),
            error="no_live_channel",
            detail="所有候选模型通道探活均失败（欠费/无订阅/被拒）")
        return {"id": item["id"], "outcome": "channel_unavailable",
                "retry_next_cycle": True}
    return {"id": item["id"], "outcome": "ready", "item": item, "cfg": cfg,
            "repo": str(_state_repo() or ""), "branch": branch, "worktree": str(wt),
            "codex": codex, "log": str(log_path), "model": model,
            "started_at": _now(), "recover": False,
            "result": {"id": item["id"], "branch": branch, "worktree": str(wt)}}


def _exec_target(item: dict, cfg: dict, repo) -> tuple:
    """一条需求对应的 (branch, worktree, slug)。

    _prepare_exec 建现场、派发限额判断「是不是已有在途成果」都用这一套命名；
    两边各写一份会让限额闸门看到的工作区和真实要用的对不上。
    """
    rid = item.get("id") or "?"
    prefix = cfg.get("branch_prefix", "codex/")
    slug = f"{_exec_slug(rid)}-{_exec_slug(item.get('title') or '')}"
    branch = f"{prefix}exec-{slug}"
    wt = Path(repo).parent / f"{Path(repo).name}-exec-{slug}"
    return branch, wt, slug


def _exec_has_inflight_work(item: dict, cfg: dict, repo) -> bool:
    """这条需求是否已经有在途成果（真分支 + 未提交改动或未落提交）。

    只读判断，不动任何文件。用途：已在途的成果只需走收口门禁，不会再拉起
    新的 Codex 会话，因此不该被「同一需求派了太多次」的上限挡住。
    """
    if not repo:
        return False
    try:
        conf = central_config.load(repo)
        main_branch = conf.get("main_branch", "main")
        _branch, wt, _slug = _exec_target(item, cfg, repo)
        real_wt = wt if wt.exists() else (_worktree_for_branch(repo, _branch) or wt)
        if real_wt.exists() and _changed_paths(real_wt):
            return True
        if _branch_pending_commits(repo, _branch, main_branch):
            return True
    except Exception:
        return False
    return False


def _prepare_exec(item: dict, cfg: dict, blocked: dict,
                  force_session: bool = False) -> dict:
    """Create the isolated worktree for one worker without waiting for it.

    Returning a job description separates worker startup from worker
    completion. The daemon can fill several slots in one cycle while keeping
    a single, separate ``land`` critical section.
    """
    rid = item.get("id") or "?"
    repo = _state_repo()
    if not repo:
        return {"id": rid, "outcome": "no_repo"}
    conf = central_config.load(repo)
    main_branch = conf.get("main_branch", "main")
    prefix = conf.get("branch_prefix", "codex/")
    branch, wt, slug = _exec_target(item, conf, repo)
    # 旧实现一见 worktree / 分支已存在就永久记 leftover，且自己从不清理残留，于是任何
    # 首次收口没走完的需求都会永远卡住（L-0029/L-0030 反复 leftover 的结构根因）。
    # 改为非破坏性自愈：有在途改动、或分支上已有未落提交，都接着走同一道门禁收口；
    # 只有真正没有任何成果（无未提交改动且分支不领先 main）的残留才清掉重建。
    # 绝不丢未提交改动，也绝不删掉已经提交、只是没走完落盘的那笔提交。
    existing = _git(repo, "rev-parse", "--verify", branch)[0] == 0 or wt.exists()
    # 分支可能还登记在别的路径（例如老版本只把旧的 kg-trunk-* worktree 留了下来）。
    # 直接沿用登记在案的现场，而不是用新路径重建/删除；在途改动和未落提交都不丢。
    existing_wt = wt if wt.exists() else (_worktree_for_branch(repo, branch) or wt)
    existing |= existing_wt.exists()
    # A 429/provider failure preserves the worktree but invalidates the
    # session. Restart Codex in that same worktree so partial files are visible
    # to the next worker, while recover=True remains reserved for work that is
    # already delivered and only needs landing.
    if force_session and _git(repo, "rev-parse", "--verify", branch)[0] == 0:
        if not existing_wt.exists():
            _git(repo, "worktree", "prune")
            _added = _add_worktree_admitted(repo, existing_wt, branch)
            if not _added["ok"]:
                _reason = _added.get("admission", {}).get("reason") or "worktree_add_fail"
                blocked[rid] = {"reason": "worktree_preserved",
                                "worktree": str(existing_wt), "branch": branch,
                                "admission": _added.get("admission"), "ts": _now()}
                log(f"[exec] {rid} 限流后重挂 worktree 被拒（{_reason}）：{_added['err'][:200]}")
                return {"id": rid, "outcome": "worktree_preserved",
                        "branch": branch, "worktree": str(existing_wt)}
            _link_side_dirs(existing_wt, conf)
        codex = _codex_bin()
        if not codex:
            blocked[rid] = {"reason": "no_codex", "ts": _now()}
            return {"id": rid, "outcome": "no_codex"}
        log(f"[exec] {rid} 通道退避结束，沿用原 worktree 重开会话（不按 recover 直接落盘）")
        return {"id": rid, "outcome": "ready", "item": item, "cfg": cfg,
                "repo": str(repo), "branch": branch, "worktree": str(existing_wt),
                "codex": codex, "log": str(_exec_dir() / f"{slug}.log"),
                "model": _exec_model(item, cfg), "started_at": _now(),
                "recover": False,
                "result": {"id": rid, "branch": branch,
                           "worktree": str(existing_wt)}}
    # If a leftover was cleaned and recreated, it is no longer an in-flight
    # branch and must get a fresh worker. Returning the stale `existing` flag
    # here made every rebuilt slot start as recover=True, so no codex session
    # was ever spawned and the pool spun without doing work.
    changed_in_flight = _changed_paths(existing_wt) if existing_wt.exists() else []
    if existing and (changed_in_flight or _branch_pending_commits(repo, branch, main_branch)):
        return {"id": rid, "outcome": "ready", "item": item, "cfg": cfg,
                "repo": str(repo), "branch": branch, "worktree": str(existing_wt),
                "log": str(_exec_dir() / f"{slug}.log"), "recover": True,
                "result": {"id": rid, "branch": branch, "worktree": str(existing_wt)}}
    if existing:
        if not _knob("reap_worktrees", True):
            if not existing_wt.exists():
                # The branch survives but its worktree directory is gone
                # (collected by an older cycle). Re-attach a worktree to the
                # same branch instead of blocking dispatch forever on a
                # phantom path; nothing is deleted.
                _git(repo, "worktree", "prune")
                _added = _add_worktree_admitted(repo, existing_wt, branch)
                if _added["ok"]:
                    log(f"[exec] {rid} 复用保留分支 {branch}（原 worktree 已不存在）")
                    _link_side_dirs(existing_wt, conf)
                    _codex2 = _codex_bin()
                    if not _codex2:
                        blocked[rid] = {"reason": "no_codex", "ts": _now()}
                        return {"id": rid, "outcome": "no_codex"}
                    return {"id": rid, "outcome": "ready", "item": item,
                            "cfg": cfg, "repo": str(repo), "branch": branch,
                            "worktree": str(existing_wt), "codex": _codex2,
                            "log": str(_exec_dir() / f"{slug}.log"),
                            "model": _exec_model(item, cfg),
                            "started_at": _now(), "recover": False,
                            "result": {"id": rid, "branch": branch,
                                       "worktree": str(existing_wt)}}
                else:
                    _reason = _added.get("admission", {}).get("reason") or "worktree_add_fail"
                    blocked[rid] = {"reason": "worktree_preserved",
                                    "worktree": str(existing_wt), "branch": branch,
                                    "admission": _added.get("admission"), "ts": _now()}
                    log(f"[exec] {rid} 复用分支建 worktree 被拒（{_reason}）："
                        f"{_added['err'][:200]}")
                    return {"id": rid, "outcome": "worktree_preserved",
                            "branch": branch, "worktree": str(existing_wt)}
            blocked[rid] = {
                "reason": "worktree_preserved",
                "worktree": str(existing_wt),
                "branch": branch,
                "ts": _now(),
            }
            log(f"[exec] {rid} 保留现有 worktree/分支（reap_worktrees=false），不删除、不重建")
            return {"id": rid, "outcome": "worktree_preserved",
                    "branch": branch, "worktree": str(existing_wt)}
        else:
            _git(repo, "worktree", "remove", "--force", str(existing_wt))
            if _git(repo, "rev-parse", "--verify", branch)[0] == 0:
                _git(repo, "branch", "-D", branch)
            log(f"[exec] {rid} 残留 worktree/分支已清掉（无未提交改动、分支无未落提交），重建")
    _git(repo, "fetch", "origin", main_branch)
    _, base, _ = _git(repo, "rev-parse", f"origin/{main_branch}")
    if not base:
        _, base, _ = _git(repo, "rev-parse", main_branch)
    added = _add_worktree_admitted(repo, wt, branch, base=base)
    if not added["ok"]:
        admission = added.get("admission") or {}
        reason = admission.get("reason") or "worktree_fail"
        log(f"[exec] 建 worktree 被拒 {rid}: {reason} "
            f"free={admission.get('free_gb')} count={admission.get('worktree_count')} "
            f"cap={admission.get('worktree_cap')} err={added['err'][:300]}")
        blocked[rid] = {"reason": reason, "admission": admission, "ts": _now()}
        return {"id": rid, "outcome": reason}
    _link_side_dirs(wt, conf)

    codex = _codex_bin()
    result = {"id": rid, "branch": branch, "worktree": str(wt)}
    if not codex:
        log("[exec] 找不到 codex 可执行文件（设 KG_EXEC_CMD 或把 codex 放进 PATH）")
        blocked[rid] = {"reason": "no_codex", "ts": _now()}
        _git(repo, "worktree", "remove", "--force", str(wt))
        _git(repo, "branch", "-D", branch)
        return {"id": rid, "outcome": "no_codex"}

    log_path = _exec_dir() / f"{slug}.log"
    model = _exec_model(item, cfg)
    if not model and _model_required(cfg):
        # 所有模型通道都欠费/无订阅：本拍不派活。这里刚建的是全新 worktree/分支
        # （没有任何成果），收回即可；同时如实写进 blocked，把失败原因记成
        # 「机器没有可用通道」而不是「这条需求做不出来」。
        log(f"[exec] {rid} 没有可用模型通道，撤掉刚建的空 worktree，本拍不派活")
        _git(repo, "worktree", "remove", "--force", str(wt))
        if _git(repo, "rev-parse", "--verify", branch)[0] == 0:
            _git(repo, "branch", "-D", branch)
        _defer_exec_channel_failure(
            rid, blocked, branch=branch, worktree="", error="no_live_channel",
            detail="所有候选模型通道探活均失败（欠费/无订阅/被拒）")
        return {"id": rid, "outcome": "channel_unavailable",
                "retry_next_cycle": True}
    return {"id": rid, "outcome": "ready", "item": item, "cfg": cfg,
            "repo": str(repo), "branch": branch, "worktree": str(wt),
            "codex": codex, "log": str(log_path), "model": model,
            "started_at": _now(), "recover": False,
            "result": {"id": rid, "branch": branch, "worktree": str(wt)}}


def _exec_command(job: dict) -> list:
    """Build the Codex CLI command for one prepared job.

    这里是**每一次真正起会话**的唯一出口 —— 首次派发、限流重挂、额度降级重挂、
    基础设施退避重试、守护重启后的接管，全都走它。所以「通道此刻还活着吗」必须
    在这里再确认一次：只在派发口查一次是不够的，重挂会沿用 job 里缓存的旧模型名，
    于是一条死通道能在重试里再烧 6 次、每次都是 403。探活结果带 TTL 缓存，重复
    调用不打上游。
    """
    cfg = job["cfg"]
    wt = Path(job["worktree"])
    _cached_model = str(job.get("model") or "").strip()
    if _cached_model and _model_probe_enabled() and _probe_model(_cached_model) is False:
        _live = _pick_live_model(_cached_model, extra=(
            str(cfg.get("slow_model") or ""), str(cfg.get("fast_model") or "")))
        if _live:
            log(f"[exec] {job.get('id') or '?'} 重挂时发现通道 {_cached_model} 已不可用，"
                f"改用 {_live}")
            job["model"] = _live
    cmd = [*job["codex"], "exec", "-C", str(wt), "-s", cfg["sandbox"],
           "--skip-git-repo-check"]
    for d in cfg.get("add_dirs") or []:
        cmd += ["--add-dir", str(d)]
    if job.get("model"):
        cmd += ["-m", job["model"]]
    effort = _exec_route_effort(job.get("item") or {}, cfg)
    cmd += ["-c", f'model_reasoning_effort="{effort}"']
    prompt = _exec_prompt(job["item"])
    if job.get("no_change_retry"):
        prompt += ("\n\n重要：上一次自动执行没有产生任何工作区改动，不能作为完成。"
                   "现在必须重新执行能留下改动的命令（写文件、修文本、补配置等），"
                   "并在命令后立刻自证。不要再做一轮只读检查。")
    cmd += [prompt]
    return cmd


def _abort_launched(launched: dict, err: str) -> None:
    """生命周期落账失败后，绝不留一个没有账本的活进程。"""
    proc = launched.get("proc")
    if proc is not None:
        try:
            if proc.poll() is None:
                try:
                    os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
                except OSError:
                    proc.kill()
        except Exception as exc:
            log(f"[exec] 回收未落账 worker 失败（继续报错）：{exc!r}")
    fh = launched.get("fh")
    if fh is not None:
        try:
            fh.close()
        except OSError:
            pass
    log(f"[exec] 生命周期落账失败，已回收本次启动：{err}")


def _spawn_with_lifecycle(job: dict, log_path: Path, note: str) -> tuple | None:
    """重试/降级/无改动重派共用的启动口：先升 generation，再 Popen。"""
    launched: dict[str, object] = {}

    def launch() -> int:
        fh = log_path.open("a", encoding="utf-8")
        if note:
            fh.write(note)
            fh.flush()
        try:
            proc = subprocess.Popen(
                _exec_command(job), stdin=subprocess.DEVNULL, stdout=fh,
                stderr=subprocess.STDOUT, cwd=str(job["worktree"]),
                start_new_session=True)
        except Exception:
            fh.close()
            raise
        launched["fh"] = fh
        launched["proc"] = proc
        return proc.pid

    _projection, err = exec_lifecycle.start_or_resume(
        job, launch, runtime=RUNTIME, reason=note.strip() or "auto_exec 重试")
    if err:
        log(f"[exec] {job.get('id') or '?'} 重试启动被生命周期闸拦住：{err}")
        _abort_launched(launched, err)
        job["start_error"] = str(err)
        return None
    job.pop("start_error", None)
    proc = launched["proc"]
    job["proc"], job["fh"], job["pid"] = proc, launched["fh"], proc.pid
    return proc, launched["fh"]


def _start_exec(job: dict) -> dict | None:
    """Start one prepared Codex worker without waiting for it."""
    if job.get("recover"):
        # No new session is needed; make the existing branch immediately
        # reapable so the same supervisor performs add/commit/land.
        _projection, err = exec_lifecycle.mark_recovered(job, runtime=RUNTIME)
        if err:
            log(f"[exec] {job.get('id') or '?'} 恢复现场生命周期落账失败：{err}")
            job["start_error"] = str(err)
            return None
        job["proc"] = _finished_proc()
        return job
    wt = Path(job["worktree"])
    log_path = Path(job["log"])
    cmd = _exec_command(job)
    log(f"[exec] 派发 {job['id']} -> {job['branch']}（worktree={wt}, "
        f"codex={job['codex'][0]}, model={job.get('model') or 'default'}）")
    launched: dict[str, object] = {}

    def launch() -> int:
        fh = log_path.open("w", encoding="utf-8")
        try:
            proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=fh,
                                    stderr=subprocess.STDOUT, cwd=str(wt),
                                    start_new_session=True)
        except Exception:
            fh.close()
            raise
        launched["fh"] = fh
        launched["proc"] = proc
        return proc.pid

    # 账本先落 start.requested/worker.started，launch 只由 lifecycle 内部调用。
    # 账本损坏、授权不合法或状态冲突时这里直接返回错误，绝不裸 Popen。
    _projection, err = exec_lifecycle.start_or_resume(
        job, launch, runtime=RUNTIME)
    if err:
        log(f"[exec] {job.get('id') or '?'} 无法启动 worker：{err}")
        _abort_launched(launched, err)
        job["start_error"] = str(err)
        return None
    job.pop("start_error", None)
    job["proc"] = launched["proc"]
    job["fh"] = launched["fh"]
    job["pid"] = int(launched["proc"].pid)
    return job


def _reap_exec(job: dict, blocked: dict) -> dict:
    """Wait for one worker; implementation is concurrent, landing is not."""
    rid = job["id"]
    item, cfg = job["item"], job["cfg"]
    repo, wt, branch = Path(job["repo"]), Path(job["worktree"]), job["branch"]
    log_path = Path(job["log"])
    if job.get("recover"):
        log(f"[exec] {rid} 已有在途 worktree -> 跳过新会话，接着收口")
        if item.get("kind") == "resolve":
            return _finish_resolve_exec(
                item, cfg, repo, wt, branch, rid,
                {"id": rid, "branch": branch, "worktree": str(wt)}, blocked)
        return _finish_exec(item, cfg, repo, wt, branch, rid,
                            {"id": rid, "branch": branch, "worktree": str(wt)}, blocked,
                            log_path)
    retries = max(0, int(cfg.get("retries", EXEC_INFRA_RETRIES)))
    no_change_retries = max(0, int(cfg.get("no_change_retries",
                                           EXEC_NO_CHANGE_RETRIES)))
    total, attempt, code, infra = (retries + no_change_retries + 1,
                                   int(job.get("attempts") or 0), 0, False)
    result = job["result"]
    while True:
        attempt += 1
        if attempt > 1:
            if job.get("model_fallback_used"):
                retry_note = ("模型通道欠费/额度失败，切到慢通道重试"
                              f"（model={job.get('model') or 'default'}）")
            else:
                retry_note = f"第 {attempt}/{total} 次重试"
            if _disk_holds_restart(rid):
                job["disk_held"] = True
                job.pop("proc", None)
                result.update({"outcome": "relaunched",
                               "retry_next_cycle": True,
                               "retry_reason": "disk_held"})
                return result
            log(f"[exec] {rid} {retry_note}"
                f"（同一 worktree={wt}，日志 {log_path}）")
            if job.get("model_fallback_used"):
                note = (f"\n===== auto_exec 模型通道额度失败，"
                        f"切换到 slow_model 重试（{_now()}，"
                        f"model={job.get('model') or 'default'}）=====\n")
            elif job.get("no_change_retry"):
                note = (f"\n===== auto_exec 无改动重试 {attempt}/{total} 次"
                        f"（{_now()}，上一次退出码={code}）=====\n")
            else:
                note = (f"\n===== auto_exec 重试 第 {attempt}/{total} 次"
                        f"（{_now()}，上一次退出码={code}，"
                        f"判定为基础设施抖动）=====\n")
            spawned = _spawn_with_lifecycle(job, log_path, note)
            if spawned is None:
                code = 125
                break
            job["proc"], job["fh"] = spawned
        try:
            code = job["proc"].wait(timeout=cfg["timeout"])
        except subprocess.TimeoutExpired:
            # Reap the whole worker process group. Leaving the child alive
            # would occupy a slot forever and duplicate work on the next poll.
            try:
                os.killpg(os.getpgid(job["proc"].pid), signal.SIGKILL)
            except OSError:
                job["proc"].kill()
            try:
                job["proc"].wait(timeout=30)
            except subprocess.TimeoutExpired:
                pass
            code = 124
            # Popen.poll() gates _reap_exec. A killed process may not have a
            # returncode yet on every platform, so synchronize it explicitly.
            job["proc"].returncode = 124
        finally:
            try:
                fh = job.get("fh")
                if fh is not None:
                    fh.close()
            except (AttributeError, OSError):
                pass
            job.pop("fh", None)
        result["exit"] = code
        log(f"[exec] {rid} codex 退出码={code}（第 {attempt}/{total} 次，日志 {log_path}）")
        # Some CLI/provider combinations print a 403 balance error and still
        # exit 0. Provider failure must win over the process exit code.
        if _should_fallback_to_slow_model(job, cfg, log_path):
            next_model = _next_fallback_model(cfg, job.get("model"))
            if not next_model:
                # 没有另一条活通道可切：这不是「需求做不出来」，而是这台机器
                # 此刻没有可用的模型通道。按通道不可用退避重试，别把任务封死。
                _defer_exec_channel_failure(
                    rid, blocked, branch=branch, worktree=str(wt),
                    error="no_live_channel",
                    detail=_exec_log_tail(log_path, limit=400))
                result.update({"outcome": "channel_unavailable",
                               "retry_next_cycle": True})
                return result
            job["model"] = next_model
            job["model_fallback_used"] = True
            detail_tail = _exec_log_tail(log_path, limit=400).strip()
            log(f"[exec] {rid} 判定为模型通道额度失败，切到备用通道="
                f"{job['model']} 重跑；日志尾部: {detail_tail[-120:]}")
            # Relaunch and return immediately. Waiting here would stop the
            # daemon loop from filling the remaining configured slots.
            if _disk_holds_restart(rid):
                job["disk_held"] = True
                job.pop("proc", None)
                result.update({"outcome": "relaunched",
                               "retry_next_cycle": True,
                               "retry_reason": "disk_held",
                               "model": job.get("model")})
                return result
            note = ("\n===== auto_exec 模型通道额度失败，切换到 slow_model 重试"
                    f"（{_now()}，model={job.get('model') or 'default'}）=====\n")
            spawned = _spawn_with_lifecycle(job, log_path, note)
            if spawned is None:
                code = 125
                break
            job["proc"], job["fh"] = spawned
            job["pid"] = job["proc"].pid
            job["detached"] = False
            job["relaunched_at"] = _now()
            job["attempts"] = attempt
            result.update({"attempts": attempt, "outcome": "relaunched",
                           "model": job.get("model")})
            return result
        if code == 0:
            if (job.get("model_fallback_used")
                    and classify_exec_model_fallback(log_path)):
                code = 1
                infra = True
            elif not _changed_paths(wt):
                tries = int(job.get("no_change_tries") or 0)
                if tries < no_change_retries:
                    if _disk_holds_restart(rid):
                        job["disk_held"] = True
                        job.pop("proc", None)
                        result.update({"outcome": "relaunched",
                                       "retry_next_cycle": True,
                                       "retry_reason": "disk_held"})
                        return result
                    job["no_change_tries"] = tries + 1
                    job["no_change_retry"] = True
                    job["attempts"] = attempt
                    log(f"[exec] {rid} 退出 0 但无改动，异步重派 "
                        f"{tries + 1}/{no_change_retries}（工作区和槽位都保留）")
                    note = (f"\n===== auto_exec 退出 0 但无改动，异步重派 "
                            f"{tries + 1}/{no_change_retries}（{_now()}）=====\n")
                    spawned = _spawn_with_lifecycle(job, log_path, note)
                    if spawned is None:
                        code = 125
                    else:
                        job["proc"], job["fh"] = spawned
                        job["pid"] = job["proc"].pid
                        job["relaunched_at"] = _now()
                        result.update({"attempts": attempt, "outcome": "relaunched",
                                       "retry_reason": "no_changes"})
                        return result
            if code == 0:
                break
        # Do not burn the supervisor's single reaping thread on repeated 429
        # sleeps. Defer this task briefly and keep every other slot moving.
        if classify_exec_throttled(log_path):
            break
        # Timeouts and startup failures are not retried. Only a transport
        # failure with a matching log tail gets another attempt.
        infra = code not in (124, 125) and classify_exec_infra_failure(log_path)
        if (not infra and job.get("model_fallback_used")
                and classify_exec_model_fallback(log_path)):
            infra = True
        if not infra or attempt > retries:
            break
        delay = EXEC_INFRA_BACKOFF * (2 ** (attempt - 1))
        log(f"[exec] {rid} 判定为基础设施抖动（退出码={code}），{delay:.0f}s 后重试")
        time.sleep(delay)
    result["attempts"] = attempt
    job["attempts"] = attempt
    if job.get("start_error"):
        # Fail at spawn time, not by waiting a full worker timeout later.
        code = 125
    if code != 0:
        if classify_exec_throttled(log_path):
            _defer_exec_channel_failure(
                rid, blocked, branch=branch, worktree=str(wt), error="throttled",
                detail=_exec_log_tail(log_path, limit=400))
            result.update({"outcome": "channel_unavailable",
                           "retry_next_cycle": True})
            return result
        # 通道欠费/无订阅（403 SUBSCRIPTION_NOT_FOUND）不是「这条需求做不出来」。
        # 以前它会落成 codex_exit_1 并被永久暂缓 —— 用户看到的就是「一堆活卡着不动」。
        # 现在统一按「通道暂时不可用」退避：现场保留，补上额度后自动续跑。
        if classify_exec_model_fallback(log_path):
            _defer_exec_channel_failure(
                rid, blocked, branch=branch, worktree=str(wt),
                error="provider_unavailable",
                detail=_exec_log_tail(log_path, limit=400))
            result.update({"outcome": "channel_unavailable",
                           "retry_next_cycle": True})
            return result
        reason = "codex_infra_fail" if infra else f"codex_exit_{code}"
        detail = ""
        if infra:
            detail = (f"基础设施抖动，同一 worktree 重试 {attempt - 1} 次仍失败；"
                      f"日志尾部: {_exec_log_tail(log_path)[-200:].strip()}")
        if item.get("kind") == "resolve":
            preserved = _preserve_exec(repo, wt, branch, rid, reason, blocked, detail=detail)
            if preserved.get("preserve"):
                result.update({"outcome": "codex_fail_preserved",
                               "commit": preserved.get("commit"),
                               "worktree": preserved.get("worktree")})
            else:
                blocked[rid] = {"reason": reason, "ts": _now()}
                result["outcome"] = "codex_fail"
            return result
        preserved = _preserve_exec(repo, wt, branch, rid, reason, blocked, detail=detail)
        if preserved.get("preserve"):
            result.update({"outcome": "codex_fail_preserved",
                           "commit": preserved.get("commit"),
                           "worktree": preserved.get("worktree")})
        else:
            blocked[rid] = {"reason": reason, "ts": _now()}
            _cleanup_exec(repo, wt, branch)
            result["outcome"] = "codex_fail"
        return result
    result["ready_to_finish"] = True
    result["outcome"] = "worker_done"
    return result


def _finish_exec(item, cfg, repo, wt, branch, rid, result, blocked,
                 log_path) -> dict:
    """codex 已实现（或从在途现场恢复）之后的公共收尾：add -> commit -> land -> close。"""
    conf = central_config.load(repo)
    main_branch = conf.get("main_branch", "main")
    # 把 codex 留下的改动显式提交（不 git add -A；只加 status 里列出的、非忽略的路径）。
    changed = _changed_paths(wt)
    pending = _branch_pending_commits(repo, branch, main_branch)
    if changed:
        add_rc, add_err = _git_add_retry(wt, changed)
        if add_rc != 0:
            log(f"[exec] {rid} git add 失败，重试后仍失败：{(add_err or '')[:300]}")
            return _preserve_exec(repo, wt, branch, rid, "add_fail", blocked, detail=add_err)
        title = (item.get("title") or "").strip().replace("\n", " ")[:60]
        msg = f"exec({item.get('id')}): {title}".rstrip()
        if _git(wt, "commit", "-m", msg)[0] != 0:
            return _preserve_exec(repo, wt, branch, rid, "commit_fail", blocked)
        _, commit, _ = _git(wt, "rev-parse", "HEAD")
        result["commit"] = commit
    elif pending:
        # 上一轮已经把改动提交进分支、只是没走完落盘（例如守护在 land 前退出）。
        # 重复实现会覆盖既定成果；直接把这笔提交交给同一道门禁收口。
        _, commit, _ = _git(repo, "rev-parse", branch)
        result["commit"] = commit or result.get("commit")
        log(f"[exec] {rid} worktree 干净但分支已有未落提交 -> 直接收口 {(commit or '')[:12]}")
    else:
        nested = _nested_exec_worktrees(wt)
        if nested:
            log(f"[exec] {rid} 外层 worktree 无改动，但嵌套 clone 有在途改动："
                f"{nested}；保留现场，不按 no_changes 清理")
            blocked[rid] = {"reason": "nested_clone_preserved", "branch": branch,
                            "worktree": str(wt), "nested": nested, "ts": _now()}
            result["outcome"] = "nested_clone_preserved"
            return result
        # 「没有改动」有两种完全不同的成因：真的做完了不需要改，和会话被
        # 额度耗尽/限流中途掐断（日志里有 403 insufficient balance、429），
        # 后者是通道问题、不是需求做不出来。把它记成 no_changes 会永久封死
        # 这条任务；这里先认通道失败，并按「不是这条任务的错」处理。
        channel_error = ""
        if classify_exec_throttled(log_path):
            channel_error = "throttled"
        elif classify_exec_model_fallback(log_path):
            channel_error = "provider_unavailable"
        if channel_error:
            _defer_exec_channel_failure(
                rid, blocked, branch=branch, worktree=str(wt),
                error=channel_error, detail=_exec_log_tail(log_path, limit=400))
            result.update({"outcome": "channel_unavailable",
                           "retry_next_cycle": True})
            return result
        log(f"[exec] {rid} 没有产生改动，记为无变化")
        # A worker may have no pending changes because its target commit was
        # already landed by an earlier pass. Keep the ledger accurate in that
        # case instead of leaving an open no_changes row forever.
        commit = str(item.get("commit") or "").strip()
        if commit:
            ancestor_rc, _, _ = _git(repo, "merge-base", "--is-ancestor",
                                     commit, main_branch)
            if ancestor_rc == 0:
                allowed, reason = _auto_close_allowed(repo, rid, commit)
                if allowed:
                    _run_truthctl(["close", rid, "auto-close: commit already in main"],
                                  extra_env={"KG_TRUTH_COMMIT": commit})
                else:
                    log(f"[exec] {rid} auto-close blocked ({reason}, "
                        f"commit={commit[:12]})")
        # 不写进 blocked：no_changes 只是「这一拍没做出东西」，不是「这活做不成」。
        # 永久阻塞会让额度抖动/超时中断过的任务再也不被重派。
        blocked.pop(rid, None)
        _cleanup_exec(repo, wt, branch)
        result["outcome"] = "no_changes"
        return result

    lrc, lout = run_kgctl(["land", branch], timeout=LAND_TIMEOUT)
    kind = classify_land(lout, lrc)
    if kind == "error":
        # fetch/push 的 TLS 或网络抖动会把整条 land 记成 error（常见为 rc=1 的
        # fetch origin/main 失败，少见于 124 超时）；真实冲突/门禁失败会被归成
        # conflict/gate_fail/merge_fail 等其他 kind。error 重试一次即可，不用把
        # 可落盘分支长期留在 exec_blocked。
        log(f"[exec] {rid} land error（可能是网络抖动），串行重试一次")
        lrc, lout = run_kgctl(["land", branch], timeout=LAND_TIMEOUT)
        kind = classify_land(lout, lrc)
    log_block(f"exec land {branch} -> {kind}", lrc, lout)
    result["land"] = kind
    if kind == "landed":
        evidence = lout.strip()[-800:]
        trc, tout = _run_truthctl(["close", rid, "auto-exec 已实现并落盘"],
                                  extra_env={"KG_TRUTH_COMMIT": commit,
                                             "KG_TRUTH_EVIDENCE": evidence})
        log(f"[exec] close {rid} rc={trc}: {tout.strip()[:200]}")
        if trc != 0:
            # 代码已经在 main，但台账没收口。此时删掉 worktree/分支再派一次，等于
            # 重复实现同一条并可能覆盖他人工作；保留现场并登记，等待人工处理。
            blocked[rid] = {"reason": "landed_close_fail", "branch": branch,
                            "worktree": str(wt), "commit": commit,
                            "close_rc": trc, "ts": _now()}
            result["outcome"] = "landed_close_fail"
            return result
        _cleanup_exec(repo, wt, branch)
        result["outcome"] = "landed"
        return result
    # 锁竞争不是失败：另一条 land 正在跑，等它结束再试就行。
    # 把它记成永久的 land_locked 阻塞，等于把「排在我前面的人还没完」
    # 判成「这活做不成」，任务会一直躺到人工干预。
    if kind == "locked":
        result["outcome"] = "land_locked"
        result["retry_next_cycle"] = True
        log(f"[exec] {rid} 落盘锁被占用，本轮让路，下一拍重试（不算阻塞）")
        return result
    # 执行者已经交付了提交，任何落盘失败都保留 worktree 和分支，避免丢掉在途工作。
    blocked[rid] = {"reason": f"land_{kind}", "branch": branch,
                    "worktree": str(wt), "commit": commit, "ts": _now()}
    result["outcome"] = f"land_{kind}"
    return result


def _cleanup_exec(repo, wt: Path, branch: str) -> None:
    # 判活：交付后收尾也可能撞上「用户此刻正站在这棵树里」。只认内核 cwd
    # （精确、不会因为一个安静的会话就永久拦住收尾），命中就保留现场，
    # 分支照样留给后续落盘。
    if workspace_guard.live_guard_blocker(wt, "cwd"):
        log(f"[exec] worktree cleanup skipped (live-cwd): {wt}")
        return
    assessment = workspace_guard.worktree_removable(
        Path(repo), wt, branch, "main", commands="", backup_unique=False,
        live_guard_mode="off")
    if assessment.get("reason") == "missing":
        # 工作区已经不在了（上一轮收尾/压力回收把它删了），但分支还在。
        # 内容已全部进 main 时应当把分支一起清掉，否则每落一条就在本地留一个
        # 永远没人删的 codex/exec-* 分支。分支未进 main 时一律保留。
        rc, ahead, _ = _git(repo, "rev-list", "--count", f"main..{branch}")
        if rc == 0 and ahead.strip() == "0":
            _git(repo, "branch", "-D", branch)
            log(f"[exec] 工作区已不在，分支内容全在 main，顺手清掉 {branch}")
        return
    if assessment.get("ok"):
        ok, detail = workspace_guard.remove_worktree(Path(repo), wt)
        if not ok:
            log(f"[exec] worktree cleanup skipped: {detail}")
    else:
        # Keep live/dirty worktrees. Their branch is still available for a
        # later landing pass; deleting it here would lose the recovery path.
        log(f"[exec] worktree cleanup skipped ({assessment.get('reason')}): {wt}")
        return
    _git(repo, "branch", "-D", branch)


def _should_retry_resolve_finish(item: dict, rec: dict | None) -> bool:
    """Resolve finish may fail once for a remote push race; retry without a new worker."""
    return bool(
        item
        and item.get("kind") == "resolve"
        and rec
        and rec.get("reason") == "resolve_gate_fail")


def _resolve_finish_waiting_human(branch: str, out: str) -> bool:
    """Land 门禁明确说人工验收未签时，停止机器重试。

    实测：resolve 面板人工验收 A-0190/A-0191/A-0192 未由人确认，
    daemon 却每拍重试同一道必失败门禁。这里是人工闸口，不是瞬时错误：
    只有人签收后显式 `resolve --finish` 才应重新走门禁。
    """
    if "人工验收项未由人确认" not in (out or ""):
        return False
    try:
        _set_resolve_status(_state_repo(), _resolve_slug_from_branch(branch),
                            "waiting_human")
    except Exception as exc:
        log(f"[resolve] {branch} 标记 waiting_human 失败：{exc!r}")
    log(f"[resolve] {branch} 停在人工验收闸口，等待人签收后显式收口")
    return True


def _resolve_slug_from_branch(branch: str) -> str:
    name = str(branch or "").split("/")[-1]
    return name[len("resolve-"):] if name.startswith("resolve-") else name


def _retry_resolve_finish(item, cfg, repo, wt, branch, rid, blocked) -> dict | None:
    """Retry a committed resolve finish that previously hit gate_fail.

    The worktree is kept by resolve registrations, and the branch can be clean
    with unlanded commits after a successful Codex resolution. Retrying the
    finish uses the same land gate as a normal finish and avoids burning a new
    Codex session on already-resolved conflict work. The existing block is
    replaced on failure so a genuinely stuck gate stays visible.
    """
    slug = item.get("slug") or ""
    rec = _resolve_task(slug)
    if not rec:
        return None
    branch = rec.get("resolve_branch") or branch
    wt = Path(rec.get("worktree") or wt)
    main_branch = (central_config.load(repo) or {}).get("main_branch", "main")
    if not wt.exists() or _resolve_worktree_dirty(wt):
        return None
    _, commit, _ = _git(repo, "rev-parse", branch)
    if not _branch_pending_commits(repo, branch, main_branch):
        return None
    result = {"id": rid, "branch": branch, "worktree": str(wt), "commit": commit}
    rrc, rout = run_kgctl(["resolve", "--finish", slug, "--go"], timeout=LAND_TIMEOUT)
    log_block(f"resolve-exec finish retry {slug}", rrc, rout)
    result["resolve_finish"] = rrc
    if _resolve_finish_waiting_human(branch, rout):
        blocked[rid] = {"reason": "resolve_waiting_human", "_id": rid,
                        "branch": branch, "worktree": str(wt),
                        "commit": commit, "ts": _now()}
        result["outcome"] = "resolve_waiting_human"
        return result
    if "outcome=landed" in rout:
        _set_resolve_status(repo, slug, "landed")
        result["outcome"] = "landed"
        blocked.pop(rid, None)
        _clear_conflict_note(branch)
        return result
    blocked[rid] = _escalate_conflict_block(
        {"reason": "resolve_gate_fail", "_id": rid, "branch": branch,
         "worktree": str(wt), "commit": commit, "ts": _now()}, branch, rout)
    result["outcome"] = "resolve_gate_fail"
    return result


def _finish_resolve_exec(item, cfg, repo, wt, branch, rid, result, blocked) -> dict:
    """codex 解完冲突后的公共收尾：显式提交，再交给 kgctl resolve --finish 走门禁。

    resolve worktree 和 resolve 分支由 kgctl 登记并回收；这里不能像普通 exec 一样
    在 land 前删除 resolve worktree，否则 finish 会认为现场丢失。
    """
    changed = _changed_paths(wt)
    commit = None
    if changed:
        add_rc, add_err = _git_add_retry(wt, changed)
        if add_rc != 0:
            log(f"[resolve-exec] {rid} git add 失败：{(add_err or '')[:300]}")
            return _preserve_exec(repo, wt, branch, rid, "add_fail", blocked, detail=add_err)
        msg = f"resolve-exec({item.get('slug')}): keep both intents"
        if _git(wt, "commit", "-m", msg)[0] != 0:
            return _preserve_exec(repo, wt, branch, rid, "commit_fail", blocked)
        _, commit, _ = _git(wt, "rev-parse", "HEAD")
        result["commit"] = commit
    else:
        # A resolved worktree may already be committed by the Codex worker while
        # leaving the worktree clean. Treat that as delivered work and send it
        # through the same resolve landing gate instead of dropping the slot.
        conf = central_config.load(repo)
        main_branch = conf.get("main_branch", "main")
        _, commit, _ = _git(repo, "rev-parse", branch)
        ancestor_rc, _, _ = _git(repo, "merge-base", "--is-ancestor",
                                 commit, main_branch)
        if _branch_pending_commits(repo, branch, main_branch) or ancestor_rc == 0:
            result["commit"] = commit or result.get("commit")
            log(f"[resolve-exec] {rid} worktree 干净且分支已有未落提交/已进 main "
                f"-> 直接收口 {(commit or '')[:12]}")
        else:
            resolve_log = _exec_dir() / f"resolve-{_exec_slug(item.get('slug') or '')}.log"
            channel_error = ""
            if classify_exec_throttled(resolve_log):
                channel_error = "throttled"
            elif classify_exec_model_fallback(resolve_log):
                channel_error = "provider_unavailable"
            if channel_error:
                _defer_exec_channel_failure(
                    rid, blocked, branch=branch, worktree=str(wt),
                    error=channel_error, detail=_exec_log_tail(resolve_log, limit=400))
                result.update({"outcome": "channel_unavailable",
                               "retry_next_cycle": True})
                return result
            log(f"[resolve-exec] {rid} 没有产生改动，不记永久阻塞（下一拍可重试）")
            blocked.pop(rid, None)
            result["outcome"] = "no_changes"
            return result

    slug = item.get("slug") or ""
    rrc, rout = run_kgctl(["resolve", "--finish", slug, "--go"], timeout=LAND_TIMEOUT)
    log_block(f"resolve-exec finish {slug}", rrc, rout)
    result["resolve_finish"] = rrc
    if _resolve_finish_waiting_human(branch, rout):
        blocked[rid] = {"reason": "resolve_waiting_human", "_id": rid,
                        "branch": branch, "worktree": str(wt),
                        "commit": commit, "ts": _now()}
        result["outcome"] = "resolve_waiting_human"
        return result
    if "outcome=landed" in rout:
        _set_resolve_status(repo, slug, "landed")
        result["outcome"] = "landed"
        _clear_conflict_note(branch)
        return result
    blocked[rid] = _escalate_conflict_block(
        {"reason": "resolve_gate_fail", "_id": rid, "branch": branch,
         "worktree": str(wt), "commit": commit, "ts": _now()}, branch, rout)
    result["outcome"] = "resolve_gate_fail"
    return result


def _looks_like_command(text: str) -> bool:
    """判断一串输入是不是「终端命令尾巴」而非一条产品需求。

    用户把 `kgctl ... --help` / `... --list` / 纯 `list` 这类命令残片误投进唯一入口时，
    它们会落到默认泳道（bug）并最终被 auto_exec 当成需求派给一个真实会话去「实现」——
    既烧会话又永不收口（L-0035/L-0037 就是这么来的）。这里挡的是明显不是需求的短命令残片：
    只识别单行、短（<=16 字符）、无空格，或纯 `--flag` 形态，或命令名后紧跟 `--flag`。
    宁可漏判成需求，也不误吞真实需求——所以命中条件收得很窄。
    """
    t = (text or "").strip()
    if not t or "\n" in t or len(t) > 16:
        return False
    if t.startswith("-"):
        return bool(re.fullmatch(r"-{1,2}[A-Za-z][\w-]*", t))
    if re.fullmatch(r"[A-Za-z][\w-]*", t):
        return True
    if re.fullmatch(r"[A-Za-z][\w-]*\s+-{1,2}[A-Za-z][\w-]*", t):
        return True
    return False


def _finished_proc(returncode: int = 0) -> "_Finished":
    """一个已结束进程的最小替身，保留真实退出码。

    守护重启后无法 wait() 上一轮的进程；收口路径只需要「进程已结束」这个
    事实，不该让 _reap_exec 对壳对象调用 subprocess.TimeoutExpired 语义再
    等一整轮 timeout（比如 3600s），否则整个 worker 池会空转。
    """
    obj = type("_Finished", (), {
        "poll": lambda self: returncode,
        "wait": lambda self, timeout=None: returncode,
        "returncode": returncode,
    })()
    return obj


def _reap_exited_child(proc, timeout: float = 0.2):
    """取回一个已退出子进程的真实退出码；状态还没就绪时返回 None。

    macOS 上进程可能已经从进程表消失，而 Popen.poll() 还没拿到状态。
    这里短暂 wait 一次，绝不把这种未知状态替换成成功码。
    """
    try:
        code = proc.poll()
        if code is not None:
            return int(code)
    except (AttributeError, OSError, TypeError, ValueError):
        return None
    try:
        code = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        return None
    except (AttributeError, OSError, TypeError, ValueError):
        return None
    try:
        return None if code is None else int(code)
    except (TypeError, ValueError):
        return None


def _worker_alive(pid) -> bool:
    # os.kill(pid, 0) 对已退出的子进程可能仍返回“存在”（父进程还没 wait 的
    # 僵尸态）。僵尸只占槽位、不会再产出任何结果，必须视为已完成，否则
    # max_workers=3 会被几个 defunct worker 占满，后续任务一直派不出去。
    try:
        pid_int = int(pid)
        os.kill(pid_int, 0)
    except (OSError, TypeError, ValueError):
        return False
    try:
        with open(f"/proc/{pid_int}/stat", "r", encoding="utf-8") as fh:
            state = fh.read().split()[2]
        if state == "Z":
            return False
    except (OSError, ValueError, IndexError):
        # macOS 没有 /proc：回退到进程表探测，僵尸态由父进程 wait 回收。
        try:
            out = proc_run(
                ["ps", "-o", "stat=", "-p", str(pid_int)],
                capture_output=True, text=True, timeout=5)
            stat = (out.stdout or "").strip()
            if stat.startswith("Z"):
                return False
        except (OSError, subprocess.TimeoutExpired):
            pass
    return True


def _resolve_records_all():
    repo = _state_repo()
    if not repo:
        return []
    p = _resolve_tasks_path(repo)
    if not p or not p.exists():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return data.get("tasks") or []


def _adopt_orphan_resolve_workers(workers: dict) -> dict:
    """Adopt a resolve worktree that has a live codex exec from a prior daemon.

    The persisted slot can be overwritten by an older daemon during restart, so
    rebuilding only from state.json is not enough. Match the open resolve worktree
    against live codex exec processes; this is cheap and only touches worktrees
    that were already registered by kgctl resolve.
    """
    jobs = workers.setdefault("exec_jobs", {})
    if not _codex_bin():
        return workers
    try:
        procs = proc_run(
            ["ps", "-axo", "pid=,command="], capture_output=True,
            text=True, timeout=15).stdout
    except (OSError, subprocess.TimeoutExpired):
        return workers
    for rec in _resolve_records_all():
        if rec.get("status") not in ("needs_agent", "gate_fail"):
            continue
        item = _resolve_task_item(rec.get("slug") or "")
        if not item:
            continue
        rid = item.get("id") or ""
        if not rid or rid in jobs:
            continue
        wt = str(Path(item.get("worktree") or "").resolve())
        if not wt:
            continue
        pid = None
        for line in procs.splitlines():
            if wt in line and "codex" in line:
                fields = line.strip().split(None, 1)
                if fields and fields[0].isdigit():
                    pid = int(fields[0])
                    break
        if not pid or not _worker_alive(pid):
            continue
        jobs[rid] = {
            "id": rid, "outcome": "ready", "item": item,
            "cfg": auto_exec_config(), "codex": _codex_bin(),
            "repo": str(_state_repo() or ""), "branch": item.get("branch") or "",
            "worktree": str(item.get("worktree") or ""), "log": str(_exec_dir() / f"resolve-{_exec_slug(item.get('slug') or rid)}.log"),
            "model": _exec_model(item, auto_exec_config()),
            "started_at": _now(), "recover": False,
            "pid": pid, "detached": True,
            "result": {"id": rid, "branch": item.get("branch") or "",
                       "worktree": str(item.get("worktree") or "")},
        }
    return workers


def _adopt_orphan_exec_workers(workers: dict, open_items: dict) -> dict:
    """Reclaim live regular workers missing from persisted state."""
    jobs = workers.setdefault("exec_jobs", {})
    if not _codex_bin():
        return workers
    try:
        out = proc_run(
            ["ps", "-axo", "pid=,command="],
            capture_output=True, text=True, timeout=10,
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return workers
    live = {}
    for line in out.splitlines():
        if "codex exec -C " not in line:
            continue
        pid_match = re.match(r"\s*(\d+)\s+", line)
        wt_match = re.search(r"codex exec -C\s+(\S+)", line)
        if not pid_match or not wt_match:
            continue
        pid = int(pid_match.group(1))
        wt = str(Path(wt_match.group(1)).resolve())
        if _worker_alive(pid) and Path(wt).exists():
            live[wt] = pid
    for rid, item in open_items.items():
        if not rid or rid in jobs:
            continue
        # 用分支名精确比对，不要用「-l-0114- 是不是子串」这种前缀匹配：
        # L-0160 的标题里带着 "L-0114"，它的 worktree 名
        # （…-exec-l-0160-l-0114-tavily-432-…）会把 L-0114 这条需求错认到自己身上，
        # 于是两个台账行抢同一个现场，真正的 L-0114 反而没人管。
        _want_branch, _want_wt, _want_slug = _exec_target(item, auto_exec_config(),
                                                         _state_repo())
        for wt, pid in live.items():
            branch_rc, branch, _ = _git(Path(wt), "branch", "--show-current")
            if branch_rc != 0 or not branch:
                continue
            if branch != _want_branch and Path(wt).name != Path(_want_wt).name:
                continue
            slug = _want_slug
            cfg = auto_exec_config()
            jobs[rid] = {
                "id": rid, "outcome": "ready", "item": item,
                "cfg": cfg, "codex": _codex_bin(),
                "repo": str(_state_repo() or ""), "branch": branch,
                "worktree": wt, "log": str(_exec_dir() / f"{slug}.log"),
                "model": _exec_model(item, cfg), "started_at": _now(),
                "recover": False, "pid": pid, "detached": True,
                "result": {"id": rid, "branch": branch, "worktree": wt},
            }
            log(f"[exec] 重新认领仍在运行的 worker {rid} "
                f"(pid={pid}, worktree={wt})")
            break
    return workers


def _hydrate_exec_jobs(workers: dict) -> dict:
    """Restore live worker jobs after daemon restart without starting new sessions."""
    workers = _adopt_orphan_resolve_workers(workers)
    jobs = workers.setdefault("exec_jobs", {})
    open_items = {item.get("id"): item for item in _exec_open_items(100)}
    workers = _adopt_orphan_exec_workers(workers, open_items)
    jobs = workers.setdefault("exec_jobs", {})
    for rid, job in list(jobs.items()):
        if job.get("proc") is not None:
            continue
        persisted_worktree = str(job.get("worktree") or "").strip()
        if persisted_worktree and not Path(persisted_worktree).exists():
            branch = str(job.get("branch") or "").strip()
            if job.get("recover") and branch and _branch_pending_commits(
                    Path(job.get("repo") or ""), branch, "main"):
                # Recover only needs the branch: the worker worktree was
                # collected by a previous cycle, but committed work is pending.
                job.pop("proc", None)
                job["detached"] = True
            else:
                jobs.pop(rid, None)
                continue
        if not persisted_worktree:
            # Jobs without a worktree cannot be reaped or verified safely.
            # Reconstruct from the ledger only through normal dispatch, not by
            # resurrecting a stale active slot.
            jobs.pop(rid, None)
            continue
        # A previous cycle may already have landed this branch while the state
        # slot was still persisted (e.g. a manual/earlier land won the race, or
        # the ledger was closed after the branch reached main). Restoring such a
        # slot would make the daemon re-run commit/land on already-landed work,
        # or resurrect a stale recover job and burn a fresh Codex session.
        branch = str(job.get("branch") or "").strip()
        # 会话还在跑的时候，分支上当然还没有提交 —— 这不叫「已落盘」，更不叫
        # 「过期槽位」。以前这里只看到 pending==0 就把在跑的 worker 从池里摘掉，
        # 于是它的收口再也没人负责：进程跑完、产物躺在 worktree 里没人 commit，
        # 台账一直 open，机器看上去「在跑」其实进度全丢。
        if job.get("pid") and _worker_alive(job.get("pid")):
            job["proc"] = None
            job["detached"] = True
            continue
        if branch and not _branch_pending_commits(Path(job.get("repo") or ""), branch, "main"):
            wt_path = Path(job.get("worktree") or "")
            if (wt_path.exists()
                    and (_changed_paths(wt_path) or _nested_exec_worktrees(wt_path))):
                # In-flight worker evidence was left untracked while the branch
                # has no pending commits. Mark the existing slot ready so the
                # normal commit/land path owns it; a recover job already owns
                # that worktree and must not be silently dropped. Do not continue
                # here: hydrate must still reconstruct job["item"] below.
                job["proc"] = _finished_proc()
                job["detached"] = True
            else:
                jobs.pop(rid, None)
                continue
        if job.get("item") is None:
            item = open_items.get(rid)
            if item is None and str(rid).startswith("resolve:"):
                # Resolve worktrees are intentionally skipped by _resolve_open_items
                # while dirty or owned, so a persisted worker could not be restored
                # from the ledger after a daemon restart. Reconstruct it from the
                # resolve record instead; the live PID is reaped when it exits.
                item = _resolve_task_item(str(rid).split(":", 1)[1])
            if item is None:
                # Persisted job whose ledger row is gone cannot be reaped safely.
                # Keep the slot metadata out of active jobs instead of letting
                # _reap_exec raise KeyError('item') every cycle.
                job["partial"] = True
                jobs.pop(rid, None)
                continue
            job["item"] = item
        ledger_status = str((job.get("item") or {}).get("status") or "")
        if ledger_status in TERMINAL_LEDGER_STATUSES:
            jobs.pop(rid, None)
            continue
        # 台账里这条已经 done/closed 时，job["item"] 可能是上一轮缓存下来的旧
        # 快照（status 还是 open）。以台账最新状态为准，否则收口完的槽位会一直
        # 占着并发名额：实测 4 个槽位被 3 个「已 done」的僵尸占住，
        # 真正要跑模型的位置只剩 1 个。
        try:
            _lts = open_items.get(rid)
            if _lts is not None and str(_lts.get("status") or "") in TERMINAL_LEDGER_STATUSES:
                jobs.pop(rid, None)
                continue
        except Exception:
            pass
        try:
            _live_status = (_ledger_latest() or {}).get(rid, {}).get("status")
            if str(_live_status or "") in TERMINAL_LEDGER_STATUSES:
                jobs.pop(rid, None)
                continue
        except Exception:
            pass
        if not job.get("cfg"):
            job["cfg"] = auto_exec_config()
        if job.get("codex") is None:
            job["codex"] = _codex_bin()
        if job.get("recover"):
            # A recover job with no live session, no pending commits AND a clean
            # worktree is a stale slot: the branch is already at main and there
            # is nothing to commit/land. Drop it so dispatch can rebuild.
            # 但 worktree 里有未提交改动时绝不能丢：那正是要收口的东西。
            # 以前这里只判断 pending==0，于是「会话已结束、改动还在工作区」的
            # 槽位每轮被清掉、下一轮又被重新建成 recover，永远轮不到
            # _collect_exec 去 commit+land —— L-0144 就这样原地转了半小时。
            _rec_wt = Path(job.get("worktree") or "")
            _rec_dirty = _changed_paths(_rec_wt) if _rec_wt.exists() else []
            if (not _worker_alive(job.get("pid"))
                    and not _branch_pending_commits(
                        Path(job.get("repo") or ""), str(job.get("branch") or ""), "main")
                    and not _rec_dirty):
                jobs.pop(rid, None)
            continue
        if job.get("pid") and _worker_alive(job["pid"]):
            # A restarted daemon cannot wait() an unrelated process. Preserve
            # the slot and finish it once the PID disappears.
            job["proc"] = None
            job["detached"] = True
        elif job.get("pid"):
            job["detached"] = True
    return workers


def _collect_exec(workers: dict, blocked: dict) -> list:
    """Reap live workers one at a time; landing remains globally serial."""
    jobs = workers.setdefault("exec_jobs", {})
    results = []
    for rid, job in list(jobs.items()):
        proc = job.get("proc")
        # 进程早就退出了，但 proc 对象还是上一轮 Popen 的句柄（重启后则是
        # None）。先按 PID 活着与否对齐一次，避免对已死的进程反复 wait 或
        # 反过来把死进程当在跑。
        if proc is not None and job.get("pid"):
            try:
                if proc.poll() is None and not _worker_alive(job.get("pid")):
                    code = _reap_exited_child(proc)
                    if code is None:
                        # Popen has not returned a status yet. Wait for the
                        # real exit code instead of fabricating success.
                        continue
                    job["proc"] = _finished_proc(code)
                    proc = job["proc"]
            except Exception:
                pass
        if job.get("recover"):
            # 恢复型槽位不需要新会话，也不会有 proc。显式标成已结束，
            # 让同一轮就走 add/commit/land；否则它永远停在「等待」。
            if proc is None:
                job["proc"] = _finished_proc()
        elif job.get("disk_held") and proc is None:
            # 低盘时被压住的重启：保持空转（不启会话、不写盘），等空间恢复后
            # 在同一现场续跑，且不消耗重试预算。
            if _disk_pressure():
                continue
            job.pop("disk_held", None)
            log(f"[exec] {rid} 磁盘已恢复到停止线以上，在同一现场续跑 worker")
            job["proc"] = _finished_proc()
            job["detached"] = True
            proc = job["proc"]
        elif proc is None and job.get("detached") and _worker_alive(job.get("pid")):
            continue
        elif proc is None and job.get("detached"):
            # A restarted daemon cannot wait() the original process. Treat a
            # dead detached worker as finished; _reap_exec then reads the
            # persisted log and runs the normal commit/land/close path.
            job["proc"] = _finished_proc()
        elif proc is None:
            # 没有 proc 但工作区还在：可能是守护重启后遗留的槽位。
            # 直接按「已结束」收口，不要记成 start_fail —— 那会把一条
            # 有真实产物的需求永久踢出队列。
            if Path(str(job.get("worktree") or "")).exists():
                job["proc"] = _finished_proc()
                job["detached"] = True
            else:
                blocked[rid] = {"reason": "start_fail", "ts": _now()}
                jobs.pop(rid, None)
                results.append({"id": rid, "outcome": "start_fail"})
                continue
        elif proc.poll() is None:
            continue
        result = _reap_exec(job, blocked)
        if result.get("outcome") == "relaunched":
            _projection, _lifecycle_err = exec_lifecycle.report(
                job, result, runtime=RUNTIME)
            if _lifecycle_err:
                log(f"[exec] {rid} 重试生命周期落账失败（继续回收）：{_lifecycle_err}")
            results.append(result)
            continue
        jobs.pop(rid, None)
        if result.get("outcome") == "worker_done":
            item = job["item"]
            if item.get("kind") == "resolve":
                result = _finish_resolve_exec(
                    item, job["cfg"], Path(job["repo"]), Path(job["worktree"]),
                    job["branch"], rid, result, blocked)
            else:
                result = _finish_exec(item, job["cfg"],
                                      Path(job["repo"]), Path(job["worktree"]),
                                      job["branch"], rid, result, blocked,
                                      Path(job["log"]))
        _projection, _lifecycle_err = exec_lifecycle.report(
            job, result, runtime=RUNTIME)
        if _lifecycle_err:
            log(f"[exec] {rid} 回收生命周期落账失败（结果不变）：{_lifecycle_err}")
        results.append(result)
        # One land per cycle; another completed worker is collected next
        # cycle. This keeps the critical section serial and auditable.
        if result.get("outcome") in ("landed", "land_locked", "land_error",
                                     "land_conflict", "land_gate_fail",
                                     "resolve_gate_fail", "no_changes",
                                     "codex_fail", "codex_fail_preserved"):
            # 串行落盘：提交/推送这一小段落只能一个接一个。但「一个落完就
            # 结束本轮」会把另一个已经跑完的 worker 压到下一轮（最长 15 分钟）。
            # 这里把串行收窄到「每次只做一件落盘」，做完继续收下一个。
            if result.get("outcome") == "landed":
                continue
            # 失败/无变化没有改变 main，也不持有落盘锁；继续收下一个已经
            # 结束的 worker，避免一条 resolve_gate_fail 把同轮其他完成项
            # 推迟到下一拍。真正 land 的分支仍在上面的 landed 分支里逐条
            # 串行处理。
            if result.get("outcome") in ("resolve_gate_fail", "no_changes",
                                         "codex_fail", "codex_fail_preserved"):
                continue
            break
    return results


# 台账里这些状态代表「不需要机器再动手」：留着并发槽位只会挤掉真正要跑的任务。
# awaiting_human = 代码已落盘、等用户确认视觉/手感，机器这边已经收工。
TERMINAL_LEDGER_STATUSES = ("done", "closed", "cancelled", "superseded",
                            "awaiting_human")

EXEC_REPEAT_CAP = 3            # 同一需求在窗口内最多派 3 次
EXEC_REPEAT_WINDOW = 6 * 3600  # 6 小时

_LIVE_EXEC_CACHE = {"ts": 0.0, "slugs": frozenset()}


def _live_exec_slugs(max_age: float = 20.0) -> frozenset:
    """正在跑的 `codex exec -C <worktree>` 的工作区名集合。

    用途：守护进程重启后，上一轮拉起的 codex exec 会变成孤儿（不在 exec_jobs
    里），dispatch 会以为槽位空着又派一次 —— 同一需求在工作区里叠加多个
    codex exec，每个都拉起后端进程，最后把机器 CPU/磁盘吃满。
    fail-open：任何异常都返回空集，最多多派一次，绝不会卡住派发。
    """
    now = time.time()
    if now - _LIVE_EXEC_CACHE["ts"] < max_age:
        return _LIVE_EXEC_CACHE["slugs"]
    slugs = set()
    try:
        out = proc_run(["ps", "-axo", "command="], capture_output=True,
                             text=True, timeout=10).stdout
        for line in out.splitlines():
            if "codex" not in line or " exec" not in line:
                continue
            m = re.search(r"-C\s+(\S+)", line)
            if m:
                slugs.add(Path(m.group(1)).name)
    except Exception as exc:  # fail-open
        log(f"[exec] 扫描在跑的 codex exec 失败（忽略）：{exc}")
        return frozenset()
    _LIVE_EXEC_CACHE.update(ts=now, slugs=frozenset(slugs))
    return _LIVE_EXEC_CACHE["slugs"]


def _exec_attempt_gate(rid: str) -> dict | None:
    """记录一次派发；窗口内超上限就返回 blocked 记录，停止自动重派。

    现象：某个需求反复失败但台账行一直 open，每轮都重新拉起 codex exec，
    一天下来把磁盘/CPU 灌满。上限到顶后交回人处理（面板 blocked 可见）。
    fail-open：读写失败就当没有上限。
    """
    """记录一次派发；窗口内超上限就返回 blocked 记录，停止自动重派。

    现象：某个需求反复失败但台账行一直 open，每轮都重新拉起 codex exec，
    一天下来把磁盘/CPU 灌满。上限到顶后交回人处理（面板 blocked 可见）。
    fail-open：读写失败就当没有上限。
    """
    try:
        path = RUNTIME / "exec_attempts.json"
        try:
            data = json.loads(path.read_text())
            if not isinstance(data, dict):
                data = {}
        except Exception:
            data = {}
        now = time.time()
        rec = [t for t in (data.get(rid) or []) if now - float(t) < EXEC_REPEAT_WINDOW]
        if len(rec) >= EXEC_REPEAT_CAP:
            data[rid] = rec
            return {"reason": "exec_retry_cap",
                    "title": f"{rid} 窗口内已派 {len(rec)} 次仍未收口，暂停自动重派",
                    "ts": _now()}
        rec.append(now)
        data[rid] = rec
        path.write_text(json.dumps(data, ensure_ascii=False))
    except Exception as exc:  # fail-open
        log(f"[exec] 派发计数失败（忽略）：{exc}")
        return None
    return None


def _closure_package_execution_gate(item: dict) -> dict:
    """新派 worker 前的 PRD 5.0 施工包闸。

    历史台账没有施工包，保持旧执行口径；新路由项一旦带施工包，就必须由 PM
    补齐并确认到 ready。不能拿“路由草案已经落账”冒充可施工。
    """
    package = item.get("closure_package") if isinstance(item, dict) else None
    if not isinstance(package, dict):
        return {"status": "pass", "reason": "历史项没有施工包，保持旧执行口径"}
    return closure_package.execution_gate(package)


def _prd_evolution_execution_gate() -> dict:
    """PRD 修订未收敛时禁止新施工；台账不存在视为暂无高影响修订。"""
    try:
        return prd_evolution.execution_gate(_state_repo())
    except Exception as exc:
        return {"status": "blocked", "reason": "PRD 修订闸读取失败：%s" % exc}


def release_attempt_slot(rid: str) -> bool:
    """Give back one dispatch slot when the attempt died of throttling.

    A 429 from the model gateway is not evidence that the task is impossible:
    the session never got to do any work. Charging those attempts against the
    repeat cap strands healthy tasks behind a transient rate limit, which is
    exactly how thirteen items went quietly un-dispatched.
    """
    try:
        path = RUNTIME / "exec_attempts.json"
        try:
            data = json.loads(path.read_text())
            if not isinstance(data, dict):
                return False
        except Exception:
            return False
        rec = list(data.get(rid) or [])
        if not rec:
            return False
        rec.pop()
        if rec:
            data[rid] = rec
        else:
            data.pop(rid, None)
        path.write_text(json.dumps(data, ensure_ascii=False))
        return True
    except Exception as exc:  # fail-open
        log(f"[exec] 归还派发名额失败（忽略）：{exc}")
        return False


# ── 防跑飞安全闸（2026-10-22：重复派发 + 无限重试把整机 CPU/磁盘耗尽）──────────
# 教训固化成代码，三条纪律：
#   1) 失败必须退避且有上限：同一件事不许无限重试（查重 + 计数封顶）；
#   2) 「需要人裁决」的信号不许进自动重试队列（同一组冲突反复撞就停手）；
#   3) 一切自动清理/限流 fail-open 且可一键关闭：safety.json 或 KG_* 环境变量。
# 关闭方式：~/.codex-autopilot/safety.json 写 {"reap_worktrees": false} 等，
# 或 export KG_REAP_WORKTREES=0 / KG_REAP_BACKENDS=0。

RESOLVE_CONFLICT_CAP = 2       # 同一组冲突文件连续撞 N 次 → 停手等人裁决
RESOLVE_CONFLICT_BLOCK_H = 6   # 停手时长（小时），到期自动允许再试一次
REAP_MIN_IDLE_H = float(os.environ.get("KG_REAP_MIN_IDLE_H", "3"))
REAP_IDLE_PRESSURE_H = float(os.environ.get("KG_REAP_IDLE_PRESSURE_H", "0.25"))
# 创建宽限期：一棵刚建好的 worktree 就算 idle 已过闸、分支 ahead=0、工作区干净，也先别回收。
# 专治「新建/迁移刚完成、人还没开始写、会话短暂离开」的空档 —— 压力模式闲置门槛只有
# 15 分钟（REAP_IDLE_PRESSURE_H=0.25），新现场会在人还没落任何改动前就落进回收视角。
# 只按目录创建时间放行，不放松任何安全判据：它只可能让回收器少删，绝不会让它多删。
# 与其它开关一致，可用 KG_REAP_CREATION_GRACE_H 调（0 即关闭）。
REAP_CREATION_GRACE_H = float(os.environ.get("KG_REAP_CREATION_GRACE_H", "1"))
# 回收扫描必须是「切片」而不是「每拍全扫」。实测：242 个现场全扫一遍，
# 每个还要跑 4~6 次 git 子进程，在 15s 的守护循环里等于常驻一个 CPU 黑洞，
# load 会被自己顶到上百，机器反而更不稳。改成按游标轮流扫一片。
REAP_SCAN_SLICE = int(os.environ.get("KG_REAP_SCAN_SLICE", "40"))
# 常规节奏下一轮回收至少隔这么久再扫（压力模式下缩短）。空闲时不做无用功。
REAP_MIN_INTERVAL_S = float(os.environ.get("KG_REAP_MIN_INTERVAL_S", "600"))
REAP_INTERVAL_PRESSURE_S = float(
    os.environ.get("KG_REAP_INTERVAL_PRESSURE_S", "90"))
# 每轮 worktree 回收的时间预算：回收不能把派活饿死。
REAP_TIME_BUDGET_S = float(os.environ.get("KG_REAP_TIME_BUDGET_S", "25"))
# 压力模式下回收要能真的追平写入速度：切片 40 个现场、每个要跑 4~6 次 git，
# 25s 常常只够删 1~2 个就撞线（2026-10-27 实测：日志连续出现「达时间预算
# 25s（已回收 0 个）」）。回收追不上派工写入，可用空间就会一路下滑到告急。
# 压力模式给足预算；常规轮仍用短预算，不拖慢派活。
REAP_TIME_BUDGET_PRESSURE_S = float(
    os.environ.get("KG_REAP_TIME_BUDGET_PRESSURE_S", "120"))
                               # worktree 至少闲置这么久才回收（按目录 mtime 与分支最后提交取较新者）
REAP_MAX_PER_ROUND = int(os.environ.get("KG_REAP_MAX_PER_ROUND", "5"))
# 空间自救阈值：可用低于它就回收零损失现场 + git gc（**不降低并发**）。
#
# 2026-11-12 死区根因：准入闸在 EXEC_DISK_STOP_FREE_GB=20 以下关闭新派发、
# 到 EXEC_DISK_RESUME_FREE_GB=24 才恢复；而压力阈值默认 12，远低于准入停止线。
# 磁盘落在 12~20GiB 时，准入已关闭（工作停摆），回收器却认为「没压力」，继续
# 按 600s 常规节奏慢扫 —— 这正是「周期性爆盘叠着周期性停摆」。默认值跟随准入
# 恢复线，让回收器在准入关闭的同一时刻就进入紧张节奏（更短间隔/更大预算/
# 更多每轮上限），安全判据一条不放松；仍可用 KG_REAP_PRESSURE_FREE_GB 覆盖。
REAP_PRESSURE_FREE_GB = float(os.environ.get(
    "KG_REAP_PRESSURE_FREE_GB", str(EXEC_DISK_RESUME_FREE_GB)))
# 低盘门禁发现空间不足时，立刻联动一次零损失签名副本回收。独立 launchd reaper
# 仍是兜底；这里补的是「门禁已经报警，却还要等 15 分钟才清源」的空窗。
# 只限制扫描频率，不放松任何删除判据；dry-run 不写节流状态。
DISK_GATE_SIGNATURE_REAP_INTERVAL_S = float(os.environ.get(
    "KG_DISK_GATE_SIGNATURE_REAP_INTERVAL_S", "300"))


def _load_disk_reap_module():
    """Load the checked-in reaper on demand, without importing it at daemon boot."""
    import importlib.util

    path = HERE / "disk_reap.py"
    spec = importlib.util.spec_from_file_location(
        "central_daemon_disk_reap", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载磁盘回收器：{path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _reap_low_disk_signature_clones(free_gb: float | None,
                                    dry: bool = False) -> dict:
    """Reclaim stale signing clones in the same cycle that detects low disk.

    This reuses the existing reaper's safety predicates: open paths, clone age,
    target-name allowlist, and allocated-size accounting. It never kills a
    process, restarts a service, or touches project files.
    """
    if os.environ.get("KG_DISK_GATE_SIGNATURE_REAP", "1").lower() in (
            "0", "false", "off", "no"):
        return {"called": False, "reason": "disabled"}
    if free_gb is None or free_gb >= REAP_PRESSURE_FREE_GB:
        return {"called": False, "reason": "not_low_disk"}
    now = time.time()
    state = load_state()
    last = float(state.get("last_low_disk_signature_reap_ts") or 0)
    if now - last < DISK_GATE_SIGNATURE_REAP_INTERVAL_S:
        return {"called": False, "reason": "throttled"}
    try:
        reaper = _load_disk_reap_module()
        removed, freed = reaper.reap_code_sign_clones(dry=dry)
    except Exception as exc:
        log(f"[safety] 低盘签名副本联动失败（忽略）："
            f"{type(exc).__name__}: {exc}")
        return {"called": True, "error": repr(exc)}
    if not dry:
        latest = load_state()
        latest["last_low_disk_signature_reap_ts"] = now
        try:
            save_state(latest)
        except OSError as exc:
            log(f"[safety] 低盘签名副本节流状态暂不能落盘：{exc}")
    if removed:
        suffix = "（dry-run）" if dry else ""
        log(f"[safety] 低盘联动回收签名临时副本 {removed} 个"
            f"（{freed / 1e9:.2f}GB）{suffix}")
    return {"called": True, "dry": bool(dry), "removed": removed,
            "freed_gb": round(freed / 1e9, 2)}


def _safety_path() -> Path:
    return RUNTIME / "safety.json"


def _knob(name: str, default: bool = True) -> bool:
    """一键开关。safety.json 的布尔值优先于环境变量，任何异常都返回 default。"""
    try:
        env = os.environ.get("KG_" + name.upper())
        if env is not None:
            return env.strip().lower() not in ("0", "off", "false", "no")
        path = _safety_path()
        if path.exists():
            val = json.loads(path.read_text()).get(name)
            if isinstance(val, bool):
                return val
    except Exception:
        pass
    return default


def _workspace_root() -> Path:
    return Path(os.environ.get("KG_WORKSPACE_ROOT")
                or (Path.home() / ".newmax" / "workspace"))


REAP_STATE = RUNTIME / "reap_state.json"


def _load_reap_state() -> dict:
    """回收自己的小账本（节流时间戳 + 游标）。

    单独存一个文件，不并进 state.json：回收跑在派发之后，如果拿一份旧快照
    写回 state.json，会把派发阶段刚落的磁盘闸/工作槽状态覆盖掉。
    """
    try:
        data = json.loads(REAP_STATE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_reap_state(data: dict) -> None:
    try:
        REAP_STATE.parent.mkdir(parents=True, exist_ok=True)
        tmp = REAP_STATE.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        tmp.replace(REAP_STATE)
    except OSError as exc:
        log(f"[safety] 回收账本写入失败（忽略）：{exc}")


def _conflict_files(out: str) -> list:
    """从 kgctl resolve --finish 的输出里扒出冲突文件名（用于认「同一组冲突」）。"""
    files = []
    try:
        lines = (out or "").splitlines()
        for i, line in enumerate(lines):
            if "个冲突文件" not in line:
                continue
            for nxt in lines[i + 1:i + 12]:
                s = nxt.strip()
                if not s or s.startswith(("×", "→", "这是", "在该工作树", "RESOLVE_RESULT")):
                    break
                if re.fullmatch(r"[\w./@+-]+\.\w{1,6}", s):
                    files.append(s)
    except Exception:
        pass
    return files[:12]


def _conflict_path() -> Path:
    return RUNTIME / "resolve_conflicts.json"


def _escalate_conflict_block(block: dict, branch: str, out: str) -> dict:
    """同一组冲突连续撞 → 把 block 升级成「需人工裁决」，不再自动重试。

    2026-10-22 实录：stability-evidence-benchmark-path-fix 每 5 分钟撞同一个
    SeedInputCard.tsx，一天 51 次 gate_fail，日志自己写着「需要归属裁决」却照样重试。
    fail-open：任何异常都保留原来的 resolve_gate_fail 语义。
    """
    try:
        files = _conflict_files(out)
        path = _conflict_path()
        try:
            data = json.loads(path.read_text())
            if not isinstance(data, dict):
                data = {}
        except Exception:
            data = {}
        rec = data.get(branch) or {}
        sig = ",".join(sorted(files)) if files else str(rec.get("sig") or "")
        count = int(rec.get("count") or 0) + 1 if (sig and rec.get("sig") == sig) else 1
        data[branch] = {"sig": sig, "files": files, "count": count, "ts": time.time()}
        path.write_text(json.dumps(data, ensure_ascii=False)[:200000])
        block["conflict_files"] = files
        block["conflict_repeat"] = count
        if files and count >= RESOLVE_CONFLICT_CAP:
            shown = "、".join(files[:3])
            block["reason"] = "resolve_conflict_needs_decision"
            block["title"] = (f"{branch} 同一组冲突连续 {count} 次（{shown}），"
                              f"需人工裁决后再放行")
            log(f"[safety] {branch} 同一组冲突连续 {count} 次（{shown}），"
                f"{RESOLVE_CONFLICT_BLOCK_H}h 内不再自动重试")
    except Exception as exc:  # fail-open
        log(f"[safety] 冲突计数失败（忽略）：{exc}")
    return block


def _clear_conflict_note(branch: str) -> None:
    """落盘成功后清掉冲突计数，下次真冲突重新从 1 开始。"""
    try:
        path = _conflict_path()
        if not path.exists():
            return
        data = json.loads(path.read_text())
        if isinstance(data, dict) and branch in data:
            data.pop(branch, None)
            path.write_text(json.dumps(data, ensure_ascii=False))
    except Exception:
        pass


def _disk_pressure() -> int:
    """Return the disk-admission state: 0 open, 1 held by low space.

    A failed probe is fail-closed. The gate only blocks new workers; live jobs
    continue to completion.
    """
    global EXEC_DISK_HOLD_IN_MEMORY
    free = _disk_free_gb()
    state = load_state()
    held = bool(state.get(
        "exec_disk_held",
        free is not None and free < EXEC_DISK_RESUME_FREE_GB))
    held = held or EXEC_DISK_HOLD_IN_MEMORY
    threshold = (EXEC_DISK_RESUME_FREE_GB if held
                 else EXEC_DISK_STOP_FREE_GB)
    if free is None:
        EXEC_DISK_HOLD_IN_MEMORY = True
        if not state.get("exec_disk_held"):
            state["exec_disk_held"] = True
            state["exec_disk_free_gb"] = None
            state["exec_disk_threshold_gb"] = EXEC_DISK_STOP_FREE_GB
            state["exec_disk_state_at"] = _now()
            try:
                save_state(state)
            except OSError as exc:
                log(f"[exec] 磁盘闸状态暂不能持久化：{exc}")
            log("[exec] 磁盘余量读取失败，按 fail-closed 暂停派发新 worker")
        return 1
    now_held = free < threshold
    transitioned = now_held != held or "exec_disk_held" not in state
    reading_changed = any(
        state.get(key) != value for key, value in (
            ("exec_disk_held", now_held),
            ("exec_disk_free_gb", round(free, 2)),
            ("exec_disk_threshold_gb", threshold),
        ))
    if transitioned or reading_changed:
        state["exec_disk_held"] = now_held
        state["exec_disk_free_gb"] = round(free, 2)
        state["exec_disk_threshold_gb"] = threshold
        state["exec_disk_state_at"] = _now()
        try:
            save_state(state)
        except OSError as exc:
            log(f"[exec] 磁盘闸状态暂不能持久化：{exc}")
    if transitioned:
        EXEC_DISK_HOLD_IN_MEMORY = now_held
        if now_held:
            log(f"[exec] 磁盘准入关闭（可用 {free:.2f}GB，"
                f"恢复线 {EXEC_DISK_RESUME_FREE_GB:.2f}GB），"
                "暂停派发新 worker；在途任务继续收尾")
        else:
            log(f"[exec] 磁盘 {free:.2f}GB >= 恢复线 {threshold:.2f}GB，"
                "恢复派发新 worker")
    return 1 if now_held else 0


def _disk_free_gb() -> float | None:
    """Return available GiB from df; unknown is rejected by disk admission."""
    try:
        out = proc_run(["df", "-k", "/System/Volumes/Data"],
                             capture_output=True, text=True, timeout=8).stdout
        return int(out.strip().splitlines()[-1].split()[3]) / 1024 / 1024
    except Exception:
        return None


def _worktree_count(repo) -> int | None:
    """Count every live worktree, including the shared checkout."""
    try:
        rc, out, _err = _git(repo, "worktree", "list", "--porcelain", timeout=30)
        if rc != 0:
            return None
        return sum(1 for line in out.splitlines() if line.startswith("worktree "))
    except Exception:
        return None


@contextlib.contextmanager
def _worktree_admission_lock(repo):
    """Serialize capacity check + worktree creation across daemon processes."""
    rc, out, err = _git(repo, "rev-parse", "--git-common-dir", timeout=30)
    if rc != 0 or not out.strip():
        raise RuntimeError(err.strip() or "cannot resolve git common dir")
    common = Path(out.strip())
    if not common.is_absolute():
        common = Path(repo) / common
    lock_path = common / ".codex-worktree-admission.lock"
    fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def _worktree_admission(repo) -> tuple[bool, dict]:
    """Fail closed when disk or inventory cannot support another checkout."""
    free = _disk_free_gb()
    count = _worktree_count(repo)
    detail = {"free_gb": free, "worktree_count": count,
              "worktree_cap": EXEC_WORKTREE_CAP}
    if free is None:
        return False, {**detail, "reason": "disk_unknown"}
    if _disk_pressure():
        return False, {**detail, "reason": "disk_pressure"}
    if count is None:
        return False, {**detail, "reason": "worktree_count_unknown"}
    if count >= EXEC_WORKTREE_CAP:
        return False, {**detail, "reason": "worktree_cap"}
    return True, detail


def _add_worktree_admitted(repo, worktree: Path, branch: str,
                           base: str | None = None) -> dict:
    """Create a worktree only while holding the shared admission lock.

    ``base`` means create the branch as part of the add. Without it, branch
    already exists and the worktree is being re-attached.
    """
    try:
        with _worktree_admission_lock(repo):
            allowed, detail = _worktree_admission(repo)
            if not allowed:
                return {"ok": False, "admission": detail,
                        "rc": 75, "out": "", "err": detail["reason"]}
            if base is None:
                rc, out, err = _git(repo, "worktree", "add", str(worktree), branch)
            else:
                rc, out, err = _git(
                    repo, "worktree", "add", "-b", branch, str(worktree), base)
            return {"ok": rc == 0, "rc": rc, "out": out, "err": err,
                    "admission": detail}
    except Exception as exc:
        return {"ok": False, "rc": 75, "out": "", "err": str(exc),
                "admission": {"reason": "admission_lock_error"}}


# 工作区里由 `npm run dev` / `tsx watch` / `vite` 拉起来、却早已没人用的 dev server。
#
# 为什么要单列这段（2026-11-12 实测）：这些进程的 argv 里**不含树路径**
# （形如 `node .../kg-x/backend/node_modules/.bin/tsx watch src/index.ts`），
# 旧判据要求命令行含 `dist/index.js` **且** 内核 cwd 带 `-exec-`，两条都匹配不上，
# 于是每小时日志恒为「孤儿后端 0 个」，而它们已经空转 8 小时。实测这些 `tsx watch`
# 连子进程都没有（`pgrep -P` 为空）—— 启动失败后只剩 watcher 在原地打转。
# 判据因此改为读内核 cwd（argv 骗不了），再逐条加保守条件。
BACKEND_DEV_MARKERS = (
    "tsx watch",
    "vite",
    "next dev",
    "dist/index.js",
    "npm run dev",
)
# 一个 dev server 闲置这么久且没有任何在用信号，才允许回收。
BACKEND_MIN_IDLE_H = float(os.environ.get("KG_REAP_BACKEND_IDLE_H", "3"))
# 每轮最多回收几棵树，以及最多检查几棵。回收是渐进的，派活不能被它饿死。
BACKEND_MAX_PER_ROUND = int(os.environ.get("KG_REAP_BACKEND_MAX_PER_ROUND", "4"))
BACKEND_MAX_SCAN = int(os.environ.get("KG_REAP_BACKEND_MAX_SCAN", "12"))
BACKEND_TIME_BUDGET_S = float(os.environ.get("KG_REAP_BACKEND_BUDGET_S", "20"))


def _workspace_dev_servers() -> list:
    """工作区内还在跑的 dev server：[{pid, cwd, wt, cmd}]。

    证据全部取自内核：cwd 来自 `lsof`，命令行来自 `ps`；缺任何一条就丢弃。
    只认 cwd 落在 `~/.newmax/workspace/<机器建的任务树>` 下的进程（名字判据见
    `workspace_guard.is_task_worktree_name`），用户在别的目录起的服务（哪怕是
    同一个 node）永远进不了这个列表。
    """
    root = _workspace_root()
    try:
        root_r = root.resolve()
    except Exception:
        return []
    try:
        ps_out = proc_run(["ps", "-axo", "pid=,command="], capture_output=True,
                          text=True, timeout=10).stdout or ""
    except Exception:
        return []
    cmd_by_pid = {}
    for line in ps_out.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) == 2 and parts[0].isdigit():
            cmd_by_pid[parts[0]] = parts[1]
    cwd_by_pid = live_guard.cwd_map()
    if not cwd_by_pid:
        return []
    found = []
    for pid, cwd in cwd_by_pid.items():
        cmd = cmd_by_pid.get(pid, "")
        if not cmd or not any(m in cmd for m in BACKEND_DEV_MARKERS):
            continue
        try:
            c = Path(cwd).resolve()
        except Exception:
            continue
        if c != root_r and root_r not in c.parents:
            continue
        rel = c.relative_to(root_r)
        # 共享谓词，与 disk_reap 的剥离通道同源（2026-11-12）。放宽这里只会
        # 让判活扫到更多树 —— 方向是「宁可少杀」，不是少保护。
        if not rel.parts or not workspace_guard.is_task_worktree_name(rel.parts[0]):
            continue
        found.append({"pid": pid, "cwd": str(c),
                      "wt": root_r / rel.parts[0], "cmd": cmd})
    return found


def _process_family(pids) -> set:
    """把这些 pid 连同它们的**后代**一起展开成一个集合。

    目的只有一个：判断「这棵树里还有没有别的活人」。dev server 自己（拉它的
    `npm run dev`、它 fork 出来的 esbuild 子进程）的 cwd 也落在这棵树里，如果不先
    把它们认出来，它们就会给「自己」作证 —— 2026-11-12 实测：加上判活之后，12 个
    候选进程里 11 个都因为「cwd 在树里」被自己否决，回收器又变回空转。

    只向下展开，**刻意不向祖先走**：一个 cwd 落在这棵树里的 shell（人或 agent 起的）
    就是「这里有人在」的真实信号，把它算进「自己人」而放过回收，方向就反了。
    只向下展开同样能解掉自证问题，而且只会让回收更少。
    """
    out = set()
    try:
        ps_out = proc_run(["ps", "-axo", "pid=,ppid="], capture_output=True,
                          text=True, timeout=10).stdout or ""
    except Exception:
        return {str(p) for p in pids}
    kids: dict = {}
    for line in ps_out.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            kids.setdefault(parts[1], []).append(parts[0])
    stack = [str(p) for p in pids]
    while stack:
        cur = stack.pop()
        if cur in out:
            continue
        out.add(cur)
        stack.extend(kids.get(cur, []))
    return out


def _dev_server_in_use(pids, tree_pids, wt: Path) -> str:
    """这台 dev server 还有人在用就返回原因，没人用返回 ""。

    `pids` 是这棵树里属于 dev server 家族的进程，`tree_pids` 是 cwd 落在树里的
    全部 pid。判活时要先把 dev server 自己摘出去，否则它会否决自己。

    每一条都是「宁可少杀」的方向：命中任何一条就跳过这一棵，别的照常。
    """
    if (wt.name in workspace_guard.PROTECTED_NAMES
            or wt.name.startswith(workspace_guard.PROTECTED_PREFIXES)):
        return "protected"
    # 有活跃会话（含只读会话）把这棵树当 cwd —— 2026-11-10 删掉 18 棵在用的树
    # 就是漏了这条；这里用最强模式，且不依赖调用方记得传参。
    try:
        if live_guard.sessions_working_in(wt):
            return "live-session"
    except Exception:
        pass
    # 树里还有 dev server 家族之外的活进程（人工 shell、门禁、编辑器）-> 放过。
    family = _process_family(pids)
    strangers = sorted(set(tree_pids) - family)
    if strangers:
        return f"live-pid:{' '.join(strangers[:4])}"
    # 树上还挂着 `codex exec` -> 它自己会拉起后端，轮不到回收器动手。
    if any(f"-{wt.name}-" in f"-{s}-" for s in _live_exec_slugs()):
        return "exec"
    # 有人在连它（浏览器页面、HMR websocket、curl 长连接）-> 立刻停手。
    for pid in pids:
        try:
            est = proc_run(["lsof", "-a", "-p", str(pid), "-iTCP",
                            "-sTCP:ESTABLISHED", "-P", "-n"],
                           capture_output=True, text=True, timeout=8).stdout or ""
        except Exception:
            return "probe-failed"
        if len(est.strip().splitlines()) > 1:
            return "connected"
    return ""


def _reap_backend_orphans() -> int:
    """回收工作区内已经没人用的 node dev server（`tsx watch` / `vite` / `next dev`）。

    2026-10-22 实录：两个 `node dist/index.js` 各自 100% CPU 烧了 6 小时，
    父进程早死、worktree 没人管，直到把整机拖到 load 11。
    2026-11-12 实录：旧判据（只认 `dist/index.js` 且 cwd 带 `-exec-`）漏掉了
    工作区里的 `tsx watch` / `vite`，它们空转 8 小时、`SIGTERM` 还杀不动
    （用户在会话里发的 `kill 83627` 挂了 2 小时没返回），每小时日志恒为 0。

    判据全部是「宁可少杀」：保护前缀、活跃会话、在跑的 exec、有人在连、
    闲置不足阈值，命中任一条就放过。fail-open：任何异常只记日志。
    """
    if not _knob("reap_backends", True):
        return 0
    if BACKEND_MIN_IDLE_H <= 0:
        return 0
    killed = 0
    try:
        cutoff = time.time() - BACKEND_MIN_IDLE_H * 3600
        # 按树归并：同一棵树上可能有 backend + frontend 两个 dev server。
        by_tree: dict = {}
        for item in _workspace_dev_servers():
            by_tree.setdefault(str(item["wt"]), []).append(item)
        # 预算：回收排在派活之前同步跑。每棵闲置树要跑一次 git + 一次 lsof，
        # 无上限地扫完几十棵树会把 tick 拖住，所以既限个数也限时间。
        deadline = time.time() + BACKEND_TIME_BUDGET_S
        examined = 0
        for items in by_tree.values():
            if killed >= BACKEND_MAX_PER_ROUND or examined >= BACKEND_MAX_SCAN:
                break
            if time.time() > deadline:
                log(f"[safety] dev server 回收达时间预算 "
                    f"{BACKEND_TIME_BUDGET_S:.0f}s（已回收 {killed} 棵）")
                break
            examined += 1
            wt = items[0]["wt"]
            try:
                if not wt.is_dir():
                    continue
                # 树本身还热（目录 mtime / 最后一次提交）就不动：判活之外再加一道
                # 与 worktree 回收同源的粗筛，避免把刚起来还在初始化的服务当成孤儿。
                if _wt_last_activity(wt) > cutoff:
                    continue
                tree_pids = live_guard.live_processes_in(wt)
            except Exception:
                continue
            pids = [it["pid"] for it in items]
            reason = _dev_server_in_use(pids, tree_pids, wt)
            if reason:
                log(f"[safety] 闲置 dev server 保留（{wt.name}）：{reason}")
                continue
            # 每个 pid 都要确认真的退出：TERM 收不动就用 KILL 兜底，
            # 不能出现「日志说回收了、进程还在」。
            stopped = [p for p in pids if _terminate_pid(p)]
            if len(stopped) != len(pids):
                log(f"[safety] 闲置 dev server 未能全部回收（{wt.name}）："
                    f"已停 {len(stopped)}/{len(pids)}")
                continue
            killed += 1
            log(f"[safety] 回收闲置 dev server {len(pids)} 个进程"
                f"（{wt.name}，闲置 >{BACKEND_MIN_IDLE_H:.0f}h）：{items[0]['cwd']}")
    except Exception as exc:  # fail-open
        log(f"[safety] 孤儿后端扫描失败（忽略）：{exc}")
    return killed


def _proc_exited(pid) -> bool:
    """这个 pid 是否已经不是一个活着的进程（僵尸也算已退出）。

    不能用 `os.kill(pid, 0)`：被 SIGKILL 之后进程会先变成僵尸（等父进程收尸），
    而 `kill -0` 对僵尸依然成功 —— 2026-11-12 单测实测，回收明明成功，判定却
    返回「还活着」，于是日志写「未能全部回收」而现场其实是干净的。这里读
    `ps -o stat=`：拿不到就是没了；拿到 `Z` 开头同样算没了。
    读不到状态时按「还活着」处理，宁可少报成功。

    刻意不复用本模块既有的 `_pid_alive`（那是给守护自身单实例锁用的）：
    把它改成「僵尸算死」会改变锁的语义，不属于本次回收修复的范围。
    """
    try:
        out = proc_run(["ps", "-p", str(int(pid)), "-o", "stat="],
                       capture_output=True, text=True, timeout=8).stdout or ""
    except Exception:
        return True
    state = out.strip()
    if not state:
        return True   # ps 查不到这个 pid：已经没了
    return state.startswith("Z")   # 僵尸 = 已经死了，等父进程收尸而已


def _terminate_pid(pid: str, grace_s: float = 10.0) -> bool:
    """先 TERM 再 KILL。返回 True 表示确认已退出。

    为什么要 KILL 兜底（2026-11-12 实测）：`tsx watch` 不理会 SIGTERM，
    用户在会话里发的 `kill 83627` 因此卡在 `while kill -0` 里 2 小时没返回。
    只发 TERM 的回收器会「报告回收成功、进程还在」—— 比不回收更坏。
    只对这一个 pid 动手，不碰它的进程组，绝不会误伤组里别的进程。
    """
    try:
        target = int(pid)
    except Exception:
        return False
    try:
        os.kill(target, signal.SIGTERM)
    except ProcessLookupError:
        return True
    except Exception:
        return False
    deadline = time.time() + max(0.0, grace_s)
    while time.time() < deadline:
        time.sleep(0.2)
        if _proc_exited(target):
            return True
    try:
        os.kill(target, signal.SIGKILL)
    except ProcessLookupError:
        return True
    except Exception:
        return False
    # SIGKILL 之后内核回收 pid 需要一小段时间，给它一点确认窗口。
    deadline = time.time() + 5.0
    while time.time() < deadline:
        time.sleep(0.2)
        if _proc_exited(target):
            return True
    return False


def _wt_last_activity(wt: Path) -> float:
    """worktree 最后一次有效活动的秒级时间：目录 mtime 与分支最后提交取较新者。

    只看目录 mtime 会误判（任何顶层增删都会刷新它），只看提交时间又会漏掉
    「刚建好还没提交」的新 worktree —— 两者取 max 最接近「真的没人动了」。
    """
    ts = 0.0
    try:
        ts = wt.stat().st_mtime
    except Exception:
        pass
    try:
        rc, out, _ = _git(wt, "log", "-1", "--format=%ct")
        if rc == 0 and out.strip().isdigit():
            ts = max(ts, float(out.strip()))
    except Exception:
        pass
    return ts


def _wt_created_at(wt: Path) -> float:
    """worktree 目录的创建时间（秒级）。

    取 st_birthtime（macOS 上文件系统的真实创建时间）；旧内核对目录不提供时退回
    st_ctime。读不到就返回当前时间 —— 与判活一致，没有证据不构成删除许可，宽限期
    因此把这棵树当成「刚创建」而放行保留，方向永远偏保守。
    """
    try:
        st = wt.stat()
        birth = getattr(st, "st_birthtime", None)
        return float(birth if birth else st.st_ctime)
    except Exception:
        return time.time()


def _within_creation_grace(wt: Path, now: float | None = None) -> bool:
    """True 表示这棵树还在「创建宽限期」内，回收扫描必须先跳过它。

    只读创建时间，不参与任何安全判据：它只让回收器少删，绝不让它多删。
    KG_REAP_CREATION_GRACE_H<=0 时恒为 False（等于关闭这条加固）。
    """
    if REAP_CREATION_GRACE_H <= 0:
        return False
    now = time.time() if now is None else now
    age_h = (now - _wt_created_at(wt)) / 3600
    # 负数（读不到创建时间时回落到「现在」，或时钟回拨）一律当作「刚创建」：
    # 宽限期只负责少删，方向永远偏保守。
    return age_h < REAP_CREATION_GRACE_H


def _worktree_repo(wt: Path) -> Path | None:
    """worktree → 它所属的主仓路径。不是 worktree（或读不到）就返回 None。"""
    try:
        if not (wt / ".git").exists() or (wt / ".git").is_dir():
            return None  # 主仓自己 / 非 git 目录，绝不动
        rc, out, _ = _git(wt, "rev-parse", "--git-common-dir")
        if rc != 0 or not out.strip():
            return None
        common = Path(out.strip())
        if not common.is_absolute():
            common = (wt / common).resolve()
        return common.parent if common.name == ".git" else common
    except Exception:
        return None


def _git_gc_maintenance() -> None:
    """Retire the automatic ``gc --prune=now`` maintenance path.

    This repository is a partial clone shared by hundreds of worktrees. Pruning
    unreachable objects while other processes lazily fetch can delete freshly
    written commits or the blobs they need, and the next command misreads the
    damaged ref as "already merged". Git's ordinary auto-gc policy (without an
    explicit immediate prune) remains available to the user, but autopilot must
    not destructively prune objects on its own.
    """
    log("[safety] automatic git gc --prune=now is disabled; no objects were pruned")


def _reap_dead_worktrees(dry: bool = False,
                       candidates: list | None = None) -> int:
    """回收闲置且安全的 worktree（无改动、分支无未落提交、没人在用）。

    2026-10-22 实录：autopilot 累计留下 336 个 worktree / 24.5GB（一天新增 22 个），
    从不回收，磁盘只剩 685MB。判据只看「安全」：分支已并入 main（内容都在 main）、
    工作区无未提交改动、没有活着的 codex exec、闲置够久。
    排除：主仓本身、resolver 登记的现场、名字带 resolve 的树。
    fail-open + 每轮上限，宁可少回收不可误删。
    """
    # 默认关闭（用户明确要求「不清理」）。但磁盘逼近硬闸时，守护要能自己活下来：
    # 只回收「零损失」的现场 —— 分支无未落提交、工作区无未提交改动、无活着的会话、
    # 闲置够久，且**只删工作目录、保留分支**。任何一条不满足就不动。
    # 用 KG_REAP_ON_DISK_PRESSURE=0 / safety.json 关掉这一层。
    def _note(msg: str) -> None:
        # dry 演练（ops/disk_reap.py --dry-run 走这条）只回显到 stdout，
        # 绝不写生产 daemon.log。否则「会回收」被下一班人读成「已回收」，
        # 而现场其实还在 —— 实测 2026-11-11 的 ca-fix-fileurl-20261111 就是这样。
        if dry:
            print(f"{_now()} [dry-run] {msg}", flush=True)
        else:
            log(msg)

    def _skip(msg: str) -> None:
        # 跳过原因只在演练时回显。生产路径每 15s 扫一片、每片几十棵树，逐条打印
        # 会把 daemon.log 刷成噪声还多写盘 —— 而 daemon.log 正是「磁盘为什么一直
        # 满」时最该保持干净可读的东西。dry-run 是人手动跑的，回显到 stdout 恰好
        # 让人看见「卡在哪、为什么一个都没回收」。
        if dry:
            print(f"{_now()} [dry-run] 跳过 {msg}", flush=True)

    _pressure_reap = False
    if not _knob("reap_worktrees", True):
        if not _knob("reap_on_disk_pressure", True):
            return 0
        _free = _disk_free_gb()
        if _free is not None and _free >= REAP_PRESSURE_FREE_GB:
            return 0          # 空间够用就不动任何现场
        _pressure_reap = True
        _note(f"[safety] 磁盘可用 {(_free if _free is not None else -1):.2f}GB "
              f"< {REAP_PRESSURE_FREE_GB}GB：对零损失现场做回收（只删目录，分支保留）")
    # 磁盘紧张度必须独立判断，不能只在「常规回收被关掉」时才成立。
    # 2026-10-27 实测：safety.json 里 reap_worktrees=true 时，上面的分支整个被
    # 跳过 → _pressure_reap 永远是 False → 一直用常规的 25s 预算 / 600s 间隔，
    # 日志里反复出现「达时间预算 25s（已回收 0 个）」，回收永远追不上派工写入。
    # 这里按真实可用空间再判一次：紧张时同样享受更大预算和更短间隔（安全判据不变）。
    _free_now = _disk_free_gb()
    _disk_tight = _free_now is not None and _free_now < REAP_PRESSURE_FREE_GB
    if _disk_tight and not _pressure_reap:
        _pressure_reap = True
        _note(f"[safety] 磁盘可用 {_free_now:.2f}GB < {REAP_PRESSURE_FREE_GB}GB："
              f"回收改用紧张节奏（更短间隔/更大时间预算；判据不变，仍只删零损失现场）")
    reaped = 0
    reap_state = _load_reap_state()
    try:
        root = _workspace_root()
        if not root.exists():
            return 0
        # 节流：常规节奏 10 分钟扫一次就够，压力模式 90 秒。以前每 15 秒全扫一次，
        # 「没人动」的时候它自己就是负载来源。
        interval = (REAP_INTERVAL_PRESSURE_S if _pressure_reap
                    else REAP_MIN_INTERVAL_S)
        _last = float(reap_state.get("last_ts") or 0.0)
        if time.time() - _last < interval:
            return 0
        reap_state["last_ts"] = time.time()
        _save_reap_state(reap_state)
        live = _live_exec_slugs()
        # 进程命令表整轮只取一次：`process_reference` 原本在调用点传 commands=""
        # 把命令行扫描整个关掉了（见下），这里改成一次性快照后复用，既恢复
        # 那道检查，又不至于每个候选树各 fork 一次 `ps ax`。
        _proc_cmds = workspace_guard.process_commands()
        # 磁盘偏紧时放宽「闲置多久算可回收」：默认 3 小时是为了不打扰正在
        # 进行的活；但今天刚收口完的现场只闲置 2 小时，卡在门槛上就一个都
        # 回收不了，磁盘照样往下走。压力模式下用 30 分钟 —— 安全判据
        # （无未提交改动、分支无未落提交、无活着的会话）一条都没放松。
        idle_h = REAP_IDLE_PRESSURE_H if _pressure_reap else REAP_MIN_IDLE_H
        cutoff = time.time() - idle_h * 3600
        # 压力模式每轮多回收一些：一轮只放 5 个时，磁盘下滑速度可能比回收
        # 速度快（每轮 45s，每个现场 ~200MB），追不上。
        max_round = REAP_MAX_PER_ROUND * 8 if _pressure_reap else REAP_MAX_PER_ROUND
        # 时间预算：回收本身要扫 282 个现场、每个还跑几次 git，压力模式下
        # 一轮能占掉一分多钟（实测 19:53:47 单个回收就花 78s）。它排在派活
        # 之前同步执行，于是 worker 掉下去后整轮都在等它，补派被拖住。
        # 超过预算就收工，剩下的留给下一轮 —— 回收是渐进目标，派活不能被它饿死。
        budget = (REAP_TIME_BUDGET_PRESSURE_S if _pressure_reap
                  else REAP_TIME_BUDGET_S)
        deadline = time.time() + budget
        # Keep the caller-owned output list separate from the scan input. A
        # same-name local used to overwrite it, so dry-run logged "would reap"
        # while disk_reap.py still received an empty candidate list.
        scan_candidates = sorted(root.iterdir())
        # 游标切片：每次只扫一片，扫完从头轮回。242 个现场全扫要 4~6 次 git/个，
        # 放在 15s 循环里就是常驻 CPU 黑洞；切片后单轮成本恒定，且每个现场最终都会被扫到。
        start = int(reap_state.get("cursor") or 0) % max(1, len(scan_candidates))
        window = (scan_candidates[start:] + scan_candidates[:start])[:REAP_SCAN_SLICE]
        reap_state["cursor"] = (start + len(window)) % max(1, len(scan_candidates))
        reap_state["last_scan_n"] = len(window)
        reap_state["last_scan_total"] = len(scan_candidates)
        _save_reap_state(reap_state)
        for d in window:
            if reaped >= max_round:
                break
            if time.time() > deadline:
                _note(f"[safety] worktree 回收达时间预算 {budget:.0f}s"
                      f"（已回收 {reaped} 个），余下留给下一轮，先回去派活")
                break
            if not d.is_dir():
                continue
            if "resolve" in d.name:
                _skip(f"{d.name}：名字带 resolve，交给冲突裁决流程")
                continue
            if any(f"-{d.name}-" in f"-{s}-" for s in live):
                _skip(f"{d.name}：有活着的 codex exec 在用")
                continue
            # 判活（2026-11-10 事故）：桌面会话的 cwd 就是这棵树，但它既不会
            # 被 `_live_exec_slugs` 认出来（那只看 `codex exec -C <tree>`），
            # 只读分析也不会刷新目录 mtime —— 于是「正在用」和「已废弃」读起来
            # 一模一样。压力模式闲置门槛只有 15 分钟，一天因此删掉 18 棵在用的树
            # （分支保留才捞得回来）。信号取自内核 cwd 与会话日志，不依赖
            # 调用方记得传 commands，所以传参失误也不会再关掉它。
            _blocker = workspace_guard.live_guard_blocker(d, "all")
            if _blocker:
                _skip(f"{d.name}：判活命中（{_blocker}）")
                continue
            # 廉价预筛：先看目录 mtime。一个 worktree 只要有文件被写过，顶层目录
            # 或子目录 mtime 就会前进；先按 mtime 砍掉明显「刚动过」的现场，
            # 能省掉后面 4~6 次 git 子进程。最终判定仍由下面的 git 检查兜底。
            try:
                if d.stat().st_mtime > cutoff:
                    _skip(f"{d.name}：目录 mtime 未过闲置门槛")
                    continue
            except OSError:
                continue
            repo = _worktree_repo(d)
            if repo is None:
                _skip(f"{d.name}：不是可识别的 worktree（no-repo）")
                continue
            if _wt_last_activity(d) > cutoff:
                _skip(f"{d.name}：分支最近活动未过闲置门槛")
                continue
            # 创建宽限期：刚建好的现场先不回收，哪怕它此刻 clean 且 ahead=0。
            # 压力模式下 idle 门槛只有 15 分钟，新建/迁移完成后人还没来得及写字的
            # 空档最危险；宽限只看创建时间，只减少回收、不增加回收。
            if _within_creation_grace(d):
                _skip(f"{d.name}：仍在创建宽限期内")
                continue
            brc, branch, _ = _git(d, "rev-parse", "--abbrev-ref", "HEAD")
            if brc != 0 or not branch or branch in ("HEAD", "main"):
                _skip(f"{d.name}：分支名为 {branch or '?'}（HEAD/main 不回收）")
                continue
            # drop_scratch 只在这一条路径上打开，而且只在压力模式打开。
            # 位置很重要：这里是「回收闲置现场」的扫描，判据是「这棵树还有没有
            # 人该保住的东西」。上面 _cleanup_exec 那条路是交付后收尾，绝不能开，
            # 那里的语义是「刚交付完，别节外生枝」。
            #
            # 2026-10-27 实测：244 棵 worktree 有 224 棵判 dirty，回收器连续几天
            # 每小时回收 0 个，磁盘被反复写爆。拦路的不是人的工作，而是每棵树下
            # 的机器残留（.kg-task-env 82 棵 / data/dev.db-shm 20 棵 /
            # frontend/.verify-tmp 21 棵）—— 任意一个就让 git status 非空。
            # 打开后只有「全部脏项都是未跟踪机器残留」才放行，已跟踪内容一律不变。
            assessment = workspace_guard.worktree_removable(
                repo, d, branch, "main", commands=_proc_cmds, backup_unique=False,
                live_guard_mode="all",
                drop_scratch=_pressure_reap,
                # 压力回收路径：如果一棵树唯一「脏」的是 backend/evidence 这类
                # 已跟踪但可重建的产物（每个 worktree 各存一份 ~131MB，实测
                # 50+ 现场合计约 6GB 完全重复），就从 HEAD 还原再判脏。
                # 安全判据一条没放松：未跟踪的人间产物、未落提交、活进程
                # 仍全部保留；还原后仍有任何脏项，这棵树照样留下。
                restore_regenerable=_pressure_reap,
                # 2026-11-09: 不再「还原」这些副本（那是每轮 235MB 的写-删抖动），
                # 改为把与 HEAD 逐字节相同的副本真正剥离，释放 86 棵树约 15.6GB
                # 的纯重复。安全判据没放松：可再生产物之外只要还有一处改动，
                # 整棵树原地不动。`git checkout -- <dir>` 可随时原样还原。
                accept_stripped_regenerable=_pressure_reap)
            if not assessment.get("ok"):
                _skip(f"{d.name}：安全判据未通过"
                      f"（{assessment.get('reason') or 'dirty'}）")
                continue
            if dry:
                # 演练：绝不调用删除。dry 的安全性必须由这条分支自己保证，不能
                # 依赖调用方先猴补一个假的 remove_worktree —— 一旦漏补，演练就会
                # 真删现场（实测 2026-11-11：dry 误删探针目录）。候选名通过
                # candidates 回给调用方（ops/disk_reap.py 用它打印清单）。
                reaped += 1
                if candidates is not None:
                    candidates.append(d.name)
                _note(f"[safety] 会回收闲置 worktree {d.name}"
                      f"（分支 {branch} 无未落提交；演练不动现场）")
                if _pressure_reap:
                    _note(f"[safety] 会保留分支 {branch}（压力回收不删分支）")
                continue
            ok, detail = workspace_guard.remove_worktree(
                repo, d, force_regenerable=_pressure_reap)
            if ok:
                # remove_worktree 的返回值只是 git 的退出码，它不校验目录是否真消失。
                # 实测 2026-11-11：日志写「回收闲置 worktree」而现场仍在。真删之后
                # 必须复核一次，否则日志会把「没删掉」记成「已回收」。
                if d.exists():
                    log(f"[safety] 回收 worktree 未生效 {d.name}"
                        f"（git 报成功但目录仍在）：{detail}")
                    continue
                reaped += 1
                scratch = assessment.get("scratch") or ""
                note = f"；已清机器残留 {scratch}" if scratch else ""
                log(f"[safety] 回收闲置 worktree {d.name}"
                    f"（分支 {branch} 无未落提交；分支本身保留{note}）")
                if _pressure_reap:
                    # 只回收目录，分支一律保留：重装/回溯时仍能从分支找回全部内容。
                    log(f"[safety] 保留分支 {branch}（压力回收不删分支）")
            else:
                _note(f"[safety] 回收 worktree 跳过 {d.name}：{detail}")
    except Exception as exc:  # fail-open
        _note(f"[safety] worktree 回收失败（忽略）：{exc}")
    return reaped


ORPHAN_MIN_IDLE_H = float(os.environ.get("KG_ORPHAN_MIN_IDLE_H", "24"))


def _reap_orphan_residue(max_round: int = 30) -> int:
    """回收「回收失败后留下的孤儿目录」。

    为什么需要单独一条：`git worktree remove` 在树里还有 git 不肯删的东西时
    会以 `Directory not empty` 失败，目录**原地留着**。而它此刻已经不在
    `git worktree list` 里了 —— 于是 `_reap_dead_worktrees` 那一套
    「扫登记在册的 worktree」永远轮不到它，它会安静地留到天荒地老。

    2026-10-27 实测：工作区根下积了 44 个这样的孤儿目录（其中
    `kg-growth-feedback-long-task-main` 只剩 `node_modules/.vite` 缓存，
    4 个条目，却是一个多小时前就报过失败的现场）。

    判据比 worktree 回收更严，因为这里没有 git 帮我们兜底：
      - 名字必须是机器生成的（`kg-` / `knowledge-graph-` 前缀），手工目录一律不碰；
      - 必须已经没有 `.git`（还登记着的现场有主人，不归这里管）；
      - 必须闲置过 24h（刚失败的现场留给它的主人重试）；
      - 没有活进程引用；
      - **目录里每一个条目都必须是机器残留**（构建产物 / 缓存 / SQLite sidecar /
        scratch 标记）。只要有一个是人写的文件，整棵跳过，一个字节都不动。
    """
    reaped = 0
    try:
        root = _workspace_root()
        if not root.exists():
            return 0
        for d in sorted(root.iterdir()):
            if reaped >= max_round:
                break
            try:
                if not d.is_dir() or d.is_symlink():
                    continue
                if "resolve" in d.name:
                    # 冲突容器目录由 resolve 流程自己收口，别抢它的活。
                    continue
            except OSError:
                continue
            assessment = workspace_guard.orphan_residue(d, ORPHAN_MIN_IDLE_H)
            if not assessment.get("ok"):
                continue
            ok, detail = workspace_guard.remove_orphan_residue(d)
            if ok:
                reaped += 1
                log(f"[safety] 回收孤儿残留目录 {d.name}"
                    f"（回收失败后遗留、已无 .git、内容全是机器残留：{assessment.get('scratch')}）")
            else:
                log(f"[safety] 回收孤儿残留目录跳过 {d.name}：{detail}")
    except Exception as exc:  # fail-open
        log(f"[safety] 孤儿残留回收失败（忽略）：{exc}")
    return reaped


def _active_exec_session_count(jobs: dict) -> int:
    """Count only model sessions with a live PID.

    A finished worker can still own a slot briefly while its worktree is being
    committed and landed. That cleanup work must keep the item reserved against
    duplicate dispatch, but it must not consume a model concurrency slot.
    """
    return sum(1 for job in jobs.values()
               if not job.get("recover") and _worker_alive(job.get("pid")))


def dispatch_exec(dry: bool, blocked: dict, workers: dict | None = None):
    """Fill up to max_workers slots; completed workers still land serially."""
    cfg = auto_exec_config()
    if not cfg["enabled"]:
        return [], workers or {}
    repo = _state_repo()
    autonomy = _project_autonomy_summary(repo)
    open_items = list(_exec_open_items())
    if repo:
        try:
            # 队列同步不等于派活：即使项目暂停，也要让面板看见真实待办。
            project_autonomy.sync_tasks(repo, open_items)
        except Exception as exc:
            log(f"[autonomy] 同步项目任务队列失败（不派新活）：{exc!r}")
            return [], workers or {}
    if repo and not project_autonomy.should_dispatch(repo, legacy_enabled=True):
        # A mode change must stop new work without abandoning a worker that is
        # already finishing. Reap existing jobs, then leave the queue intact.
        workers = _hydrate_exec_jobs(workers if workers is not None else {})
        existing_jobs = dict(workers.get("exec_jobs") or {})
        results = _collect_exec(workers, blocked)
        _record_project_results(results, {"exec_jobs": existing_jobs})
        log("[autonomy] 项目未处于 running：不派发新 worker，保留已有现场")
        return results, workers
    codex = _codex_bin()
    if not codex:
        log("[exec] auto_exec 已开，但找不到 codex 可执行文件，跳过")
        return [], workers or {}
    workers = _hydrate_exec_jobs(workers if workers is not None else {})
    jobs = workers.setdefault("exec_jobs", {})
    _renew_project_leases(repo, workers)
    # 先按台账真实状态清掉已完成槽位。hydrate 只在启动时跑一次，而一轮里
    # 可能有多个槽位刚收口完；不在这里清，它们会一直占着并发名额。
    try:
        _latest = _ledger_latest() or {}
        for _rid in list(jobs):
            _st = str((_latest.get(_rid) or {}).get("status") or "")
            if _st in ("done", "closed", "cancelled", "superseded"):
                jobs.pop(_rid, None)
    except Exception:
        pass
    # 只差落盘的 recover 槽位不耗模型，先把它们收口可以立刻腾出「需要会话」
    # 的名额，也不会和正在跑的 worker 争资源。
    existing_jobs = dict(jobs)
    results = _collect_exec(workers, blocked)
    # 先收口已有的 recover/worker，再检查新派发准入。磁盘不足只挡新 worker，
    # 绝不终止已经在跑的任务。
    _record_project_results(results, {"exec_jobs": existing_jobs})
    disk_held = bool(_disk_pressure())
    if disk_held:
        free = _disk_free_gb()
        shown = "读取失败" if free is None else f"{free:.2f}GB"
        log(f"[exec] 磁盘准入关闭（可用 {shown}）：本轮不派新 worker，"
            f"在途 {_active_exec_session_count(jobs)} 个继续运行；"
            f"恢复到 {EXEC_DISK_RESUME_FREE_GB:.2f}GB 后自动放行")
    # 并发槽位仍由配置上限决定；磁盘只决定「能不能开始新工作」。
    limit = max(1, int(cfg.get("max_workers", EXEC_DEFAULT_MAX_WORKERS)))
    # A completed worker frees one slot immediately. Keep filling in the same
    # cycle instead of idling until the next 10-minute heartbeat.
    active_ids = {rid for rid, job in jobs.items() if not job.get("recover")}
    # ``open_items`` is intentionally read before collection so the dispatcher
    # can fill several slots in one pass. A worker that just landed is still
    # present in that snapshot, though; do not start it again in the same
    # cycle before the next truth refresh observes its closed ledger row.
    handled_this_cycle = {r.get("id") for r in results if r.get("id")}
    # If _collect_exec just wrote a resolve gate_fail into blocked, it must not
    # be retried until the next cycle. Retrying inside the same cycle can race
    # another resolve worker that has already been dispatched for the same slug.
    failed_this_cycle = {r.get("id") for r in results
                         if r.get("outcome") == "resolve_gate_fail"}
    force_session_ids = set()
    open_items = list(_exec_open_items())
    items_by_id = {it.get("id"): it for it in open_items if it.get("id")}
    _inflight_cache = {}

    def _inflight(it):
        """这条需求是否已有在途成果（只读，同一条一拍只查一次）。"""
        _rid = it.get("id") or ""
        if _rid not in _inflight_cache:
            try:
                _inflight_cache[_rid] = _exec_has_inflight_work(
                    it, cfg, _state_repo())
            except Exception:
                _inflight_cache[_rid] = False
        return _inflight_cache[_rid]

    # 「文件占地」判据的持有者：正在跑会话的 + 已有在途成果、且这一拍会继续
    # 推进的条目。**已经卡住的不算持有者** —— 让一条永远推不动的需求长期占着
    # 文件，等于把别的活一起锁死，那是死锁不是调度。
    #
    # 这里**不能**在同一次派发循环里缓存：刚派发的 worker 立刻就是下一条的
    # 持有者。缓存一次会让同一拍里后一条看不见前一条，闸门等于没接。
    def _holders_now():
        holders = []
        seen = set()
        for _rid, _job in jobs.items():
            if _rid in blocked or _rid in seen:
                continue
            _it = _job.get("item") or items_by_id.get(_rid) or {}
            holders.append((_rid, exec_overlap.declared_files(_it)))
            seen.add(_rid)
        for _rid, _it in items_by_id.items():
            if _rid in blocked or _rid in seen:
                continue
            if _inflight(_it):
                holders.append((_rid, exec_overlap.declared_files(_it)))
                seen.add(_rid)
        return holders
    def _session_slots() -> int:
        # 只数「真在跑/真要用模型」的槽位；recover 只是等落盘，不占算力名额。
        return _active_exec_session_count(jobs)

    # 守护重启会 hydrate 回一批仍在跑的 worker。若上一轮已经跑到上限，
    # 这里必须直接停手 —— 只在「新派一个之后」才检查上限，会让每次重启
    # 都多塞一个进池子，实测累积到 7 个 codex 会话同时跑，把机器压死。
    if _session_slots() >= limit:
        log(f"[exec] 已有 {_session_slots()} 个会话在跑（上限 {limit}），本轮不派新活")
        return results, workers
    for item in sorted(open_items,
                       key=lambda it: (it.get("id") in blocked, it.get("ts", ""))):
        rid = item.get("id")
        if rid in jobs or rid in active_ids or rid in handled_this_cycle:
            continue
        if _session_slots() >= limit:
            break
        # 防重复派发：同一工作区已经有 codex exec 在跑（多半是重启后遗留的孤儿），
        # 再派一个只会叠加进程把机器拖死。
        try:
            _rid_slug = _exec_slug(rid)
            if any(f"-{_rid_slug}-" in f"-{_s}-" for _s in _live_exec_slugs()):
                log(f"[exec] {rid} 已有 codex exec 在该工作区运行，本轮不重复派发")
                continue
        except Exception:
            pass
        if (item.get("kind") == "resolve"
                and not _resolve_auto_allowed(item)):
            blocked[rid] = {"reason": "needs_product_decision",
                            "title": (item.get("title") or "")[:60],
                            "ts": _now()}
            continue
        if rid in blocked and item.get("kind") == "resolve":
            rec = _resolve_task(item.get("slug") or "")
            # Existing markers are the reason the conflict is still blocked;
            # they are not evidence that a human-decision hold has cleared.
            # Clearing here made the 6h stop-repeat gate retry every cycle.
            if (blocked[rid].get("reason") not in (
                    "resolve_conflict_needs_decision", "resolve_waiting_human",
                    "channel_unavailable")
                    and _resolve_worktree_has_markers(rec)):
                blocked.pop(rid, None)
        if rid in blocked:
            if blocked[rid].get("reason") == "channel_unavailable":
                if not _channel_retry_due(blocked[rid]):
                    continue
                blocked.pop(rid, None)
                force_session_ids.add(rid)
                log(f"[exec] {rid} 通道退避到期，重开模型会话")
            elif blocked[rid].get("reason") == exec_overlap.REASON_OVERLAP_HOLD:
                # 排队不是判死：每一拍都按当时的持有者重算一次。前一条已经收口、
                # 或者持有者本身也卡住了，这条就该放行，而不是等下一个人来清。
                _hold_again = exec_overlap.overlap_hold(item, _holders_now())
                if _hold_again:
                    blocked[rid] = dict(_hold_again, ts=_now())
                    continue
                blocked.pop(rid, None)
                log(f"[exec] {rid} 撞的文件已经让开，放行开工")
            else:
                if (_should_retry_resolve_finish(item, blocked[rid])
                        and rid not in failed_this_cycle):
                    # Previous cycle left a committed resolve branch at gate_fail.
                    # Do not start a new Codex session; finish the same resolved
                    # branch through the land gate now.
                    if item.get("kind") == "resolve":
                        retried = _retry_resolve_finish(
                            item, cfg, Path(item.get("repo") or ""),
                            Path(item.get("worktree") or ""), item.get("branch") or "",
                            rid, blocked)
                        if retried:
                            results.append(retried)
                continue
        if _looks_like_command(item.get("title")) or _looks_like_command(item.get("detail")):
            log(f"[exec] {rid} 输入像命令残片（{(item.get('title') or '')[:24]!r}），"
                f"不派给执行器")
            blocked[rid] = {"reason": "looks_like_command",
                            "title": (item.get("title") or "")[:60], "ts": _now()}
            continue
        # A resolve branch may already carry a committed resolution from an
        # earlier worker while the ledger row is still needs_agent/gate_fail.
        # Dispatch would otherwise start a second Codex session to redo the
        # same conflict. Reuse the finish path for committed work instead of
        # burning a fresh worker on it.
        if (item.get("kind") == "resolve"
                and _resolve_worktree_clean_for_finish(item)):
            retried = _retry_resolve_finish(
                item, cfg, Path(item.get("repo") or ""),
                Path(item.get("worktree") or ""), item.get("branch") or "",
                rid, blocked)
            if retried:
                results.append(retried)
            continue
        if disk_held:
            # 上方「只差落盘」的 finish 重试已经过闸；从这里往下都要开新会话。
            log(f"[exec] 磁盘准入关闭：{rid} 需开新会话，延后到 {EXEC_DISK_RESUME_FREE_GB:.2f}GB 以上再派")
            break
        if dry:
            log(f"[dry] 会派发 {rid}（{item.get('kind')}）{item.get('title')}")
            break
        # 派发上限的目的是「不要让同一件事反复拉起新会话把机器灌满」。
        # 已经有在途成果的（worktree 里留着改动、或分支上有未落提交）不需要
        # 新会话，只走收口门禁；把它们算进上限等于让旧 bug 留下的
        # exec_retry_cap 伪失败永久锁死已经做完的活。
        if item.get("kind") != "resolve":
            try:
                # “分支已无独有提交”只能证明准备的基线已在 main，不能证明这条
                # 需求被修过。若分支只是从旧 main 创建且 worker 没留下提交，
                # 直接 close 会把真实 open 项永久误关。只有台账明确记录了某个
                # commit、且该 commit 已在 main 时，才允许免会话自动收口。
                _commit = str(item.get("commit") or "").strip()
                if _commit and _main_contains(_commit):
                    _allowed_c, _reason_c = _auto_close_allowed(repo, rid, _commit)
                    if not _allowed_c:
                        log(f"[exec] {rid} auto-close blocked ({_reason_c})")
                    else:
                        _rc_c, _out_c = _run_truthctl(
                            ["close", rid, "auto-close: commit already in main"],
                            extra_env={"KG_TRUTH_COMMIT": _commit})
                        log(f"[exec] {rid} 台账 commit 已在 main -> 自动收口 "
                            f"rc={_rc_c}")
                        if _rc_c == 0:
                            continue
            except Exception as _exc:
                log(f"[exec] {rid} 自动收口判断失败（忽略）：{_exc!r}")
        _has_inflight = _inflight(item)
        # 已经有在途成果的，不会开新会话，也不该被「文件占地」挡住：它只是
        # 继续走自己的收口门禁，不会和谁抢同一份文件的写入。
        if item.get("kind") != "resolve" and not _has_inflight:
            _hold = exec_overlap.overlap_hold(item, _holders_now())
            if _hold:
                _why = "、".join(
                    f"{h['id']}（{'、'.join(h['files'][:3])}）"
                    for h in _hold.get("holders") or [])
                blocked[rid] = dict(_hold, ts=_now())
                log(f"[exec] {rid} 与在途施工项撞同一批文件，先排队等"
                    f"{_why} 落地（不占槽位，也不计失败）")
                continue
        if (item.get("kind") != "resolve"
                and not _has_inflight):
            _prd_gate = _prd_evolution_execution_gate()
            if _prd_gate.get("status") == "blocked":
                _prd_detail = str(_prd_gate.get("reason") or "PRD 修订未收敛")
                blocked[rid] = {"reason": "prd_not_current", "detail": _prd_detail,
                                "ts": _now()}
                results.append({"id": rid, "outcome": "prd_not_current",
                                "detail": _prd_detail})
                log(f"[exec] {rid} PRD 未同步最新决策，不能进入 execute：{_prd_detail}")
                continue
            _pkg_gate = _closure_package_execution_gate(item)
            if _pkg_gate.get("status") == "blocked":
                _pkg_detail = str(_pkg_gate.get("reason") or "闭环施工包未完成")
                blocked[rid] = {"reason": "planning_incomplete",
                                "detail": _pkg_detail,
                                "ts": _now()}
                results.append({"id": rid, "outcome": "planning_incomplete",
                                "detail": _pkg_detail})
                log(f"[exec] {rid} 闭环施工包未完成，不能进入 execute：{_pkg_detail}")
                continue
            _cap = _exec_attempt_gate(rid)
            if _cap:
                blocked[rid] = _cap
                log(f"[exec] {rid} 已达自动派发上限（{_cap['reason']}），交回人工处理")
                continue
        if item.get("kind") == "resolve":
            job = _prepare_resolve_exec(item, cfg, blocked)
        else:
            job = _prepare_exec(item, cfg, blocked,
                                force_session=rid in force_session_ids)
        if job.get("outcome") != "ready":
            results.append(job)
            handled_this_cycle.add(rid)
            continue
        if not _ensure_live_model(job, blocked):
            results.append({"id": rid, "outcome": "channel_unavailable",
                            "retry_next_cycle": True})
            continue
        started = _start_exec(job)
        if started is None:
            err = str(job.get("start_error") or "worker_start_fail")
            blocked[rid] = {"reason": "worker_start_fail", "error": err,
                            "ts": _now()}
            results.append({"id": rid, "outcome": "start_fail", "error": err})
            continue
        if repo:
            try:
                started["autonomy_worker"] = "daemon:%s" % os.getpid()
                project_autonomy.claim(
                    repo, rid, worker=started["autonomy_worker"],
                    branch=started.get("branch") or "",
                    worktree=started.get("worktree") or "")
            except Exception as exc:
                log(f"[autonomy] {rid} 租约未取得，跳过派发：{exc!r}")
                # The worker has already started, so preserve it for normal
                # collection instead of launching a duplicate next cycle.
                started["autonomy_claim_error"] = repr(exc)
        jobs[rid] = started
        # 槽位只统计「需要跑 codex 会话」的工作。recover 槽位不需要模型
        # （只是等落盘门禁按序收口），把它们算进并发上限等于用一条不需要
        # 算力的队列项去挤占真正要跑模型的位置 —— 实测 4 个槽位里 3 个是
        # recover，机器上只剩 1 个 codex 在跑，看起来「没在并行」就是这个原因。
        if _session_slots() > limit:
            break
    return results, workers


def _exec_dir() -> Path:
    d = RUNTIME / "exec"
    d.mkdir(parents=True, exist_ok=True)
    return d


def run_cycle(dry: bool, max_land: int, only=None, mode=None) -> dict:
    """用户可见的一轮：先过「暂停」闸门，再调用真正的周期实现。

    暂停语义（面板「暂停」按钮就是写这个开关）：
      * 暂停时**不启动任何新周期** —— 不 tick、不 land、不 resolve。
      * 正在跑的周期允许安全收尾，不会被从中间砍断（land 自带完整门禁）。
      * 因此这里是最外层也最可靠的闸门；`_run_cycle` 里的逐子系统闸门是第二道保险，
        防止别的调用方绕过本函数直接进内部实现。

    `only` / `mode` 是临时观测口径（见 `_run_cycle`），只在 `--once` 类型的手动
    触发下给；常驻循环里不带。
    """
    if not control_state.is_enabled():
        log("[disabled] 自动挡已关闭或控制文件异常：本轮不启动任何新工作")
        return {"ts": time.time(), "iso": _now(), "dry": dry,
                "disabled": True, "summary": {}, "landed": [], "failures": [],
                "passes": []}
    if control_state.is_paused():
        log("[pause] 已暂停：本轮不启动任何新工作（面板可恢复）")
        return {"ts": time.time(), "iso": _now(), "dry": dry,
                "paused": True, "summary": {}, "landed": [], "failures": [],
                "passes": []}
    return _run_cycle(dry, max_land, deadline=time.monotonic() + CYCLE_BUDGET,
                      only=only, mode=mode)


def _over_budget(deadline, step: str) -> bool:
    """整拍预算用完了吗？用完就不再开新步骤，并如实记一行。

    「静默」是最贵的失败方式：用户看到的是卡住，运维看到的是没事发生。
    所以超预算必须留痕，写清掐在哪一步。
    """
    if deadline is None:
        return False
    if time.monotonic() < deadline:
        return False
    log(f"[budget] 本拍已用满 {CYCLE_BUDGET}s 预算，跳过「{step}」，留给下一拍")
    return True


# ------------------------------------------------------------------ 周期 pass
#
# 历史形态：`_run_cycle()` 是一个 350 行的大函数，route → dispatch_exec → 回收 →
# tick → supersede → land → port → resolve 顺序串下来，靠几十个局部变量互相可见。
# 它有三个结构性缺陷，都在真实事故里露过头：
#   1. 任何一步抛异常，整拍后面一步都不跑 —— 用户看到的是「自动挡什么也没干」；
#   2. 没有逐子系统开关，想只跑回收、只跑 land，只能改代码或加散落的 env；
#   3. 预算检查是每个长步骤前手写的 if，漏写一处就是半小时黑洞。
#
# 现在每一步是注册表里的一个 pass（`ops/pass_registry.py`）：单步异常被隔离成一条
# 失败记录、可以按名字单独跑（`--only`）、可以整体降成 propose/observe 观察期
# （`--mode`），预算由注册表统一检查。pass 之间只通过下面这个 ctx 字典交换结果，
# 「这一拍跑了哪些 pass、各自什么状态、花了多久」直接落进 state 和日志。
#
# **顺序是语义，不是风格**：route 必须在 exec 之前（否则新收进来的条目白等一整拍），
# 回收必须在 exec 之后（它要扫几百个现场，跑在派活前面会挤掉一整轮派发）。
# 注册顺序 = 执行顺序，注册表不做任何排序。

def _new_cycle_ctx(dry: bool, max_land: int, deadline) -> dict:
    """一轮周期的共享状态。pass 之间只通过这个字典交换结果。"""
    return {
        "dry": dry,
        "max_land": max_land,
        "deadline": deadline,
        "passes": [],
        "wake": {},
        "followup": {},
        "route_rc": 0,
        "route_out": "",
        "exec_cfg": {},
        "exec_results": [],
        "exec_landed": [],
        "exec_workers": {},
        "exec_blocked": {},
        "reaped": {},
        "tick_rc": 0,
        "tick_out": "",
        "convergence": {"families": 0, "made": 0},
        "superseded": 0,
        "landed": [],
        "failures": [],
        "summary": {"other": 0, "merged": 0, "conflict": 0, "unresolved": 0},
        "land_blocked": {},
        "ported": [],
        "port_blocked": {},
        "resolve_landed_any": False,
        "resolved_tasks": [],
        "resolve_gate_fail": [],
        "resolve_blocked": {},
    }


def _deliver_wake_to_inbox(text: str, spec: dict) -> str:
    """把 timer / resume 请求写回唯一入口，不直接开 worker。"""
    env_extra = {
        "KG_INBOX_SOURCE": "timer" if spec.get("kind") == wake_resume.KIND_WAKE
        else "resume",
        "KG_INBOX_KIND": "unknown",
    }
    if spec.get("project"):
        env_extra["KG_INBOX_PROJECT"] = str(spec["project"])
    if spec.get("files"):
        env_extra["KG_INBOX_FILES"] = ":".join(str(x) for x in spec["files"])
    rc, out = run_kgctl(["inbox", text], timeout=TICK_TIMEOUT,
                        env_extra=env_extra)
    if rc != 0:
        raise RuntimeError(f"kgctl inbox rc={rc}: {out.strip()[:500]}")
    return out.strip()[-1000:]


def _pass_wake(ctx: dict) -> dict:
    """把到期的 timer / 显式恢复请求写回唯一入口。

    放在 route 之前：这一拍刚写回的唤醒项应当立刻被同一拍路由，不必白等一轮。
    这里只投递消息，不启动 worker、不改分支；worker 仍由 exec pass 按生命周期
    账本派发。投递失败由 wake_resume 账本退避重试，坏账本 fail-closed。
    """
    if ctx["dry"]:
        return {"dry": True}
    service = wake_resume.WakeResume(RUNTIME)
    fired: list[str] = []
    failures: list[dict] = []
    for projection in service.due():
        rid = projection["request_id"]
        result = service.fire(
            rid,
            lambda spec, current: wake_resume.deliver_to_inbox(
                spec, current, _deliver_wake_to_inbox))
        if result["state"] == wake_resume.STATE_DELIVERED:
            fired.append(rid)
        elif result["state"] == wake_resume.STATE_FAILED:
            failures.append({"id": rid, "error": result.get("last_error", "")})
    ctx["wake"] = {"fired": fired, "failures": failures}
    return {"fired": len(fired), "failed": len(failures)}


def _followup_ledger_rows(root: Path | None = None) -> list[dict]:
    """追问资格校验用的问题台账快照；读不到返回空列表，不把 unknown 当成通过。"""
    repo = Path(root) if root else _state_repo()
    if not repo:
        return []
    path = repo / "ops" / "truth" / "ledger.jsonl"
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return []
    rows = []
    for line in raw.splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            rows.append(row)
    return rows


def _followup_native_bindings(root: Path | None = None) -> dict[str, dict]:
    """每个工作项最近一次原生窗口绑定。绑定台账可缺失，那是「0 条绑定」。"""
    repo = Path(root) if root else _state_repo()
    if not repo:
        return {}
    path = repo / "ops" / "truth" / "native_routes.jsonl"
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return {}
    latest = {}
    for line in raw.splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            continue
        ledger_id = (row or {}).get("ledger_id") if isinstance(row, dict) else None
        if ledger_id:
            latest[str(ledger_id)] = row
    return latest


def _followup_is_eligible(spec: dict, root: Path | None = None) -> bool:
    """发送前再确认工作项还活着，且 thread 绑定仍是用户点头的那一个。

    授权发生在面板点击时；从点击到守护下一拍之间，工作项可能收口、窗口可能重绑。
    这里重新读真相层，避免把过期授权投递到新窗口或一个已完成的任务里。
    """
    ticket_id = str(spec.get("ticket_id") or "")
    thread_id = str(spec.get("thread_id") or "")
    if not ticket_id or not thread_id:
        return False
    item = latest_ledger_by_id(_followup_ledger_rows(root)).get(ticket_id)
    if not item or item.get("status") not in ("open", "doing", "todo", "wip", "blocked"):
        return False
    binding = _followup_native_bindings(root).get(ticket_id) or {}
    bound = binding.get("thread_id") or item.get("thread_id")
    return str(bound or "") == thread_id


def _pass_followup(ctx: dict) -> dict:
    """投递逐项授权且发送前仍合格的进度追问；无授权时不碰宿主。"""
    if ctx["dry"]:
        return {"dry": True}
    root = _state_repo()
    if not root:
        return {"skipped": "没有状态根，不发送任何追问"}
    pending = authorized_followup.pending(root)
    if not pending:
        return {"approved": 0}
    by_id = {row["request_id"]: row for row in pending}

    def sender(request_id: str, prompt: str):
        spec = by_id.get(request_id) or {}
        thread_id = str(spec.get("thread_id") or "")
        if not thread_id:
            raise RuntimeError("授权记录缺少 thread 绑定")
        result, error = codex_native.follow_up(thread_id, prompt)
        if error:
            raise RuntimeError(str(error))
        return result

    result = authorized_followup.deliver_approved(
        sender,
        is_eligible=lambda spec: _followup_is_eligible(spec, root),
        root=root,
    )
    ctx["followup"] = result
    return result


def _pass_disk_admission(ctx: dict) -> dict:
    """每拍刷新磁盘准入状态；即使 auto_exec 关闭也要让状态机跟上现场。

    历史事故：完整守护模式的周期没有独立的磁盘闸刷新，`_disk_pressure()` 只在
    dispatch / 维护路径里被调用。auto_exec 关闭时，state.json 可以一直停在几周前
    的 exec_disk_held / exec_disk_state_at；一旦重新打开派活，旧快照会先挡住 worker，
    用户看到的是「磁盘够用但自动挡不动」。这里只刷新准入状态和日志，不改阈值、
    不派活、不删任何东西；后续 pass 仍从同一份 state 读最新值。
    """
    held = bool(_disk_pressure())
    state = load_state()
    return {
        "held": held,
        "free_gb": state.get("exec_disk_free_gb"),
        "threshold_gb": state.get("exec_disk_threshold_gb"),
        "state_at": state.get("exec_disk_state_at"),
    }


def _pass_route(ctx: dict) -> dict:
    """把新收进来的零散需求路由到泳道。必须在派活之前跑。

    dispatch_exec 只看账本里已经存在的行；路由放在派活之后，会让刚收进来的
    需求白等一整拍，而那时所有工作槽都空着。
    """
    # `--all`：守护是全局单例、只认一个 KG_REPO。不加这一层，用户在别的项目窗口
    # 提的需求会写进那个项目的 inbox，却没有任何人在跑它的 route —— 永久停在
    # 「待路由」，既不在看板上、也不进台账、也不报错（2026-11-18 实测：
    # codex-autopilot 账本里 8 条躺了 7~20 天，而本守护每 15 分钟都报 rc=0）。
    rc, out = run_kgctl(["route", "--all", "--go"], timeout=TICK_TIMEOUT)
    log_block("route(pre-exec)", rc, out)
    ctx["route_rc"], ctx["route_out"] = rc, out
    return {"rc": rc}


def _pass_exec(ctx: dict) -> dict:
    """按台账派 worker 去实现，并把已落盘的结果收回。"""
    ctx["exec_blocked"] = dict(load_state().get("exec_blocked") or {})
    for stale in _prune_exec_blocked(ctx["exec_blocked"]):
        log(f"[exec] 台账已收口，清掉实现暂缓：{stale}")
    ctx["exec_cfg"] = auto_exec_config()
    ctx["exec_workers"] = dict(load_state().get("exec_workers") or {})
    if ctx["dry"]:
        dispatch_exec(True, ctx["exec_blocked"], ctx["exec_workers"])
        return {"dry": True}
    if not ctx["exec_cfg"]["enabled"]:
        log("[exec] auto_exec 未开启（面板开关 / control.json），跳过自动实现")
        return {"enabled": False}
    results, workers = dispatch_exec(False, ctx["exec_blocked"], ctx["exec_workers"])
    ctx["exec_results"] = results
    ctx["exec_workers"] = workers
    ctx["exec_landed"] = [r for r in results if r.get("outcome") == "landed"]
    return {"enabled": True, "started": len(results)}


def _pass_reap(ctx: dict) -> dict:
    """空间自救：清孤儿后端 + 零损失 worktree + 需要时 git gc。

    放在派活之后是硬要求：这一步要扫几百个现场、每个还跑几次 git，跑在派活前面
    时会挤掉一整轮派发。全部 fail-open，可一键关。
    """
    free_before = _disk_free_gb()
    # 签名副本回收与其他回收相互独立：即使它自己的状态读写异常，也不能挡住
    # 后面的孤儿后端 / 死 worktree / git gc 清理。
    low_disk_signature = {"called": False, "reason": "not_checked"}
    try:
        low_disk_signature = _reap_low_disk_signature_clones(
            free_before, dry=bool(ctx.get("dry")))
    except Exception as exc:
        low_disk_signature = {"called": False, "error": repr(exc)}
        log(f"[safety] 低盘签名副本联动入口异常（忽略）：{exc!r}")
    ctx["low_disk_signature_reap"] = low_disk_signature
    try:
        _reap_backend_orphans()
        _reap_dead_worktrees()
        # 紧跟一条：回收失败的现场会变成「不在册的孤儿目录」，上面那条永远看不到它。
        _reap_orphan_residue()
        if free_before is None or free_before < REAP_PRESSURE_FREE_GB:
            _git_gc_maintenance()
    except Exception as exc:
        log(f"[safety] 回收阶段异常（忽略，继续本轮）：{exc}")
        ctx["reaped"] = {"error": repr(exc)}
        return {"error": repr(exc)}
    ctx["reaped"] = {"free_gb": _disk_free_gb()}
    return ctx["reaped"]


def _pass_checkpoint(ctx: dict) -> dict:
    """把裁过的 exec_blocked / 工作槽元数据提前落盘。

    The later save only refreshes worker metadata; otherwise a closed item can be
    restored from stale state before tick completes and occupy an exec slot.
    """
    try:
        early = load_state()
        early["exec_blocked"] = ctx["exec_blocked"]
        early["exec_workers"] = {
            "exec_jobs": {
                rid: {k: v for k, v in job.items()
                      if k not in ("proc", "fh", "item", "cfg", "codex")}
                for rid, job in (ctx["exec_workers"].get("exec_jobs") or {}).items()
                if not job.get("partial")
            }
        }
        save_state(early)
    except Exception as exc:
        log(f"[exec] 工作槽状态提前落盘失败（继续）：{exc!r}")
        return {"error": repr(exc)}
    return {"ok": True}


def _route_health_exec_payloads(ctx: dict) -> list[dict]:
    """把本拍仍在跑的实现槽位投影成巡检判据；不探测、不重派、不改 worker。"""
    payloads = []
    for rid, job in ((ctx.get("exec_workers") or {}).get("exec_jobs") or {}).items():
        if not isinstance(job, dict) or job.get("partial") or job.get("recover"):
            continue
        if not _worker_alive(job.get("pid")):
            continue
        worktree = str(job.get("worktree") or "")
        if not worktree or not Path(worktree).is_dir():
            continue
        payloads.append({"exec_now": {"id": rid, "worktree": worktree}})
    return payloads


def _pass_route_health(ctx: dict) -> dict:
    """每拍只读检查路线与效用比：状态签名变化才留账/提示，不自动纠偏。"""
    prior = route_health_runtime.last_summary(RUNTIME)
    payloads = _route_health_exec_payloads(ctx)
    route_state = {
        "exec_workers": ctx.get("exec_workers") or {},
        # 面板投影会丢掉 exec_blocked.ts；巡检必须读 daemon 原始记录，
        # 否则「已经卡了多久」永远取不到，只能诚实报 unknown。
        "exec_blocked": ctx.get("exec_blocked") or {},
    }
    summary = route_health_runtime.summarize_many(
        payloads, state=route_state, runtime=RUNTIME)
    exec_ids = sorted(
        str(p.get("exec_now", {}).get("id") or "") for p in payloads)
    written = route_health_runtime.append_if_changed(
        RUNTIME, summary, prior=prior, exec_id=",".join(exec_ids))
    record = dict(summary)
    record["signature"] = written.get("signature")
    # 复核状态机只追加「发现异常 → 复测仍异常/恢复」；它不改 worker、路线或配置。
    # 状态签名变化才通知用户，问题键用来合并同一问题的分钟数增长。
    level = str(summary.get("level") or "unknown")
    owner = str(summary.get("issue_owner") or ",".join(exec_ids))
    issue_keys = [str(x) for x in (summary.get("issue_keys") or []) if str(x).strip()]
    issue_key = ""
    if level == "attention":
        if not issue_keys:
            issue_key = route_health_runtime.issue_signature(summary, owner)
    review = route_review.sync(
        summary, written.get("signature"), issue_keys=issue_keys,
        issue_key=issue_key,
        observed_owners=summary.get("observed_owners"),
        owner_levels=summary.get("owner_levels"),
        root=RUNTIME)
    record["review"] = review
    ctx["route_health"] = record
    if written.get("written") and level == "attention":
        notify("自动挡：路线与效能需复核",
               f"{summary.get('headline') or '发现路线偏离或低效空转'}"
               "（只提复核；不会自动停 worker、改路线或改配置）")
    elif written.get("written") and prior.get("level") == "attention":
        notify("自动挡：路线与效能已恢复",
               "上一轮的路线/效能复核信号已消失；判据与留账见 route_health.jsonl")
    log(f"[route-health] level={level} action={summary.get('action')} "
        f"headline={summary.get('headline')} written={written.get('written')}")
    return record


def _pass_tick(ctx: dict) -> dict:
    """刷新真相层。

    Refresh truth after local work has already started. A slow/unreachable
    remote must not hold worker dispatch behind the network timeout.
    """
    rc, out = run_kgctl(["tick", "--no-converge"], env_extra={"KG_TICK_LIGHT": "1"})
    log_block("tick", rc, out)
    ctx["tick_rc"], ctx["tick_out"] = rc, out
    ctx["convergence"] = parse_convergence(out)
    log(f"[converge] 可收拢族 {ctx['convergence']['families']}，"
        f"本轮新建 {ctx['convergence']['made']}")
    if rc == 124:
        # 超时必须算失败：旧实现里 tick 超时的 out 是一条说明文案（非空），于是既不进
        # failures 也不报警——30 分钟的黑洞在面板上显示成 last_failures=0。
        ctx["failures"].append(("(tick)", "tick_timeout"))
    elif rc != 0 and not out.strip():
        ctx["failures"].append(("(tick)", "tick_error"))
    return {"rc": rc, "families": ctx["convergence"]["families"]}


def _pass_supersede(ctx: dict) -> dict:
    """归档「内容已全部在 main」的重复分支。

    这一步只写台账（加法），不动任何代码，也不动任何源分支，所以放进守护的
    安全子集。用 --fast（patch-id）保证秒级返回。
    """
    src, sout = run_kgctl(["supersede", "--go", "--fast"], timeout=SUPERSEDE_TIMEOUT,
                          env_extra={"KG_SUPERSEDE_LIGHT": "1"})
    log_block("supersede", src, sout)
    made = SUPERSEDE_DONE_RE.search(sout)
    if made:
        ctx["superseded"] = int(made.group(1))
    return {"superseded": ctx["superseded"]}


def _pass_land(ctx: dict) -> dict:
    """串行落盘安全子集：一次只 land 一个，落一个重算一次队列。"""
    auto_land = control_state.load().get("auto_land", True)
    ctx["land_blocked"] = dict(load_state().get("land_blocked") or {})
    attempts = 0
    while auto_land and attempts < ctx["max_land"]:
        if _over_budget(ctx["deadline"], "下一轮 land"):
            break
        rc, qout = run_kgctl(["queue", "--light"])
        clean, summary, files_by_branch = parse_queue(qout)
        ctx["summary"] = summary
        if rc != 0:
            log_block("queue", rc, qout)
            ctx["failures"].append(("(queue)", "queue_error"))
            break
        clean = [b for b in clean
                 if b not in ctx["land_blocked"] and files_by_branch.get(b, 0) > 0]
        if not clean:
            log(f"[queue] 可落盘 0 个（merged={summary['merged']} "
                f"conflict={summary['conflict']}）")
            break
        target = clean[0]
        attempts += 1
        if ctx["dry"]:
            log(f"[dry] 本轮会 land: {target}（队列 {len(clean)} 个）")
            break
        lrc, lout = run_kgctl(["land", target], timeout=LAND_TIMEOUT)
        kind = classify_land(lout, lrc)
        log_block(f"land {target} -> {kind}", lrc, lout)
        if kind == "landed":
            ctx["landed"].append(target)
            ctx["land_blocked"].pop(target, None)
            continue
        if kind == "already":
            ctx["land_blocked"].pop(target, None)
            continue
        if kind in ("locked", "noop"):
            break
        ctx["failures"].append((target, kind))
        if kind in ("merge_fail", "gate_fail", "conflict", "unresolved_markers"):
            ctx["land_blocked"][target] = {"reason": kind, "ts": _now()}
            log(f"[land] {target} 记进 land_blocked（{kind}），后续周期跳过，"
                f"避免反复占用自动落盘")
        break
    return {"landed": list(ctx["landed"]), "attempts": attempts}


def _tick_unhealthy(ctx: dict) -> bool:
    """tick 明确失败时，后续依赖真相层的 pass 不该继续猜。"""
    return ctx["tick_rc"] != 0 and not ctx["tick_out"].strip()


def _pass_port(ctx: dict) -> dict:
    """自动移植「只差几个提交」的冲突分支。

    cherry-pick 到当前 main，过门禁才落盘，冲突即整体放弃。默认关闭，由状态根
    ops/central.config.json 的 auto_port 打开。一周期内把所有候选试一遍：成功的
    落盘并继续，冲突的进 port_blocked 后跳过，于是循环不断收窄，直到没有候选或
    达到上限。试过且不行的分支后续周期不再重试。
    """
    cfg = auto_port_config()
    if ctx["dry"]:
        return {"dry": True}
    if not cfg["enabled"]:
        log("[port] auto_port 未开启（ops/central.config.json），跳过自动移植")
        return {"enabled": False}
    if _tick_unhealthy(ctx):
        log("[port] 上一拍 tick 失败，跳过自动移植（避免基于旧真相挑分支）")
        return {"tick_unhealthy": True}
    ctx["port_blocked"] = dict(load_state().get("port_blocked") or {})
    port_state = load_state()
    port_scan_ts = float(port_state.get("last_port_scan_ts") or 0)
    port_scan_hit = bool(port_state.get("last_port_scan_hit"))
    if not port_scan_hit and time.time() - port_scan_ts < PORT_SCAN_COOLDOWN:
        log(f"[port] 上一轮无候选扫描在 {PORT_SCAN_COOLDOWN}s 冷却期内，跳过本轮全量扫描")
        return {"cooldown": True}
    for _ in range(PORT_MAX_ATTEMPTS):
        prc, pout = run_kgctl(["port", "--auto", "--go",
                               "--max-unlanded", str(cfg["max_unlanded"])],
                              timeout=PORT_TIMEOUT,
                              env_extra={"KG_PORT_SKIP": ":".join(ctx["port_blocked"])})
        log_block("port(auto)", prc, pout)
        pm = PORT_RESULT_RE.search(pout)
        if not pm:
            # 没有候选 / 扫描超时：把扫描时间记回 state，下一轮不重扫同一批
            # 无候选分支，也不让超时后的下一次循环再白等几分钟。
            port_state = load_state()
            port_state["last_port_scan_ts"] = str(int(time.time()))
            port_state["last_port_scan_hit"] = False
            save_state(port_state)
            if prc == 124:
                log(f"[port] 扫描超时后进入 {PORT_SCAN_COOLDOWN}s 冷却，避免下一轮重复全量扫描")
            break
        port_state["last_port_scan_hit"] = True
        save_state(port_state)
        pb, po = pm.group(1), pm.group(2)
        if po == "landed":
            ctx["ported"].append(pb)
            ctx["port_blocked"].pop(pb, None)
            continue  # main 已前进，下一轮重新挑
        ctx["port_blocked"][pb] = {"reason": po, "ts": _now()}
    # 移植推进了 main，可能让别的分支的改动「现在全部在 main 了」——再扫一次归档。
    if ctx["ported"]:
        src2, sout2 = run_kgctl(["supersede", "--go", "--fast"],
                                timeout=SUPERSEDE_TIMEOUT,
                                env_extra={"KG_SUPERSEDE_LIGHT": "1"})
        log_block("supersede(post-port)", src2, sout2)
        made2 = SUPERSEDE_DONE_RE.search(sout2)
        if made2:
            ctx["superseded"] += int(made2.group(1))
    return {"ported": list(ctx["ported"]), "superseded": ctx["superseded"]}


def _pass_resolve(ctx: dict) -> dict:
    """把冲突分支拆成独立可执行单元，不推给用户逐条裁决。

    每周期把一条「文件少、未落改动小」的冲突拆成独立单元。能被确定性解掉的
    （append-only jsonl 行级并集）直接走门禁落盘；其余保留 marker，写出一份
    任务书 + 独立 worktree，交给 agent 按 slug 收口。拆不动 / 门禁没过的分支记进
    resolve_blocked，后续周期跳过，不反复拆同一条。
    """
    cfg = auto_resolve_config()
    ctx["resolve_blocked"] = dict(load_state().get("resolve_blocked") or {})
    if ctx["dry"]:
        return {"dry": True}
    if not cfg["enabled"]:
        log("[resolve] auto_resolve 未开启（ops/central.config.json），跳过冲突拆分")
        return {"enabled": False}
    if _tick_unhealthy(ctx):
        log("[resolve] 上一拍 tick 失败，跳过冲突拆分（避免基于旧真相挑分支）")
        return {"tick_unhealthy": True}
    for _ in range(RESOLVE_MAX_ATTEMPTS):
        skip = ":".join(b for b in ctx["resolve_blocked"] if b)
        rrc, rout = run_kgctl(["resolve", "--auto", "--go",
                               "--max-files", str(cfg["max_files"]),
                               "--max-lines", str(cfg["max_lines"])],
                              timeout=RESOLVE_TIMEOUT,
                              env_extra={"KG_RESOLVE_SKIP": skip,
                                         "KG_RESOLVE_LIGHT": "1"})
        log_block("resolve(auto)", rrc, rout)
        rm = RESOLVE_RESULT_RE.search(rout)
        if not rm:
            break  # 没有候选了
        rb, ro = rm.group(1), rm.group(2)
        if ro == "landed":
            ctx["resolve_landed_any"] = True
        elif ro == "needs_agent":
            ctx["resolved_tasks"].append(rb)
        elif ro in ("too_big", "blocked", "clean"):
            ctx["resolve_blocked"][rb] = {"reason": ro, "ts": _now()}
        elif ro == "gate_fail":
            ctx["resolve_gate_fail"].append(rb)
            ctx["resolve_blocked"][rb] = {"reason": ro, "ts": _now()}
        # 每条结果都让候选集变小（落盘 / 占用 / 跳过），继续拆下一条。
        if ctx["resolve_landed_any"]:
            break  # 落盘推进了 main，下一周期基于新 main 重挑
    return {"landed": ctx["resolve_landed_any"],
            "tasks": list(ctx["resolved_tasks"]),
            "gate_fail": list(ctx["resolve_gate_fail"])}


def _pass_tick_post(ctx: dict) -> dict:
    """落过盘就再刷一次控制面，让看板/快照反映新 main。"""
    if ctx["dry"]:
        return {"dry": True}
    moved = (ctx["landed"] or ctx["ported"] or ctx["resolve_landed_any"]
             or ctx["exec_landed"])
    if not moved:
        return {"skipped": True}
    rc2, out2 = run_kgctl(["tick", "--no-converge"], env_extra={"KG_TICK_LIGHT": "1"})
    log_block("tick(post-land)", rc2, out2)
    return {"rc": rc2}


def _build_cycle_registry(ctx: dict):
    """按语义顺序注册这一拍要跑的所有 pass。

    注册顺序 = 执行顺序（见文件头注释）。

    pass_registry 现在默认 `observe`：**没写 level 的 pass 只会观察，不执行副作用**。
    下面这十三条是既有自动挡工序，逐条显式转正 —— 每条都声明 `level=auto` 加
    `authorization=explicit`，表示「人已经授权这条工序自动跑」，不是系统自行升权。
    这样新加的 pass 不会因为忘记声明就悄悄执行（fail-closed），而既有行为保持原样。
    `effect` 区分可逆与破坏性：`disk-admission/route/checkpoint/tick/tick-post` 只改控制面与账本
    （可逆），其余会动分支/工作区/磁盘（破坏性）。破坏性动作在授权来源变成 inferred
    时会被注册表拦成提案，所以这里显式标注 `explicit`。
    要观察某一步，用 `--only` + `--mode` 临时降权，不改默认值。
    """
    reg = Registry(log=log,
                   over_budget=lambda step: _over_budget(ctx["deadline"], step))
    reg.register(Pass("disk-admission", lambda: _pass_disk_admission(ctx),
                      title="每拍刷新磁盘准入状态",
                      level=MODE_AUTO, authorization=AUTH_EXPLICIT,
                      effect=EFFECT_REVERSIBLE))
    reg.register(Pass("wake", lambda: _pass_wake(ctx), title="到期唤醒写回唯一入口",
                      level=MODE_AUTO, authorization=AUTH_EXPLICIT,
                      effect=EFFECT_REVERSIBLE))
    reg.register(Pass("followup", lambda: _pass_followup(ctx),
                      title="投递已逐项授权的进度追问",
                      level=MODE_AUTO, authorization=AUTH_EXPLICIT,
                      effect=EFFECT_REVERSIBLE))
    reg.register(Pass("route", lambda: _pass_route(ctx), title="路由新收需求",
                      level=MODE_AUTO, authorization=AUTH_EXPLICIT,
                      effect=EFFECT_REVERSIBLE))
    reg.register(Pass("exec", lambda: _pass_exec(ctx), title="派 worker 实现",
                      level=MODE_AUTO, authorization=AUTH_EXPLICIT,
                      effect=EFFECT_DESTRUCTIVE))
    reg.register(Pass("reap", lambda: _pass_reap(ctx), title="回收磁盘与死 worktree",
                      level=MODE_AUTO, authorization=AUTH_EXPLICIT,
                      effect=EFFECT_DESTRUCTIVE))
    reg.register(Pass("checkpoint", lambda: _pass_checkpoint(ctx),
                      title="工作槽状态提前落盘",
                      level=MODE_AUTO, authorization=AUTH_EXPLICIT,
                      effect=EFFECT_REVERSIBLE))
    reg.register(Pass("route-health", lambda: _pass_route_health(ctx),
                      title="每拍只读巡检路线与效用比",
                      level=MODE_AUTO, authorization=AUTH_EXPLICIT,
                      effect=EFFECT_REVERSIBLE))
    reg.register(Pass("tick", lambda: _pass_tick(ctx), title="刷新真相层",
                      level=MODE_AUTO, authorization=AUTH_EXPLICIT,
                      effect=EFFECT_REVERSIBLE))
    reg.register(Pass("supersede", lambda: _pass_supersede(ctx), title="归档重复分支",
                      level=MODE_AUTO, authorization=AUTH_EXPLICIT,
                      effect=EFFECT_DESTRUCTIVE))
    reg.register(Pass("land", lambda: _pass_land(ctx), title="串行落盘",
                      level=MODE_AUTO, authorization=AUTH_EXPLICIT,
                      effect=EFFECT_DESTRUCTIVE))
    reg.register(Pass("port", lambda: _pass_port(ctx), title="自动移植小差异分支",
                      level=MODE_AUTO, authorization=AUTH_EXPLICIT,
                      effect=EFFECT_DESTRUCTIVE))
    reg.register(Pass("resolve", lambda: _pass_resolve(ctx), title="冲突拆成任务",
                      level=MODE_AUTO, authorization=AUTH_EXPLICIT,
                      effect=EFFECT_DESTRUCTIVE))
    reg.register(Pass("tick-post", lambda: _pass_tick_post(ctx), title="落盘后刷新看板",
                      level=MODE_AUTO, authorization=AUTH_EXPLICIT,
                      effect=EFFECT_REVERSIBLE))
    return reg


def _run_cycle(dry: bool, max_land: int, deadline: float = None,
               only=None, mode=None) -> dict:
    """一个周期：注册表按序跑各 pass -> 落盘结果 -> 按需通知。返回本轮结果。

    deadline 是这一整拍的硬预算（CYCLE_BUDGET）。超预算由注册表在**每个 pass 调用前**
    统一检查，掐在哪一步会写进日志和 `passes[].status=over_budget`。
    单步各有时限不等于整拍有时限——历史上就是多步叠加吃掉半小时而日志一片空白。

    `only` / `mode` 是给运维用的临时口径（`--once --only land --mode observe`）：
      * `only`：只跑指定名字的 pass，顺序仍按注册顺序；
      * `mode`：全局覆盖自治等级。`propose` / `observe` 下注册表**不会调用任何
        副作用函数**，所以这是一条真正的只读预演路径，比 `--dry-run` 覆盖面更广。
    两者都只影响这一轮，不改任何默认值。
    """
    if dry:
        # 真预演：只问队列，不 tick（tick 会提交并推送真相层）、不 land、不通知。
        log("--- dry-run: 只预测本轮会 land 哪些分支 ---")
        rc, qout = run_kgctl(["queue", "--light"])
        clean, summary, files_by_branch = parse_queue(qout)
        log_block("queue(dry)", rc, qout)
        log(f"[dry] 本轮会 land {min(len(clean), max_land)} / {len(clean)} 个: "
            f"{clean[:max_land]}")
        return {"ts": time.time(), "iso": _now(), "dry": True,
                "summary": summary, "landed": [], "failures": [], "passes": []}

    log("--- cycle start (live) ---")
    if not control_state.is_enabled():
        log("[disabled] 周期开始前自动挡已关闭：不做路由/落盘")
        return {"ts": time.time(), "iso": _now(), "dry": dry,
                "disabled": True, "summary": {}, "landed": [], "failures": [],
                "passes": []}
    if control_state.is_paused():
        log("[pause] 周期开始前被暂停：只刷新状态，不做路由/落盘")
        return {"ts": time.time(), "iso": _now(), "dry": dry,
                "paused": True, "summary": {}, "landed": [], "failures": [],
                "passes": []}

    ctx = _new_cycle_ctx(dry, max_land, deadline)
    registry = _build_cycle_registry(ctx)
    known = set(registry.names())
    unknown = [n for n in (only or []) if n not in known]
    if unknown:
        # 名字写错时不能假装「只跑了这几个」——静默少跑一步是最难发现的失败方式。
        log(f"[pass] --only 里有不认识的 pass：{', '.join(unknown)}；"
            f"可用：{', '.join(registry.names())}")
    results = registry.run(override=mode, only=only)
    ctx["passes"] = [r.as_dict() for r in results]
    counts = Registry.summarize(results)["counts"]
    log(f"[pass] 本轮 {len(results)} 个 pass："
        + " ".join(f"{k}={v}" for k, v in sorted(counts.items())))

    landed = ctx["landed"]
    failures = ctx["failures"]
    summary = ctx["summary"]
    superseded = ctx["superseded"]
    ported = ctx["ported"]
    port_blocked = ctx["port_blocked"]
    resolved_tasks = ctx["resolved_tasks"]
    resolve_gate_fail = ctx["resolve_gate_fail"]
    resolve_landed_any = ctx["resolve_landed_any"]
    resolve_blocked = ctx["resolve_blocked"]
    land_blocked = ctx["land_blocked"]
    exec_results = ctx["exec_results"]
    exec_landed = ctx["exec_landed"]
    exec_workers = ctx["exec_workers"]
    exec_blocked = ctx["exec_blocked"]
    convergence = ctx["convergence"]

    result = {"ts": time.time(), "iso": _now(), "dry": dry,
              "summary": summary, "landed": landed, "failures": failures,
              "superseded": superseded,
              "ported": ported,
              "resolved_tasks": resolved_tasks,
              "resolve_gate_fail": resolve_gate_fail,
              "exec_results": exec_results,
              "convergence": convergence,
              "passes": ctx["passes"],
              "pass_counts": counts,
              "mode": mode,
              "only": sorted(only) if only else None}

    # ---- 通知：只在「完成 / 失败 / 新收拢出族」时出声，且去重 ----
    state = load_state()
    prev_families = int(state.get("convergence_families", 0))

    if landed:
        notify("自动挡：已自动落盘",
               f"自动合入 {len(landed)} 个分支：{', '.join(landed[:3])}"
               + (" 等" if len(landed) > 3 else ""))
    if superseded:
        notify("自动挡：已归档重复分支",
               f"{superseded} 个分支的改动已全部在 main，已归档，不再占用冲突队列")
    if ported:
        notify("自动挡：已自动移植落盘",
               f"{len(ported)} 个「只差几个提交」的冲突分支已移植并落盘："
               f"{', '.join(ported[:3])}")
    if resolve_landed_any:
        notify("自动挡：冲突已自动解掉并落盘",
               "一条冲突分支的确定性部分已并集、过了门禁并合进 main")
    if resolved_tasks:
        notify("自动挡：冲突已拆成可执行任务",
               f"{len(resolved_tasks)} 条冲突分支已拆成独立任务书（保留冲突文件），"
               "agent 按任务书解开后走同一道门禁落盘，不用你逐条裁决")
    if resolve_gate_fail:
        notify("自动挡：冲突任务门禁没过",
               f"{', '.join(resolve_gate_fail[:3])} 留在独立 worktree 里，"
               "已登记 gate_fail，修到过门禁再收口")
    if exec_landed:
        notify("自动挡：已自己做完并落盘",
               f"{len(exec_landed)} 条需求由独立会话实现、过门禁并合进 main："
               f"{', '.join(str(r.get('id', '')) for r in exec_landed[:3])}")
    exec_failed = [r for r in exec_results
                   if r.get("outcome") not in ("landed", "channel_unavailable")]
    if exec_failed:
        r0 = exec_failed[0]
        notify("自动挡：自动实现没走完",
               f"{r0.get('id')} 卡在 {r0.get('outcome')}，已记进 exec_blocked，不再重复派"
               "（修好对应条件后可重开该条目）")
    fail_sig = _sig(failures) if failures else None
    if failures and fail_sig != state.get("last_failure_sig"):
        target, kind = failures[0]
        notify("自动挡：有分支没落成",
               f"{target} 卡在 {kind}，需要裁决或改门禁（其余 "
               f"{max(len(failures) - 1, 0)} 项见 daemon.log）")
    # 冲突不再推给用户逐条裁决：自动收拢成族，只在「新收拢出族」时告知一次。
    if convergence["made"] > 0 and convergence["families"] != prev_families:
        notify("自动挡：冲突已收拢成族",
               f"冲突分支已收成 {convergence['families']} 个 convergence 任务"
               f"（本轮新建 {convergence['made']} 个），agent 逐族解，不用你逐条裁决")

    state["last_summary"] = summary
    state["last_cycle_ts"] = result["ts"]
    state["last_cycle_iso"] = result["iso"]
    state["last_landed"] = landed or state.get("last_landed", [])
    state["last_failures"] = failures
    state["last_failure_sig"] = fail_sig
    state["convergence_families"] = convergence["families"]
    state["total_landed"] = int(state.get("total_landed", 0)) + len(landed)
    state["total_superseded"] = int(state.get("total_superseded", 0)) + superseded
    state["total_ported"] = int(state.get("total_ported", 0)) + len(ported)
    state["total_resolved"] = int(state.get("total_resolved", 0)) + (
        1 if resolve_landed_any else 0) + len(resolved_tasks)
    state["last_resolved_tasks"] = resolved_tasks or state.get("last_resolved_tasks", [])
    state["land_blocked"] = land_blocked
    state["resolve_blocked"] = resolve_blocked
    state["port_blocked"] = port_blocked
    state["exec_blocked"] = exec_blocked
    # Persist only JSON-safe worker metadata. Popen handles and file handles
    # are process-local and must never leak into state.json.
    state["exec_workers"] = {
        "exec_jobs": {
            rid: {k: v for k, v in job.items()
                  if k not in ("proc", "fh", "item", "cfg", "codex")}
            for rid, job in (exec_workers.get("exec_jobs") or {}).items()
            if not job.get("partial")
        }
    }
    state["last_exec"] = ([{"id": r.get("id"), "outcome": r.get("outcome")}
                           for r in exec_results] or state.get("last_exec", []))
    state["total_exec"] = int(state.get("total_exec", 0)) + len(exec_landed)
    # 这一拍跑了哪些 pass、各自什么状态、花了多久：出问题时第一眼要看的东西。
    state["last_passes"] = ctx["passes"]
    state["last_pass_counts"] = counts
    # pass 被关闭 / observe / 超预算时这一拍没有新摘要，不能把上一拍的巡检结论抹成 None。
    if ctx.get("route_health") is not None:
        state["route_health"] = ctx["route_health"]
    save_state(state)

    log(f"--- cycle done: landed={len(landed)} failures={len(failures)} "
        f"conflict={summary['conflict']} converge_families={convergence['families']} ---")
    control_state.append_event(
        "cycle_done",
        landed=list(landed),
        ported=list(ported),
        superseded=superseded,
        resolved_tasks=list(resolved_tasks),
        resolve_gate_fail=list(resolve_gate_fail),
        exec=[{"id": r.get("id"), "outcome": r.get("outcome")} for r in exec_results],
        failures=[{"target": t, "kind": k} for t, k in failures],
        conflict=summary.get("conflict"),
        merged=summary.get("merged"),
        passes=counts,
    )
    return result


# ------------------------------------------------------------------ 单实例

def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def _pid_is_daemon(pid: int) -> bool:
    """锁里的 pid 必须是仍在运行的 autopilot 守护自己。

    2026-11-29 真机现场：陈旧锁写着 pid 828，但 828 已被 ToDesk 复用。
    只看 kill(pid, 0) 会把外来进程当成守护实例，launchd 每轮以 exit 1 退出，
    面板/发布评估因此长期显示「守护未运行」。这里按 /proc 或 ps 的命令行
    再核一次身份，读不到时 fail-closed 当陈旧锁处理。
    """
    if not _pid_alive(pid):
        return False
    try:
        if sys.platform.startswith("linux"):
            cmdline = Path("/proc/%d/cmdline" % pid).read_bytes().replace(b"\0", b" ").decode(
                "utf-8", "replace")
        else:
            out = proc_run(["ps", "-p", str(pid), "-o", "command="],
                           capture_output=True, text=True, timeout=5)
            if out.returncode != 0:
                return False
            cmdline = out.stdout
    except (OSError, subprocess.TimeoutExpired):
        return False
    return "central_daemon.py" in cmdline and ("--loop" in cmdline or "--maintenance-only" in cmdline)


def _lock_owner_alive() -> bool:
    """读锁文件，看里面那个 pid 是否还是活着的 autopilot 守护。"""
    try:
        pid = int(DAEMON_LOCK.read_text(encoding="utf-8").split()[0])
    except (OSError, ValueError, IndexError):
        return False
    return pid > 0 and pid != os.getpid() and _pid_is_daemon(pid)


def acquire_lock() -> bool:
    """单实例锁。

    原子性靠 O_CREAT|O_EXCL —— 谁先创建成功谁持锁，杜绝 bootstrap + kickstart
    同时拉起两个进程时的 check-then-act 竞态（旧版 read-then-write 会双开）。
    锁里 pid 已死才清陈旧锁；活锁直接让位。
    """
    RUNTIME.mkdir(parents=True, exist_ok=True)
    payload = f"{os.getpid()} {_now()}\n"
    for _ in range(3):
        try:
            fd = os.open(DAEMON_LOCK, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            if _lock_owner_alive():
                return False
            try:
                DAEMON_LOCK.unlink()  # 陈旧锁：持锁进程已不在
            except OSError:
                return False
            continue
        except OSError:
            return False
        try:
            os.write(fd, payload.encode("utf-8"))
        finally:
            os.close(fd)
        return True
    return False


def heartbeat_lock() -> None:
    """刷新锁文件时间戳，让存活中的守护不会被当成陈旧锁。只在自己持锁时写。"""
    try:
        content = DAEMON_LOCK.read_text(encoding="utf-8")
        if content.split()[0] == str(os.getpid()):
            DAEMON_LOCK.write_text(f"{os.getpid()} {_now()}\n", encoding="utf-8")
    except (OSError, IndexError, ValueError):
        pass


def release_lock() -> None:
    try:
        if DAEMON_LOCK.exists():
            content = DAEMON_LOCK.read_text(encoding="utf-8")
            if content.split()[0] == str(os.getpid()):
                DAEMON_LOCK.unlink()
    except (OSError, IndexError, ValueError):
        pass


# ------------------------------------------------------------------ launchd

def _python_for_plist() -> str:
    return sys.executable or "/usr/bin/python3"


def plist_program_arguments():
    """读已装 launchd plist 的 ProgramArguments；没装/读不了返回 None。"""
    try:
        with PLIST_PATH.open("rb") as fh:
            data = plistlib.load(fh)
    except (OSError, ValueError, plistlib.InvalidFileException):
        return None
    args = data.get("ProgramArguments")
    return [str(arg) for arg in args] if isinstance(args, list) else None


def plist_script_path():
    """读已装 launchd plist 里实际会跑的那个脚本路径；没装/读不了返回 None。"""
    for arg in plist_program_arguments() or []:
        if str(arg).endswith("central_daemon.py"):
            return str(arg)
    return None


def plist_maintenance_only():
    """已装守护是否处于维护模式；没装/读不了返回 None（不冒充已知）。"""
    args = plist_program_arguments()
    if args is None:
        return None
    return "--maintenance-only" in args


def plist_drift():
    """守护跑的到底是不是「当前这一份」代码。

    这是「装完新版本、live 还在跑旧代码」的可见化开关。版本目录是不可变的，
    plist 里写死了某一次安装的绝对路径；只切 marketplace 指针不会改 plist，
    于是升级之后 launchd 仍按旧路径拉起旧脚本，KeepAlive 还会一直把它拉回来。
    历史上正是这个静默漂移让人反复「清一轮」却不知道为什么没好。

    返回 (是否漂移, plist 指向的脚本, 当前脚本)。没装守护时不算漂移。
    """
    running = plist_script_path()
    here = str(HERE / "central_daemon.py")
    if running is None:
        return False, None, here
    try:
        same = Path(running).resolve() == Path(here).resolve()
    except (OSError, ValueError):
        same = running == here
    return (not same), running, here


def _env_flag(name: str):
    """Read a tri-state boolean env knob: None when unset or empty."""
    raw = os.environ.get(name)
    if raw is None or raw == "":
        return None
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _maintenance_only_choice(explicit):
    """Decide the daemon mode without silently changing what is installed.

    Precedence: explicit caller/CLI > environment override > installed plist >
    full autopilot. The installed-plist step matters because preview.80 rewrote
    the launchd job without `--maintenance-only`, so a routine reinstall turned
    the zero-touch daemon back into a route/land daemon. Reading the installed
    job makes the mode sticky; an explicit env value still lets an operator opt
    out on purpose.
    """
    if explicit is not None:
        return bool(explicit)
    env_choice = _env_flag("KG_DAEMON_MAINTENANCE_ONLY")
    if env_choice is not None:
        return env_choice
    installed = plist_maintenance_only()
    if installed is not None:
        return installed
    return False


def build_plist(interval_min: int, maintenance_only=None) -> dict:
    # 守护永远跑插件目录里的这份脚本。KG_TRUNK 是落盘用的主干 worktree，它的 ops/
    # 可能是旧副本；如果 plist 指向 `$KG_TRUNK/ops/central_daemon.py`，插件升级后
    # 守护又会跑旧代码 —— 这正是自包含安装要消掉的问题。KG_TRUNK 只作为运行时旋钮
    # 传给脚本，不用来定位运行时。
    #
    # 关键约束：落盘主干不能等于状态根（KG_REPO）。KG_TRUNK 指到账本目录时，land 的
    # merge/reset 会直接改写 ops/tasks、ops/truth，实测因此丢过路由结果。所以
    # KG_TRUNK 缺省、或恰好等于 KG_REPO，都退回独立的 `<KG_REPO>-trunk`。
    script = HERE / "central_daemon.py"
    env = {
        "KG_DAEMON_HOME": str(RUNTIME),
        "PATH": os.environ.get("PATH", "/usr/bin:/bin:/usr/sbin:/sbin"),
        "LANG": os.environ.get("LANG", "en_US.UTF-8"),
        # launchd 起的进程看不到交互 shell 里的 no_proxy，而 macOS 系统级 HTTP 代理
        # 开着时，codex 的 reqwest 会把打向本地模型网关的请求也送进代理，代理对
        # /v1/responses 回 502 —— 表现为每条 auto_exec 都 codex_exit_1。
        # 2026-10-14 实测：最小环境不加这两个变量 -> 502；加上 -> 正常返回。
        # 本地回环永远不该走代理，所以在这里硬钉住。
        "no_proxy": "127.0.0.1,localhost,::1",
        "NO_PROXY": "127.0.0.1,localhost,::1",
    }
    if os.environ.get("KG_EXEC_FAST_MODEL"):
        env["KG_EXEC_FAST_MODEL"] = os.environ["KG_EXEC_FAST_MODEL"]
    if os.environ.get("KG_EXEC_MODEL"):
        env["KG_EXEC_MODEL"] = os.environ["KG_EXEC_MODEL"]
    # 自包含状态根不是代码主工作树，不能靠默认值找到前端/后端 node_modules。
    # 把共享检出显式带进 launchd，kgctl gate / auto_exec 才能真的跑门禁。
    if os.environ.get("KG_SHARED"):
        env["KG_SHARED"] = str(Path(os.environ["KG_SHARED"]).expanduser())
    # KG_REPO 是账本所在；自包含安装下它和 KG_TRUNK 不一定同一个目录。
    repo_env = os.environ.get("KG_REPO")
    trunk_env = os.environ.get("KG_TRUNK")
    if repo_env:
        repo_path = Path(repo_env).expanduser()
        env["KG_REPO"] = str(repo_path)
        trunk = Path(trunk_env).expanduser() if trunk_env else None
        if trunk is None or trunk.resolve() == repo_path.resolve():
            trunk = repo_path.parent / (repo_path.name + "-trunk")
        env["KG_TRUNK"] = str(trunk)
    elif trunk_env:
        env["KG_TRUNK"] = str(Path(trunk_env).expanduser())
    maintenance_only = _maintenance_only_choice(maintenance_only)
    args = [_python_for_plist(), str(script),
            "--loop", "--interval", str(interval_min),
            "--max-land", str(DEFAULT_MAX_LAND)]
    if maintenance_only:
        args.append("--maintenance-only")
    return {
        "Label": PLIST_LABEL,
        "ProgramArguments": args,
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 60,
        "ProcessType": "Background",
        "Nice": int(os.environ.get("KG_DAEMON_NICE", "10")),
        "StandardOutPath": str(LOG),
        "StandardErrorPath": str(LOG),
        "EnvironmentVariables": env,
    }


def launchctl(*args, capture: bool = False) -> int:
    """跑 launchctl。

    默认不 capture：`bootstrap` / `kickstart` 会拉起一个长期运行的 job，
    若用 capture_output，job 继承的管道写端不关，subprocess.run 会一直挂住
    （实测 --install 卡死）。查询类调用才显式 capture=True。
    """
    std = subprocess.PIPE if capture else subprocess.DEVNULL
    try:
        return proc_run(["launchctl", *args], stdin=subprocess.DEVNULL,
                              stdout=std, stderr=std, text=capture).returncode
    except OSError:
        return 127


def _launchctl_show(uid: int) -> str:
    try:
        p = proc_run(["launchctl", "print", f"gui/{uid}/{PLIST_LABEL}"],
                           stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return p.stdout or ""


def _job_pid(uid: int):
    """查 launchd 里本 job 的 pid；没有就返回 None。"""
    m = re.search(r"pid = (\d+)", _launchctl_show(uid))
    return int(m.group(1)) if m else None


def wait_for_job_gone(uid: int, timeout: float = 30.0) -> bool:
    """bootout 是异步的：等旧实例真正退干净再 bootstrap，否则新实例抢不到锁会退出。

    旧进程收到 SIGTERM 后要跑完当前周期才退；最多等 timeout 秒。
    """
    deadline = time.time() + timeout
    while time.time() < deadline:
        if _job_pid(uid) is None:
            return True
        time.sleep(1.0)
    return _job_pid(uid) is None


def verify_job_running(timeout: float = 20.0) -> tuple[bool, dict]:
    """bootstrap 之后回读 launchd，确认 job 真的拿到了 pid。

    只看 `launchctl bootstrap` 的退出码不够：进程可能在 RunAtLoad 后立刻崩掉，
    控制面板却会把 `daemon_enabled` 写成 true，重新制造「开关绿、进程无」。
    判据复用面板/CLI 共用的 daemon_liveness，不在这里另写一套 launchctl 正则。
    """
    deadline = time.monotonic() + timeout
    last = {"status": "unknown", "pid": None}
    while True:
        last = daemon_liveness.daemon_liveness()
        if last.get("status") == "running" and last.get("pid") is not None:
            return True, last
        if time.monotonic() >= deadline:
            return False, last
        time.sleep(1.0)


def install(interval_min: int, maintenance_only=None) -> int:
    if sys.platform != "darwin":
        log("install 只支持 macOS（launchd）。其它平台请用 `--loop` 自己托管。")
        return 1
    trunk = Path(os.environ.get("KG_TRUNK", str(CODE_ROOT))).expanduser()
    PLIST_PATH.parent.mkdir(parents=True, exist_ok=True)
    before = plist_script_path()
    plist_data = build_plist(interval_min, maintenance_only)
    with PLIST_PATH.open("wb") as fh:
        plistlib.dump(plist_data, fh)
    log(f"已写 {PLIST_PATH}")
    if before and Path(before).resolve() != (HERE / "central_daemon.py").resolve():
        # 不静默：把「从哪一份切到哪一份」写进日志，事后能核对守护到底加载了谁。
        log(f"守护代码已改指：{before} -> {HERE / 'central_daemon.py'}")
    uid = os.getuid()
    launchctl("bootout", f"gui/{uid}/{PLIST_LABEL}")
    if not wait_for_job_gone(uid):
        log("× 旧实例在 30s 内没退干净；稍后重试 --install")
        return 1
    # launchd 会把被面板/系统禁用的 label 直接拒绝在 bootstrap 阶段
    # (实测 2026-11-13：print-disabled 显示 disabled，bootstrap 返回 EIO=5)。
    # enable 必须先于 bootstrap；放在后面会在这一阶段永远走不到。
    launchctl("enable", f"gui/{uid}/{PLIST_LABEL}")
    # bootstrap 带 RunAtLoad，会直接把进程拉起；不要用 kickstart：
    # kickstart -k 要等常驻进程退出才返回，会一直挂住（实测）。
    rc = launchctl("bootstrap", f"gui/{uid}", str(PLIST_PATH))
    if rc != 0:
        time.sleep(2.0)
        rc = launchctl("bootstrap", f"gui/{uid}", str(PLIST_PATH))
    if rc != 0:
        log("× launchctl bootstrap 失败；请检查上面的 plist 和 python 路径")
        return 1
    live, state = verify_job_running()
    if not live:
        log("× launchd 已加载 job，但回读不到运行中的守护进程"
            f"（状态={state.get('status')}）；不把常驻开关写成已开启。"
            f" 日志：{LOG}")
        return 1
    mode = ("维护模式"
            if "--maintenance-only" in (plist_data.get("ProgramArguments") or [])
            else "完整自动挡")
    log(f"已启用 {PLIST_LABEL}（pid={state.get('pid')}，每 {interval_min} 分钟一轮，{mode}，"
        f"nice={os.environ.get('KG_DAEMON_NICE', '10')}）")
    return 0


def uninstall() -> int:
    uid = os.getuid()
    launchctl("bootout", f"gui/{uid}/{PLIST_LABEL}")
    wait_for_job_gone(uid)
    try:
        PLIST_PATH.unlink()
        log(f"已删除 {PLIST_PATH}")
    except OSError:
        pass
    release_lock()
    log(f"已停用 {PLIST_LABEL}")
    return 0


# ------------------------------------------------------------------ 状态

def open_resolve_tasks():
    """从状态根的 ops/tasks/resolve.json 读出**还没落地**的冲突任务。

    以前这里显示的是守护进程上一轮拆过谁（`state.last_resolved_tasks`），它一旦写进去
    就永不清空：一条冲突任务已经 `landed` 了，`--status` 还会一直把它列成「冲突任务」，
    看着像还有活没干完——这正是"状态信号不可信"的来源。改成实时读任务账本，只列
    status 还在进行中的（needs_agent / gate_fail 等），落盘或放弃的不再出现。
    """
    repo = _state_repo()
    if not repo:
        return []
    try:
        data = json.loads((repo / "ops" / "tasks" / "resolve.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    tasks = data.get("tasks") or []
    settled = {t.get("slug") for t in tasks if t.get("status") in ("landed", "abandoned")}
    settled |= {t.get("branch") for t in tasks if t.get("status") in ("landed", "abandoned")}
    return [t for t in tasks
            if t.get("status") in ("needs_agent", "gate_fail")
            and t.get("slug") not in settled and t.get("branch") not in settled]


def show_status() -> int:
    state = load_state()
    workers = _hydrate_exec_jobs(dict(state.get("exec_workers") or {}))
    state["exec_workers"] = workers
    uid = os.getuid()
    loaded = launchctl("print", f"gui/{uid}/{PLIST_LABEL}", capture=True) == 0
    lock = DAEMON_LOCK.read_text().strip() if DAEMON_LOCK.exists() else "(无)"
    print("=== 自动挡常驻（KgCentralDaemon）===")
    print(f"守护状态       {'launchd 已加载' if loaded else '未加载'}"
          f"{'' if loaded else '（用 --install 打开）'}")
    installed_mode = plist_maintenance_only()
    if installed_mode is True:
        print("守护模式       维护模式（只刷新磁盘闸 + 零损失回收；不 route/land/exec）")
    elif installed_mode is False:
        print("守护模式       完整自动挡")
    else:
        print("守护模式       （未安装/读不到 plist）")
    drifted, running_script, this_script = plist_drift()
    if drifted:
        print(f"⚠ 版本不一致   守护跑的是 {running_script}")
        print(f"               当前这份是 {this_script}")
        print("               修法：用当前版本重跑一次 --install，守护会改指这一份")
    print(f"实例锁         {lock}")
    print(f"运行目录       {RUNTIME}")
    print(f"日志           {LOG}")
    print(f"通知流水       {NOTIFICATIONS}")
    if state:
        print(f"上一轮         {state.get('last_cycle_iso', '?')}"
              f"{'（dry-run）' if state.get('dry') else ''}")
        print(f"累计自动落盘   {state.get('total_landed', 0)} 个分支")
        print(f"累计归档重复   {state.get('total_superseded', 0)} 个分支")
        print(f"累计自动移植   {state.get('total_ported', 0)} 个分支")
        print(f"累计冲突拆分   {state.get('total_resolved', 0)} 条（含确定性并集落盘）")
        print(f"累计自动实现   {state.get('total_exec', 0)} 条需求（独立会话实现并落盘）")
        blocked = state.get("port_blocked") or {}
        if blocked:
            print(f"移植暂缓       {len(blocked)} 个分支（冲突/门禁不过，等 converge）")
        rblocked = state.get("resolve_blocked") or {}
        if rblocked:
            print(f"冲突暂缓       {len(rblocked)} 个分支（拆不动/门禁不过，已跳过）")
        eblocked = state.get("exec_blocked") or {}
        if eblocked:
            print(f"实现暂缓       {len(eblocked)} 条（无改动/门禁不过，已跳过，不再重复派）")
        rtasks = open_resolve_tasks()
        if rtasks:
            shown = ", ".join(f"{t.get('slug')} [{t.get('status')}]" for t in rtasks[:5])
            print(f"冲突任务       {shown}")
        last = state.get("last_landed") or []
        if last:
            print(f"最近落盘       {', '.join(last[:5])}")
        fails = state.get("last_failures") or []
        if fails:
            print(f"上轮失败       {fails}")
        s = state.get("last_summary") or {}
        if s:
            print(f"队列           merged={s.get('merged')} "
                  f"clean={s.get('clean')} conflict={s.get('conflict')}")
    else:
        print("上一轮         （还没跑过；用 --once 试跑一次）")
    return 0


# ------------------------------------------------------------------ 主循环

def _sigint(_s, _f):
    global _stop
    _stop = True
    log("收到停止信号，本轮结束后退出")


ACTIVE_BREATH_S = float(os.environ.get("KG_ACTIVE_BREATH_S", "45"))


def _exec_pool_busy() -> bool:
    """这一拍还要不要快点回来？只读判断，任何异常都当作不忙。

    两个来源都算「忙」：
      1) 进程表里真有 codex exec 在跑；
      2) 状态里还挂着 worker 槽位 —— 哪怕进程已经没了，也必须尽快回来
         收口/回收。只看进程表会漏掉这一种：worker 退出后槽位还在，
         但守护以为「没事干」于是睡满 15 分钟，槽位一直占着并发名额，
         整池子看上去满员、实际一个会话都没有（实测空转过一次）。
    """
    try:
        st = load_state()
        jobs = ((st.get("exec_workers") or {}).get("exec_jobs") or {})
        if jobs:
            return True
    except Exception:
        pass
    try:
        out = proc_run(["ps", "-axo", "command="], capture_output=True,
                             text=True, timeout=10).stdout
        for line in out.splitlines():
            if "codex" in line and " exec " in line and "-C" in line:
                return True
    except (OSError, subprocess.TimeoutExpired):
        return False
    return False


def loop(interval_min: int, max_land: int, dry: bool,
         only=None, mode=None) -> int:
    if not acquire_lock():
        log(f"已有实例在跑（{DAEMON_LOCK}），本次退出")
        return 1
    signal.signal(signal.SIGTERM, _sigint)
    signal.signal(signal.SIGINT, _sigint)
    try:
        try:
            os.nice(int(os.environ.get("KG_DAEMON_NICE", "10")))
        except (OSError, ValueError):
            pass
        log(f"常驻启动 pid={os.getpid()} interval={interval_min}min "
            f"max_land/cycle={max_land}")
        while not _stop:
            heartbeat_lock()
            started = time.time()
            try:
                run_cycle(dry, max_land, only=only, mode=mode)
            except Exception as exc:  # 单轮失败不能让守护退出
                log(f"× 本轮异常（已吞掉，下轮继续）：{exc!r}")
            # 预算闸门（fail-open）：测量长驻窗口预算、按需自动换代、按需暂停派活。
            # 放在本轮 land/resolve 之后 —— 既有工作先收尾，闸门不插队。
            # 任何异常都当作「没有这个钩子」，绝不影响自动挡本体。
            try:
                import budget_gate
                budget_gate.daemon_hook(dry=dry, log_fn=log)
            except Exception as exc:
                log(f"[budget] 闸门跳过（fail-open）：{exc!r}")
            # 状态管家（fail-open）：按体检结论出「harness 调整卡」。这一钩子**只写
            # 提案、从不改 config** —— 真正应用必须由人显式点头（见 harness_tune.py）。
            # 与预算闸门同族：只读判定、动作显式、一键关、异常一律吞掉。
            try:
                import harness_tune
                harness_tune.daemon_hook(dry=dry, log_fn=log)
            except Exception as exc:
                log(f"[tune] 出卡跳过（fail-open）：{exc!r}")
            # 上下文管家（fail-open）：扫已路由的入口原话，命中规范性措辞就出「约束候选卡」。
            # 与状态管家同族：**只提名、从不写生效约束** —— 真正升成约束必须由人显式点头
            # （见 constraint_candidates.py）。候选不参与落盘门禁，异常一律吞掉。
            try:
                import constraint_candidates
                constraint_candidates.daemon_hook(dry=dry, log_fn=log)
            except Exception as exc:
                log(f"[constraint] 提名跳过（fail-open）：{exc!r}")
            # 上下文管家自学习（fail-open）：跨会话找反复出现的共性诉求，只出候选。
            # 不自动追问、不写生效约束；人确认后才进现有 constraint 候选闸。
            try:
                import context_learning
                context_learning.daemon_hook(dry=dry, log_fn=log)
            except Exception as exc:
                log(f"[context-learning] 学习跳过（fail-open）：{exc!r}")
            # 验收管家（fail-open）：把已路由的「怎么算完成」原话提名成验收标准候选。
            # 这里只提名、绝不登记验收项：promote 必须人显式确认，且不得伪造证据。
            # 顺序放在上下文候选之后，两个候选来源彼此独立；异常一律吞掉。
            try:
                import acceptance_criteria
                acceptance_criteria.daemon_hook(dry=dry, log_fn=log)
            except Exception as exc:
                log(f"[acceptance] 提名跳过（fail-open）：{exc!r}")
            # 空转记分（fail-open）：给每一拍分类，连续空转就点名并把记分写进下一拍的 prompt。
            # 与预算闸门同族：只读判定、动作显式、一键关、异常一律吞掉。
            try:
                import beat_audit
                beat_audit.daemon_hook(dry=dry, log_fn=log)
            except Exception as exc:
                log(f"[beat] 记分跳过（fail-open）：{exc!r}")
            if _stop:
                break
            was_paused = control_state.is_paused()
            # 自适应心跳：worker 一跑完就必须尽快收口，等满 15 分钟等于把
            # 一个已完成的结果压在槽位里发呆。有 vivo worker 或刚派过新活时
            # 用短呼吸，只有真正空闲时才退回完整周期。
            busy = _exec_pool_busy()
            sleep_for = max(5, interval_min * 60 - (time.time() - started))
            if busy and not was_paused:
                sleep_for = min(sleep_for, ACTIVE_BREATH_S)
                log(f"[beat] 有 worker 在跑，{sleep_for:.0f}s 后回来收口")
            log(f"下一轮 {sleep_for/60:.1f} 分钟后"
                f"{'（当前暂停中）' if was_paused else ''}")
            slept = 0.0
            while slept < sleep_for and not _stop:
                time.sleep(min(5.0, sleep_for - slept))
                slept += 5.0
                # 面板里恢复运行后，最多 5 秒就重新进入下一轮，不必等满整个周期。
                if was_paused and not control_state.is_paused():
                    log("[pause] 已恢复运行，提前进入下一轮")
                    break
    finally:
        release_lock()
        log("常驻退出")
    return 0


def maintenance_loop(interval_min: int) -> int:
    """Run the host-maintenance lane as a launchd-managed daemon."""
    if not acquire_lock():
        log(f"已有实例在跑（{DAEMON_LOCK}），本次退出")
        return 1
    signal.signal(signal.SIGTERM, _sigint)
    signal.signal(signal.SIGINT, _sigint)
    try:
        try:
            os.nice(int(os.environ.get("KG_DAEMON_NICE", "10")))
        except (OSError, ValueError):
            pass
        log(f"维护守护启动 pid={os.getpid()} interval={interval_min}min；"
            "不 route/land/port/resolve/exec")
        while not _stop:
            heartbeat_lock()
            try:
                run_maintenance_cycle()
            except Exception as exc:
                log(f"× 维护周期异常（守护继续运行）：{exc!r}")
            sleep_for = max(5, interval_min * 60)
            log(f"维护下一轮 {sleep_for/60:.1f} 分钟后")
            slept = 0.0
            while slept < sleep_for and not _stop:
                time.sleep(min(5.0, sleep_for - slept))
                slept += 5.0
    finally:
        release_lock()
        log("维护守护退出")
    return 0


def run_maintenance_cycle() -> dict:
    """Refresh the admission state and run zero-loss cleanup only.

    Maintenance mode never routes intake or touches project branches. It
    keeps the host healthy while broad auto-landing behavior stays disabled,
    and still respects the global control gates.
    """
    if not control_state.is_enabled():
        log("[maintenance] 自动挡已关闭：本轮不启动安全维护")
        return {"ts": time.time(), "iso": _now(), "maintenance_only": True,
                "disabled": True, "landed": [], "failures": []}
    if control_state.is_paused():
        log("[maintenance] 自动挡已暂停：本轮不启动安全维护")
        return {"ts": time.time(), "iso": _now(), "maintenance_only": True,
                "paused": True, "landed": [], "failures": []}

    _disk_pressure()
    maybe_reap()
    failures = []
    free_before = _disk_free_gb()
    # 与完整周期走同一个零损失回收器；异常计入维护观察，但不阻断后续回收。
    try:
        low_disk_signature = _reap_low_disk_signature_clones(free_before)
    except Exception as exc:
        low_disk_signature = {"called": False, "error": repr(exc)}
        failures.append(("(low-disk-signature)", repr(exc)))
        log(f"[maintenance] 低盘签名副本联动异常（已隔离）：{exc!r}")
    try:
        _reap_backend_orphans()
        _reap_dead_worktrees()
        _reap_orphan_residue()
        if free_before is None or free_before < REAP_PRESSURE_FREE_GB:
            _git_gc_maintenance()
    except Exception as exc:
        failures.append(("(maintenance)", repr(exc)))
        log(f"[maintenance] 安全回收异常（已隔离，不触碰项目工作）：{exc!r}")

    result = {"ts": time.time(), "iso": _now(), "maintenance_only": True,
              "summary": {}, "landed": [], "failures": failures,
              "low_disk_signature_reap": low_disk_signature}
    state = load_state()
    state["last_run"] = result
    try:
        save_state(state)
    except OSError as exc:
        log(f"[maintenance] 本轮结果暂不能持久化：{exc}")
    return result


def main() -> int:
    ap = argparse.ArgumentParser(
        description="自动挡常驻执行器（安全子集：合无冲突分支 + 移植小改动 + 拆冲突为任务）")
    ap.add_argument("--once", action="store_true", help="跑一个周期就退出")
    ap.add_argument("--loop", action="store_true", help="常驻，按 --interval 循环")
    ap.add_argument("--dry-run", action="store_true", help="只预演，不真的 land")
    ap.add_argument(
        "--maintenance-only", action="store_true",
        help="常驻时只刷新磁盘闸并执行零损失回收；不 route/land/port/resolve/exec",
    )
    ap.add_argument("--interval", type=int, default=int(
        os.environ.get("KG_DAEMON_INTERVAL", DEFAULT_INTERVAL_MIN)),
        help=f"常驻周期，分钟（默认 {DEFAULT_INTERVAL_MIN}）")
    ap.add_argument("--max-land", type=int, default=int(
        os.environ.get("KG_DAEMON_MAX_LAND", DEFAULT_MAX_LAND)),
        help=f"每轮最多 land 几个（默认 {DEFAULT_MAX_LAND}）")
    ap.add_argument("--status", action="store_true", help="看守护 / 队列状态")
    ap.add_argument("--install", action="store_true", help="装成 launchd 守护并启用")
    ap.add_argument(
        "--install-maintenance-only", action="store_true",
        help="安装时强制零触碰维护模式（不带则继承已装 plist 的模式）",
    )
    ap.add_argument(
        "--install-full", action="store_true",
        help="安装时强制完整自动挡模式（不带则继承已装 plist 的模式）",
    )
    ap.add_argument("--uninstall", action="store_true", help="停用并删除 launchd 守护")
    ap.add_argument(
        "--only", default=os.environ.get("KG_DAEMON_ONLY"),
        help="只跑指定的 pass（逗号分隔，如 route,land）；顺序仍按注册顺序",
    )
    ap.add_argument(
        "--mode", default=os.environ.get("KG_DAEMON_MODE"), choices=None,
        help="临时覆盖自治等级：auto | propose | observe（propose/observe 不执行任何副作用）",
    )
    args = ap.parse_args()
    only = [n.strip() for n in args.only.split(",") if n.strip()] if args.only else None
    mode = args.mode.strip().lower() if args.mode else None
    if mode is not None and mode not in pass_registry.MODES:
        # 写错模式名不许 fail-silent：那会让人以为「观测期开着」其实还是 auto。
        ap.error(f"--mode 只能是 {' | '.join(pass_registry.MODES)}，收到 {args.mode!r}")

    if args.install_maintenance_only and args.install_full:
        ap.error("--install-maintenance-only 与 --install-full 不能同时使用")
    if args.install:
        explicit = None
        if args.install_maintenance_only:
            explicit = True
        elif args.install_full:
            explicit = False
        return install(args.interval, explicit)
    if args.uninstall:
        return uninstall()
    if args.status:
        return show_status()
    if args.loop:
        if args.maintenance_only:
            return maintenance_loop(args.interval)
        return loop(args.interval, args.max_land, args.dry_run, only=only, mode=mode)
    # 默认（含 --once）：跑一个周期。
    run_cycle(args.dry_run, args.max_land, only=only, mode=mode)
    return 0


if __name__ == "__main__":
    sys.exit(main())
