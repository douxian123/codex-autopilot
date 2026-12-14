#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""自动挡的最小安全检查。

覆盖一个曾经真实发生的坏路径：convergence 分支把未解冲突保留在提交里，
它和 main 本身没有新的合并冲突，于是被误判成 CLEAN，守护进程可能直接把它推上 main。
这里用临时仓库锁住这道门禁：坏分支不能入队，也不能 land。
"""

import os
import importlib
import json
import shutil
import subprocess
import sys
import tempfile
import time as _time
from contextlib import redirect_stdout
from importlib.util import module_from_spec, spec_from_file_location
from io import StringIO
from pathlib import Path

OPS = Path(__file__).resolve().parent
KGCTL = OPS / "kgctl.py"


def _installed_version() -> str:
    import json
    candidates = (
        OPS.parent / "plugin" / ".codex-plugin" / "plugin.json",
        OPS.parent / ".codex-plugin" / "plugin.json",
    )
    for path in candidates:
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))["version"]
    raise AssertionError(f"找不到插件清单：{candidates[0]}")


def _make_state_root(path: Path) -> None:
    """把 release 副本补成合法的 `--no-seed` 状态根夹具。

    release 目录按设计不带 ops/tasks 和 ops/truth；安装器的生产校验必须拒绝
    空壳目录。测试若要模拟“已经初始化的项目”，就得自己放可提交的账本占位；
    Git 不跟踪空目录，所以这里写文件而不是只 mkdir。
    """
    (path / "ops" / "tasks").mkdir(parents=True, exist_ok=True)
    (path / "ops" / "truth").mkdir(parents=True, exist_ok=True)
    (path / "ops" / "tasks" / "inbox.jsonl").write_text("", encoding="utf-8")
    (path / "ops" / "truth" / "ledger.jsonl").write_text("", encoding="utf-8")


def run(cmd, cwd=None, env=None, check=True):
    p = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True)
    if check and p.returncode != 0:
        raise AssertionError(
            f"命令失败: {' '.join(map(str, cmd))}\nstdout:\n{p.stdout}\nstderr:\n{p.stderr}")
    return p


def git(repo, *args):
    return run(["git", "-C", str(repo), *args])


def kgctl(repo, trunk, *args, extra_env=None):
    env = os.environ.copy()
    env["KG_REPO"] = str(repo)
    env["KG_TRUNK"] = str(trunk)
    env["KG_TRUTH_ID_STATE_ROOT"] = str(
        Path(repo).expanduser().resolve().parent / "truth-ids")
    if extra_env:
        env.update({k: str(v) for k, v in extra_env.items()})
    return run([sys.executable, str(KGCTL), *args], cwd=str(OPS.parent), env=env, check=False)


def truthctl(repo, *args, extra_env=None):
    env = os.environ.copy()
    env["KG_REPO"] = str(repo)
    env["KG_TRUTH_ID_STATE_ROOT"] = str(
        Path(repo).expanduser().resolve().parent / "truth-ids")
    if extra_env:
        env.update({k: str(v) for k, v in extra_env.items()})
    return run([sys.executable, str(OPS / "truthctl.py"), *args],
               cwd=str(OPS.parent), env=env, check=False)


def main():
    # 模型通道探活（POST 一次极小请求）在门禁里必须关掉：门禁要在断网、无额度的
    # 机器上都稳定通过，探活打网络会让断言随上游抖动而假失败。探活本身的行为由
    # test_model_channel_identity_and_dead_channel_fallback 用 mock 精确锁住。
    os.environ.setdefault("KG_MODEL_PROBE", "off")
    saved_env = {
        key: os.environ.get(key)
        for key in ("KG_REPO", "KG_TRUNK", "KG_TRUTH_ID_STATE_ROOT")
    }
    with tempfile.TemporaryDirectory(prefix="codex-autopilot-selftest-") as tmp:
        root = Path(tmp)
        # 源码仓库不再携带运行账本；在起第一组子进程之前先准备一个临时空白项目，
        # 让所有会导入 kgctl 的门禁都有明确状态根，而不是意外落到源码目录。
        selftest_state = root / "selftest-state"
        _make_state_root(selftest_state)
        os.environ["KG_REPO"] = str(selftest_state)
        os.environ["KG_TRUNK"] = str(selftest_state)
        # 子进程里的编号高水位必须落在本次临时根；否则会写宿主目录，
        # 或在上一组临时目录删除后继续指向失效路径。
        os.environ["KG_TRUTH_ID_STATE_ROOT"] = str(root / "truth-ids")
        run([sys.executable, str(OPS / "test_truthctl_cross_worktree_ids.py")],
            cwd=str(OPS.parent), check=True,
            env={**os.environ, "KG_TRUTH_ID_STATE_ROOT": str(root / "truth-ids")})
        run([sys.executable, str(OPS / "test-ledger-terminal-state.py")],
            cwd=str(OPS.parent), check=True)
        run([sys.executable, str(OPS / "test-land-build-only-todo.py")],
            cwd=str(OPS.parent), check=True,
            env={**os.environ, "KG_TRUTH_ID_STATE_ROOT": str(root / "truth-ids")})
        # 孤儿残留回收：回收失败的现场会变成「不在册的目录」，主回收器看不见它。
        # 这条断言的重点是「不许删人的东西」，所以给它一个干净的空目录做现场。
        orphan_root = root / "orphan-residue"
        orphan_root.mkdir()
        # run() 的 env 是整体替换而非合并，所以要显式带上当前环境，
        # 否则子进程会丢掉 PATH / PYTHONPATH 之类，失败信息还会指向别处。
        run([sys.executable, str(OPS / "test-orphan-residue.py")],
            cwd=str(OPS.parent), check=True,
            env={**os.environ, "ORPHAN_TEST_ROOT": str(orphan_root)})
        # 多个会话同时启动 tsc / Vite build / Playwright 会把交互编辑与
        # 视频导出挤进 swap。准入器只延后新的重验证，不终止已有工作。
        run([sys.executable, str(OPS / "test-resource-admission.py")],
            cwd=str(OPS.parent), check=True)
        # 回收日志不许把「演练」和「没删掉」说成「已回收」。2026-11-11 实测：
        # `disk_reap.py --dry-run` 会把「会回收」写进生产 daemon.log，而现场还在
        # （ca-fix-fileurl-20261111 就是铁证），用户因此以为工作被清空重做。
        run([sys.executable, str(OPS / "test-reap-log-honesty.py")],
            cwd=str(OPS.parent), check=True)
        # 回收器的安全判据必须由总闸托管。此前这些独立门禁只有人工点名才会跑，
        # 一次普通的全量 selftest 绿灯并不能证明「在用现场」仍被保住。
        reap_guards = (
            "test-reap-worktree-lock.py",
            "test-reap-live-session-guard.py",
            "test-reap-weak-signal-mode.py",
            # kg-gate 崩溃残留只能凭自动挡 sidecar 认领；无标记/外部标记/宽限期内
            # 一律不碰，过宽限期仍要走 worktree guard 的 all 判活。L-0001。
            "test-gate-owner-reap.py",
            "test-reap-creation-grace.py",
            "test-reap-stripped-only.py",
            "test-reap-backend-orphans.py",
            # 删分支前必须先钉 preserve ref：插件这份 reap 此前完全没有保护，而守护
            # 一拉起就会在磁盘压力下真跑 `reap --go`（2026-11-16 实测 34 条待删）。
            # 这条门禁不只断言 ref 存在，还用 `git gc --prune=now` 证明对象真的没被回收。
            "test-reap-branch-preserve.py",
            # detached HEAD 的 worktree 里若带独占提交，判据必须拒绝回收，而不是
            # 因为「拿不到分支名」就把 ahead 读成 0 放行。2026-11-17 实测这条路径
            # 上有两个叠在一起的缺陷（计数 + 拦截条件），修完才拦住：这条门禁对
            # 三种传参（""/"HEAD"/真实 sha）都断言，并用反向用例证明「无独占提交
            # 仍可回收」，防止把它们一起焊死。
            "test-reap-detached-head-guard.py",
        )
        for guard in reap_guards:
            print(f"  run  {guard}", flush=True)
            run([sys.executable, str(OPS / guard)],
                cwd=str(OPS.parent), check=True)
        # 同一类缺口：`ops/test-*.py` 里有门禁文件、也随发版进了版本目录，但
        # selftest 是**显式点名**跑的（没有 glob 自动发现）。不点名 = 发了不跑 =
        # 回归绿灯是假的。2026-11-17 审计实测：40 条 ops/test-*.py 里有 5 条从未
        # 被总闸点名，其中就包括刚加的 detached HEAD 回收门禁。下面这几条补进总闸，
        # 并由 `test-gate-registration.py` 锁住「不许再有漏网的门禁」。
        standalone_guards = (
            "test-reap-zstd-path.py",
            "test-snapshot-clone-prune.py",
            "test-runtime-truthctl-selection.py",
            "test-runtime-install-contract.py",
            "test-state-root-freshness.py",
            "test-mirror-truth-jsonl-union.py",
            "test-selftest-release-dir.py",
            "test-gate-registration.py",
            "test-ledger-identity-collision.py",
            "test-acceptance-criteria.py",
            "test-worker-lifecycle.py",
            "test-exec-lifecycle.py",
            "test-wake-resume.py",
            "test-authorized-followup.py",
            "test-runtime-freshness.py",
            "test-context-archive.py",
            "test-stale-worktree-map.py",
            "test-stale-resolve-worktree-registration.py",
            "test-resolve-truth-baseline.py",
            "test-e2e-ten-real-inputs.py",
            "test-pm-research-decision.py",
            "test-closure-package.py",
            "test-prd-evolution.py",
            "test-cost-discipline.py",
            "test-experience-contract.py",
            "test-experience-contract-gate.py",
            "test-gate-experience-base.py",
            "test-gate-failed-precheck-void.py",
            "test-panel-renderer-contract.py",
            "test-panel-render-snapshot-retry.py",
            "test-panel-shot-timeout.py",
            "test-panel-intent-trigger.py",
            "test-panel-no-html-fallback.py",
            "test-binding-recovery-action.py",
            "test-binding-drift.py",
            "test-dynamic-acceptance-scope.py",
            "test-specialized-acceptance-executors.py",
            "test-central-command-followup-contract.py",
            "test-collect-pre-acceptance-evidence.py",
        )
        for guard in standalone_guards:
            print(f"  run  {guard}", flush=True)
            run([sys.executable, str(OPS / guard)],
                cwd=str(OPS.parent), check=True)
        # 前面的夹具会临时改写父进程的 KG_REPO；后续门禁必须显式回到本次
        # selftest 的临时状态根。公开源码不再携带运行账本，清空变量会让
        # 子进程导入 kgctl 时直接 fail-closed。
        rebound_env = os.environ.copy()
        rebound_env["KG_REPO"] = str(selftest_state)
        rebound_env["KG_TRUNK"] = str(selftest_state)
        rebound_env["KG_TRUTH_ID_STATE_ROOT"] = str(root / "truth-ids")
        run([sys.executable, str(OPS / "test-loop-guard-command-repeat.py")],
            cwd=str(OPS.parent), check=True, env=rebound_env)
        # 真相同步的两条现场根因（2026-11-16 守护重启后第一拍实测）：
        #   ① 被误提交进版本库的 `data/*.db-wal` 一 checkpoint 就留下 ` D`，从此每拍
        #      都挡住真相层推送，路由结果永远推不上 main；
        #   ② 旧版把 `docs/OCT29_PROGRESS_RADAR.generated.md`（脚本生成、文件头写明
        #      「勿手改」）当成「非真相层改动」，同样每拍拒绝同步。
        # 同时锁住「陈旧追加型台账不得删已落盘章节」——supersede 每拍切不回 main
        # 就是这份截断快照造成的。
        run([sys.executable, str(OPS / "test-truth-sync-sidecar-and-ledger.py")],
            cwd=str(OPS.parent), check=True)
        # 旧 HEAD + 工作副本/索引已等于 origin/main 时，git status 会报出假脏。
        # 门禁要求假脏既不卡住 tick 的真相同步，也不能被吞进 chore(truth)；
        # 真代码改动、第三种暂存内容和文件删除仍必须 fail-closed。
        run([sys.executable, str(OPS / "test-truth-sync-stale-head-fake-dirty.py")],
            cwd=str(OPS.parent), check=True)
        # 状态根 HEAD 停在旧分支分叉时，真相推送不能在脏共享检出里原地 merge；
        # 必须在干净 worktree 合并并真推到 bare remote，且不碰用户脏文件。
        run([sys.executable, str(OPS / "test-truth-push-diverged-clean-worktree.py")],
            cwd=str(OPS.parent), check=True)
        # 生成视图（PROJECT_STATUS / CONTROL_BOARD / CONTROL_PLANE / ops/context）被
        # .gitignore 排除且从未跟踪，旧实现照 `git add` 会报 `paths are ignored`，
        # 并把已 add 成功的真账本留在索引里形成半暂存 —— 下一次 merge 立刻被挡住，
        # main 永久推不动（2026-11-17 本轮 land 实测）。门禁要求：视图/`.bak-*`
        # 副本不卡死同步、不进版本库，add 失败时索引清干净。
        run([sys.executable, str(OPS / "test-truth-sync-ignored-views.py")],
            cwd=str(OPS.parent), check=True)
        # `reset_trunk_head` 切换主干前抓真相快照，旧实现把快照直接写回，实测让
        # PRODUCT_MAINLINE 的生成时间从 2026-11-11 回退到 2026-10-13，并删掉
        # 已落盘路线/决策/验收。门禁要求按文件类型保全较新内容。
        run([sys.executable, str(OPS / "test-restore-truth-snapshot-freshness.py")],
            cwd=str(OPS.parent), check=True)
        # 落盘门禁的配置来源：旧实现用状态根（共享检出，常停在别的分支、没有
        # central.config.json）的 CFG，退化成内置默认 npm run build + frontend，
        # 每次 land 都报 `cwd 不存在` 并丢弃合并（2026-11-17 本轮实测）。门禁描述
        # 的是「这棵树怎么验」，配置必须来自正在被验证的 trunk。
        run([sys.executable, str(OPS / "test-verify-gates-use-target-tree.py")],
            cwd=str(OPS.parent), check=True)
        # 落盘主干必须是本仓库的 worktree，不能是另一个 clone：本仓
        # central.config.json 的 trunk_dir 曾被写死成
        # ~/Documents/Codex/codex-autopilot-native-autopilot-trunk（远端相同、
        # git common dir 不同），于是默认 land 跑到别人的检出里 checkout/merge/reset，
        # 被那边的未跟踪 runtime 产物挡住（2026-11-17 本轮实测）。门禁要求：身份判据
        # 用 git common dir，判为 foreign 时退回本仓 <项目名>-trunk。
        run([sys.executable, str(OPS / "test-trunk-is-same-repo.py")],
            cwd=str(OPS.parent), check=True)
        # Apple Git 不支持 `git checkout --dry-run`；落盘主干切换预演必须
        # 用 read-tree + 未跟踪文件交集判断，避免把不支持的 flag 当成主干脏。
        run([sys.executable, str(OPS / "test-trunk-checkout-probe.py")],
            cwd=str(OPS.parent), check=True)
        # 用户共享检出常有与本次合并无关的在途改动。land 必须在对齐 ref /
        # checkout 前发现它们，改走一次性干净 worktree，不能 stash/reset 用户文件。
        run([sys.executable, str(OPS / "test-land-dirty-trunk-clean-worktree.py")],
            cwd=str(OPS.parent), check=True)
        # 本地 main 滞后于 origin/main 时，预检不能拿旧引用做 merge-tree；
        # 否则对远端干净的候选分支会在 _align_main() 之前被误判成 C 组冲突。
        run([sys.executable, str(OPS / "test-land-precheck-origin-base.py")],
            cwd=str(OPS.parent), check=True)
        # supersede / land 每拍 `× 主干工作树切不到 main` 的那条：trunk 与 main 没有
        # 共同祖先，且两份追加型台账的工作副本是旧截断版，`git checkout --detach main`
        # 被拒。门禁要求：切得过去、main 章节一条不丢、本地新条目保留，同时夹带**代码**
        # 改动时仍然 fail-closed（宁可失败，也不静默丢弃别人的在途改动）。
        run([sys.executable, str(OPS / "test-reset-trunk-head-stale-ledger.py")],
            cwd=str(OPS.parent), check=True)
        # 修完上面两条后当场暴露的第三种形态：回收器为省磁盘把 trunk 里与 HEAD 逐字节
        # 相同的 backend/evidence、evidence 剥掉，留下的 ` D` 又反过来挡住 supersede /
        # land（实测 331 条、141.8MiB）。豁免必须严格到「HEAD 里确有该 blob 的删除」，
        # 再生目录里被人改过的文件、以及真代码改动一律照旧 fail-closed。
        run([sys.executable, str(OPS / "test-reap-stripped-evidence-not-blocking.py")],
            cwd=str(OPS.parent), check=True)
        # hooks 看门狗不许「非空即通过」：2026-11-15 实测到，只要 hooks 是
        # dict，install-resource-hooks.py 就会往里追加条目，于是「丢了 Stop」
        # 的坏文件会被判成挂载正常 → Stop 熔断永远不恢复 → 所有对话裸奔空转。
        run([sys.executable, str(OPS / "test-hooks-guard-stop-recovery.py")],
            cwd=str(OPS.parent), check=True)
        # pass 注册表：把「一个周期」拆成一组可独立开关/观测/预算的 pass 之后，
        # 最容易腐化的形态是「异常隔离写成假的」——try 只包住 fn 却漏了 propose_fn，
        # 或者某个 pass 的异常被吞得连记录都没有，于是「静默死亡」换个地方又回来。
        # 这条门禁同时锁住异常隔离、模式分级（auto/propose/observe）与预算统一。
        run([sys.executable, str(OPS / "test-pass-registry.py")],
            cwd=str(OPS.parent), check=True)
        # 并发施工项的文件占地：两条需求声明改同一批文件时，后开工的那条必须
        # 先排队等前一条落地，而不是各改一版、落盘时白干一条或变成语义冲突。
        # 这条同时锁住「没有文件线索不做判断 / 自己不算自己的持有者」两个反向边界。
        run([sys.executable, str(OPS / "test-exec-overlap.py")],
            cwd=str(OPS.parent), check=True)
        # 验收管家必须先自己验一遍，才有资格来敲用户的门。没有自验证据就跑过来说
        # 「需要你验收」，等于让用户当第一道测试——用户明确要求过这个顺序。
        run([sys.executable, str(OPS / "test-acceptance-selfcheck.py")],
            cwd=str(OPS.parent), check=True)
        # 产品级预验收：工程、真实前端、小白可理解性、PRD 对齐四类证据
        # 未全部通过时，人工验收不得进入用户台。
        run([sys.executable, str(OPS / "test-acceptance-dictionary.py")],
            cwd=str(OPS.parent), check=True)
        run([sys.executable, str(OPS / "test-acceptance-evidence.py")],
            cwd=str(OPS.parent), check=True)
        run([sys.executable, str(OPS / "test-pre-acceptance.py")],
            cwd=str(OPS.parent), check=True)
        # 动态验收范围必须先裁剪本次最小充分检查集；确认落盘边界与未映射风险
        # 阻断也必须进入总闸，避免新能力只在单独运行时才受保护。
        run([sys.executable, str(OPS / "test-generate-acceptance-scope-tool.py")],
            cwd=str(OPS.parent), check=True)
        # 复核截图必须由人点确认、只追加附件、失败时不写假路径。
        # 面板按钮和 MCP 工具都靠这条门禁守住边界，不能只做静态文案检查。
        run([sys.executable, str(OPS / "test-acceptance-screenshot.py")],
            cwd=str(OPS.parent), check=True)
        # 全局项目健康：只读聚合真相/执行/验收三层，取不到必须 unknown。
        # 这条同时锁住「空台账与文件缺失不同」「overlap 排队不是病」「待自验没人跑是真卡点」。
        run([sys.executable, str(OPS / "test-project-health.py")],
            cwd=str(OPS.parent), check=True)
        # 路线与效能健康：状态管家要能发现路线跑偏、无关卡点和重试空转，
        # 但只能提复核。取不到必须 unknown；正常重试和 overlap 排队不能误报。
        run([sys.executable, str(OPS / "test-route-health.py")],
            cwd=str(OPS.parent), check=True)
        # daemon 每拍巡检：必须共用同一份运行时判据、只提复核、状态变化才留账，
        # observe 模式不能触碰账本，且 route-health pass 不能被静默升成破坏性动作。
        run([sys.executable, str(OPS / "test-route-health-pass.py")],
            cwd=str(OPS.parent), check=True)
        # 路线复核状态机：异常发现后要能自动复测，恢复要清除，判据不足要保留；
        # 全程只追加只读事件，不能长出杀 worker / 改配置 / 写工单的动作。
        run([sys.executable, str(OPS / "test-route-review.py")],
            cwd=str(OPS.parent), check=True)
        # 关系层：跨项目长期目标必须有稳定对象。显式来源、空账本与取不到的区别、
        # 损坏账本 fail-closed、只读投影不派活，都由这条门禁锁住。
        run([sys.executable, str(OPS / "test-relationship-ledger.py")],
            cwd=str(OPS.parent), check=True)
        # 结果代理分：只读已有台账，北极星判据缺失不能由其他项替补，
        # unknown 不算 0 分，机器门禁绿灯不等于用户结果变好。
        run([sys.executable, str(OPS / "test-outcome-score.py")],
            cwd=str(OPS.parent), check=True)
        # PM 简报：预期打磨、施工让路、进度追问候选必须来自已有台账，
        # 取不到说 unknown；尤其不许把「只生成候选」做成自动发消息。
        run([sys.executable, str(OPS / "test-pm-briefing.py")],
            cwd=str(OPS.parent), check=True)
        # PM 施工闭环：十条真实输入必须能从原话走到施工项、依赖、路线投影、
        # 追问候选和关闭证据；没有文件声明时保留 unknown，模块只读不派活。
        run([sys.executable, str(OPS / "test-pm-closure-loop.py")],
            cwd=str(OPS.parent), check=True)
        # 归属判定：「万法归一」入口后面那一层。最容易腐化的形态不是「判错」而是
        # 「判不清时悄悄猜」——插件 .mcp.json 写死一个 KG_REPO，于是用户在 A 项目
        # 窗口里说 B 项目的事，记录照样落进 A（2026-11-16 用户实测的 bug）。
        # 这条门禁锁住：分层证据有序、近似并列不猜、判不清时任何项目账本都不许写。
        run([sys.executable, str(OPS / "test-request-context.py")],
            cwd=str(OPS.parent), check=True)
        run([sys.executable, str(OPS / "test-project-router.py")],
            cwd=str(OPS.parent), check=True,
            env={**os.environ, "KG_AUTOPILOT_HOME": str(root / "autopilot-home")})
        # 全局待路由箱的复核出口：自动路由猜不出时进全局箱是对的，但箱里的历史
        # 记录此前没有可审计的指派路径，重复条目也一直占着面板注意力。这条门禁
        # 锁住默认只读、显式 --go 才写、原始记录不回写、重复原文只落一次。
        run([sys.executable, str(OPS / "test-route-inbox.py")],
            cwd=str(OPS.parent), check=True)
        # 「装的版本」与「跑的版本」是两件事：Codex 升级插件时替换版本目录，却不
        # 重启已经在跑的 MCP 进程。那些进程的 OPS_DIR 指向已删除的目录，每次调用
        # kgctl 都只拿到 can't open file，而宿主只表现为「工具坏了」——不抛异常、
        # 只是安静地失败（2026-11-16 实测：13 个进程 cwd 全是已删的 .82）。
        # 这条门禁锁住：陈旧进程必须跟随 install-state 找到当前版本，且必须判 broken。
        run([sys.executable, str(OPS / "test-plugin-live-ops.py")],
            cwd=str(OPS.parent), check=True)
        # 陈旧进程 fatally broken 时，不能再让其它工具从旧 KG_REPO/KG_TRUNK 返回
        # 与面板互相矛盾的项目态；只保留状态诊断和原生面板打开入口。
        run([sys.executable, str(OPS / "test-mcp-stale-failclosed.py")],
            cwd=str(OPS.parent), check=True)
        # 状态管家：harness 的上下文健康（压缩频率 / 峰值 input）本来只写进
        # daemon.log，用户看不到 —— 于是「配置健不健康」在面板上是个盲区。
        # 这条门禁锁住：结论来自既有体检记录（取最差的一条）、取不到时绝不
        # 伪装成「正常」，且面板第二问真的把它显示出来。
        run([sys.executable, str(OPS / "test-harness-health-on-panel.py")],
            cwd=str(OPS.parent), check=True)
        # 产品路线的状态词归一：项目侧写 in_progress，面板只认 doing，于是
        # 「当前阶段」静默退到 next / 首个未完成项 —— 而 panel_logic_check 当时
        # 用的是同一套错误取值，两边一起错、门禁照样全绿。这条锁住归一与原值。
        run([sys.executable, str(OPS / "test-roadmap-status-alias.py")],
            cwd=str(OPS.parent), check=True)
        # 工作项的 stage 判据只能有一份：原本 central_mcp / panel.html / doctor 三处
        # 各写一条 if 链，本项目已经因此出现过「CLI 说没跑、面板说在跑」的自相矛盾。
        # 这条锁住 first-match-wins 的优先级（出错>关闭>暂停>实现中>要你拍板>等你
        # 验收>判不清>常驻没接上>有分支可合>闲），以及「缺项=不知道，不凭空报警」。
        run([sys.executable, str(OPS / "test-stage-table.py")],
            cwd=str(OPS.parent), check=True)
        # 上下文管家：约束台账必须能写、能按 scope 精准调取、能注入执行者 prompt。
        # 此前只有 judgments.jsonl（判断逻辑），没有 scope 也没有强制回路 ——
        # 写了不会被后续实现自动引用，等于「规范是文字，文字输给顺手」。
        run([sys.executable, str(OPS / "test-constraints-intake.py")],
            cwd=str(OPS.parent), check=True)
        # 真相层 append-only 台账的 active 投影不能因为重复落盘长出双份：
        # 决策/判断/约束同一内容出现两次，会把产品主线和实现 prompt 一起污染。
        # 这条同时锁住 retire 必须追加状态行、不许删历史物理行。
        run([sys.executable, str(OPS / "test-truth-dedupe.py")],
            cwd=str(OPS.parent), check=True)
        # 常驻自追踪每拍都会综合产品主线。正文没变时不许重写生成时间，
        # 否则共享主干会被同一份「刚更新」的假进展反复弄脏。
        run([sys.executable, str(OPS / "test-selftrack-mainline.py")],
            cwd=str(OPS.parent), check=True)
        # 约束必须真的能兜底：标了 enforceable=gate 的约束此前从没被执行过 ——
        # 落盘门禁只读 central.config.json，而 CLI/面板却渲染成「有门禁」，是实打实
        # 的假绿灯（2026-11-17 实测，knowledge-graph 的 C-0001 连命令都没写）。
        # 这条锁住：gate+cmd 真进落盘门禁、失败即整体失败、缺命令如实报缺口并在
        # 写入端直接拒绝。
        run([sys.executable, str(OPS / "test-constraint-gates.py")],
            cwd=str(OPS.parent), check=True)
        # 真相同步闸门：陈旧 index.lock 曾让 tick 的 `[7/8] git add` 每拍静默失败，
        # 真相层（含新写的约束台账）连写几小时都进不了 git，而守护与面板全显示正常。
        # 这条锁住：陈旧锁会被隔离留证、真持有者的锁绝不搬动、探不清时 loud-fail。
        run([sys.executable, str(OPS / "test-truth-sync-index-lock.py")],
            cwd=str(OPS.parent), check=True)
        # 「万法归一」入口的转发出口：kgctl 把 route/snapshot/synthesize/next 委托给
        # truthctl，却用 proc_run 捕获子进程输出后整段丢弃，只带回退出码。实测
        # `kgctl route` 0 字节 / 内门 1460 字节、`kgctl next` 0 字节 / 127 字节 ——
        # 守护返回码 0、日志 rc=0，用户从总入口什么都看不到，是最难发现的假绿灯。
        # 这条锁住：stdout/stderr 都原样透传、退出码不被顺手改绿。
        run([sys.executable, str(OPS / "test-kgctl-truth-output.py")],
            cwd=str(OPS.parent), check=True)
        # 守护是全局单例、只认一个 KG_REPO；route pass 若只扫绑定项目，用户在别的
        # 项目窗口提的需求就没人接管 —— 永久停在 routed=false，既不上看板、不进
        # 台账、也不报错（2026-11-18 实测：codex-autopilot 账本 8 条躺了 7~20 天，
        # 而守护每 15 分钟都报 rc=0）。这条锁住 --all 真能收下别的已注册项目、
        # 预演只读不写、不碰绑定项目账本，且守护那层确实挂着 --all。
        run([sys.executable, str(OPS / "test-route-all-projects.py")],
            cwd=str(OPS.parent), check=True)
        # 路由归并的语义边界：kind 不同不能因为引用同一个公共文件就并到一起。
        # 2026-11-17 真实现场：两条 arch 输入都引用 ops/central_daemon.py，被并进了
        # gate 台账 L-0001；同时 inbox 的 lane 字段被写成台账 ID，面板按泳道过滤时
        # 整条消失。这条锁住：同 kind 才归并、lane 只放固定泳道名、ledger_id 单独存。
        run([sys.executable, str(OPS / "test-route-lane-semantics.py")],
            cwd=str(OPS.parent), check=True)
        # 状态管家：`budget_gate` 只测不改，于是「压缩线/工具输出上限该不该调」
        # 仍然要人肉判断 + 人肉改 config + 人肉记回滚点 —— 承诺的「提卡 → 点头才改
        # → 备份 → 一键回滚」根本没接线（2026-11-18 实测：没有任何代码写 config.toml）。
        # 这条锁住：propose 绝不碰 config、没 --confirm 一律拒绝、只改白名单内的键、
        # 应用前按字节备份、回滚逐字节还原、人改过 config 后旧卡作废（不覆盖人的编辑）、
        # section 里的同名键不动、取不到体检证据就不出卡。
        run([sys.executable, str(OPS / "test-harness-tune.py")],
            cwd=str(OPS.parent), check=True)
        # 上下文管家：用户要的是「任何入口说过的预期/返修/禁忌自动收成项目约束，
        # 说过一次就不再犯」。实测 `truthctl route` 只写泳道与问题台账，从不蒸馏约束
        # （本项目 constraints.jsonl 长期 0 条），自动收录根本没接线。这条锁住候选：
        # 只扫已路由的入口原话、命中规范性措辞才提名、描述现状的句子不误收、
        # 提名阶段绝不写生效台账、promote 才走 truthctl 真写、按原话去重（dismiss
        # 过的同句不再弹回）。
        run([sys.executable, str(OPS / "test-constraint-candidates.py")],
            cwd=str(OPS.parent), check=True)
        # 上下文管家自学习：跨会话重复诉求只能出候选，用户确认前不改
        # constraints.jsonl；确认后带 source=context_learning 进统一约束闸；
        # 否掉的同主题不再复发；源目录读不到时如实报 unknown。
        run([sys.executable, str(OPS / "test-context-learning.py")],
            cwd=str(OPS.parent), check=True)
        # 验收管家：模糊预期必须先变成「怎么算完成」的候选，确认前不写验收台账；
        # 人点头后登记 A-id，但仍不伪造 evidence，机器项要真门禁、人工项先自验。
        run([sys.executable, str(OPS / "test-acceptance-criteria.py")],
            cwd=str(OPS.parent), check=True)
        # 关单必须有命令/cwd/退出码或已落 commit，回归必须重新打开：
        # 自由文本不能把台账刷成 done，也不能把原证据抹掉。
        run([sys.executable, str(OPS / "test-acceptance-close-reopen.py")],
            cwd=str(OPS.parent), check=True)
        repo = root / "state"
        trunk = root / "state-trunk"
        repo.mkdir()
        (repo / "ops" / "tasks").mkdir(parents=True)
        (repo / "ops" / "truth").mkdir(parents=True)
        (repo / "ops" / "tasks" / "inbox.jsonl").write_text("", encoding="utf-8")
        (repo / "ops" / "truth" / "ledger.jsonl").write_text("", encoding="utf-8")
        (repo / "ops" / "truth" / "progress.jsonl").write_text("", encoding="utf-8")
        (repo / "ops" / "truth" / "decisions.jsonl").write_text("", encoding="utf-8")
        (repo / "ops" / "truth" / "acceptance.jsonl").write_text("", encoding="utf-8")
        (repo / "ops" / "truth" / "mainline.json").write_text("{}\n", encoding="utf-8")

        run(["git", "init", "-q", "-b", "main", str(repo)])
        git(repo, "config", "user.email", "selftest@example.invalid")
        git(repo, "config", "user.name", "Autopilot Selftest")
        (repo / "app.txt").write_text("main\n", encoding="utf-8")
        git(repo, "add", "app.txt")
        git(repo, "commit", "-q", "-m", "init")
        # port --go 会 _align_main()，需要一个 origin/main 才能跑；给 fixture 配一个裸远端，
        # 否则测试本身会因为「没有 origin」而失败，测不到目标行为。
        origin = root / "origin.git"
        run(["git", "init", "-q", "--bare", str(origin)])
        git(repo, "remote", "add", "origin", str(origin))
        git(repo, "push", "-q", "origin", "main")

        git(repo, "checkout", "-q", "-b", "codex/good")
        (repo / "good.txt").write_text("clean\n", encoding="utf-8")
        git(repo, "add", "good.txt")
        git(repo, "commit", "-q", "-m", "clean branch")

        git(repo, "checkout", "-q", "main")
        git(repo, "checkout", "-q", "-b", "codex/bad")
        (repo / "bad.txt").write_text(
            "<<<<<<< HEAD\nleft\n=======\nright\n>>>>>>> branch\n", encoding="utf-8")
        git(repo, "add", "bad.txt")
        git(repo, "commit", "-q", "-m", "unresolved marker branch")

        q = kgctl(repo, trunk, "queue")
        if "codex/good" not in q.stdout or "codex/bad" in q.stdout:
            raise AssertionError(f"queue 没有正确排除坏分支:\n{q.stdout}\n{q.stderr}")
        if "残留冲突标记" not in q.stdout:
            raise AssertionError(f"queue 没有报告残留冲突标记:\n{q.stdout}")

        land = kgctl(repo, trunk, "land", "codex/bad", "--dry")
        if land.returncode != 0 or "拒绝自动 land" not in land.stdout:
            raise AssertionError(f"land 没有拒绝坏分支:\n{land.stdout}\n{land.stderr}")

        # Regression: network errors are classified as transport failures;
        # authentication failures stay fatal. The full land path below covers
        # the actual local-main advance.
        sys.path.insert(0, str(OPS))
        import kgctl as _kgctl
        # 子进程刚在临时状态根里跑过；父进程直接 import 时必须切回同一现场，
        # 否则 KG_REPO 会从真实开发仓库解析，后续 land 夹具不再隔离。
        _saved_repo = os.environ.get("KG_REPO")
        _saved_trunk = os.environ.get("KG_TRUNK")
        _saved_truth = os.environ.get("KG_TRUTH_ID_STATE_ROOT")
        os.environ["KG_REPO"] = str(repo)
        os.environ["KG_TRUNK"] = str(trunk)
        os.environ["KG_TRUTH_ID_STATE_ROOT"] = str(root / "truth-ids")
        try:
            _kgctl = importlib.reload(_kgctl)
        except Exception:
            os.environ.pop("KG_REPO", None)
            os.environ.pop("KG_TRUNK", None)
            os.environ.pop("KG_TRUTH_ID_STATE_ROOT", None)
            raise
        finally:
            if _saved_repo is None:
                os.environ.pop("KG_REPO", None)
            else:
                os.environ["KG_REPO"] = _saved_repo
            if _saved_trunk is None:
                os.environ.pop("KG_TRUNK", None)
            else:
                os.environ["KG_TRUNK"] = _saved_trunk
            if _saved_truth is None:
                os.environ.pop("KG_TRUTH_ID_STATE_ROOT", None)
            else:
                os.environ["KG_TRUTH_ID_STATE_ROOT"] = _saved_truth
        if not _kgctl._is_network_unreachable(
                "fatal: unable to access: Failed to connect to 127.0.0.1 port 9674"):
            raise AssertionError("网络不可达没有被识别为可离线收口")
        if not _kgctl._is_network_unreachable(
                "fatal: unable to access: Error in the HTTP2 framing layer"):
            raise AssertionError("HTTP2 framing 抖动没有被识别为可离线收口")
        if _kgctl._is_network_unreachable("fatal: Authentication failed for repository"):
            raise AssertionError("认证失败被错误地识别为网络抖动")

        good = kgctl(repo, trunk, "land", "codex/good", "--dry")
        if good.returncode != 0 or "无冲突" not in good.stdout:
            raise AssertionError(f"干净分支 dry-run 失败:\n{good.stdout}\n{good.stderr}")

        # 回归：分支提交的等价内容已在 main，git cherry 因 patch-id 不同仍报 +。
        # port --go 必须自决：无论判 already 还是 conflict，都不能留下 port 分支/worktree，
        # 也不能把源分支或 main 弄脏。锁住「失败即整体回滚」这条底线。
        git(repo, "checkout", "-q", "main")
        doc_first = git(repo, "rev-parse", "HEAD").stdout.strip()
        (repo / "doc.txt").write_text("L1\nL2\n", encoding="utf-8")
        git(repo, "add", "doc.txt")
        git(repo, "commit", "-q", "-m", "main adds superset doc")
        # 从 doc.txt 存在之前的 main 拉分支，只加 main 已有内容的子集：patch-id 不同，
        # 但 cherry-pick 到当前 main 是空操作。
        git(repo, "checkout", "-q", "-b", "codex/dup", doc_first)
        (repo / "doc.txt").write_text("L1\n", encoding="utf-8")
        git(repo, "add", "doc.txt")
        git(repo, "commit", "-q", "-m", "backup: doc subset already on main")
        git(repo, "checkout", "-q", "main")
        git(repo, "push", "-q", "origin", "main")
        (repo / "ops" / "tasks" / "conflict_burden.json").write_text(
            json.dumps({
                "main": git(repo, "rev-parse", "main").stdout.strip(),
                "branches": ["codex/dup"],
                "burden": {"codex/dup": 1},
            }, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        port_dup = kgctl(repo, trunk, "port", "--auto", "--go", "--max-unlanded", "1")
        if "冲突缓存命中 1 条" not in port_dup.stdout:
            raise AssertionError(f"auto-port 没有复用冲突缓存:\n{port_dup.stdout}\n{port_dup.stderr}")
        if "选中 codex/dup" not in port_dup.stdout:
            raise AssertionError(f"auto-port 没选中缓存候选:\n{port_dup.stdout}\n{port_dup.stderr}")
        if "未落提交 1 条" not in port_dup.stdout:
            raise AssertionError(f"fixture 没造出 patch-id 不匹配的未落提交:\n{port_dup.stdout}")
        if "PORT_RESULT" not in (port_dup.stdout + port_dup.stderr):
            raise AssertionError(f"port 没有给出可判定的 PORT_RESULT:\n{port_dup.stdout}\n{port_dup.stderr}")
        if "outcome=conflict" in (port_dup.stdout + port_dup.stderr) and "已回滚" not in port_dup.stdout:
            raise AssertionError(f"conflict 未整体回滚:\n{port_dup.stdout}")
        leftover = [q.name for q in root.iterdir()
                    if q.is_dir() and "-port-" in q.name]
        if leftover:
            raise AssertionError(f"already 判定未清理 port worktree: {leftover}")

        # 合法缓存被 skip 全部过滤后仍是缓存命中；这里若退回 scan()，真实项目会再次
        # 在自动派活前卡满 90 秒。
        port_cached_skip = kgctl(
            repo, trunk, "port", "--auto", "--go", "--max-unlanded", "1",
            extra_env={"KG_PORT_SKIP": "codex/dup"})
        if "冲突缓存命中 0 条" not in port_cached_skip.stdout:
            raise AssertionError(
                f"合法空缓存错误回退全量扫描:\n{port_cached_skip.stdout}\n"
                f"{port_cached_skip.stderr}")


        # 回归：冲突路径落在被 ignore 的目录里。目录整体被 .gitignore 命中、但文件是
        # tracked，此时 `git add -- <全部未合并>` 会因该路径返回非零。旧实现把它当致命
        # 错误抛出，把 worktree 留在 MERGE_HEAD 半合并；收敛分支已登记，之后每次 converge
        # 都“已存在则跳过”，worktree 永久半合并。这里锁住：converge 必须收敛完成，
        # 且不能留下任何 MERGE_HEAD，二次运行还要幂等。
        git(repo, "checkout", "-q", "main")
        (repo / ".gitignore").write_text("gen/\n", encoding="utf-8")
        (repo / "common.txt").write_text("x\n", encoding="utf-8")
        (repo / "gen").mkdir()
        (repo / "gen" / "f.json").write_text("v0\n", encoding="utf-8")
        git(repo, "add", ".gitignore", "common.txt")
        git(repo, "add", "-f", "gen/f.json")
        git(repo, "commit", "-q", "-m", "ignored-dir fixture on main")

        git(repo, "checkout", "-q", "-b", "codex/ig-a")
        (repo / "gen" / "f.json").write_text("vA\n", encoding="utf-8")
        (repo / "common.txt").write_text("A\n", encoding="utf-8")
        git(repo, "commit", "-qam", "A")

        git(repo, "checkout", "-q", "main")
        git(repo, "checkout", "-q", "-b", "codex/ig-b")
        (repo / "gen" / "f.json").write_text("vB\n", encoding="utf-8")
        (repo / "common.txt").write_text("B\n", encoding="utf-8")
        git(repo, "commit", "-qam", "B")

        # main 必须往前走，两支才会与 main 各自冲突（否则只是各自延长 main，合起来是干净的）。
        git(repo, "checkout", "-q", "main")
        (repo / "gen" / "f.json").write_text("vM\n", encoding="utf-8")
        (repo / "common.txt").write_text("M\n", encoding="utf-8")
        git(repo, "commit", "-qam", "main advances")

        for attempt in (1, 2):
            conv = kgctl(repo, trunk, "converge", "--go")
            if conv.returncode != 0:
                raise AssertionError(
                    f"converge 第 {attempt} 次失败:\n{conv.stdout}\n{conv.stderr}")
            if "没有冲突分支" in conv.stdout:
                raise AssertionError(f"fixture 没造出冲突分支:\n{conv.stdout}")
            converge_wts = [q for q in root.iterdir()
                            if q.is_dir() and "-converge-" in q.name]
            if not converge_wts:
                raise AssertionError(f"converge 没有建出收敛 worktree:\n{conv.stdout}")
            for wt in converge_wts:
                gd = run(["git", "-C", str(wt), "rev-parse", "--git-dir"]).stdout.strip()
                gdp = Path(gd) if os.path.isabs(gd) else (wt / gd)
                if (gdp / "MERGE_HEAD").exists():
                    raise AssertionError(
                        f"converge 第 {attempt} 次后仍残留半合并（MERGE_HEAD）: {wt}")

        # 回归：收拢分支不能被当成源分支再喂回收拢。
        # 触发条件是 main 前进：旧的收拢分支基于旧 main，main 一动它就重新与 main 冲突，
        # 于是被 CONFLICT 扫描当成源分支捞回来。成员集自我膨胀、id 漂移、旧 worktree 变
        # 孤儿、永久半合并。这一整套都锁在这里。
        import json as _json
        cj = repo / "ops" / "tasks" / "convergence.json"
        data = _json.loads(cj.read_text(encoding="utf-8"))
        if not data.get("groups"):
            raise AssertionError("converge 应登记至少一个收拢组")
        first_ids = {g["id"] for g in data["groups"]}
        before_wts = {q.name for q in root.iterdir() if q.is_dir() and "-converge-" in q.name}

        # main 前进，复现真实漂移：旧收拢分支重新与 main 冲突。
        git(repo, "checkout", "-q", "main")
        (repo / "common.txt").write_text("M2\n", encoding="utf-8")
        (repo / "gen" / "f.json").write_text("vM2\n", encoding="utf-8")
        git(repo, "commit", "-qam", "main advances again")

        conv = kgctl(repo, trunk, "converge", "--go")
        if conv.returncode != 0:
            raise AssertionError(f"漂移后 converge 失败:\n{conv.stdout}\n{conv.stderr}")
        if "没有冲突分支" in conv.stdout:
            raise AssertionError(f"漂移后 fixture 没造出冲突:\n{conv.stdout}")
        matrix_cmd = kgctl(repo, trunk, "matrix")
        if matrix_cmd.returncode != 0 or "codex/converge-" in matrix_cmd.stdout:
            raise AssertionError(f"收拢分支仍被计入 matrix / 一屏:\n{matrix_cmd.stdout}")
        queue_cmd = kgctl(repo, trunk, "queue")
        if queue_cmd.returncode != 0 or "codex/converge-" in queue_cmd.stdout:
            raise AssertionError(f"收拢分支仍被计入 queue:\n{queue_cmd.stdout}")

        after_wts = {q.name for q in root.iterdir() if q.is_dir() and "-converge-" in q.name}
        if after_wts != before_wts:
            raise AssertionError(
                f"漂移后凭空多出收拢 worktree：before={before_wts} after={after_wts}")
        data2 = _json.loads(cj.read_text(encoding="utf-8"))
        now_ids = {g["id"] for g in data2["groups"]}
        if now_ids != first_ids:
            raise AssertionError(f"漂移后收拢 id 未粘住：{first_ids} -> {now_ids}")
        for g in data2["groups"]:
            for src in g.get("branches", []):
                if "/converge-" in src:
                    raise AssertionError(f"收拢分支被当成源分支写入组：{src}")
        matrix = _json.loads((repo / "ops" / "tasks" / "matrix.json").read_text(encoding="utf-8"))
        if any("/converge-" in r.get("branch", "") for r in matrix):
            raise AssertionError("收拢分支仍被写进 matrix / 状态扫描")
        for wt in [q for q in root.iterdir() if q.is_dir() and "-converge-" in q.name]:
            gd = run(["git", "-C", str(wt), "rev-parse", "--git-dir"]).stdout.strip()
            gdp = Path(gd) if os.path.isabs(gd) else (wt / gd)
            if (gdp / "MERGE_HEAD").exists():
                raise AssertionError(f"漂移收敛后残留半合并: {wt}")

        # 回归：孤儿收拢记录（id 已不再被算出来）里卡着的半合并必须被清掉，不能永久残留。
        orphan_branch = "codex/converge-deadbeef00"
        owt = root / "state-converge-deadbeef00"
        git(repo, "branch", orphan_branch, "main")
        git(repo, "worktree", "add", "-q", str(owt), orphan_branch)
        run(["git", "-C", str(owt), "merge", "--no-commit", "--no-ff", "codex/ig-a"], check=False)
        ogd = run(["git", "-C", str(owt), "rev-parse", "--git-dir"]).stdout.strip()
        ogdp = Path(ogd) if os.path.isabs(ogd) else (owt / ogd)
        if not (ogdp / "MERGE_HEAD").exists():
            raise AssertionError("fixture 没造出孤儿半合并")
        data3 = _json.loads(cj.read_text(encoding="utf-8"))
        data3["groups"].append({
            "id": "deadbeef00", "branch": orphan_branch, "worktree": str(owt),
            "branches": ["codex/ig-a"], "files": ["common.txt"], "status": "needs_resolution",
        })
        cj.write_text(_json.dumps(data3, ensure_ascii=False), encoding="utf-8")
        kgctl(repo, trunk, "converge", "--go")
        if (ogdp / "MERGE_HEAD").exists():
            raise AssertionError("孤儿收拢的残留半合并没有被清掉")

    print("selftest ok: 干净分支可入队；带冲突标记的分支被 queue 排除且 land 拒绝。")
    print("selftest ok: 冲突路径落在被 ignore 目录时，converge 不残留半合并且可重跑。")
    print("selftest ok: 收拢分支不被当源分支喂回收拢；main 漂移后 id 粘住；孤儿收拢的半合并被清掉。")
    for key, value in saved_env.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value



def test_replan():
    """replan 把一个真实的 needs_resolution 收拢组解散：标 replanned、删 worktree/分支，
    且后续 converge 不许把它重建。这是「过时大杂烩不再反复复活」的核心保证。"""
    import json as _json
    with tempfile.TemporaryDirectory(prefix="codex-autopilot-replan-") as tmp:
        root = Path(tmp)
        repo = root / "state"
        trunk = root / "state-trunk"
        repo.mkdir()
        (repo / "ops" / "tasks").mkdir(parents=True)
        (repo / "ops" / "truth").mkdir(parents=True)
        (repo / "ops" / "tasks" / "inbox.jsonl").write_text("", encoding="utf-8")
        for f in ("ledger", "progress", "decisions", "acceptance"):
            (repo / "ops" / "truth" / f"{f}.jsonl").write_text("", encoding="utf-8")
        (repo / "ops" / "truth" / "mainline.json").write_text("{}\n", encoding="utf-8")
        run(["git", "init", "-q", "-b", "main", str(repo)])
        git(repo, "config", "user.email", "selftest@example.invalid")
        git(repo, "config", "user.name", "Autopilot Selftest")
        (repo / "doc.txt").write_text("base\n", encoding="utf-8")
        git(repo, "add", "doc.txt")
        git(repo, "commit", "-q", "-m", "init")
        origin = root / "origin.git"
        run(["git", "init", "-q", "--bare", str(origin)])
        git(repo, "remote", "add", "origin", str(origin))
        git(repo, "push", "-q", "origin", "main")
        base = git(repo, "rev-parse", "HEAD").stdout.strip()

        # 两支抢同一个文件，各写不同内容，形成真实冲突族。
        for name, val in (("codex/rp-a", "A"), ("codex/rp-b", "B")):
            git(repo, "checkout", "-q", "-b", name, base)
            (repo / "doc.txt").write_text(val + "\n", encoding="utf-8")
            git(repo, "commit", "-qam", name)
        git(repo, "checkout", "-q", "main")
        (repo / "doc.txt").write_text("M\n", encoding="utf-8")
        git(repo, "commit", "-qam", "main advances")
        git(repo, "push", "-q", "origin", "main")

        conv = kgctl(repo, trunk, "converge", "--go")
        if "已收拢" not in conv.stdout:
            raise AssertionError(f"fixture 没造出可收拢的冲突组:\n{conv.stdout}")
        cj = repo / "ops" / "tasks" / "convergence.json"
        groups = _json.loads(cj.read_text(encoding="utf-8"))["groups"]
        grp = next(g for g in groups if g.get("status") == "needs_resolution")
        gid, gbr, gwt = grp["id"], grp["branch"], Path(grp["worktree"])

        rp = kgctl(repo, trunk, "replan", "--go")
        if rp.returncode != 0:
            raise AssertionError(f"replan --go 失败:\n{rp.stdout}\n{rp.stderr}")
        rec = next(g for g in _json.loads(cj.read_text(encoding="utf-8"))["groups"]
                   if g["id"] == gid)
        if rec.get("status") != "replanned":
            raise AssertionError(f"replan 未把组标为 replanned: {rec.get('status')}")
        if gwt.exists():
            raise AssertionError("replan 未清理超级合并 worktree")
        if run(["git", "-C", str(repo), "rev-parse", "--verify", gbr],
               check=False).returncode == 0:
            raise AssertionError("replan 未删除超级合并分支")

        # 关键：成员仍在冲突，converge 会重新算出同 id 的组，但必须跳过、不重建。
        conv2 = kgctl(repo, trunk, "converge", "--go")
        if "已 replan" not in conv2.stdout:
            raise AssertionError(f"converge 没有跳过已 replan 的组:\n{conv2.stdout}")
        if run(["git", "-C", str(repo), "rev-parse", "--verify", gbr],
               check=False).returncode == 0:
            raise AssertionError("已 replan 的组被 converge 重建了")
    print("selftest ok: replan 解散超级合并组后不复活，worktree/分支被清理。")


def test_resolve():
    """resolve 把一条真冲突分支拆成独立、可验收的单任务。

    锁住四件事：
      * 预演不建树；`--go` 才在 origin/main 上开 resolve worktree，把源分支合进来，
        非确定性冲突保留 marker 交给 agent，main 与源分支都不动；
      * `--finish` 走的就是 land 的同一道门禁：解干净才落盘并回收 worktree；
      * 拆出来的容器分支（codex/resolve-*）不许被 scan/matrix/queue 当成源分支回收；
      * append-only 的 .jsonl 冲突走确定性行级并集，直接落盘、两端记录都保住。
    """
    import json as _json
    with tempfile.TemporaryDirectory(prefix="codex-autopilot-resolve-") as tmp:
        root = Path(tmp)
        previous_id_root = os.environ.get("KG_TRUTH_ID_STATE_ROOT")
        os.environ["KG_TRUTH_ID_STATE_ROOT"] = str(root / "truth-ids")
        try:
            _test_resolve(root)
        finally:
            if previous_id_root is None:
                os.environ.pop("KG_TRUTH_ID_STATE_ROOT", None)
            else:
                os.environ["KG_TRUTH_ID_STATE_ROOT"] = previous_id_root

    print("selftest ok: resolve 拆冲突为单任务、保留 marker、走门禁落盘并回收；容器不被当源分支。")
    print("selftest ok: resolve --abandon 清容器且源分支不动；append-only JSONL 确定性并集落盘。")
    print("selftest ok: KG_RESOLVE_SKIP 让守护进程跳过已判定的冲突分支，不重复拆。")


def _test_resolve(root):
        import json as _json
        repo = root / "state"
        trunk = root / "state-trunk"
        repo.mkdir()
        (repo / "ops" / "tasks").mkdir(parents=True)
        (repo / "ops" / "truth").mkdir(parents=True)
        (repo / "ops" / "tasks" / "inbox.jsonl").write_text("", encoding="utf-8")
        for f in ("ledger", "progress", "decisions", "acceptance"):
            (repo / "ops" / "truth" / f"{f}.jsonl").write_text("", encoding="utf-8")
        (repo / "ops" / "truth" / "mainline.json").write_text("{}\n", encoding="utf-8")
        # 编排逻辑的测试不测前端构建：关掉门禁，否则 land 会去找不存在的 frontend。
        (repo / "ops" / "central.config.json").write_text(
            _json.dumps({"build": {"cmd": "", "cwd": "."}}), encoding="utf-8")
        run(["git", "init", "-q", "-b", "main", str(repo)])
        git(repo, "config", "user.email", "selftest@example.invalid")
        git(repo, "config", "user.name", "Autopilot Selftest")
        (repo / "doc.txt").write_text("base\n", encoding="utf-8")
        (repo / "data.jsonl").write_text("base\n", encoding="utf-8")
        git(repo, "add", "doc.txt", "data.jsonl")
        git(repo, "commit", "-q", "-m", "init")
        origin = root / "origin.git"
        run(["git", "init", "-q", "--bare", str(origin)])
        git(repo, "remote", "add", "origin", str(origin))
        git(repo, "push", "-q", "origin", "main")
        base = git(repo, "rev-parse", "HEAD").stdout.strip()

        # 一条抢 doc.txt 的真冲突分支：改同一文件的不同内容，语义冲突必须人/agent 解。
        git(repo, "checkout", "-q", "-b", "codex/light", base)
        (repo / "doc.txt").write_text("light\n", encoding="utf-8")
        git(repo, "commit", "-qam", "codex/light")
        git(repo, "checkout", "-q", "main")
        (repo / "doc.txt").write_text("mainline\n", encoding="utf-8")
        git(repo, "commit", "-qam", "main advances")
        git(repo, "push", "-q", "origin", "main")

        main_before = git(repo, "rev-parse", "main").stdout.strip()
        light_before = git(repo, "rev-parse", "codex/light").stdout.strip()

        plan = kgctl(repo, trunk, "resolve", "--auto")
        if plan.returncode != 0 or "--go" not in plan.stdout:
            raise AssertionError(f"resolve 预演没给出 --go 提示:\n{plan.stdout}\n{plan.stderr}")
        if any(q.is_dir() and "-resolve-" in q.name for q in root.iterdir()):
            raise AssertionError("resolve 预演就建了 worktree")

        go = kgctl(repo, trunk, "resolve", "--auto", "--go")
        if "outcome=needs_agent" not in (go.stdout + go.stderr):
            raise AssertionError(f"resolve --go 没给出 needs_agent:\n{go.stdout}\n{go.stderr}")
        wt = root / "state-resolve-light"
        if not wt.is_dir():
            raise AssertionError(f"resolve 没有建出 worktree {wt}:\n{go.stdout}")
        if git(repo, "rev-parse", "main").stdout.strip() != main_before:
            raise AssertionError("resolve 把 main 弄动了")
        if git(repo, "rev-parse", "codex/light").stdout.strip() != light_before:
            raise AssertionError("resolve 把源分支弄动了")
        rec = next(t for t in _json.loads((repo / "ops" / "tasks" / "resolve.json").read_text(
            encoding="utf-8"))["tasks"] if t["slug"] == "light")
        if rec.get("status") != "needs_agent" or rec.get("branch") != "codex/light":
            raise AssertionError(f"resolve 任务登记不对: {rec}")

        # 容器分支不许被当成源分支回收：matrix / queue / 状态扫描都不该出现它。
        matrix = kgctl(repo, trunk, "matrix")
        if "codex/resolve-" in matrix.stdout:
            raise AssertionError(f"matrix 把 resolve 容器当源分支:\n{matrix.stdout}")
        queue = kgctl(repo, trunk, "queue")
        if "codex/resolve-" in queue.stdout:
            raise AssertionError(f"queue 把 resolve 容器当源分支:\n{queue.stdout}")
        rows = _json.loads((repo / "ops" / "tasks" / "matrix.json").read_text(encoding="utf-8"))
        if any("/resolve-" in r.get("branch", "") for r in rows):
            raise AssertionError("resolve 容器被写进 matrix / 状态扫描")

        # 已在解的源分支不会被重复拆任务（此时没有别的候选）。
        again = kgctl(repo, trunk, "resolve", "--auto", "--go")
        if "outcome=needs_agent" in (again.stdout + again.stderr):
            raise AssertionError(f"resolve 重复拆了同一源分支:\n{again.stdout}")

        # agent 解掉 marker、显式提交，再 finish。
        (wt / "doc.txt").write_text("light\nmainline\n", encoding="utf-8")
        git(wt, "add", "doc.txt")
        git(wt, "commit", "-q", "-m", "resolve: keep both intents in doc.txt")

        finish = kgctl(repo, trunk, "resolve", "--finish", "light", "--go")
        if "outcome=landed" not in (finish.stdout + finish.stderr):
            raise AssertionError(f"resolve --finish 没有落盘:\n{finish.stdout}\n{finish.stderr}")
        if git(repo, "rev-parse", "main").stdout.strip() == main_before:
            raise AssertionError("resolve --finish 没有推进 main")
        if wt.exists():
            raise AssertionError("resolve --finish 没有回收 worktree")
        if git(repo, "rev-parse", "codex/light").stdout.strip() != light_before:
            raise AssertionError("落盘动了源分支")
        landed_doc = git(repo, "show", "main:doc.txt").stdout
        if "light" not in landed_doc or "mainline" not in landed_doc:
            raise AssertionError(f"落盘内容不对: {landed_doc!r}")
        rec = next(t for t in _json.loads((repo / "ops" / "tasks" / "resolve.json").read_text(
            encoding="utf-8"))["tasks"] if t["slug"] == "light")
        if rec.get("status") != "landed":
            raise AssertionError(f"落盘后任务未标 landed: {rec.get('status')}")

        # 历史残留：同一源分支早期留下的 needs_agent 与后面的 landed 并存。已落盘的分支
        # 不能再被当成开放任务、也不能被自动重拆。
        data = _json.loads((repo / "ops" / "tasks" / "resolve.json").read_text(encoding="utf-8"))
        data["tasks"].append({"slug": "light-stale", "branch": "codex/light",
                              "resolve_branch": "codex/resolve-light", "worktree": str(wt),
                              "status": "needs_agent", "updated": "2000-01-01 00:00:00"})
        data["tasks"].append({"slug": "light", "branch": "codex/light-stale-branch",
                              "resolve_branch": "codex/resolve-light-stale", "worktree": str(wt),
                              "status": "gate_fail", "updated": "1999-01-01 00:00:00"})
        (repo / "ops" / "tasks" / "resolve.json").write_text(
            _json.dumps(data, ensure_ascii=False), encoding="utf-8")
        listed = kgctl(repo, trunk, "resolve", "--list")
        if ("light-stale" in listed.stdout
                or "[needs_agent] light " in listed.stdout
                or "[gate_fail] light " in listed.stdout):
            raise AssertionError(f"已落盘分支仍被列成开放任务:\n{listed.stdout}")
        # codex/light 已进 main（不再是冲突分支），landed 记录应直接挡住重拆。
        landed_again = kgctl(repo, trunk, "resolve", "codex/light", "--go")
        if "已经 resolve 落盘过" not in landed_again.stdout:
            raise AssertionError(f"landed 的源分支没被挡住重拆:\n{landed_again.stdout}")

        # --abandon：清容器、源分支原样不动。用一次性 worktree 造分支，避免动状态根检出
        # （land 用 update-ref 推进 main，状态根工作区会与 HEAD 脱节，不该再 checkout）。
        mkw = root / "mk-second"
        git(repo, "worktree", "add", "-q", "-b", "codex/second", str(mkw), base)
        (mkw / "doc.txt").write_text("second\n", encoding="utf-8")
        git(mkw, "add", "doc.txt")
        git(mkw, "commit", "-q", "-m", "codex/second")
        git(repo, "worktree", "remove", "--force", str(mkw))
        go2 = kgctl(repo, trunk, "resolve", "codex/second", "--go")
        if "outcome=needs_agent" not in (go2.stdout + go2.stderr):
            raise AssertionError(f"resolve codex/second 没建出任务:\n{go2.stdout}\n{go2.stderr}")
        wt2 = root / "state-resolve-second"
        if not wt2.is_dir():
            raise AssertionError("第二条 resolve 没建出 worktree")
        second_before = git(repo, "rev-parse", "codex/second").stdout.strip()
        ab = kgctl(repo, trunk, "resolve", "--abandon", "second", "--go")
        if ab.returncode != 0 or "已放弃" not in ab.stdout:
            raise AssertionError(f"resolve --abandon 失败:\n{ab.stdout}\n{ab.stderr}")
        if wt2.exists():
            raise AssertionError("resolve --abandon 没清 worktree")
        if run(["git", "-C", str(repo), "rev-parse", "--verify", "codex/resolve-second"],
               check=False).returncode == 0:
            raise AssertionError("resolve --abandon 没删容器分支")
        if git(repo, "rev-parse", "codex/second").stdout.strip() != second_before:
            raise AssertionError("resolve --abandon 动了源分支")

        # append-only 的 .jsonl 冲突：确定性行级并集，直接落盘、两端记录都保住。
        mka = root / "mk-append"
        git(repo, "worktree", "add", "-q", "-b", "codex/append", str(mka), "main")
        (mka / "data.jsonl").write_text("base\nappend\n", encoding="utf-8")
        git(mka, "add", "data.jsonl")
        git(mka, "commit", "-q", "-m", "codex/append")
        git(repo, "worktree", "remove", "--force", str(mka))
        # 让 main 也改 data.jsonl，才构成真冲突（否则 append 只是快进）。
        mkm = root / "mk-main"
        git(repo, "worktree", "add", "-q", "--detach", str(mkm), "main")
        (mkm / "data.jsonl").write_text("base\nmainline\n", encoding="utf-8")
        git(mkm, "add", "data.jsonl")
        git(mkm, "commit", "-q", "-m", "main edits data.jsonl")
        new_main = git(mkm, "rev-parse", "HEAD").stdout.strip()
        git(repo, "worktree", "remove", "--force", str(mkm))
        git(repo, "update-ref", "refs/heads/main", new_main)
        git(repo, "push", "-q", "origin", "main")
        ap = kgctl(repo, trunk, "resolve", "codex/append", "--go")
        if "outcome=landed" not in (ap.stdout + ap.stderr):
            raise AssertionError(f"append-only JSONL 没自动并集落盘:\n{ap.stdout}\n{ap.stderr}")
        merged = git(repo, "show", "main:data.jsonl").stdout
        if "append" not in merged or "mainline" not in merged:
            raise AssertionError(f"JSONL 行级并集丢了记录: {merged!r}")

        # KG_RESOLVE_SKIP：守护进程用它跳过「拆不动 / 门禁没过」的分支，不许反复拆同一条。
        mks = root / "mk-skip"
        git(repo, "worktree", "add", "-q", "-b", "codex/skipme", str(mks), base)
        (mks / "doc.txt").write_text("skipme\n", encoding="utf-8")
        git(mks, "add", "doc.txt")
        git(mks, "commit", "-q", "-m", "codex/skipme")
        git(repo, "worktree", "remove", "--force", str(mks))
        skipped = kgctl(repo, trunk, "resolve", "--auto", "--go",
                        extra_env={"KG_RESOLVE_SKIP": "codex/skipme"})
        if "RESOLVE_RESULT branch=codex/skipme" in (skipped.stdout + skipped.stderr):
            raise AssertionError(f"KG_RESOLVE_SKIP 没跳过指定分支:\n{skipped.stdout}")
        if (root / "state-resolve-skipme").exists():
            raise AssertionError("KG_RESOLVE_SKIP 还是建了 worktree")


def test_resolve_gate_failure_surfaces_stderr():
    """land 把真实失败写在 stderr 时，resolve 任务不能再留下空门禁结果。"""
    from unittest import mock

    with tempfile.TemporaryDirectory(prefix="kgctl-stderr-surface-") as tmp:
        state = Path(tmp) / "state"
        _make_state_root(state)
        (state / "ops" / "central.config.json").write_text("{}\n", encoding="utf-8")
        if str(OPS) not in sys.path:
            sys.path.insert(0, str(OPS))
        with mock.patch.dict(os.environ, {
            "KG_REPO": str(state),
            "KG_TRUNK": str(Path(tmp) / "trunk"),
        }):
            spec = spec_from_file_location("kgctl_under_test", KGCTL)
            kgctl_module = module_from_spec(spec)
            spec.loader.exec_module(kgctl_module)
            rec = {
                "slug": "stderr-surface",
                "branch": "codex/stderr-surface",
                "resolve_branch": "codex/resolve-stderr-surface",
                "worktree": str(Path(tmp) / "wt"),
            }
            real_run = kgctl_module.proc_run
            real_write_record = kgctl_module._write_resolve_record
            real_write_task_md = kgctl_module._write_resolve_task_md
            stdout = StringIO()
            try:
                kgctl_module.proc_run = lambda *args, **kwargs: subprocess.CompletedProcess(
                    args=args[0],
                    returncode=1,
                    stdout="partial land output\n",
                    stderr="fatal: another land operation owns the lock\n",
                )
                kgctl_module._write_resolve_record = lambda record: None
                kgctl_module._write_resolve_task_md = lambda record: None
                with redirect_stdout(stdout):
                    kgctl_module._resolve_land(rec, Path(rec["worktree"]))
            finally:
                kgctl_module.proc_run = real_run
                kgctl_module._write_resolve_record = real_write_record
                kgctl_module._write_resolve_task_md = real_write_task_md

            combined = stdout.getvalue() + rec.get("gate_output", "")
            if rec.get("status") != "gate_fail":
                raise AssertionError(f"模拟失败后状态不对: {rec.get('status')}")
            for expected in ("partial land output",
                             "fatal: another land operation owns the lock"):
                if expected not in combined:
                    raise AssertionError(
                        f"resolve 门禁结果漏掉 {expected!r}: {combined!r}")

    print("selftest ok: resolve 落盘失败会同时保留 stdout/stderr，不再留下空门禁原因。")


def test_reset_trunk_truth_conflict():
    """锁住 reset_trunk_head 的回归：失败 land 在主干工作树留下「纯真相层」提交后，
    origin/main 又前进了同一批真相文件（别的 land 更新了 PROJECT_STATUS / inbox.jsonl）。

    旧实现直接在主干工作树 `git merge origin/main`，一冲突就 `sys.exit(1)`：于是这一次
    落盘、以及之后每一次落盘，都被上一次失败留下的真相提交永久锁死。这里要求下一次
    land 必须能把真相层并到 origin/main 之上（JSONL 行级并集、生成视图以远端为底），
    并正常推进 main——只要出现「已放弃」或没有「main 推进」就算回归。
    """
    import json as _json
    with tempfile.TemporaryDirectory(prefix="codex-autopilot-trunk-reset-") as tmp:
        root = Path(tmp)
        repo = root / "state"
        trunk = root / "state-trunk"
        repo.mkdir()
        (repo / "ops" / "tasks").mkdir(parents=True)
        (repo / "ops" / "truth").mkdir(parents=True)
        (repo / "docs").mkdir(parents=True)
        (repo / "ops" / "tasks" / "inbox.jsonl").write_text("", encoding="utf-8")
        for f in ("ledger", "progress", "decisions", "acceptance"):
            (repo / "ops" / "truth" / f"{f}.jsonl").write_text("", encoding="utf-8")
        (repo / "ops" / "truth" / "mainline.json").write_text("{}\n", encoding="utf-8")
        (repo / "docs" / "PROJECT_STATUS.md").write_text("# status\n\nbase\n", encoding="utf-8")
        # 编排逻辑不测前端构建：关掉门禁，否则 land 会去找不存在的 frontend。
        (repo / "ops" / "central.config.json").write_text(
            _json.dumps({"build": {"cmd": "", "cwd": "."}}), encoding="utf-8")
        run(["git", "init", "-q", "-b", "main", str(repo)])
        git(repo, "config", "user.email", "selftest@example.invalid")
        git(repo, "config", "user.name", "Autopilot Selftest")
        git(repo, "add", ".")
        git(repo, "commit", "-q", "-m", "init")
        origin = root / "origin.git"
        run(["git", "init", "-q", "--bare", str(origin)])
        git(repo, "remote", "add", "origin", str(origin))
        git(repo, "push", "-q", "origin", "main")
        base = git(repo, "rev-parse", "HEAD").stdout.strip()

        # 主干工作树留下一条「纯真相层」提交，模拟上一次 land 失败的残留。
        git(repo, "worktree", "add", "-q", "--detach", str(trunk), "main")
        (trunk / "docs" / "PROJECT_STATUS.md").write_text("# status\n\ntrunk-residue\n",
                                                          encoding="utf-8")
        (trunk / "ops" / "tasks" / "inbox.jsonl").write_text(
            '{"id":"trunk-residue"}\n', encoding="utf-8")
        git(trunk, "add", ".")
        git(trunk, "commit", "-q", "-m", "chore(truth): failed land residue")

        # origin/main 前进：改了同一批真相文件的不同内容，构成真相层冲突。
        (repo / "docs" / "PROJECT_STATUS.md").write_text("# status\n\norigin\n", encoding="utf-8")
        (repo / "ops" / "tasks" / "inbox.jsonl").write_text(
            '{"id":"origin-line"}\n', encoding="utf-8")
        git(repo, "commit", "-qam", "advance origin truth")
        git(repo, "push", "-q", "origin", "main")

        # 一条只剩干净代码、和真相层无关的分支等着落盘。
        mkc = root / "mk-clean"
        git(repo, "worktree", "add", "-q", "-b", "codex/clean", str(mkc), base)
        (mkc / "clean.txt").write_text("clean\n", encoding="utf-8")
        git(mkc, "add", "clean.txt")
        git(mkc, "commit", "-q", "-m", "codex/clean")
        git(repo, "worktree", "remove", "--force", str(mkc))

        main_before = git(repo, "rev-parse", "main").stdout.strip()
        landed = kgctl(repo, trunk, "land", "codex/clean")
        out = landed.stdout + landed.stderr
        if landed.returncode != 0 or "已放弃" in out:
            raise AssertionError(f"真相层残留把后续 land 锁死了:\n{out}")
        if "main 推进" not in out:
            raise AssertionError(f"land 没有推进 main:\n{out}")
        if git(repo, "rev-parse", "main").stdout.strip() == main_before:
            raise AssertionError("land 报成功但 main 引用没动")
        if git(repo, "show", "main:clean.txt").stdout.strip() != "clean":
            raise AssertionError("干净分支的代码没进 main")
        status_md = git(repo, "show", "main:docs/PROJECT_STATUS.md").stdout
        if "trunk-residue" in status_md:
            raise AssertionError(f"真相层残留没被远端覆盖: {status_md!r}")

    print("selftest ok: 失败 land 留下的真相层残留不再锁死后续落盘，JSONL 并集、main 正常推进。")


def test_sync_trunk_truth_failclosed_non_truth():
    """锁住 tick/sync 的回归：主干工作树带非真相层改动时，真相同步必须放弃提交。

    旧实现只把 TRUTH_PATHS 显式 add，但如果同一棵树里已经有大量代码/测试改动，
    `git commit` 仍会把索引里那些非真相文件一起卷进 `chore(truth)`。这里构造
    「真相文件 + 代码文件同时脏」的共享检出场景，要求 sync_trunk_truth 返回 False、
    不产生 chore(truth) 提交、非真相文件继续留在工作区。
    """
    import importlib
    with tempfile.TemporaryDirectory(prefix="codex-autopilot-truth-sync-failclosed-") as tmp:
        root = Path(tmp)
        repo = root / "state"
        trunk = root / "state-trunk"
        repo.mkdir()
        (repo / "ops" / "tasks").mkdir(parents=True)
        (repo / "ops" / "truth").mkdir(parents=True)
        (repo / "ops" / "tasks" / "inbox.jsonl").write_text("", encoding="utf-8")
        for f in ("ledger", "progress", "decisions", "acceptance"):
            (repo / "ops" / "truth" / f"{f}.jsonl").write_text("", encoding="utf-8")
        (repo / "ops" / "truth" / "mainline.json").write_text("{}\n", encoding="utf-8")
        (repo / "docs").mkdir(parents=True)
        (repo / "docs" / "PROJECT_STATUS.md").write_text("# status\n\nbase\n", encoding="utf-8")
        (repo / "ops" / "central.config.json").write_text(
            json.dumps({"build": {"cmd": "", "cwd": "."}}), encoding="utf-8")
        run(["git", "init", "-q", "-b", "main", str(repo)])
        git(repo, "config", "user.email", "selftest@example.invalid")
        git(repo, "config", "user.name", "Autopilot Selftest")
        git(repo, "add", ".")
        git(repo, "commit", "-q", "-m", "init")
        git(repo, "worktree", "add", "-q", "--detach", str(trunk), "main")

        # 共享检出同时存在真相层改动和代码改动。
        (trunk / "docs" / "PROJECT_STATUS.md").write_text("# status\n\nnew-truth\n", encoding="utf-8")
        (trunk / "backend" / "src" / "app.ts").parent.mkdir(parents=True, exist_ok=True)
        (trunk / "backend" / "src" / "app.ts").write_text("export const x = 1;\n", encoding="utf-8")
        git(trunk, "add", "backend/src/app.ts")

        before = git(trunk, "rev-parse", "HEAD").stdout.strip()
        sys.path.insert(0, str(OPS))
        os.environ["KG_REPO"] = str(repo)
        os.environ["KG_TRUNK"] = str(trunk)
        os.environ.pop("KG_TICK_LIGHT", None)
        import kgctl
        importlib.reload(kgctl)
        ok = kgctl.sync_trunk_truth(trunk, "sync from tick")
        if ok:
            raise AssertionError("非真相层改动存在时 sync_trunk_truth 仍提交了")
        after = git(trunk, "rev-parse", "HEAD").stdout.strip()
        if after != before:
            raise AssertionError(f"sync_trunk_truth 产生了提交: {before} -> {after}")
        status = git(trunk, "status", "--porcelain").stdout
        if "backend/src/app.ts" not in status:
            raise AssertionError("非真相层改动被 sync_trunk_truth 吞掉或清掉")
        if "docs/PROJECT_STATUS.md" not in status:
            raise AssertionError("真相层改动被 sync_trunk_truth 吞掉或清掉")
    print("selftest ok: 工作树夹带代码改动时，真相同步 fail-closed 不吞文件、不产生 chore(truth) 提交。")


def test_publish_lock_and_origin_containment():
    """锁住并发发布故障：land 与真相推送不能同时持有发布权，成功必须由远端祖先证明。"""
    import importlib
    with tempfile.TemporaryDirectory(prefix="codex-autopilot-publish-lock-") as tmp:
        root = Path(tmp)
        repo = root / "state"
        repo.mkdir()
        (repo / "ops" / "tasks").mkdir(parents=True)
        (repo / "ops" / "truth").mkdir(parents=True)
        run(["git", "init", "-q", "-b", "main", str(repo)])
        git(repo, "config", "user.email", "selftest@example.invalid")
        git(repo, "config", "user.name", "Autopilot Selftest")
        (repo / "app.txt").write_text("base\n", encoding="utf-8")
        git(repo, "add", "app.txt")
        git(repo, "commit", "-q", "-m", "init")
        origin = root / "origin.git"
        run(["git", "init", "-q", "--bare", str(origin)])
        git(repo, "remote", "add", "origin", str(origin))
        git(repo, "push", "-q", "origin", "main")
        git(repo, "fetch", "-q", "origin", "main")

        sys.path.insert(0, str(OPS))
        saved_repo = os.environ.get("KG_REPO")
        saved_trunk = os.environ.get("KG_TRUNK")
        os.environ["KG_REPO"] = str(repo)
        os.environ["KG_TRUNK"] = str(root / "unused-trunk")
        import kgctl
        importlib.reload(kgctl)
        real_lock = kgctl.LOCK
        real_push = kgctl._push_truth_state_locked
        kgctl.LOCK = root / "publish.lock"
        calls = []
        kgctl._push_truth_state_locked = lambda: calls.append("truth")
        try:
            assert kgctl._acquire_lock("land")
            kgctl.push_truth_state()
            if calls:
                raise AssertionError("land 持锁时真相推送仍进入了发布临界区")
            kgctl._release_lock()
            kgctl.push_truth_state()
            if calls != ["truth"]:
                raise AssertionError(f"无锁时真相推送没有执行: {calls}")
            if kgctl.LOCK.exists():
                raise AssertionError("真相推送结束后没有释放发布锁")

            (repo / "app.txt").write_text("landed\n", encoding="utf-8")
            git(repo, "commit", "-qam", "landed")
            landed = git(repo, "rev-parse", "HEAD").stdout.strip()
            if kgctl._origin_contains(landed):
                raise AssertionError("未推送的本地提交被误判为已在 origin/main")
            git(repo, "push", "-q", "origin", "main")
            git(repo, "fetch", "-q", "origin", "main")
            if not kgctl._origin_contains(landed):
                raise AssertionError("已推送提交没有被 origin/main 祖先检查确认")
        finally:
            kgctl._push_truth_state_locked = real_push
            kgctl.LOCK = real_lock
            if saved_repo is None:
                os.environ.pop("KG_REPO", None)
            else:
                os.environ["KG_REPO"] = saved_repo
            if saved_trunk is None:
                os.environ.pop("KG_TRUNK", None)
            else:
                os.environ["KG_TRUNK"] = saved_trunk

    print("selftest ok: land/真相推送发布锁互斥，且只有 origin/main 祖先校验通过才算落盘。")


def test_stale_lock_selfheals_and_never_deletes_others():
    """僵死锁必须自愈；且任何路径都不许删掉别人的锁。

    真实踩到的坑（2026-10-27）：`.git/kgctl-land.lock` 里写着 `71714 supersede`，
    而 71714 早就死了。僵死隔离机制本身是好的，但 supersede / converge / replan
    三条路径用的是 `LOCK.write_text(...)` + `finally: LOCK.unlink()`：
      * 「探活 → 写文件」之间没有原子性，两个进程可以同时通过探活；
      * `unlink()` 不核对 pid，会把**别人正持有的锁**删掉，落盘开始互相踩。
    这条门禁把三件事一起锁住：死锁自愈、活锁不被误删、隔离出来的证据不会无限堆。
    """
    import importlib
    import time as _t

    sys.path.insert(0, str(OPS))
    tmp = Path(tempfile.mkdtemp(prefix="kg-lock-"))
    # kgctl 导入时就会解析编排状态根并 sys.exit；必须在 reload 之前把 KG_REPO
    # 指到一个「看起来像状态根」的临时目录，否则本用例会吃上一个用例留下的
    # 已删除临时路径，报「找不到编排状态根」——那不是锁的问题，却会让门禁红。
    state = tmp / "state"
    (state / "ops" / "tasks").mkdir(parents=True)
    (state / "ops" / "truth").mkdir(parents=True)
    _saved_repo = os.environ.get("KG_REPO")
    os.environ["KG_REPO"] = str(state)
    os.environ.setdefault("KG_TRUNK", str(tmp / "unused-trunk"))
    import kgctl
    importlib.reload(kgctl)

    real = kgctl.LOCK
    kgctl.LOCK = tmp / "kgctl-land.lock"
    try:
        # 1) 一个确定已死的 pid：必须被判为不阻塞，并把锁挪成证据。
        dead_pid = 999999999
        kgctl.LOCK.write_text(f"{dead_pid} supersede\n", encoding="utf-8")
        assert kgctl._lock_blocked() is False, "持有者已死却被当成有人在做"
        assert not kgctl.LOCK.exists(), "僵死锁没有被隔离，仍会挡住整个舰队"
        assert list(tmp.glob("kgctl-land.lock.stale-*")), "隔离时没有留下证据文件"

        # 2) 自己的进程是活的：必须判为阻塞，且不许被别人顺手删掉。
        kgctl.LOCK.write_text(f"{os.getpid()} converge\n", encoding="utf-8")
        assert kgctl._lock_blocked() is True, "活锁必须挡住第二个进程"
        saved = kgctl.LOCK.read_text(encoding="utf-8")
        # 模拟「另一个进程」调用释放：把 getpid 换成别的值，它不该删除。
        import unittest.mock as _mock
        with _mock.patch.object(kgctl.os, "getpid", return_value=os.getpid() + 1):
            kgctl._release_lock()
        assert kgctl.LOCK.exists(), "非持有者把别人的锁删掉了——落盘会开始互相踩"
        assert kgctl.LOCK.read_text(encoding="utf-8") == saved

        # 3) 隔离证据不许无限堆：超过 keep 条就把旧的清掉。
        for i in range(12):
            f = tmp / f"kgctl-land.lock.stale-{1000 + i}"
            f.write_text("x\n", encoding="utf-8")
            _t.sleep(0.002)
        kgctl._prune_stale_locks(keep=5)
        left = sorted(tmp.glob("kgctl-land.lock.stale-*"))
        assert len(left) == 5, f"僵死锁证据没有按 keep 剪枝，还剩 {len(left)} 条"

        # 4) 可执行代码里只剩 _release_lock 一处 unlink（且它核对 pid）。
        #    文档字符串里提到 `finally: LOCK.unlink()` 是解释历史 bug，不算。
        import ast as _ast
        tree = _ast.parse((OPS / "kgctl.py").read_text(encoding="utf-8"))
        unlinks = []
        for node in _ast.walk(tree):
            if isinstance(node, _ast.Call) and isinstance(node.func, _ast.Attribute) \
                    and node.func.attr == "unlink" \
                    and isinstance(node.func.value, _ast.Name) \
                    and node.func.value.id == "LOCK":
                unlinks.append(node.lineno)
        assert len(unlinks) == 1, (
            f"有 {len(unlinks)} 处不核对 pid 的 LOCK.unlink()（行 {unlinks}），"
            "应当只剩 _release_lock 里那一处")
    finally:
        kgctl.LOCK = real
        if _saved_repo is None:
            os.environ.pop("KG_REPO", None)
        else:
            os.environ["KG_REPO"] = _saved_repo
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)
    print("selftest ok: 僵死锁自愈、活锁不被误删、隔离证据按 keep 剪枝。")


def test_daemon_lock_rejects_reused_pid():
    """守护锁里的 pid 被别的进程复用时，必须按陈旧锁回收。

    2026-11-29 真机现场：陈旧锁写着 pid 828，828 已被 ToDesk 复用。旧判据只看
    kill(pid, 0)，launchd 每轮误判「已有实例」并以 exit 1 退出，product_eval
    因此长期显示「守护未运行」。这里同时锁住两边：外来进程复用 pid 不许挡住
    新守护；真正的 central_daemon.py --loop 仍必须让位，不能被误删。
    """
    import importlib
    import subprocess
    import sys
    import tempfile
    from pathlib import Path
    from unittest import mock

    ops = Path(__file__).resolve().parent
    if str(ops) not in sys.path:
        sys.path.insert(0, str(ops))
    import central_daemon
    importlib.reload(central_daemon)

    foreign_pid = 828 if os.getpid() != 828 else 999999
    with tempfile.TemporaryDirectory(prefix="autopilot-daemon-lock-") as tmp:
        runtime = Path(tmp)
        lock = runtime / "daemon.lock"
        saved_runtime, saved_lock = central_daemon.RUNTIME, central_daemon.DAEMON_LOCK
        try:
            central_daemon.RUNTIME = runtime
            central_daemon.DAEMON_LOCK = lock
            lock.write_text(f"{foreign_pid} 2026-11-29 14:26:36\n", encoding="utf-8")
            with mock.patch.object(central_daemon, "_pid_alive", return_value=True), \
                 mock.patch.object(central_daemon, "proc_run", return_value=(
                     subprocess.CompletedProcess(
                         ["ps"], 0,
                         "/Applications/ToDesk.app/Contents/MacOS/ToDesk_Session_Proxy\n",
                         ""))):
                if central_daemon._lock_owner_alive():
                    raise AssertionError("复用 pid 的外来进程被当成 autopilot 守护")
                if not central_daemon.acquire_lock():
                    raise AssertionError("陈旧锁没被回收，新守护永远起不来")
                if lock.read_text(encoding="utf-8").split()[0] != str(os.getpid()):
                    raise AssertionError("新守护没有把锁改写为自己的 pid")

                lock.write_text(f"{foreign_pid} 2026-11-29 14:26:36\n", encoding="utf-8")
                daemon_cmd = (
                    f"/opt/homebrew/opt/python@3.14/bin/python3.14 "
                    f"{ops / 'central_daemon.py'} --loop --interval 15 --max-land 3\n")
                with mock.patch.object(central_daemon, "proc_run", return_value=(
                        subprocess.CompletedProcess(["ps"], 0, daemon_cmd, ""))):
                    if not central_daemon._lock_owner_alive():
                        raise AssertionError("真正的守护锁被误判为陈旧")
                    before = lock.read_text(encoding="utf-8")
                    if central_daemon.acquire_lock():
                        raise AssertionError("活守护的锁被第二个实例抢占")
                    if lock.read_text(encoding="utf-8") != before:
                        raise AssertionError("活守护的锁被改写")
        finally:
            central_daemon.RUNTIME = saved_runtime
            central_daemon.DAEMON_LOCK = saved_lock
    print("selftest ok: 复用 pid 的陈旧守护锁会自愈，活守护的锁不会被抢占。")


def test_remote_benchmark_pollution_failclosed():
    """锁住稳定基线保护的运行入口：远端 origin/main 的 36 题报告被伪快照覆盖时，
    tick/intake 必须 fail-closed，不能把伪快照写回本地真实基线，也不能继续推送。
    """
    import hashlib as _hashlib
    REAL_HASH = "a9e242bff237e3836484776640ce751e9470948e976bc1f4c795401d6767050f"
    with tempfile.TemporaryDirectory(prefix="codex-autopilot-benchmark-pollution-") as tmp:
        root = Path(tmp)
        repo = root / "state"
        trunk = root / "state-trunk"
        repo.mkdir()
        (repo / "ops" / "tasks").mkdir(parents=True)
        (repo / "ops" / "truth").mkdir(parents=True)
        (repo / "docs").mkdir(parents=True)
        (repo / "ops" / "tasks" / "inbox.jsonl").write_text("", encoding="utf-8")
        for f in ("ledger", "progress", "decisions", "acceptance"):
            (repo / "ops" / "truth" / f"{f}.jsonl").write_text("", encoding="utf-8")
        (repo / "ops" / "truth" / "mainline.json").write_text("{}\n", encoding="utf-8")
        (repo / "docs" / "PROJECT_STATUS.md").write_text("# status\n\nbase\n", encoding="utf-8")
        (repo / "ops" / "central.config.json").write_text(
            json.dumps({"build": {"cmd": "", "cwd": "."}}), encoding="utf-8")
        fixture = OPS / "selftest_fixtures" / "benchmark-contract-report.json"
        if not fixture.exists():
            raise AssertionError("真实 36 题基线 fixture 缺失")
        real_bytes = fixture.read_bytes()
        if _hashlib.sha256(real_bytes).hexdigest() != REAL_HASH:
            raise AssertionError("自测基线 fixture 与真实基线常量不一致")
        (repo / "ops" / "truth" / "benchmark-contract-report.json").write_bytes(real_bytes)
        run(["git", "init", "-q", "-b", "main", str(repo)])
        git(repo, "config", "user.email", "selftest@example.invalid")
        git(repo, "config", "user.name", "Autopilot Selftest")
        git(repo, "add", ".")
        git(repo, "commit", "-q", "-m", "init")
        origin = root / "origin.git"
        run(["git", "init", "-q", "--bare", str(origin)])
        git(repo, "remote", "add", "origin", str(origin))
        git(repo, "push", "-q", "origin", "main")

        # 远端被覆盖成伪快照，同时本地仍保留真实字节。
        git(repo, "checkout", "-q", "-b", "codex/pollute", "main")
        (repo / "ops" / "truth" / "benchmark-contract-report.json").write_text(
            '{"itemCount": 1, "fabricated": true}\n', encoding="utf-8")
        git(repo, "add", "ops/truth/benchmark-contract-report.json")
        git(repo, "commit", "-q", "-m", "pollute remote baseline")
        git(repo, "checkout", "-q", "main")
        git(repo, "update-ref", "refs/heads/main", "codex/pollute")
        git(repo, "push", "-q", "origin", "main")
        git(repo, "update-ref", "refs/heads/main", "HEAD@{1}")

        before_local = (repo / "ops" / "truth" / "benchmark-contract-report.json").read_text(
            encoding="utf-8")
        before_main = git(repo, "rev-parse", "main").stdout.strip()
        tick = kgctl(repo, trunk, "tick", "--no-converge")
        out = tick.stdout + tick.stderr
        if tick.returncode == 0:
            raise AssertionError(f"远端污染时 tick 没有 fail-closed:\n{out}")
        if "远端保护证据本身已被污染" not in out:
            raise AssertionError(f"tick 没有报告远端污染:\n{out}")
        if "不传播伪快照" not in out:
            raise AssertionError(f"tick 没有说明不传播伪快照:\n{out}")
        after_local = (repo / "ops" / "truth" / "benchmark-contract-report.json").read_text(
            encoding="utf-8")
        if after_local != before_local:
            raise AssertionError("tick 覆盖了本地真实基线")
        if git(repo, "rev-parse", "main").stdout.strip() != before_main:
            raise AssertionError("tick 推进了 main 或本地 main 引用")
    print("selftest ok: 远端基准被污染时 tick fail-closed，本地真实基线不被动、不传播伪快照。")


def test_control_state():
    """用户级开关：暂停闸门、开关持久化、损坏即安全暂停。"""
    import importlib
    sys.path.insert(0, str(OPS))
    home = tempfile.mkdtemp(prefix="kg-ctl-")
    os.environ["KG_DAEMON_HOME"] = home
    try:
        import control_state
        importlib.reload(control_state)
        import central_daemon
        importlib.reload(central_daemon)

        # 默认不暂停，三个动作开关按设计默认值。
        d = control_state.load()
        assert d["enabled"] is True and d["paused"] is False and d["auto_land"] is True
        assert d["auto_resolve"] is True and d["auto_port"] is False

        # 暂停后 run_cycle 必须秒返回且不启动任何工作。
        control_state.set_keys(paused=True)
        result = central_daemon.run_cycle(dry=False, max_land=1)
        assert result.get("paused") is True, f"暂停后 run_cycle 仍启动工作: {result}"

        # 用户开关拥有最终否决权：项目开着 auto_resolve，用户关掉也不生效。
        control_state.set_keys(paused=False, auto_resolve=False)
        assert central_daemon.auto_resolve_config()["enabled"] is False
        control_state.set_keys(auto_resolve=True)
        assert central_daemon.auto_resolve_config()["enabled"] is True

        # auto_exec 默认关闭；只有用户显式打开才可能派真实会话。
        assert d["auto_exec"] is False, "auto_exec 不该默认打开"
        control_state.set_keys(auto_exec=False)
        assert central_daemon.auto_exec_config()["enabled"] is False
        control_state.set_keys(auto_exec=True)
        assert central_daemon.auto_exec_config()["enabled"] is True

        control_state.set_keys(enabled=False, auto_exec=True)
        assert control_state.lifecycle_status() == "off"
        blocked = control_state.mutation_guard()
        assert blocked and blocked["code"] == "AUTOPILOT_DISABLED"
        disabled_cycle = central_daemon.run_cycle(dry=False, max_land=1)
        assert disabled_cycle.get("disabled") is True
        restored = control_state.set_keys(enabled=True)
        assert restored["enabled"] is True and restored["auto_exec"] is True
        assert control_state.mutation_guard() is None

        # control.json 损坏 -> 安全暂停 + error 可见。
        control_state.path().write_text("{ this is not json", encoding="utf-8")
        bad = control_state.load()
        assert bad["enabled"] is False and bad["paused"] is True and bad["error"], \
            "损坏的 control.json 没有安全暂停"

        # 事件流水可写可读。
        control_state.save(dict(control_state.DEFAULTS))
        control_state.append_event("pause")
        control_state.append_event("cycle_done", landed=["x"], conflict=3)
        ev = control_state.read_events(5)
        assert ev and ev[0]["kind"] == "cycle_done" and ev[0]["conflict"] == 3
    finally:
        os.environ.pop("KG_DAEMON_HOME", None)
        import shutil
        shutil.rmtree(home, ignore_errors=True)
    print("selftest ok: 用户级开关生效，暂停闸门拦住新工作，损坏即安全暂停。")


def test_project_auto_exec_default_is_off():
    """项目配置也必须保持 opt-in，避免旧控制状态误恢复后直接派 worker。"""
    import json

    config_path = OPS / "central.config.json"
    data = json.loads(config_path.read_text(encoding="utf-8"))
    auto_exec = data.get("auto_exec") or {}
    assert auto_exec.get("enabled") is False, (
        "项目级 auto_exec 必须默认关闭，只有用户显式打开两层开关才可派发"
    )
    assert int(auto_exec.get("max_per_cycle", 1)) == 1, (
        "自动实现每轮最多只能派一个 worker"
    )
    print("selftest ok: 项目级 auto_exec 默认关闭，单轮 worker 上限为 1。")


def test_installer():
    """版本化安装只切 marketplace 指针，不覆盖旧插件；回滚只还原自动挡入口。"""
    import json as _json
    import shutil

    install = OPS.parent / "install.sh"
    # 源码级锁：装完必须尝试把守护改指新版本。少了这一段，用户「装了新版」
    # 而 live 继续跑旧代码，且没有任何报错 —— 只能靠反复清盘碰运气。
    _install_src = install.read_text(encoding="utf-8")
    assert "--install" in _install_src and "NO_DAEMON_REPOINT" in _install_src, \
        "install.sh 缺少「装完把守护改指新版本」这一步"
    assert ("local daemon_label=\"${KG_DAEMON_LABEL:-com.codex-autopilot.daemon}\""
            in _install_src), "install.sh 缺少可覆盖的守护 label"
    assert ('local daemon_plist="$HOME/Library/LaunchAgents/${daemon_label}.plist"'
            in _install_src), "install.sh 没有检查本机是否已装守护"
    assert '[ -f "$daemon_plist" ] && daemon_exists=1' in _install_src, \
        "install.sh 没有根据 plist 是否存在判断守护是否已装"
    assert "--install-daemon" in _install_src, \
        "install.sh 缺少显式首次安装守护入口"
    assert "按约定不替你启用常驻" in _install_src, \
        "install.sh 缺少「默认不替用户启用常驻」的明确出口"
    assert "install-resource-hooks.py" in _install_src, \
        "install.sh 缺少「安装时主动刷新资源准入 hook」这一步"
    assert "资源准入 hook 安装失败" in _install_src, \
        "资源准入 hook 安装失败时没有明确中止安装"
    assert "本机集成按默认策略跳过" in _install_src, \
        "install.sh 缺少默认零本机副作用的明确提示"
    assert "--enable-local-guards" in _install_src, \
        "install.sh 缺少本机资源准入 hook 的独立 opt-in 开关"
    installed_version = _installed_version()
    release_path = f"./plugins/codex-autopilot/releases/{installed_version}"
    with tempfile.TemporaryDirectory(prefix="autopilot-install-test-") as tmp:
        home = Path(tmp) / "home"
        # 安装器同时检查两处 git：
        #   1) REPO（安装脚本所在目录）可追到 source_commit；
        #   2) PROJECT（状态根）必须是 git 仓库根。
        # 发版目录本身不是 git 仓，若继续拿 OPS.parent 当 PROJECT，test_installer
        # 在 release 目录里必然红。这里构建一个临时 git 源仓 + detached worktree，
        # 忠实模拟真实安装布局，而不是放宽安装器的生产校验。
        source = Path(tmp) / "source"
        shutil.copytree(OPS.parent, source,
                        ignore=shutil.ignore_patterns(".git", ".build"))
        _make_state_root(source)
        source_install = source / "install.sh"
        run(["git", "init", "-q", "-b", "main", str(source)])
        run(["git", "-C", str(source), "config", "user.email",
             "selftest@example.invalid"])
        run(["git", "-C", str(source), "config", "user.name", "Autopilot Selftest"])
        run(["git", "-C", str(source), "add", "."])
        run(["git", "-C", str(source), "commit", "-qm", "fixture"])
        trunk = Path(tmp) / "source-trunk"
        run(["git", "-C", str(source), "worktree", "add", "-q", "--detach",
             str(trunk), "main"])
        release_dir = home / "plugins" / "codex-autopilot" / "releases" / installed_version
        old_plugin = home / "plugins" / "codex-autopilot"
        old_plugin.mkdir(parents=True)
        sentinel = old_plugin / "user-preserved.txt"
        sentinel.write_text("keep\n", encoding="utf-8")
        market = home / ".agents" / "plugins" / "marketplace.json"
        market.parent.mkdir(parents=True)
        market.write_text(_json.dumps({
            "name": "personal",
            "plugins": [
                {"name": "other-plugin", "source": {"source": "local", "path": "./plugins/other"}},
                {"name": "codex-autopilot",
                 "source": {"source": "local", "path": "./plugins/codex-autopilot"},
                 "policy": {"installation": "AVAILABLE"}},
            ],
        }), encoding="utf-8")

        env = os.environ.copy()
        env["HOME"] = str(home)
        # 这些用例在开发中的脏 worktree 里真实跑安装；发布溯源由
        # test_installer_requires_clean_source 单独锁住默认行为。
        env["CODEX_AUTOPILOT_ALLOW_DIRTY_SOURCE"] = "1"
        # --no-companion：菜单栏 .app 的编译单独测（test_companion_contract），
        # 不让一次安装测试既跑安装又跑 Swift 编译。
        command = ["bash", str(source_install), "--trunk", str(trunk),
                   "--no-seed", "--no-companion", str(source)]
        upgraded = run(command, env=env, check=False)
        if upgraded.returncode:
            raise AssertionError(f"版本化安装失败:\n{upgraded.stdout}\n{upgraded.stderr}")
        assert "本机集成按默认策略跳过" in upgraded.stdout, \
            f"默认安装没说清本机集成已跳过:\n{upgraded.stdout}"
        data = _json.loads(market.read_text(encoding="utf-8"))
        entry = next(p for p in data["plugins"] if p["name"] == "codex-autopilot")
        other = next(p for p in data["plugins"] if p["name"] == "other-plugin")
        assert entry["source"]["path"] == release_path
        assert other["source"]["path"] == "./plugins/other"
        assert sentinel.read_text(encoding="utf-8") == "keep\n"
        release = release_dir
        assert (release / "ops" / "central_mcp.py").is_file()
        # registry 登记的 launchd 脚本和依赖必须随版本目录一起发布。
        # 少了任何一个，5.7 改指后会变成 missing-script 或任务启动即失败；
        # 发布门禁必须比本机 freshness 更早发现这件事。
        guard_registry = _json.loads(
            (release / "ops" / "guards" / "registry.json").read_text(encoding="utf-8"))
        for guard_entry in guard_registry.get("entries") or []:
            _label = guard_entry["label"]
            for rel in [guard_entry["script"], *(guard_entry.get("siblings") or [])]:
                assert (release / rel).is_file(), (
                    f"发布版本缺少 launchd 登记脚本 {rel}（{_label}）")
        for required in ("docs/PUBLIC_ARCHITECTURE.md",
                         "docs/BETA_LOCAL_TRIAL.md",
                         "docs/PREVIEW.md",
                         "docs/experience/panel-renderer-contract.json"):
            assert (release / required).is_file(), f"发布版本缺少公开文档 {required}"
        # 公开 beta 默认只装插件主链：不写 hook、不写 launchd、不碰密钥。
        assert not (home / ".codex" / "hooks" / "resource-admission.py").exists(), \
            "默认安装擅自落地了资源准入 hook"
        assert not (home / ".codex" / "hooks.json").exists(), \
            "默认安装擅自写了 hooks.json"
        assert not (home / "Library" / "LaunchAgents").exists(), \
            "默认安装擅自写了 launchd plist"
        # Companion 源码必须随版本目录一起装：以后能从这个目录重建菜单栏应用。
        assert (release / "companion" / "build.sh").is_file()
        assert (release / "companion" / "Info.plist").is_file()
        assert (release / "companion" / "Sources" / "CodexAutopilotCompanion"
                / "main.swift").is_file()

        duplicate = run(command, env=env, check=False)
        assert duplicate.returncode != 0 and "拒绝覆盖" in duplicate.stderr
        data_after_duplicate = _json.loads(market.read_text(encoding="utf-8"))
        entry_after_duplicate = next(
            p for p in data_after_duplicate["plugins"] if p["name"] == "codex-autopilot")
        assert entry_after_duplicate["source"]["path"] == entry["source"]["path"]

        # 故障回归：版本目录被手工移除后，用户会用同一版本重装恢复。
        # 这时 marketplace 已指向当前版本，不能把回滚指针也覆盖成当前版本。
        shutil.rmtree(release)
        reinstalled = run(command, env=env, check=False)
        if reinstalled.returncode:
            raise AssertionError(
                f"同版本恢复安装失败:\n{reinstalled.stdout}\n{reinstalled.stderr}")
        assert (release / "ops" / "central_mcp.py").is_file()
        state = _json.loads(
            (home / "plugins" / "codex-autopilot" / "install-state.json")
            .read_text(encoding="utf-8"))
        assert state["source"] == release_path
        assert state["previous_source"] == "./plugins/codex-autopilot", \
            "同版本恢复安装把回滚指针覆盖成了当前版本"

        rolled_back = run(["bash", str(source_install), "--rollback"],
                          env=env, check=False)
        if rolled_back.returncode:
            raise AssertionError(f"回滚失败:\n{rolled_back.stdout}\n{rolled_back.stderr}")
        restored = _json.loads(market.read_text(encoding="utf-8"))
        restored_entry = next(p for p in restored["plugins"] if p["name"] == "codex-autopilot")
        assert restored_entry["source"]["path"] == "./plugins/codex-autopilot"
        assert any(p["name"] == "other-plugin" for p in restored["plugins"])
        assert sentinel.read_text(encoding="utf-8") == "keep\n"
        assert (release / "ops" / "central_mcp.py").is_file()
        # 现场事故回归：旧版回滚只改 marketplace，install-state 仍指向新版本，
        # current_ops() 与面板因此继续跑旧代码。回滚必须同时回写安装态。
        rolled_state = _json.loads(
            (home / "plugins" / "codex-autopilot" / "install-state.json")
            .read_text(encoding="utf-8"))
        assert rolled_state["source"] == restored_entry["source"]["path"], \
            "回滚后 install-state 与 marketplace 入口不一致"
        assert rolled_state["version"] == state["version"], \
            "回滚后 install-state.version 丢失可追溯版本"
        second_rollback = run(["bash", str(source_install), "--rollback"],
                              env=env, check=False)
        if second_rollback.returncode:
            raise AssertionError(f"连续回滚失败:\n{second_rollback.stdout}\n{second_rollback.stderr}")
        second_state = _json.loads(
            (home / "plugins" / "codex-autopilot" / "install-state.json")
            .read_text(encoding="utf-8"))
        assert second_state["source"] == restored_entry["source"]["path"], \
            "连续回滚把 install-state 改到了错误版本"

        # 2026-11-23 现场事故：把不存在的 <状态根>-trunk 写进 KG_TRUNK 和 release
        # 配置，安装看似成功，product_eval 的 consistent 判据永久失败。显式 --trunk
        # 必须 fail closed，不能把坏路径包装成「已安装」。
        home_bad = Path(tmp) / "home-bad-trunk"
        home_bad.mkdir()
        bad_env = os.environ.copy()
        bad_env.update({
            "HOME": str(home_bad),
            "CODEX_AUTOPILOT_ALLOW_DIRTY_SOURCE": "1",
        })
        missing_trunk = Path(tmp) / "definitely-missing-trunk"
        bad = run(["bash", str(source_install), "--trunk", str(missing_trunk),
                   "--no-seed", "--no-marketplace", "--no-companion", str(source)],
                  env=bad_env, check=False)
        bad_combined = bad.stdout + bad.stderr
        assert bad.returncode != 0, f"不存在的 --trunk 被误接受:\n{bad_combined}"
        assert "落盘主干" in bad_combined, bad_combined
        assert not (home_bad / "plugins" / "codex-autopilot" / "releases"
                    / installed_version).exists(), "坏 trunk 仍留下了不可变版本目录"

        # 默认路径不存在时，安装可以完成，但绝不能把不存在的路径写进配置。
        # 不能用上面的 source 夹具：它旁边已有合法 source-trunk，那种情况下
        # 写进配置是正确行为。这里另建一个没有同级 trunk 的源码仓库。
        source_no_default_trunk = Path(tmp) / "source-no-default-trunk"
        shutil.copytree(OPS.parent, source_no_default_trunk,
                        ignore=shutil.ignore_patterns(".git", ".build"))
        _make_state_root(source_no_default_trunk)
        # 新环境没有默认 trunk 时，不能从旧 release 继承一个必然误判的 trunk_dir。
        stale_trunk = Path(tmp) / "stale-trunk"
        stale_cfg = source_no_default_trunk / "ops" / "central.config.json"
        stale_data = _json.loads(stale_cfg.read_text(encoding="utf-8"))
        stale_data["trunk_dir"] = str(stale_trunk)
        stale_cfg.write_text(_json.dumps(stale_data, ensure_ascii=False, indent=2) + "\n",
                             encoding="utf-8")
        run(["git", "init", "-q", "-b", "main", str(source_no_default_trunk)])
        run(["git", "-C", str(source_no_default_trunk), "config", "user.email",
             "selftest@example.invalid"])
        run(["git", "-C", str(source_no_default_trunk), "config", "user.name",
             "Autopilot Selftest"])
        run(["git", "-C", str(source_no_default_trunk), "add", "."])
        run(["git", "-C", str(source_no_default_trunk), "commit", "-qm", "fixture"])
        assert not (Path(tmp) / "source-no-default-trunk-trunk").exists()
        home_default = Path(tmp) / "home-default-trunk"
        home_default.mkdir()
        default_env = os.environ.copy()
        default_env.update({
            "HOME": str(home_default),
            "CODEX_AUTOPILOT_ALLOW_DIRTY_SOURCE": "1",
        })
        default_install = run(["bash", str(source_install),
                               "--no-seed", "--no-marketplace", "--no-companion",
                               str(source_no_default_trunk)], env=default_env, check=False)
        assert default_install.returncode == 0, (
            f"默认 trunk 缺失时安装失败:\n{default_install.stdout}\n{default_install.stderr}")
        default_release = (home_default / "plugins" / "codex-autopilot" / "releases"
                           / installed_version)
        default_cfg = _json.loads(
            (default_release / "ops" / "central.config.json").read_text(encoding="utf-8"))
        assert not default_cfg.get("trunk_dir"), (
            "默认 trunk 不存在却从旧 release 继承了 trunk_dir：%r"
            % default_cfg.get("trunk_dir"))
        default_mcp = _json.loads(
            (default_release / ".mcp.json").read_text(encoding="utf-8"))
        default_server = default_mcp["mcpServers"]["codex-autopilot"]
        assert "KG_TRUNK" not in default_server.get("env", {}), (
            "默认 trunk 不存在却写进了 .mcp.json：%r" % default_server.get("env"))

    print("selftest ok: 安装器使用不可变版本目录、拒绝覆盖同版本、"
          "同版本目录恢复重装仍保留上一版回滚指针。")


def test_installer_requires_clean_source():
    """不可变发布必须能追到唯一提交，不能把 dirty 工作区混进版本目录。"""
    import json as _json
    import shutil

    install = OPS.parent / "install.sh"
    installed_version = _installed_version()
    with tempfile.TemporaryDirectory(prefix="autopilot-source-proof-") as tmp:
        root = Path(tmp)
        source = root / "source"
        shutil.copytree(OPS.parent, source, ignore=shutil.ignore_patterns(".git"))
        _make_state_root(source)
        source_install = source / "install.sh"
        run(["git", "init", "-q", "-b", "main", str(source)])
        run(["git", "-C", str(source), "config", "user.email", "selftest@example.invalid"])
        run(["git", "-C", str(source), "config", "user.name", "Autopilot Selftest"])
        run(["git", "-C", str(source), "add", "."])
        run(["git", "-C", str(source), "commit", "-qm", "fixture"])
        commit = run(["git", "-C", str(source), "rev-parse", "HEAD"],
                     check=False).stdout.strip()
        # 安装器的生产约束要求落盘主干是独立 worktree；fixture 也必须按真实布局建，
        # 不能靠默认路径恰好不存在来证明安装成功。
        trunk = root / "source-trunk"
        run(["git", "-C", str(source), "worktree", "add", "-q", "--detach", str(trunk), "main"])

        home = root / "home"
        home.mkdir()
        env = os.environ.copy()
        env["HOME"] = str(home)
        clean = run(["bash", str(source_install), "--trunk", str(trunk),
                     "--no-seed", "--no-marketplace", "--no-companion", str(source)],
                    env=env, check=False)
        if clean.returncode:
            raise AssertionError(f"干净安装失败:\n{clean.stdout}\n{clean.stderr}")
        release = home / "plugins" / "codex-autopilot" / "releases" / installed_version
        meta = _json.loads(
            (release / ".codex-autopilot-source.json").read_text(encoding="utf-8"))
        assert meta == {"version": installed_version, "commit": commit, "dirty": False}, \
            f"不可变版本没有记录准确来源提交：{meta}"

        home2 = root / "home-dirty"
        home2.mkdir()
        env["HOME"] = str(home2)
        (source / "UNPUBLISHED.py").write_text("# dirty\n", encoding="utf-8")
        dirty = run(["bash", str(source_install), "--trunk", str(trunk),
                     "--no-seed", "--no-marketplace", "--no-companion", str(source)],
                    env=env, check=False)
        combined = dirty.stdout + dirty.stderr
        assert dirty.returncode != 0, f"脏工作区被误发布:\n{combined}"
        assert "拒绝发布不可变版本" in combined, combined
        dirty_release = (
            home2 / "plugins" / "codex-autopilot" / "releases" / installed_version)
        assert not dirty_release.exists(), "拒绝之后仍留下了不可变版本目录"

        # preview.116 事故：从非 git 的 release 目录换代时，旧安装器会把
        # commit=null/dirty=true 写进新版本，现场于是静默跑回旧代码。必须拒绝。
        no_commit_source = root / "source-no-commit"
        shutil.copytree(OPS.parent, no_commit_source,
                        ignore=shutil.ignore_patterns(".git"))
        _make_state_root(no_commit_source)
        (no_commit_source / ".codex-autopilot-source.json").write_text(
            _json.dumps({"version": installed_version, "commit": None, "dirty": True}),
            encoding="utf-8")
        home3 = root / "home-no-commit"
        home3.mkdir()
        env["HOME"] = str(home3)
        no_commit = run(["bash", str(no_commit_source / "install.sh"),
                         "--trunk", str(trunk), "--no-seed", "--no-marketplace",
                         "--no-companion", str(no_commit_source)],
                        env=env, check=False)
        combined = no_commit.stdout + no_commit.stderr
        assert no_commit.returncode != 0, f"无 commit 的 release 被误发布:\n{combined}"
        assert "拒绝发布不可变版本" in combined, combined
        no_commit_release = (
            home3 / "plugins" / "codex-autopilot" / "releases" / installed_version)
        assert not no_commit_release.exists(), "拒绝之后仍留下了不可追溯版本目录"

        # 反向锁：从已有真实 release 目录换代时，必须继承它的 commit，
        # 不能因为目录本身不是 git worktree 就拒绝正常回退/重装。
        proven_source = root / "source-proven-release"
        shutil.copytree(OPS.parent, proven_source,
                        ignore=shutil.ignore_patterns(".git"))
        _make_state_root(proven_source)
        (proven_source / ".codex-autopilot-source.json").write_text(
            _json.dumps({"version": installed_version, "commit": commit, "dirty": False}),
            encoding="utf-8")
        home4 = root / "home-proven-release"
        home4.mkdir()
        env["HOME"] = str(home4)
        proven = run(["bash", str(proven_source / "install.sh"),
                      "--trunk", str(trunk), "--no-seed", "--no-marketplace",
                      "--no-companion", str(source)],
                     env=env, check=False)
        assert proven.returncode == 0, f"带真实来源的 release 换代失败:\n{proven.stdout}\n{proven.stderr}"
        proven_release = (
            home4 / "plugins" / "codex-autopilot" / "releases" / installed_version)
        proven_meta = _json.loads(
            (proven_release / ".codex-autopilot-source.json").read_text(encoding="utf-8"))
        assert proven_meta == {"version": installed_version, "commit": commit, "dirty": False}, \
            f"release 换代没有继承来源提交：{proven_meta}"

    print("selftest ok: 不可变安装记录唯一来源提交，拒绝 dirty/不可追溯发布，并允许带真实元数据的 release 换代。")


def test_installer_seeds_blank_project_history():
    """新项目只得到空白安装种子，不继承自动挡仓库自己的运行历史。"""
    import json as _json
    import shutil

    installed_version = _installed_version()
    with tempfile.TemporaryDirectory(prefix="autopilot-seed-isolation-") as tmp:
        root = Path(tmp)
        source = root / "source"
        shutil.copytree(OPS.parent, source, ignore=shutil.ignore_patterns(".git", ".build"))
        _make_state_root(source)
        source_install = source / "install.sh"
        run(["git", "init", "-q", "-b", "main", str(source)])
        run(["git", "-C", str(source), "config", "user.email", "selftest@example.invalid"])
        run(["git", "-C", str(source), "config", "user.name", "Autopilot Selftest"])
        run(["git", "-C", str(source), "add", "."])
        run(["git", "-C", str(source), "commit", "-qm", "fixture"])

        project = root / "consumer-project"
        project.mkdir()
        run(["git", "init", "-q", "-b", "main", str(project)])
        run(["git", "-C", str(project), "config", "user.email", "selftest@example.invalid"])
        run(["git", "-C", str(project), "config", "user.name", "Autopilot Selftest"])
        (project / ".gitkeep").write_text("", encoding="utf-8")
        run(["git", "-C", str(project), "add", "."])
        run(["git", "-C", str(project), "commit", "-qm", "empty project"])

        trunk = root / "source-trunk"
        run(["git", "-C", str(source), "worktree", "add", "-q", "--detach",
             str(trunk), "main"])
        home = root / "home"
        home.mkdir()
        env = os.environ.copy()
        env["HOME"] = str(home)
        result = run(["bash", str(source_install), "--trunk", str(trunk),
                      "--no-companion", str(project)],
                     env=env, check=False)
        if result.returncode:
            raise AssertionError(f"空白项目安装失败:\n{result.stdout}\n{result.stderr}")

        for rel in ("ops/truth/ledger.jsonl", "ops/truth/progress.jsonl"):
            content = (project / rel).read_text(encoding="utf-8")
            assert content == "\n", f"{rel} 继承了开发仓库历史：{content[:200]!r}"
        lanes = _json.loads((project / "ops/tasks/lanes.json").read_text(encoding="utf-8"))
        assert len(lanes.get("lanes") or []) == 4, "新项目没有初始化固定泳道"
        install_state = _json.loads(
            (home / "plugins/codex-autopilot/install-state.json").read_text(
                encoding="utf-8"))
        assert install_state["version"] == installed_version
        assert not (project / "CONTEXT.md").exists(), "安装种子带入了开发交接文档"

    print("selftest ok: 新项目安装只写空白种子，不继承开发仓库历史。")


def test_installer_shell_portability():
    """安装脚本必须能在 macOS 自带 bash 3.2 + set -u 下跑完整条路径。

    bash 3.2 有个多字节解析缺陷：`$VAR` 紧跟全角字符时，那个字节会被算进变量名，
    set -u 下直接判 unbound 并中断安装。这类写法在中文提示里很容易踩到，所以既静态
    扫一遍，也真跑一次完整安装路径（覆盖 Companion 分支前后整段），防止只在非中文
    路径下才暴露。
    """
    import re
    import shutil

    installed_version = _installed_version()
    pattern = re.compile(rb"\$[A-Za-z_][A-Za-z0-9_]*")
    for path in sorted(OPS.parent.rglob("*.sh")):
        if ".git" in path.parts or ".build" in path.parts:
            continue
        blob = path.read_bytes()
        for m in pattern.finditer(blob):
            end = m.end()
            if end < len(blob) and blob[end] >= 0x80:
                line = blob[:m.start()].count(b"\n") + 1
                raise AssertionError(
                    f"{path.name}:{line} 用了 $VAR 紧跟多字节字符，bash 3.2 下会 unbound；"
                    f"改成 ${{VAR}} 写法")

    install = OPS.parent / "install.sh"
    with tempfile.TemporaryDirectory(prefix="autopilot-install-bash32-") as tmp:
        source = Path(tmp) / "source"
        shutil.copytree(OPS.parent, source,
                        ignore=shutil.ignore_patterns(".git", ".build"))
        _make_state_root(source)
        run(["git", "init", "-q", "-b", "main", str(source)])
        run(["git", "-C", str(source), "config", "user.email",
             "selftest@example.invalid"])
        run(["git", "-C", str(source), "config", "user.name", "Autopilot Selftest"])
        run(["git", "-C", str(source), "add", "."])
        run(["git", "-C", str(source), "commit", "-qm", "fixture"])
        home = Path(tmp) / "home"
        home.mkdir(parents=True)
        # 用一个立刻失败的 swiftc 桩，只为让 Companion 分支走「编译失败降级」，
        # 覆盖它前后的整段提示/权限路径；真编译由 test_companion_contract 覆盖。
        fake_bin = Path(tmp) / "bin"
        fake_bin.mkdir()
        stub = fake_bin / "swiftc"
        stub.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        stub.chmod(0o755)
        trunk = Path(tmp) / "project-trunk"
        run(["git", "-C", str(source), "worktree", "add", "-q", "--detach",
             str(trunk), "HEAD"])

        env = os.environ.copy()
        env["HOME"] = str(home)
        env["PATH"] = str(fake_bin) + os.pathsep + env.get("PATH", "")
        env["CODEX_AUTOPILOT_ALLOW_DIRTY_SOURCE"] = "1"
        result = run(["bash", str(source / "install.sh"), "--trunk", str(trunk),
                      "--no-seed", "--no-marketplace", str(source)],
                     env=env, check=False)
        combined = result.stdout + result.stderr
        assert "unbound variable" not in combined, f"bash 3.2 变量解析崩了:\n{combined}"
        assert result.returncode == 0, f"完整安装路径没跑完:\n{combined}"
        assert (home / "plugins" / "codex-autopilot" / "releases" / installed_version
                / "ops" / "central_mcp.py").is_file()
        release_config = (home / "plugins" / "codex-autopilot" / "releases"
                          / installed_version / "ops" / "central.config.json")
        assert release_config.is_file(), "版本目录缺 ops/central.config.json"
        release_cfg = json.loads(release_config.read_text(encoding="utf-8"))
        assert release_cfg.get("trunk_dir") == str(trunk), (
            "显式 --trunk 没写进版本内 central.config.json，"
            "product_eval 会回退到陈旧 -trunk：%r" % release_cfg.get("trunk_dir"))
        # 同一份安装不带 Companion 时也必须照样成功。
        result2 = run(["bash", str(source / "install.sh"), "--trunk", str(trunk),
                       "--no-seed", "--no-marketplace", "--no-companion", str(source)],
                      env=env, check=False)
        # 版本目录已存在，第二次会因「拒绝覆盖」退出；只要不是崩在变量解析上就说明路径健康。
        assert "unbound variable" not in (result2.stdout + result2.stderr)

    print("selftest ok: 安装脚本在 macOS bash 3.2 + set -u 下整条路径跑完，没有多字节变量解析崩溃。")


def test_panel_first_screen():
    """面板首屏必须真的把控制层数据渲染出来，而不是只有对得上的元素 id。

    这条真执行面板脚本（最小 DOM），核对：绑定项目、总状态、正在做什么、
    原生直连结论、三个计数，以及「关掉总闸后是明确关闭态」。没有 node 时跳过。
    """
    import shutil

    if not shutil.which("node"):
        print("selftest skip: 没有 node，面板首屏逻辑检查跳过。")
        return
    script = OPS / "panel_logic_check.py"
    assert script.is_file(), "panel_logic_check.py 缺失"
    env = os.environ.copy()
    # 前序隔离夹具会临时改父进程的 KG_REPO；面板子进程必须固定绑定本次源码
    # 项目，否则同一套 selftest 会因执行顺序读到不同账本，产生假红/假绿。
    env["KG_REPO"] = str(OPS.parent)
    result = run([sys.executable, str(script), "--quiet"],
                 cwd=str(OPS.parent), env=env, check=False)
    if result.returncode != 0:
        raise AssertionError(f"面板首屏逻辑检查未通过:\n{result.stdout}\n{result.stderr}")
    print("selftest ok: 面板首屏（含关闭态）每个值都来自真实控制层数据。")


def test_installed_copy_binding():
    """装出来的那份副本必须自己认得项目，并且 MCP 能应答。

    这条防的是最容易翻车、又最难查的一类问题：插件装是装上了，marketplace 也列出来了，
    但 Codex 拉起它时它不知道自己该管哪个项目，于是面板一片空白——用户只会觉得
    「装了没用」。这里真装一次到隔离 HOME，然后用装出来的副本、不带任何环境变量跑：
      1) kgctl status —— 能不能自己解析出项目；
      2) MCP 握手 —— initialize/tools/list 能不能应答。
    """
    import json as _json
    import shutil

    installed_version = _installed_version()
    with tempfile.TemporaryDirectory(prefix="autopilot-installed-bind-") as tmp:
        home = Path(tmp) / "home"
        home.mkdir(parents=True)
        # preview.137 起，显式 --trunk 必须属于安装源仓库。这里不能用当前
        # 源码工作区直接装：它的 git common-dir 不属于这个临时项目。先复制
        # 一份干净安装源，再从它建独立 worktree，忠实模拟真实发版布局。
        source = Path(tmp) / "source"
        shutil.copytree(OPS.parent, source,
                        ignore=shutil.ignore_patterns(".git", ".build"))
        _make_state_root(source)
        source_install = source / "install.sh"
        run(["git", "init", "-q", "-b", "main", str(source)])
        run(["git", "-C", str(source), "config", "user.email", "selftest@example.invalid"])
        run(["git", "-C", str(source), "config", "user.name", "Autopilot Selftest"])
        run(["git", "-C", str(source), "add", "."])
        run(["git", "-C", str(source), "commit", "-qm", "fixture"])
        project = Path(tmp) / "project"
        # 状态根判据是 ops/tasks + ops/truth 两个目录都在；目标项目本身是个 git 仓库。
        (project / "ops" / "tasks").mkdir(parents=True)
        (project / "ops" / "truth").mkdir(parents=True)
        (project / "ops" / "truth" / "ledger.jsonl").write_text("", encoding="utf-8")
        (project / "ops" / "tasks" / "inbox.jsonl").write_text("", encoding="utf-8")
        run(["git", "init", "-q", "-b", "main", str(project)], check=False)
        run(["git", "-C", str(project), "-c", "user.email=t@t", "-c", "user.name=t",
             "add", "."], check=False)
        run(["git", "-C", str(project), "-c", "user.email=t@t", "-c", "user.name=t",
             "commit", "-qm", "init"], check=False)
        trunk = Path(tmp) / "source-trunk"
        run(["git", "-C", str(source), "worktree", "add", "-q", "--detach",
             str(trunk), "main"])

        env = os.environ.copy()
        env["HOME"] = str(home)
        env["CODEX_AUTOPILOT_ALLOW_DIRTY_SOURCE"] = "1"
        for key in ("KG_REPO", "KG_TRUNK", "KG_DAEMON_HOME"):
            env.pop(key, None)
        result = run(["bash", str(source_install), "--trunk", str(trunk), "--no-seed",
                      "--no-marketplace", "--no-companion", str(project)],
                     env=env, check=False)
        assert result.returncode == 0, f"安装失败:\n{result.stdout}\n{result.stderr}"

        release = home / "plugins" / "codex-autopilot" / "releases" / installed_version
        binding = _json.loads((release / ".mcp.json").read_text(encoding="utf-8"))
        bound = binding["mcpServers"]["codex-autopilot"]["env"]["KG_REPO"]
        assert bound == str(project), f"插件没有把项目写进绑定：{bound}"

        # 1) 不带 KG_REPO：装出来的副本要能自己认出项目
        status = run([sys.executable, str(release / "ops" / "kgctl.py"), "status"],
                     env=env, cwd=str(release), check=False)
        assert status.returncode == 0, f"装出来的副本跑不起来:\n{status.stdout}\n{status.stderr}"
        assert str(project) in (status.stdout + status.stderr), \
            f"装出来的副本没有认出项目：\n{status.stdout}"

        # 2) MCP 握手：Codex 拉起它时要能应答
        proc = subprocess.Popen([sys.executable, str(release / "ops" / "central_mcp.py")],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, env=env,
                                cwd=str(release))
        try:
            def send(o):
                proc.stdin.write(_json.dumps(o, ensure_ascii=False) + "\n")
                proc.stdin.flush()

            send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                  "params": {"protocolVersion": "2025-06-18"}})
            init = _json.loads(proc.stdout.readline())["result"]
            assert "resources" in init["capabilities"], "装出来的 MCP 没声明 resources"
            assert init["serverInfo"]["name"], "装出来的 MCP 没有名字"

            send({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
            tools = _json.loads(proc.stdout.readline())["result"]["tools"]
            names = {t["name"] for t in tools}
            for need in ("autopilot_status", "intake_request", "autopilot_control"):
                assert need in names, f"装出来的 MCP 少了工具 {need}"
        finally:
            proc.kill()
            proc.wait(timeout=10)

    print("selftest ok: 装出来的副本自带绑定、kgctl 认得出项目、MCP 能应答（不带任何环境变量）。")


def test_binding_preflight_rejects_empty_shell():
    """锁住 2026-11-08 的真实空转：目录存在、但既不是 git 仓库也没有任务账本。

    ``install-49`` 正是这种形态：只有 3 个 truth 文件，安装却仍写 ``KG_REPO``，
    面板显示 enabled。用户每说一句需求，都没有落到项目账本里。
    """
    import json as _json

    with tempfile.TemporaryDirectory(prefix="autopilot-binding-health-") as tmp:
        root = Path(tmp)
        shell = root / "empty-state-root"
        (shell / "ops" / "truth").mkdir(parents=True)
        (shell / "ops" / "truth" / "acceptance.jsonl").write_text("", encoding="utf-8")
        # plugin_binding.py 从自身 ops/ 的上一级找 .mcp.json。测试复制一份临时插件根，
        # 既隔离真实配置，也验证 binding_health 的真实解析路径。
        temp_plugin = root / "plugin"
        (temp_plugin / "ops").mkdir(parents=True)
        (temp_plugin / ".mcp.json").write_text(_json.dumps({
            "mcpServers": {"codex-autopilot": {
                "env": {"KG_REPO": str(shell)}}},
        }), encoding="utf-8")
        (temp_plugin / "ops" / "plugin_binding.py").write_text(
            (OPS / "plugin_binding.py").read_text(encoding="utf-8"), encoding="utf-8")
        # 真实的插件 ops/ 里必定有 kgctl.py / central_mcp.py。夹具也必须像真的，
        # 否则「跑的代码已被删除」那条陈旧判据会把一个健康夹具误报成 broken。
        for _stub in ("kgctl.py", "central_mcp.py", "truthctl.py", "central_daemon.py"):
            (temp_plugin / "ops" / _stub).write_text("# stub\n", encoding="utf-8")

        script = (
            "import json, sys; from pathlib import Path; "
            "sys.path.insert(0, sys.argv[1]); import plugin_binding as b; "
            "print(json.dumps(b.binding_health(), ensure_ascii=False))"
        )
        env = os.environ.copy()
        for key in ("KG_REPO", "KG_TRUNK"):
            env.pop(key, None)
        bad = run([sys.executable, "-c", script, str(temp_plugin / "ops")],
                  env=env, cwd=str(temp_plugin), check=False)
        assert bad.returncode == 0, f"体检脚本自己坏了：{bad.stderr}"
        report = _json.loads(bad.stdout)
        assert report["status"] == "broken", report
        joined = "\n".join(report["problems"])
        assert "不是 git 仓库" in joined and "缺少账本目录" in joined, joined

        project = root / "real-project"
        (project / "ops" / "tasks").mkdir(parents=True)
        (project / "ops" / "truth").mkdir(parents=True)
        (project / "ops" / "tasks" / "inbox.jsonl").write_text("", encoding="utf-8")
        run(["git", "init", "-q", "-b", "main", str(project)])
        # 首次安装允许显式主干尚未创建：这里必须是 ok + warning，不能因
        # “等待第一次落盘时自建”而把整个安装判死。
        pending_trunk = root / "real-project-trunk"
        (temp_plugin / ".mcp.json").write_text(_json.dumps({
            "mcpServers": {"codex-autopilot": {
                "env": {"KG_REPO": str(project), "KG_TRUNK": str(pending_trunk)}}},
        }), encoding="utf-8")
        good = run([sys.executable, "-c", script, str(temp_plugin / "ops")],
                   env=env, cwd=str(temp_plugin), check=False)
        assert good.returncode == 0, f"体检脚本自己坏了：{good.stderr}"
        good_health = _json.loads(good.stdout)
        assert good_health["status"] == "ok", good.stdout
        assert good_health["warnings"], "首次安装缺 trunk 应明确给出待创建警告"

        # 已存在的 trunk 仍是硬约束：若它存在却不是 git worktree，必须拒绝。
        pending_trunk.mkdir()
        bad_trunk = run([sys.executable, "-c", script, str(temp_plugin / "ops")],
                        env=env, cwd=str(temp_plugin), check=False)
        assert bad_trunk.returncode == 0, f"体检脚本自己坏了：{bad_trunk.stderr}"
        bad_trunk_health = _json.loads(bad_trunk.stdout)
        assert bad_trunk_health["status"] == "broken", bad_trunk.stdout
        assert "不是 git worktree" in "\n".join(bad_trunk_health["problems"]), bad_trunk.stdout

    print("selftest ok: 空壳状态根被判 broken，真仓库根被判 ok。")


def test_broken_binding_panel_contract():
    """坏绑定必须经真实 MCP 状态返回完整面板契约。

    只测 ``binding_health()`` 不够：面板调用 ``autopilot_status``。若它提前返回
    字段残缺的 payload，UI 会把队列、计数和验收显示成空白或 0，用户仍看不出
    “自动挡没接上项目”。这里复制插件，把 .mcp.json 真改成事故形态，再经 MCP
    子进程读状态。
    """
    import json as _json
    with tempfile.TemporaryDirectory(prefix="autopilot-broken-binding-") as tmp:
        root = Path(tmp)
        plugin = root / "plugin"
        shutil.copytree(OPS.parent, plugin)
        shell = root / "install-49"
        shell.mkdir()
        (plugin / ".mcp.json").write_text(_json.dumps({
            "mcpServers": {"codex-autopilot": {
                "env": {"KG_REPO": str(shell),
                        "KG_TRUNK": str(root / "install-49-trunk")}}},
        }, ensure_ascii=False, indent=2), encoding="utf-8")

        child_env = os.environ.copy()
        child_env["KG_DAEMON_HOME"] = str(root / "home")
        # 这个用例要验证 .mcp.json 指向的坏状态根；外层 selftest 可能因为上一个
        # 夹具留下 KG_REPO，被新的漂移判据当成用户在另一个项目投稿，遮住原本要测
        # 的「不是 git 仓库 / 普通目录无法闭环」提示。
        child_env.pop("KG_REPO", None)
        child_env.pop("KG_TRUNK", None)
        proc = subprocess.Popen([sys.executable, str(plugin / "ops" / "central_mcp.py")],
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True,
                                env=child_env, cwd=str(plugin))
        try:
            def send(obj):
                proc.stdin.write(_json.dumps(obj, ensure_ascii=False) + "\n")
                proc.stdin.flush()

            send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                  "params": {"protocolVersion": "2025-06-18"}})
            _json.loads(proc.stdout.readline())
            send({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                  "params": {"name": "autopilot_status",
                             "arguments": {"fast": True}}})
            result = _json.loads(proc.stdout.readline())["result"]
            payload = result.get("structuredContent") or _json.loads(
                result["content"][0]["text"])
            assert payload["state"] == "binding_broken", payload
            assert payload["ok"] is False and payload["enabled"] is False, payload
            assert "不是 git 仓库" in payload["why"], payload
            assert "普通目录无法闭环" in payload["why"], payload
            for key in ("project", "switches", "queue", "counters", "closure_rate",
                        "human_acceptance", "daemon", "doing_items", "todo_items",
                        "project_health", "route_health",
                        "machine_verified", "roadmap", "project_folders"):
                assert key in payload, f"坏绑定状态缺少面板字段：{key}"
            assert payload["counters"]["landed"] is None, "坏绑定的计数不能伪装成 0"
            assert payload["queue"]["clean"] is None, "坏绑定的队列不能伪装成空"
            assert payload["route_health"]["level"] == "unknown", \
                "坏绑定时路线与效能不能伪装成正常"
            import central_mcp
            closure_line = central_mcp._closure_rate_line(payload["closure_rate"])
            assert "取不到" in closure_line, closure_line
        finally:
            proc.stdin.close()
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
            err = proc.stderr.read()
            assert proc.returncode is not None, err
        print("selftest ok: 坏绑定经真实 MCP 状态返回完整面板契约，"
              "不伪装为空队列或 0。")


def test_release_contract_includes_pm_briefing_and_acceptance_screenshots():
    """发布树必须带上 PM 简报和复核截图通道，防止面板/后台版本回退。

    这两项不是可选装饰：PM 简报承载预期、让路和追问候选；截图附件承载
    「先自验再请人看」的复核现场。发布包缺任一项，现场就会静默退回旧产品。
    """
    root = OPS.parent
    manifest = root / "plugin" / ".codex-plugin" / "plugin.json"
    if not manifest.is_file():
        manifest = root / ".codex-plugin" / "plugin.json"
    version = json.loads(manifest.read_text(encoding="utf-8"))["version"]
    def _version_key(text):
        parts = text.replace("-preview.", ".").split(".")
        return tuple(int(p) if p.isdigit() else 0 for p in parts)
    assert _version_key(version) >= _version_key("0.6.0-preview.103"), \
        f"发布清单版本低于 launchd guard 版本化版：{version}"

    pm = root / "ops" / "pm_briefing.py"
    assert pm.is_file(), "发布树缺少 ops/pm_briefing.py"
    pm_text = pm.read_text(encoding="utf-8")
    assert "follow_up_candidates" in pm_text, "PM 简报缺少追问候选契约"
    assert "不会自动追问" in pm_text, "PM 简报必须明示候选不是动作"
    assert "acceptance_criteria" in pm_text, "PM 简报缺少验收标准候选契约"

    archive = root / "ops" / "context_archive.py"
    assert archive.is_file(), "发布树缺少 ops/context_archive.py"
    archive_text = archive.read_text(encoding="utf-8")
    assert "取不到就明确说取不到" in archive_text, "上下文档案缺少 unknown 边界"
    assert "不把不知道当成 0 条" in archive_text, "上下文档案会把取不到伪装成空"

    followup = root / "ops" / "authorized_followup.py"
    assert followup.is_file(), "发布树缺少 ops/authorized_followup.py"
    followup_text = followup.read_text(encoding="utf-8")
    assert "authorization != \"explicit\"" in followup_text, \
        "追问授权必须拒绝 inferred/隐式授权"
    assert "effect != \"reversible\"" in followup_text, \
        "追问授权必须拒绝破坏性副作用"
    assert "STATE_CANCELLED" in followup_text and "mark_failed" in followup_text, \
        "追问授权缺少撤销/失败留账"

    acceptance = root / "ops" / "acceptance_criteria.py"
    assert acceptance.is_file(), "发布树缺少 ops/acceptance_criteria.py"
    acceptance_text = acceptance.read_text(encoding="utf-8")
    assert "confirm" in acceptance_text and "不在这里伪造" in acceptance_text, \
        "验收标准候选缺少显式确认与不伪造证据约束"
    assert "routed" in acceptance_text, "验收标准候选没有沿用已路由入口闸门"

    # 源码树把插件放在 plugin/ui/；不可变发布树的插件内容直接位于发布根。
    # 这条契约要同时守住两种真实布局，不能只在源码 checkout 里绿。
    panel = root / "plugin" / "ui" / "panel.html"
    if not panel.is_file():
        panel = root / "ui" / "panel.html"
    assert panel.is_file(), "发布树缺少 ui/panel.html"
    panel_text = panel.read_text(encoding="utf-8")
    assert "pmBriefingBox" in panel_text, "面板缺少 PM 简报容器"
    assert "renderPmBriefing" in panel_text, "面板未接 PM 简报渲染"
    assert "contextArchiveFold" in panel_text, "面板缺少上下文档案次入口"
    assert "renderContextArchive" in panel_text, "面板未接上下文档案渲染"
    assert "复核截图" in panel_text, "面板缺少复核截图展示"
    assert "capture_acceptance_screenshot" in panel_text, \
        "面板补图按钮没有接 MCP 工具"
    assert "补一张复核截图" in panel_text, "面板缺少补图按钮"
    assert "{id:a.id, confirm:true}" in panel_text, \
        "面板补图按钮没有显式带 confirm=true"
    assert "followup_authorize" in panel_text and "followup_cancel" in panel_text, \
        "面板缺少追问授权/撤销工具"
    assert "confirm: true" in panel_text, \
        "面板授权追问按钮没有显式带 confirm=true"

    mcp = (root / "ops" / "central_mcp.py").read_text(encoding="utf-8")
    assert '"screenshots"' in mcp, "MCP 工具契约缺少 screenshots"
    assert "_pm_briefing_summary" in mcp, "MCP 状态未接 PM 简报"
    assert "_context_archive_summary" in mcp, "MCP 状态未接上下文档案"
    assert "_acceptance_criteria_summary" in mcp, "MCP 状态未接验收标准候选"
    assert "_route_health_summary" in mcp, "MCP 状态未接路线与效能检测"
    assert '"route_health"' in mcp, "MCP 状态快照缺少 route_health"
    for tool in ("context_archive", "acceptance_criteria_list", "acceptance_criteria_promote",
                 "acceptance_criteria_dismiss"):
        assert f'"name": "{tool}"' in mcp, f"MCP 未注册 {tool}"
    for tool in ("followup_authorize", "followup_cancel", "followup_list"):
        assert f'"name": "{tool}"' in mcp, f"MCP 未注册 {tool}"
    assert "FOLLOWUP_CONFIRM_REQUIRED" in mcp, \
        "MCP 追问授权缺少 confirm=true 闸门"
    assert '"name": "capture_acceptance_screenshot"' in mcp, \
        "MCP 未注册 capture_acceptance_screenshot"
    assert "SCREENSHOT_CONFIRM_REQUIRED" in mcp, \
        "MCP 补图工具缺少显式确认闸门"

    daemon_text = (root / "ops" / "central_daemon.py").read_text(encoding="utf-8")
    assert 'Pass("followup"' in daemon_text, \
        "daemon pass registry 缺少 followup 投递工序"
    assert "_followup_is_eligible" in daemon_text, \
        "followup pass 发送前缺少工作项与 thread 资格复核"

    truthctl = (root / "ops" / "truthctl.py").read_text(encoding="utf-8")
    assert "_split_screenshots" in truthctl and "_merge_screenshots" in truthctl, \
        "验收台账未接截图附件"
    assert "KG_TRUTH_SOURCE_HASH" in truthctl, \
        "验收台账未记原话 hash，候选台账丢失后同一条会复发"
    route_health = root / "ops" / "route_health.py"
    assert route_health.is_file(), "发布树缺少 ops/route_health.py"
    route_health_text = route_health.read_text(encoding="utf-8")
    assert "propose_review" in route_health_text, \
        "路线与效能检测缺少只提复核的机器约束"
    assert "不杀 worker" in route_health_text or "不自动纠偏" in route_health_text, \
        "路线与效能检测缺少非破坏性边界"
    route_runtime = root / "ops" / "route_health_runtime.py"
    assert route_runtime.is_file(), "发布树缺少 ops/route_health_runtime.py"
    runtime_text = route_runtime.read_text(encoding="utf-8")
    assert "def summarize_many" in runtime_text, \
        "路线与效能运行时缺少多 worker 聚合门禁"
    assert "def append_if_changed" in runtime_text, \
        "路线与效能运行时缺少按状态变化去重留账"
    assert "Pass(\"route-health\"" in daemon_text, \
        "daemon pass registry 缺少每拍路线与效能巡检"
    assert "if ctx.get(\"route_health\") is not None:" in daemon_text \
        and "state[\"route_health\"] = ctx[\"route_health\"]" in daemon_text, \
        "daemon 运行态缺少最近一次路线与效能摘要，或会抹掉上一拍摘要"
    route_review = root / "ops" / "route_review.py"
    assert route_review.is_file(), "发布树缺少 ops/route_review.py"
    review_text = route_review.read_text(encoding="utf-8")
    assert "route_reviews.jsonl" in review_text, \
        "路线复核状态机缺少 append-only 账本"
    assert "unknown" in review_text and "不冒充恢复" in review_text, \
        "路线复核状态机缺少判据不足的诚实边界"
    assert "route_review.sync" in daemon_text, \
        "daemon 每拍巡检没有接路线复核状态机"
    assert "route_review.current" in (root / "ops" / "central_mcp.py").read_text(
        encoding="utf-8"), "面板数据层没有读取路线复核状态"
    print(f"selftest ok: 发布包包含 PM 简报、验收标准候选与截图通道，版本 {version}。")


def test_public_beta_docs_match_release_tags():
    """公开 beta 文档只能指向真实发布的 tag，不能把源码候选写成可安装版本。

    2026-11-24 现场：公开远端只有 v0.6.0-preview.140，仓库文档却写了
    v0.6.0-preview.146 prerelease 和 clone 命令。源码候选已经合入主干不等于
    普通用户能下载；这类文档错误会让新用户第一步就失败。
    """
    import re

    root = OPS.parent
    beta = root / "docs" / "BETA_LOCAL_TRIAL.md"
    assert beta.is_file(), "公开 beta 说明不存在"
    beta_text = beta.read_text(encoding="utf-8")

    declared = re.search(r"公开 beta：`([^`]+)`", beta_text)
    assert declared, "BETA_LOCAL_TRIAL.md 没有声明当前公开 beta 版本"
    published = declared.group(1)

    clone = re.search(r"git clone --branch v([^\s]+)", beta_text)
    assert clone, "公开 beta 说明缺少 clone 命令"
    assert clone.group(1) == published, (
        f"公开 beta 版本 {published} 与 clone tag {clone.group(1)} 不一致")

    links = re.findall(r"releases/tag/v([0-9A-Za-z.\-]+)", beta_text)
    assert links, "公开 beta 说明缺少 prerelease 链接"
    assert all(tag == published for tag in links), (
        f"公开 beta 链接混入了非当前版本：{links}，公开版本={published}")

    for needle in ("验证入口", "render_autopilot_panel", "当前能力范围",
                   "自动执行默认关闭", "模型与账号"):
        assert needle in beta_text, f"BETA_LOCAL_TRIAL.md 缺少普通用户入口说明：{needle}"
    setup = root / "plugin" / "skills" / "setup" / "SKILL.md"
    if setup.is_file():
        setup_text = setup.read_text(encoding="utf-8")
        assert "原生面板出现" in setup_text and "render_autopilot_panel" in setup_text, \
            "setup 入门没有说明怎么验证原生面板入口"
        assert "八个名字" not in setup_text and "八个机器人" not in setup_text, \
            "setup 入门不应暴露内部责任视图清单"

    source_version = _installed_version()
    if source_version != published:
        expected_candidate = (
            f"仓库源码候选为 `{source_version}`，尚未打公开 tag；"
            f"公开安装入口仍为 `.{published.rsplit('.', 1)[-1]}`。")
        assert expected_candidate in beta_text, (
            f"源码版本 {source_version} 未明确区分为未公开候选")
        assert f"git clone --branch v{source_version}" not in beta_text, (
            "未发布候选被写成用户安装入口")
        assert f"releases/tag/v{source_version}" not in beta_text, (
            "未发布候选被写成公开 prerelease 链接")

    # 源码 checkout 有 Git 元数据时，公开版本必须在仓库里真有 tag；
    # 安装后的不可变 release 目录没有 .git，只做文档一致性检查。
    shown_root = run(["git", "-C", str(root), "rev-parse", "--show-toplevel"],
                     check=False)
    if shown_root.returncode == 0 and Path(
            shown_root.stdout.strip()).resolve() == root.resolve():
        tags = run(["git", "-C", str(root), "tag", "--list",
                    f"v{published}"]).stdout.splitlines()
        assert f"v{published}" in tags, (
            f"公开 beta {published} 在仓库里没有对应 tag")

    preview = root / "docs" / "PREVIEW.md"
    if preview.is_file():
        preview_text = preview.read_text(encoding="utf-8")
        preview_version = re.search(r"版本：`([^`]+)`", preview_text)
        if preview_version and preview_version.group(1) != published:
            assert any(note in preview_text for note in (
                "源码发布候选", "不是公开 prerelease", "尚未打公开 tag")), (
                "PREVIEW.md 的非公开版本没有标明候选状态")

    print(f"selftest ok: 公开 beta 入口 {published} 指向真实发布版本，"
          f"源码 {source_version} 不会被误写成公开下载。")


def test_preview_check_contract():
    """预览验收脚本是用户唯一的一键验收入口，必须真检查、真报错。

    它把安装、落地物、市场指向、菜单栏应用、原生直连、总闸状态串成一次运行。
    这里守三件事：脚本存在且可执行、引用的路径就是真实安装布局、没装的时候
    如实报失败并用非零退出码（不能变成只会打印「全部通过」的摆设）。
    """
    script = OPS.parent / "preview-check.sh"
    assert script.is_file(), "preview-check.sh 缺失"
    assert os.access(script, os.X_OK), "preview-check.sh 不可执行"
    text = script.read_text(encoding="utf-8")
    for needle in ("plugin/.codex-plugin/plugin.json",
                   "plugins/codex-autopilot/releases",
                   "Applications/CodexAutopilotCompanion.app",
                   ".agents/plugins/marketplace.json",
                   "ops/codex_native.py probe",
                   "ops/companion_api.py status",
                   "CodexAutopilot/companion.json"):
        assert needle in text, f"preview-check.sh 少了 {needle}"
    assert "FAILS=$((FAILS + 1))" in text and 'exit "${FAILS}"' in text, \
        "验收脚本没有把失败项数当退出码"

    home = tempfile.mkdtemp(prefix="kg-preview-home-")
    try:
        env = os.environ.copy()
        env["HOME"] = home
        result = run(["bash", str(script), "--no-install", "--no-open"],
                     cwd=str(OPS.parent), env=env, check=False)
        combined = result.stdout + result.stderr
        assert "unbound variable" not in combined, combined
        assert "FAIL" in combined, f"空环境里什么都没报：\n{combined}"
        assert "全部通过" not in combined, "什么都没装却报全部通过"
        assert result.returncode > 0, "什么都没装却是零退出码"
    finally:
        import shutil
        shutil.rmtree(home, ignore_errors=True)
    print("selftest ok: 预览验收脚本引用真实路径，未安装时如实报失败并非零退出。")


def test_daemon_project_binding():
    """仅把绑定到当前项目的 launchd 守护显示为当前项目正在运行。"""
    import importlib
    from unittest import mock

    sys.path.insert(0, str(OPS))
    import central_mcp
    importlib.reload(central_mcp)
    old_repo = os.environ.get("KG_REPO")
    os.environ["KG_REPO"] = "/tmp/autopilot-project-a"
    try:
        same_project = mock.Mock(
            returncode=0,
            stdout=("state = running\npid = 4321\n"
                    "KG_REPO => /tmp/autopilot-project-a\n"),
        )
        with mock.patch.object(central_mcp.subprocess, "run", return_value=same_project):
            live, pid, project = central_mcp._daemon_live()
            assert live and pid == 4321 and project == str(Path("/tmp/autopilot-project-a").resolve())

        other_project = mock.Mock(
            returncode=0,
            stdout=("state = running\npid = 8765\n"
                    "KG_REPO => /tmp/autopilot-project-b\n"),
        )
        with mock.patch.object(central_mcp.subprocess, "run", return_value=other_project):
            live, pid, project = central_mcp._daemon_live()
            assert live and pid == 8765 and project == str(Path("/tmp/autopilot-project-b").resolve())
            target = str(Path(os.environ["KG_REPO"]).resolve())
            assert project != target
    finally:
        if old_repo is None:
            os.environ.pop("KG_REPO", None)
        else:
            os.environ["KG_REPO"] = old_repo
    import central_daemon
    with mock.patch.dict(os.environ, {
        "KG_SHARED": "/tmp/autopilot-shared-code",
        "KG_REPO": "/tmp/autopilot-state-root",
        "KG_TRUNK": "/tmp/autopilot-trunk",
        "KG_DAEMON_MAINTENANCE_ONLY": "1",
    }):
        plist = central_daemon.build_plist(15)
        assert plist["EnvironmentVariables"]["KG_SHARED"] == "/tmp/autopilot-shared-code", \
            "launchd 丢了共享检出，自包含状态根的门禁找不到 node_modules"
        assert "--maintenance-only" in plist["ProgramArguments"], \
            "维护模式安装了，但 launchd 启动参数没有带上它"
    print("selftest ok: launchd 状态通过 launchctl 查询，跨项目 daemon 不冒充当前项目；"
          "共享检出会传给启动后的门禁；维护模式参数会随 plist 持久化。")


def test_daemon_plist_repoints_on_upgrade():
    """升级之后守护必须改指新版本目录，否则 live 永远跑旧代码。

    真实踩到的坑（2026-10-27）：版本目录是不可变的，plist 里写死某一次安装的
    绝对路径；`install.sh` 只切 marketplace 指针、不重写 plist，于是装完
    preview.33 之后 launchd 仍按旧路径拉起 preview.32 的脚本，KeepAlive=True
    还一直把它拉回来。用户看到的是「明明发了新版，问题一点没变」，只能反复清盘。
    这里锁三件事：plist 指向的脚本可读出来、与当前这份不一致时判为漂移、
    `--install` 会把它改指当前这一份。
    """
    import importlib
    import plistlib as _plistlib

    sys.path.insert(0, str(OPS))
    import central_daemon
    importlib.reload(central_daemon)

    tmp = Path(tempfile.mkdtemp(prefix="kg-plist-drift-"))
    real_plist = central_daemon.PLIST_PATH
    central_daemon.PLIST_PATH = tmp / "com.codex-autopilot.daemon.plist"
    try:
        # 没装守护：不算漂移，不能反过来报警。
        drifted, running, here = central_daemon.plist_drift()
        assert drifted is False and running is None, (drifted, running)

        # 模拟一条旧 plist：指向另一个（旧）版本目录里的脚本。
        old_script = tmp / "releases" / "0.6.0-preview.32" / "ops" / "central_daemon.py"
        old_script.parent.mkdir(parents=True)
        old_script.write_text("# old\n", encoding="utf-8")
        central_daemon.PLIST_PATH.write_bytes(_plistlib.dumps({
            "Label": central_daemon.PLIST_LABEL,
            "ProgramArguments": ["/usr/bin/python3", str(old_script), "--loop"],
        }))
        assert central_daemon.plist_script_path() == str(old_script)
        drifted, running, here = central_daemon.plist_drift()
        assert drifted is True, "plist 指着旧版本却没判成漂移"
        assert running == str(old_script) and here.endswith("central_daemon.py")

        # --install 必须把 plist 改指当前这一份（这里 mock 掉 launchctl，
        # 门禁不真的去启停用户的守护）。
        from unittest import mock
        calls = []
        with mock.patch.object(central_daemon, "launchctl",
                              side_effect=lambda *a, **k: calls.append(a) or 0), \
             mock.patch.object(central_daemon, "wait_for_job_gone", return_value=True), \
             mock.patch.object(central_daemon, "verify_job_running",
                               return_value=(True, {"status": "running", "pid": 4242})), \
             mock.patch.object(central_daemon, "log"):
            rc = central_daemon.install(15)
        assert rc == 0, "改指新版本的 install 失败"
        drifted, running, here = central_daemon.plist_drift()
        assert drifted is False, f"--install 之后 plist 仍指向旧脚本：{running}"
        assert central_daemon.plist_script_path() == str(
            central_daemon.HERE / "central_daemon.py")
        assert any("bootout" in " ".join(str(x) for x in c) for c in calls), \
            f"--install 没有先停旧实例：{calls}"
        joined = [" ".join(str(x) for x in c) for c in calls]
        enable_i = next((i for i, c in enumerate(joined) if "enable" in c), None)
        bootstrap_i = next((i for i, c in enumerate(joined) if "bootstrap" in c), None)
        assert enable_i is not None and bootstrap_i is not None and enable_i < bootstrap_i, \
            f"被 launchd 禁用的 label 必须先 enable 再 bootstrap：{calls}"

        # 阴性对照：bootstrap 即使返回 0，回读不到运行中 pid 也必须失败。
        # 否则又会回到「安装命令成功、开关写开、实际没有进程」的静默失效。
        logs = []
        with mock.patch.object(central_daemon, "launchctl", return_value=0), \
             mock.patch.object(central_daemon, "wait_for_job_gone", return_value=True), \
             mock.patch.object(central_daemon, "verify_job_running",
                               return_value=(False, {"status": "not_installed", "pid": None})), \
             mock.patch.object(central_daemon, "log", side_effect=logs.append):
            rc = central_daemon.install(15)
        assert rc == 1, "回读不到守护进程却报安装成功"
        assert any("回读不到运行中的守护进程" in line for line in logs), logs
    finally:
        central_daemon.PLIST_PATH = real_plist
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)
    print("selftest ok: 升级后守护改指新版本目录，旧 plist 漂移可被 --status 看出。")


def test_daemon_maintenance_mode_is_zero_touch():
    """维护模式只能刷新磁盘与安全回收，不能路由或碰项目分支。"""
    import importlib
    from unittest import mock

    sys.path.insert(0, str(OPS))
    import central_daemon
    importlib.reload(central_daemon)

    with mock.patch.object(central_daemon.control_state, "is_enabled", return_value=True), \
         mock.patch.object(central_daemon.control_state, "is_paused", return_value=False), \
         mock.patch.object(central_daemon, "_disk_pressure") as disk, \
         mock.patch.object(central_daemon, "maybe_reap") as reap, \
         mock.patch.object(central_daemon, "_reap_low_disk_signature_clones",
                           return_value={"called": True, "removed": 0}) as sig_reap, \
         mock.patch.object(central_daemon, "_reap_backend_orphans") as backends, \
         mock.patch.object(central_daemon, "_reap_dead_worktrees") as worktrees, \
         mock.patch.object(central_daemon, "_reap_orphan_residue") as residue, \
         mock.patch.object(central_daemon, "_git_gc_maintenance") as gc, \
         mock.patch.object(central_daemon, "_disk_free_gb", return_value=8.0), \
         mock.patch.object(central_daemon, "run_kgctl") as kgctl, \
         mock.patch.object(central_daemon, "load_state", return_value={}), \
         mock.patch.object(central_daemon, "save_state"):
        result = central_daemon.run_maintenance_cycle()

    assert result["maintenance_only"] is True
    disk.assert_called_once_with()
    reap.assert_called_once_with()
    sig_reap.assert_called_once_with(8.0)
    backends.assert_called_once_with()
    worktrees.assert_called_once_with()
    residue.assert_called_once_with()
    gc.assert_called_once_with()
    kgctl.assert_not_called()
    assert result["low_disk_signature_reap"] == {"called": True, "removed": 0}
    print("selftest ok: 维护模式只刷新磁盘闸和安全回收，route/land/port/resolve/exec 全不调用。")


def test_low_disk_gate_reaps_signature_clones():
    """磁盘闸报低盘时，必须在同一轮联动零损失签名副本回收。"""
    import importlib
    from types import SimpleNamespace
    from unittest import mock

    sys.path.insert(0, str(OPS))
    import central_daemon
    importlib.reload(central_daemon)

    reaper = SimpleNamespace(
        reap_code_sign_clones=mock.Mock(return_value=(2, 3.0e9)))
    env = {"KG_DISK_GATE_SIGNATURE_REAP": "1",
           "KG_DISK_GATE_SIGNATURE_REAP_INTERVAL_S": "300"}

    with mock.patch.dict(os.environ, env), \
         mock.patch.object(central_daemon,
                           "DISK_GATE_SIGNATURE_REAP_INTERVAL_S", 300), \
         mock.patch.object(central_daemon, "_load_disk_reap_module",
                           return_value=reaper) as load_reaper, \
         mock.patch.object(central_daemon, "load_state", return_value={}), \
         mock.patch.object(central_daemon, "save_state") as save, \
         mock.patch.object(central_daemon, "log"):
        result = central_daemon._reap_low_disk_signature_clones(8.0, dry=False)

    assert result == {"called": True, "dry": False, "removed": 2,
                      "freed_gb": 3.0}
    load_reaper.assert_called_once_with()
    reaper.reap_code_sign_clones.assert_called_once_with(dry=False)
    save.assert_called_once()
    saved = save.call_args.args[0]
    assert saved["last_low_disk_signature_reap_ts"] > 0

    reaper.reap_code_sign_clones.reset_mock()
    now = _time.time()
    with mock.patch.dict(os.environ, env), \
         mock.patch.object(central_daemon,
                           "DISK_GATE_SIGNATURE_REAP_INTERVAL_S", 300), \
         mock.patch.object(central_daemon, "_load_disk_reap_module",
                           return_value=reaper) as load_reaper, \
         mock.patch.object(central_daemon, "load_state",
                           return_value={"last_low_disk_signature_reap_ts": now}), \
         mock.patch.object(central_daemon, "save_state") as save, \
         mock.patch.object(central_daemon, "log"):
        result = central_daemon._reap_low_disk_signature_clones(8.0, dry=False)

    assert result == {"called": False, "reason": "throttled"}
    load_reaper.assert_not_called()
    reaper.reap_code_sign_clones.assert_not_called()
    save.assert_not_called()

    reaper.reap_code_sign_clones.reset_mock()
    with mock.patch.dict(os.environ, env), \
         mock.patch.object(central_daemon,
                           "DISK_GATE_SIGNATURE_REAP_INTERVAL_S", 300), \
         mock.patch.object(central_daemon, "_load_disk_reap_module",
                           return_value=reaper) as load_reaper:
        result = central_daemon._reap_low_disk_signature_clones(25.0, dry=False)

    assert result == {"called": False, "reason": "not_low_disk"}
    load_reaper.assert_not_called()
    reaper.reap_code_sign_clones.assert_not_called()

    reaper.reap_code_sign_clones.reset_mock()
    with mock.patch.dict(os.environ, env), \
         mock.patch.object(central_daemon,
                           "DISK_GATE_SIGNATURE_REAP_INTERVAL_S", 300), \
         mock.patch.object(central_daemon, "_load_disk_reap_module",
                           return_value=reaper), \
         mock.patch.object(central_daemon, "load_state", return_value={}), \
         mock.patch.object(central_daemon, "save_state") as save, \
         mock.patch.object(central_daemon, "log"):
        result = central_daemon._reap_low_disk_signature_clones(8.0, dry=True)

    assert result == {"called": True, "dry": True, "removed": 2,
                      "freed_gb": 3.0}
    reaper.reap_code_sign_clones.assert_called_once_with(dry=True)
    save.assert_not_called()

    with mock.patch.dict(os.environ, env), \
         mock.patch.object(central_daemon,
                           "DISK_GATE_SIGNATURE_REAP_INTERVAL_S", 300), \
         mock.patch.object(central_daemon, "_load_disk_reap_module",
                           side_effect=RuntimeError("boom")), \
         mock.patch.object(central_daemon, "load_state", return_value={}), \
         mock.patch.object(central_daemon, "save_state") as save, \
         mock.patch.object(central_daemon, "log") as log:
        result = central_daemon._reap_low_disk_signature_clones(8.0, dry=False)

    assert result["called"] is True and "boom" in result["error"]
    assert log.called and save.call_count == 0

    ctx = {"dry": True}
    with mock.patch.object(central_daemon, "_disk_free_gb", return_value=8.0), \
         mock.patch.object(central_daemon, "_reap_low_disk_signature_clones",
                           side_effect=RuntimeError("boom")) as sig_reap, \
         mock.patch.object(central_daemon, "_reap_backend_orphans") as backends, \
         mock.patch.object(central_daemon, "_reap_dead_worktrees") as worktrees, \
         mock.patch.object(central_daemon, "_reap_orphan_residue") as residue, \
         mock.patch.object(central_daemon, "_git_gc_maintenance") as gc, \
         mock.patch.object(central_daemon, "log"):
        result = central_daemon._pass_reap(ctx)

    sig_reap.assert_called_once_with(8.0, dry=True)
    backends.assert_called_once_with()
    worktrees.assert_called_once_with()
    residue.assert_called_once_with()
    gc.assert_called_once_with()
    assert "error" in ctx["low_disk_signature_reap"]
    assert "error" not in result
    print("selftest ok: 低盘门禁同轮联动签名副本回收，节流/dry-run/异常均不越界。")


def test_daemon_install_preserves_maintenance_mode():
    """重装/升级不能把零触碰维护模式静默改回完整自动挡。

    preview.80 的真实故障：`install.sh` 重写 launchd plist 时没有带上
    `--maintenance-only`，于是「只做磁盘维护」的守护在下次安装后变成会
    route/land 的完整自动挡。这里锁住三件事：
      1. 已装 plist 是维护模式时，普通重装继续是维护模式；
      2. 显式环境变量/CLI 仍可有意覆盖（既能强制维护，也能强制完整）；
      3. 模式写进 plist，下一次安装不依赖上一次进程的环境。
    """
    import importlib
    import plistlib as _plistlib
    from unittest import mock

    sys.path.insert(0, str(OPS))
    import central_daemon
    importlib.reload(central_daemon)

    tmp = Path(tempfile.mkdtemp(prefix="kg-plist-mode-"))
    real_plist = central_daemon.PLIST_PATH
    central_daemon.PLIST_PATH = tmp / "com.codex-autopilot.daemon.plist"
    try:
        script = str(central_daemon.HERE / "central_daemon.py")
        central_daemon.PLIST_PATH.write_bytes(_plistlib.dumps({
            "Label": central_daemon.PLIST_LABEL,
            "ProgramArguments": ["/usr/bin/python3", script,
                                 "--loop", "--maintenance-only"],
        }))

        # 普通重装：环境变量为空，继承已装 plist 的维护模式。
        calls = []
        with mock.patch.dict(os.environ, {"KG_DAEMON_MAINTENANCE_ONLY": ""}), \
             mock.patch.object(central_daemon, "launchctl",
                              side_effect=lambda *a, **k: calls.append(a) or 0), \
             mock.patch.object(central_daemon, "wait_for_job_gone", return_value=True), \
             mock.patch.object(central_daemon, "verify_job_running",
                               return_value=(True, {"status": "running", "pid": 4242})), \
             mock.patch.object(central_daemon, "log"):
            assert central_daemon.plist_maintenance_only() is True
            assert central_daemon.install(15) == 0

        after = central_daemon.plist_program_arguments()
        assert after is not None and "--maintenance-only" in after, (
            "普通重装把维护模式丢了；launchd 又会 route/land"
        )

        # 显式覆盖：环境变量 false 才能退出维护模式；CLI 显式 true 能强制。
        with mock.patch.dict(os.environ, {"KG_DAEMON_MAINTENANCE_ONLY": "0"}):
            assert "--maintenance-only" not in central_daemon.build_plist(15)["ProgramArguments"]
        assert "--maintenance-only" in central_daemon.build_plist(
            15, True)["ProgramArguments"]
        assert "--maintenance-only" not in central_daemon.build_plist(
            15, False)["ProgramArguments"]
    finally:
        central_daemon.PLIST_PATH = real_plist
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)
    print("selftest ok: 已装维护模式在重装后仍是维护模式，显式开关才能改变它。")


def test_installer_first_install_daemon_is_explicit():
    """守护首次安装必须显式授权，且回读 launchd 运行后才报成功。

    L-0004 的真实故障：`install.sh` 只在 plist 已存在时改指守护。plist 被清掉后
    每次安装都成功、launchd 里没有 job，control.json 却仍显示常驻开启。这里用
    假 launchctl 端到端跑安装器：默认不写 plist，只有 --install-daemon 才写，
    并且 bootstrap 后回读不到 pid 时 install 不能返回 0。
    """
    import json as _json
    import shutil

    installed_version = _installed_version()
    with tempfile.TemporaryDirectory(prefix="autopilot-daemon-first-install-") as tmp:
        root = Path(tmp)
        source = root / "source"
        shutil.copytree(OPS.parent, source, ignore=shutil.ignore_patterns(".git"))
        _make_state_root(source)
        run(["git", "init", "-q", "-b", "main", str(source)])
        run(["git", "-C", str(source), "config", "user.email", "selftest@example.invalid"])
        run(["git", "-C", str(source), "config", "user.name", "Autopilot Selftest"])
        run(["git", "-C", str(source), "add", "."])
        run(["git", "-C", str(source), "commit", "-qm", "fixture"])
        trunk = root / "source-trunk"
        run(["git", "-C", str(source), "worktree", "add", "-q", "--detach", str(trunk), "main"])

        fake_bin = root / "bin"
        fake_bin.mkdir()
        fake_launchctl = fake_bin / "launchctl"
        fake_launchctl.write_text(
            "#!/bin/sh\n"
            'STATE_FILE="${KG_FAKE_LAUNCHCTL_STATE_FILE:?}"\n'
            'case "$1" in\n'
            '  print)\n'
            '    if [ "$(cat "$STATE_FILE" 2>/dev/null)" = "running" ]; then\n'
            "      printf 'state = running\\n'\n"
            "      printf 'pid = 4242\\n'\n"
            "      printf 'KG_REPO => %s\\n' \"${KG_FAKE_PROJECT:-/tmp/fixture}\"\n"
            "      exit 0\n"
            "    fi\n"
            "    exit 1\n"
            "    ;;\n"
            '  bootout) printf "gone\\n" > "$STATE_FILE" ;;\n'
            '  bootstrap) printf "running\\n" > "$STATE_FILE" ;;\n'
            "esac\n"
            "exit 0\n",
            encoding="utf-8")
        fake_launchctl.chmod(0o755)

        def install_env(home, state_file):
            home.mkdir(parents=True)
            state_file.write_text("gone\n", encoding="utf-8")
            env = os.environ.copy()
            env["HOME"] = str(home)
            env["PATH"] = str(fake_bin) + os.pathsep + env.get("PATH", "")
            env["KG_DAEMON_LABEL"] = "com.codex-autopilot.fixture.daemon"
            env["KG_FAKE_LAUNCHCTL_STATE_FILE"] = str(state_file)
            env["KG_FAKE_PROJECT"] = str(source)
            return env

        plist_name = "com.codex-autopilot.fixture.daemon.plist"
        install = source / "install.sh"
        base = ["bash", str(install), "--trunk", str(trunk),
                "--no-seed", "--no-marketplace", "--no-companion"]

        home_default = root / "home-default"
        default_env = install_env(home_default, root / "launchctl-default")
        default = run(base + [str(source)], env=default_env, check=False)
        assert default.returncode == 0, \
            f"默认安装失败:\n{default.stdout}\n{default.stderr}"
        assert "本机集成按默认策略跳过" in default.stdout, default.stdout
        assert not (home_default / "Library" / "LaunchAgents" / plist_name).exists(), \
            "默认安装擅自写了守护 plist"

        home_explicit = root / "home-explicit"
        explicit_state = root / "launchctl-explicit"
        explicit_env = install_env(home_explicit, explicit_state)
        explicit = run(base + ["--install-daemon", str(source)],
                       env=explicit_env, check=False)
        assert explicit.returncode == 0, \
            f"显式首次安装失败:\n{explicit.stdout}\n{explicit.stderr}"
        assert "首次安装" in explicit.stdout, explicit.stdout
        plist = home_explicit / "Library" / "LaunchAgents" / plist_name
        assert plist.is_file(), "显式 --install-daemon 没有写 plist"
        assert explicit_state.read_text(encoding="utf-8").strip() == "running", \
            "安装器没有回读到运行中的 launchd job"
        meta = _json.loads(
            (home_explicit / "plugins" / "codex-autopilot" / "releases"
             / installed_version / ".codex-autopilot-source.json").read_text(encoding="utf-8"))
        assert meta["dirty"] is False, f"首次安装混入了未提交改动：{meta}"

    print("selftest ok: 首次安装守护必须显式 --install-daemon，且回读 launchd 后才报成功。")


def test_daemon_control_action():
    """后台常驻开关必须真启停 launchd，而不是只改偏好位。

    面板上的「后台常驻」如果只写配置、不装守护，用户会以为关掉 Codex 还能推进，
    实际什么都没在跑。这里锁住三件事：总闸关掉时拒绝、开启/关闭真转发到
    `central_daemon.py --install/--uninstall`、安装失败不谎报已开启。
    """
    import importlib

    home = tempfile.mkdtemp(prefix="kg-daemon-ctl-")
    project = Path(tempfile.mkdtemp(prefix="kg-daemon-ctl-proj-"))
    (project / "ops" / "truth").mkdir(parents=True)
    (project / "ops" / "truth" / "ledger.jsonl").write_text("", encoding="utf-8")
    old_home = os.environ.get("KG_DAEMON_HOME")
    old_repo = os.environ.get("KG_REPO")
    os.environ["KG_DAEMON_HOME"] = home
    os.environ["KG_REPO"] = str(project)
    try:
        sys.path.insert(0, str(OPS))
        import control_state
        import central_mcp
        importlib.reload(control_state)
        importlib.reload(central_mcp)

        calls = []
        real_run = central_mcp._run

        def fake_run(argv, extra_env=None, timeout=900):
            calls.append(list(argv))
            return "fake launchctl ok", 0

        central_mcp._run = fake_run

        # 总闸关掉后，连后台常驻开关都不许碰 launchd。
        control_state.set_keys(enabled=False, daemon_enabled=False)
        refused, rc = central_mcp.control_action("enable_daemon")
        assert rc == 2, f"总闸关掉后 enable_daemon 竟然返回 {rc}"
        assert "AUTOPILOT_DISABLED" in str(refused), refused
        assert calls == [], f"总闸关掉后仍去动了 launchd: {calls}"
        assert control_state.load()["daemon_enabled"] is False

        control_state.set_keys(enabled=True)

        payload, rc = central_mcp.control_action("enable_daemon")
        assert rc == 0, f"开启后台常驻失败: {payload}"
        assert calls and calls[-1][-1] == "--install", \
            f"开启后台常驻没真调 --install: {calls}"
        assert control_state.load()["daemon_enabled"] is True

        calls.clear()
        payload, rc = central_mcp.control_action("disable_daemon")
        assert rc == 0, f"关闭后台常驻失败: {payload}"
        assert calls and calls[-1][-1] == "--uninstall", \
            f"关闭后台常驻没真调 --uninstall: {calls}"
        assert control_state.load()["daemon_enabled"] is False

        # 真装不上时不能把偏好写成「已开启」。
        control_state.set_keys(daemon_enabled=False)

        def failing_run(argv, extra_env=None, timeout=900):
            return "launchctl bootstrap 失败", 1

        central_mcp._run = failing_run
        payload, rc = central_mcp.control_action("enable_daemon")
        assert rc == 1, f"launchd 安装失败却返回成功: {rc}"
        assert control_state.load()["daemon_enabled"] is False, \
            "launchd 安装失败却把偏好写成已开启"
    finally:
        # 打桩不还原会污染后面的测试：它们会拿到假的 launchctl 结果。
        central_mcp._run = real_run
        if old_home is None:
            os.environ.pop("KG_DAEMON_HOME", None)
        else:
            os.environ["KG_DAEMON_HOME"] = old_home
        if old_repo is None:
            os.environ.pop("KG_REPO", None)
        else:
            os.environ["KG_REPO"] = old_repo
        import shutil
        shutil.rmtree(home, ignore_errors=True)
        shutil.rmtree(project, ignore_errors=True)
    print("selftest ok: 后台常驻开关真启停 launchd，失败不谎报。")


def test_companion_contract():
    """菜单栏 Companion 只有一条通道：ops/companion_api.py。

    查三件事：打包元数据齐全（否则装出来是个没服务菜单的壳）、用户入口真的接上了
    （快捷键/截图/拖入/服务菜单，缺一个就是少一个入口）、总闸关掉后这个通道同样拒绝新需求。
    真编译 .app 需要 swiftc，默认跳过；设 AUTOPILOT_SELFTEST_COMPANION=1 会真编一次。
    """
    import importlib
    import json as _json
    import shutil

    companion = OPS.parent / "companion"
    build = companion / "build.sh"
    plist = companion / "Info.plist"
    source = companion / "Sources" / "CodexAutopilotCompanion" / "main.swift"
    assert build.is_file() and os.access(build, os.X_OK), "companion/build.sh 缺失或不可执行"
    assert plist.is_file() and source.is_file(), "Companion 打包元数据缺失"

    plist_text = plist.read_text(encoding="utf-8")
    for needle in ("LSUIElement", "sendToAutopilot",
                   "com.douxian.codex-autopilot.companion"):
        assert needle in plist_text, f"Info.plist 缺少 {needle}"

    source_text = source.read_text(encoding="utf-8")
    for needle in ("kVK_ANSI_A", "kVK_ANSI_S", "kVK_ANSI_D", "/usr/sbin/screencapture",
                   "registerForDraggedTypes", "servicesProvider", "companion_api",
                   # 附件必须看得见、撤得掉，不能退化成一个数字
                   "lastPathComponent", "xmark.circle.fill",
                   # 「打开 Codex」按 bundle id 激活，不去猜应用路径
                   "com.openai.codex", "openCodex",
                   # 主面板在 Codex 本体里：菜单栏只负责送回去，HTML 驾驶舱是备用
                   "openCodexPanel", "openCockpit", "onOpenCockpit",
                   # 仅在待办集合变化时发系统提醒，轮询不重复打扰
                   "UNUserNotificationCenter", "notifyIfNeeded",
                   "Codex 自动挡需要你处理", "lastAttentionFingerprint"):
        assert needle in source_text, f"Companion 源码缺少 {needle}"

    # 「完整面板」不许把浏览器里的驾驶舱当主面板直接打开。
    primary_panel = source_text.split("func openPanel()", 1)[1].split(
        "func openCockpit()", 1)[0]
    assert 'call(["panel"])' not in primary_panel, \
        "菜单栏「完整面板」又去开 HTML 驾驶舱了，主面板必须在 Codex 里"
    # Companion 不许自己造第二套任务账本或第二套状态文件。
    for forbidden in ("intake.jsonl", "ledger.jsonl", "control.json"):
        assert forbidden not in source_text, f"Companion 自己碰了 {forbidden}"

    api = OPS / "companion_api.py"
    home = tempfile.mkdtemp(prefix="kg-companion-home-")
    staged_repo = Path(tempfile.mkdtemp(prefix="kg-companion-repo-"))
    empty_repo = Path(tempfile.mkdtemp(prefix="kg-companion-empty-"))
    old_daemon_home = os.environ.get("KG_DAEMON_HOME")
    old_repo = os.environ.get("KG_REPO")
    os.environ["KG_DAEMON_HOME"] = home
    try:
        def api_run(*args, repo=None):
            env = os.environ.copy()
            if repo is not None:
                env["KG_REPO"] = str(repo)
            return run([sys.executable, str(api), *args],
                       cwd=str(OPS.parent), env=env, check=False)

        os.environ["KG_REPO"] = str(OPS.parent)
        status = _json.loads(api_run("status").stdout)
        assert status["ok"] is True and status["enabled"] is True
        assert status["lifecycle"] == "on"
        assert status["project"] == str(OPS.parent.resolve())
        for key in ("switches", "attention", "daemon", "recent_completed"):
            assert key in status, f"status 输出缺少 {key}"

        off = _json.loads(api_run("disable").stdout)
        assert off["enabled"] is False and off["lifecycle"] == "off"
        refused = api_run("intake", "总闸关掉后不该收需求")
        assert refused.returncode == 2 and "AUTOPILOT_DISABLED" in refused.stdout, \
            f"关掉总闸后 Companion 通道仍收需求: {refused.stdout}{refused.stderr}"
        back = _json.loads(api_run("enable").stdout)
        assert back["enabled"] is True and back["lifecycle"] == "on"

        # 附件与需求原话分开：--attach 进 files，不改写用户那句话。
        sys.path.insert(0, str(OPS))
        import companion_api
        importlib.reload(companion_api)
        text, files = companion_api._split_attachments(
            ["--attach", "/tmp/shot.png", "左边", "排版", "坏了", "-a", "/tmp/a.log"])
        assert text == "左边 排版 坏了", text
        assert files == ["/tmp/shot.png", "/tmp/a.log"], files
        assert companion_api._split_attachments(["--attach"]) == ("", [])

        # open status 指向真实状态文件；没有就如实报错，不编一个路径出来。
        (staged_repo / "docs").mkdir(parents=True)
        mainline = staged_repo / "docs" / "PRODUCT_MAINLINE.md"
        mainline.write_text("# 主线\n", encoding="utf-8")
        opened = _json.loads(api_run("open", "status", repo=staged_repo).stdout)
        # 状态根会被 resolve（macOS 的 /var 是指向 /private/var 的软链），按解析后的路径比。
        assert opened["ok"] is True and opened["path"] == str(mainline.resolve()), opened
        missing = api_run("open", "status", repo=empty_repo)
        assert missing.returncode == 1 and '"ok": false' in missing.stdout
        unknown = api_run("nonsense")
        assert unknown.returncode == 2 and "UNKNOWN_ACTION" in unknown.stdout
    finally:
        if old_daemon_home is None:
            os.environ.pop("KG_DAEMON_HOME", None)
        else:
            os.environ["KG_DAEMON_HOME"] = old_daemon_home
        if old_repo is None:
            os.environ.pop("KG_REPO", None)
        else:
            os.environ["KG_REPO"] = old_repo
        shutil.rmtree(home, ignore_errors=True)
        shutil.rmtree(staged_repo, ignore_errors=True)
        shutil.rmtree(empty_repo, ignore_errors=True)

    print("selftest ok: Companion 契约（打包元数据、快捷键/截图/拖入/服务入口、"
          "总闸关掉后同一通道拒收）。")

    if os.environ.get("AUTOPILOT_SELFTEST_COMPANION") == "1":
        built = run(["bash", str(build)], cwd=str(companion), check=False)
        assert built.returncode == 0, f"Companion 编译失败:\n{built.stdout}\n{built.stderr}"
        app = companion / "dist" / "CodexAutopilotCompanion.app"
        assert (app / "Contents" / "MacOS" / "CodexAutopilotCompanion").is_file()
        assert (app / "Contents" / "Info.plist").is_file()
        print("selftest ok: Companion 真编译出可安装的 .app。")


def test_panel_contract():
    """面板只通过 MCP 工具读写，而且它引用的每个元素都真实存在。

    这一条防的是「面板看着对、其实点不动」：id 对不上时按钮就是死的，
    HTML/JS 语法检查完全看不出来。同时也挡住「面板自己造第二套工具/开关」。
    """
    import re

    panel = OPS.parent / "ui" / "panel.html"
    if not panel.exists():
        panel = OPS.parent / "plugin" / "ui" / "panel.html"
    html = panel.read_text(encoding="utf-8")
    script = "\n".join(re.findall(r"<script>([\s\S]*?)</script>", html))
    assert script.strip(), "面板里没有脚本，等于没接上控制层"

    # 原生感必须来自官方 Apps SDK UI 语义 token，不是另写一套色板。
    # 顺序是硬契约：官方 token -> 旧宿主变量 -> 独立浏览器兜底色。
    root_css = html.split("<style>", 1)[1].split("</style>", 1)[0]
    root_css = root_css.split(":root{", 1)[1].split("}", 1)[0]
    required_tokens = (
        ("--bg", "--color-surface-secondary", "--color-background-secondary"),
        ("--surface", "--color-surface", "--color-background-primary"),
        ("--surface-2", "--color-surface-secondary", "--color-background-secondary"),
        ("--surface-3", "--color-surface-tertiary", "--color-background-tertiary"),
        ("--ink", "--color-text", "--color-text-primary"),
        ("--line", "--color-border", "--color-border-primary"),
    )
    for local, official, legacy in required_tokens:
        match = re.search(re.escape(local) + r"\s*:\s*var\(([^;]+);", root_css)
        assert match, f"面板主题缺少 {local} 的 token 映射"
        chain = match.group(1)
        assert chain.find(official) < chain.find("#"), (
            f"{local} 没有优先使用官方 token：{chain}")
    semantic_soft_tokens = {
        "success": ("--ok-soft", "--color-background-success-soft", "--green-25"),
        "warning": ("--warn-soft", "--color-background-warning-soft", "--orange-25"),
        "danger": ("--err-soft", "--color-background-danger-soft", "--red-25"),
    }
    semantic_border_tokens = {
        "success": ("--ok-line", "--color-border-success-surface", "--color-border-success"),
        "warning": ("--warn-line", "--color-border-warning-surface", "--color-border-warning"),
        "danger": ("--err-line", "--color-border-danger-surface", "--color-border-danger"),
    }
    for semantic, (local, official, primitive) in semantic_soft_tokens.items():
        match = re.search(re.escape(local) + r"\s*:\s*var\(([^;]+);", root_css)
        assert match, f"面板主题缺少 {local} 的 token 映射"
        chain = match.group(1)
        assert chain.find(official) < chain.find(primitive) < chain.find("#"), (
            f"{local} 没有按 官方 token -> primitive token -> 兜底色 排序：{chain}")
    for semantic, (local, official, legacy) in semantic_border_tokens.items():
        match = re.search(re.escape(local) + r"\s*:\s*var\(([^;]+);", root_css)
        assert match, f"面板主题缺少 {local} 的 token 映射"
        chain = match.group(1)
        assert chain.find(official) < chain.find("#"), (
            f"{local} 没有优先使用官方 token：{chain}")

    dom_ids = set(re.findall(r'id="([^"]+)"', html))
    used_ids = set(re.findall(r'\bel\("([^"]+)"\)', script))
    created_ids = set(re.findall(r'\.id\s*=\s*"([^"]+)"', script))
    missing = sorted(used_ids - dom_ids - created_ids)
    assert not missing, f"面板引用了不存在的元素：{missing}"

    sys.path.insert(0, str(OPS))
    import central_mcp
    import control_state

    tool_names = {tool["name"] for tool in central_mcp.TOOLS}
    called = set(re.findall(r'callTool\("([^"]+)"', script))
    assert called <= tool_names, f"面板调了不存在的工具：{sorted(called - tool_names)}"
    assert "route_preview" in called, "输入落点预览没有调用 route_preview，删了功能门禁也会绿"
    assert re.search(
        r'callTool\("route_preview",\s*\{[^}]*\bcwd\s*:\s*currentCwd\(\)', script
    ), "route_preview 没有传当前 cwd，跨项目预览会判不清"

    # 宿主能力边界：面板走官方 entrypoint，不伪造置顶或侧栏默认展开。
    render_tool = next(
        (t for t in central_mcp.TOOLS if t["name"] == "render_autopilot_panel"), None)
    assert render_tool is not None, "面板没有注册入口工具"
    assert render_tool["_meta"]["ui"]["resourceUri"] == "ui://autopilot/panel-v2.html"
    entrypoints = render_tool["_meta"]["openai/ui"]["entrypoints"]
    assert {e.get("type") for e in entrypoints} == {"global", "thread"}, (
        f"面板入口应同时支持全局与会话：{entrypoints}")

    switch_keys = set(re.findall(r'data-key="([^"]+)"', html))
    unknown = sorted(switch_keys - set(control_state.DEFAULTS))
    assert not unknown, f"面板有控制层不认识的开关：{unknown}"

    # 首屏必须能回答「当前绑定哪个项目」：面板元素、控制层字段、真实名字三边都在。
    assert "projectLine" in dom_ids, "面板首屏缺少绑定项目那一行"
    assert "intakeRoute" in dom_ids, "面板首屏缺少输入落点预览那一行"
    payload = central_mcp._status_payload(fast=True)
    project = payload.get("project")
    assert isinstance(project, dict), "控制层没有把绑定项目吐给面板"
    assert project.get("name"), "绑定项目没有名字，面板会显示未绑定"
    assert project.get("path"), "绑定项目没有路径，用户无法确认是哪一个"

    # 首屏必须按「项目 → 路线 → 工作项 → 验收」归口，而不是把所有台账混成一口锅。
    folders = payload.get("project_folders") or {}
    rows = folders.get("folders") or []
    assert rows, "控制层没有产出项目文件夹，面板无法按项目归类"
    folder = rows[0]
    assert folder.get("path") == project.get("path"), "项目文件夹没有绑定当前项目"
    assert folder.get("current_step"), "项目文件夹没有当前步骤"
    for key in ("doing_items", "todo_items", "human_acceptance", "counts"):
        assert key in folder, f"项目文件夹缺少 {key}"

    # 多项目不是把工作项堆在同一口锅：注册表另一个项目必须按自己的 path 单独出现。
    # 用临时状态根隔离测试，绝不写当前项目的真实注册表。
    with tempfile.TemporaryDirectory(prefix="autopilot-project-folder-") as tmp:
        state = Path(tmp) / "current"
        foreign = Path(tmp) / "foreign"
        (state / "ops" / "truth").mkdir(parents=True)
        (foreign / "ops" / "truth").mkdir(parents=True)
        import json as _json
        (state / "ops" / "truth" / "mainline.json").write_text(
            _json.dumps({"product": "当前产品"}, ensure_ascii=False), encoding="utf-8")
        (foreign / "ops" / "truth" / "mainline.json").write_text(
            _json.dumps({"product": "另一个产品"}, ensure_ascii=False), encoding="utf-8")
        (foreign / "ops" / "truth" / "ledger.jsonl").write_text(
            _json.dumps({"id": "L-9001", "title": "另一个项目的工作项", "status": "doing",
                         "source_thread_id": "thread-foreign"}, ensure_ascii=False) + "\n",
            encoding="utf-8")
        (foreign / "ops" / "truth" / "quality-report.json").write_text(
            _json.dumps({"passed": False, "humanReview": {"completed": 0}},
                        ensure_ascii=False),
            encoding="utf-8")
        registry = state / "ops" / "truth" / "project_folders.json"
        registry.write_text(_json.dumps({"folders": [
            {"id": "foreign", "name": "另一个项目", "path": str(foreign),
             "active": False, "source_thread_id": "thread-foreign"}]}, ensure_ascii=False),
            encoding="utf-8")
        # 装出来的 release 目录带 .mcp.json，绑定守卫会拒绝临时 KG_REPO；
        # 这里复制源码式 ops/ 并隔离 HOME，避免 current_ops() 回退到用户真实安装
        # 记录后再读到真实 .mcp.json。只为多项目探针构造无插件绑定的运行布局。
        probe_ops = Path(tmp) / "probe-ops"
        shutil.copytree(OPS, probe_ops,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        probe_home = Path(tmp) / "probe-home"
        probe_home.mkdir()
        script = (
            "import json,sys\n"
            "sys.path.insert(0,%r)\n"
            "import central_mcp\n"
            "p=central_mcp._status_payload(fast=True)['project_folders']\n"
            "print(json.dumps(p,ensure_ascii=False))\n" % str(probe_ops))
        env = os.environ.copy()
        env["KG_REPO"] = str(state)
        env["HOME"] = str(probe_home)
        probe = subprocess.run([sys.executable, "-c", script], cwd=str(tmp), env=env,
                               capture_output=True, text=True)
        assert probe.returncode == 0, f"多项目状态探针失败：{probe.stderr[-500:]}"
        multi = _json.loads(probe.stdout.strip().splitlines()[-1])
        rows2 = multi.get("folders") or []
        assert len(rows2) >= 2, "注册表里的第二个项目没有出现在项目文件夹里"
        row = next((r for r in rows2
                    if Path(str(r.get("path") or "")).resolve() == foreign.resolve()), None)
        assert row is not None, "第二个项目没有按自己的 path 单独成组"
        assert row.get("readable") is True, "读得到的项目被标成不可读"
        assert row.get("doing_items") and row["doing_items"][0].get("id") == "L-9001", \
            "跨项目工作项没有按项目归属"
        assert row.get("source_thread_id") == "thread-foreign", "跨项目来源对话丢失"

        # 质量门禁与工程验收不是同一口径：36 题 RED 和 50 题真人待办必须
        # 保持各自状态，不能被“项目可读 / 工作项可读”折叠成通过。
        registry.write_text(_json.dumps({"folders": [
            {"id": "foreign", "name": "另一个项目", "path": str(foreign),
             "active": False, "source_thread_id": "thread-foreign",
             "quality_gate": {
                 "report": "ops/truth/quality-report.json",
                 "checks": [
                     {"label": "36 题严格质量", "path": "passed", "equals": True},
                     {"label": "50 题真人盲评", "path": "humanReview.completed",
                      "equals": 50, "fail_status": "HUMAN_PENDING"}
                 ]
             }}]}, ensure_ascii=False), encoding="utf-8")
        probe = subprocess.run([sys.executable, "-c", script], cwd=str(OPS.parent), env=env,
                               capture_output=True, text=True)
        assert probe.returncode == 0, f"质量门禁状态探针失败：{probe.stderr[-500:]}"
        quality_rows = _json.loads(probe.stdout.strip().splitlines()[-1]).get("folders") or []
        quality = next((r for r in quality_rows
                        if Path(str(r.get("path") or "")).resolve() == foreign.resolve()), {})
        gate = quality.get("quality_gate") or {}
        assert gate.get("status") == "red", "36 题严格质量 RED 被折叠成了通过"
        assert [c.get("status") for c in gate.get("checks") or []] == ["red", "human_pending"], \
            "36 题 RED 与 50 题真人盲评待办没有分别保留"

        (foreign / "ops" / "truth" / "quality-report.json").write_text(
            _json.dumps({"passed": True, "humanReview": {"completed": 0}},
                        ensure_ascii=False),
            encoding="utf-8")
        probe = subprocess.run([sys.executable, "-c", "import json,sys; sys.path.insert(0, %r); "
                               "import central_mcp; print(json.dumps(central_mcp._project_folders(), "
                               "ensure_ascii=False))" % str(OPS)],
                               cwd=str(OPS.parent), env=env, capture_output=True, text=True)
        assert probe.returncode == 0, f"真人盲评状态探针失败：{probe.stderr[-500:]}"
        quality_rows = _json.loads(probe.stdout.strip().splitlines()[-1]).get("folders") or []
        quality = next((r for r in quality_rows
                        if Path(str(r.get("path") or "")).resolve() == foreign.resolve()), {})
        gate = quality.get("quality_gate") or {}
        assert gate.get("status") == "human_pending", "50 题真人盲评待办被折叠成了通过"

        # 报告损坏时必须 fail-closed 成不可读，不能因为读取器抛错或空 checks 就变绿。
        registry.write_text(_json.dumps({"folders": [
            {"id": "foreign", "name": "另一个项目", "path": str(foreign),
             "active": False,
             "quality_gate": {
                 "report": "quality-report.json",
                 "checks": [{"label": "损坏配置", "path": "passed"}],
             }}]}, ensure_ascii=False), encoding="utf-8")
        broken = subprocess.run([sys.executable, "-c", "import json,sys; sys.path.insert(0, %r); "
                                "import central_mcp; print(json.dumps(central_mcp._read_quality_gate(%r), "
                                "ensure_ascii=False))" % (str(OPS), str(foreign))],
                               cwd=str(OPS.parent), env=env, capture_output=True, text=True)
        assert broken.returncode == 0, f"损坏门禁配置没有安全降级：{broken.stderr[-500:]}"
        broken_gate = _json.loads(broken.stdout.strip().splitlines()[-1])
        assert broken_gate.get("status") == "unverified", "损坏门禁配置被误报成通过"

        # 36 题门禁变绿时，50 题盲评仍必须独立保持待人工，不能被折叠成整体通过。
        (foreign / "ops" / "truth" / "quality-report.json").write_text(
            _json.dumps({"passed": True}, ensure_ascii=False), encoding="utf-8")
        (foreign / "human-review.json").write_text(
            _json.dumps({"rows": [{"reviewStatus": "pending"}] * 50},
                        ensure_ascii=False), encoding="utf-8")
        registry.write_text(_json.dumps({"folders": [
            {"id": "foreign", "name": "另一个项目", "path": str(foreign),
             "active": False,
             "quality_gate": {
                 "report": "ops/truth/quality-report.json",
                 "checks": [
                     {"label": "36 题严格质量", "path": "passed", "equals": True},
                     {"label": "50 题真人盲评", "report": "human-review.json",
                      "path": "rows", "equals": 50, "fail_status": "HUMAN_PENDING",
                      "aggregate": {"mode": "count", "field": "reviewStatus",
                                    "equals": "reviewed"}},
                 ],
             }}]}, ensure_ascii=False), encoding="utf-8")
        split = subprocess.run([sys.executable, "-c", "import json,sys; sys.path.insert(0, %r); "
                                "import central_mcp; print(json.dumps(central_mcp._read_quality_gate(%r), "
                                "ensure_ascii=False))" % (str(OPS), str(foreign))],
                               cwd=str(OPS.parent), env=env, capture_output=True, text=True)
        assert split.returncode == 0, f"双质量口径探针失败：{split.stderr[-500:]}"
        split_gate = _json.loads(split.stdout.strip().splitlines()[-1])
        assert split_gate.get("status") == "human_pending", \
            "36 题变绿后，50 题真人盲评待办被折叠成了整体通过"
        states = {row.get("label"): row.get("status") for row in split_gate.get("checks") or []}
        assert states == {"36 题严格质量": "pass", "50 题真人盲评": "human_pending"}, \
            "36 题与 50 题盲评的状态没有分别保留"

    # 状态文本里那行「开关」必须把 auto_exec 报出来。少了它，一行全绿却一步
    # 没实现——用户以为需求在被做，其实只被记了账。守护静默死亡那条同源教训：
    # 机器可读的开关名（data-key）和给模型/CLI 读的那行字，必须同时覆盖 auto_exec。
    text = central_mcp._status_text(payload)
    switch_line = next((l for l in text.splitlines() if l.startswith("开关：")), "")
    assert switch_line, "状态文本里没有「开关」那一行"
    assert "自动实现=" in switch_line, \
        f"「开关」那行漏了 auto_exec，用户看不到需求是否会被真的实现：{switch_line!r}"
    assert "auto_exec" in switch_keys, "面板高级里没有 auto_exec 开关，用户无法自己打开"

    print(f"selftest ok: 面板元素（{len(used_ids)} 个）与工具（{len(called)} 个）"
          f"全部真实存在，项目文件夹按项目归口，开关项都在控制层里。")


def test_codex_native_bridge():
    """app-server 使用官方协议参数；历史数据库只读降级，不写宿主状态。"""
    import importlib
    import json as _json
    import sqlite3
    from unittest import mock

    sys.path.insert(0, str(OPS))
    import codex_native
    importlib.reload(codex_native)

    with tempfile.TemporaryDirectory(prefix="codex-fake-server-") as tmp:
        server = Path(tmp) / "fake_app_server.py"
        server.write_text(
            "import json, sys\n"
            "for line in sys.stdin:\n"
            "    req = json.loads(line)\n"
            "    method, rid = req.get('method'), req.get('id')\n"
            "    if rid is None:\n"
            "        continue\n"
            "    if method == 'thread/start':\n"
            "        result = {'thread': {'id': 'thread-1', 'cwd': '/tmp'}}\n"
            "    elif method == 'turn/start':\n"
            "        result = {'turn': {'id': 'turn-1'}}\n"
            "    else:\n"
            "        result = {}\n"
            "    print(json.dumps({'id': rid, 'result': result}), flush=True)\n",
            encoding="utf-8",
        )
        proc, error = codex_native._open_session([sys.executable, str(server)])
        assert error is None and proc is not None
        try:
            created, error = codex_native._session_request(
                proc, "thread/start", {"cwd": "/tmp"})
            assert error is None and created["thread"]["id"] == "thread-1"
            moved, error = codex_native._session_request(
                proc, "thread/section/move",
                {"threadId": "thread-1", "sectionId": "section-1"})
            assert error is None and moved == {}
            started, error = codex_native._session_request(
                proc, "turn/start", {
                    "threadId": "thread-1",
                    "input": codex_native._turn_input("请实现并验证这个任务"),
                })
            assert error is None and started["turn"]["id"] == "turn-1"
            assert codex_native._turn_input("x") == [{"type": "text", "text": "x"}]
        finally:
            codex_native._close_session(proc)

    with mock.patch.object(codex_native, "_rpc", return_value=(None, "unavailable")):
        with tempfile.TemporaryDirectory(prefix="codex-history-") as tmp:
            db_path = Path(tmp) / "history.sqlite"
            with sqlite3.connect(db_path) as db:
                db.executescript("""
                    CREATE TABLE thread_turns (
                        thread_id TEXT, completed_at INTEGER, started_at INTEGER, status TEXT
                    );
                    CREATE TABLE thread_items (
                        thread_id TEXT, item_type TEXT, rollout_ordinal INTEGER, item_json TEXT
                    );
                    INSERT INTO thread_turns VALUES ('historic-thread', 20, 10, 'idle');
                    INSERT INTO thread_items VALUES (
                        'historic-thread', 'userMessage', 1, '{"text":"历史标题"}'
                    );
                """)
            old_db, codex_native.HISTORY_DB = codex_native.HISTORY_DB, db_path
            try:
                snapshot = codex_native.snapshot()
                assert snapshot["available"] is False
                assert snapshot["transport"] == "history-read-only"
                assert snapshot["threads"][0]["id"] == "historic-thread"
                with sqlite3.connect(db_path) as db:
                    assert db.execute("SELECT count(*) FROM thread_turns").fetchone()[0] == 1
            finally:
                codex_native.HISTORY_DB = old_db

    fake_proc = object()
    with mock.patch.object(codex_native, "_session", return_value=(fake_proc, None)) as session_mock, \
            mock.patch.object(codex_native, "_session_request", side_effect=[
                ({"thread": {"id": "thread-dispatch", "cwd": "/tmp"}}, None),
                ({}, None),
                ({"turn": {"id": "turn-dispatch"}}, None),
            ]) as request_mock, \
            mock.patch.object(codex_native, "_close_session") as close_mock:
        dispatched, error = codex_native.dispatch_task(
            "/tmp", "请实现并验证这个任务", "section-1")
        assert error is None
        assert dispatched["thread_id"] == "thread-dispatch"
        assert dispatched["turn_id"] == "turn-dispatch"
        session_mock.assert_called_once_with(host_only=True)
        assert [call.args[1] for call in request_mock.call_args_list] == [
            "thread/start", "thread/section/move", "turn/start"]
        assert "sectionId" not in request_mock.call_args_list[0].args[2]
        assert request_mock.call_args_list[1].args[2]["sectionId"] == "section-1"
        assert request_mock.call_args_list[2].args[2]["threadId"] == "thread-dispatch"
        close_mock.assert_called_once_with(fake_proc)

    with mock.patch.object(codex_native, "_session", return_value=(fake_proc, None)) as session_mock, \
            mock.patch.object(codex_native, "_session_request", side_effect=[
                ({"thread": {"id": "thread-dispatch"}}, None),
                ({"turn": {"id": "turn-follow-up"}}, None),
            ]) as request_mock, \
            mock.patch.object(codex_native, "_close_session"):
        continued, error = codex_native.follow_up("thread-dispatch", "继续处理并回报卡点")
        assert error is None and continued["turn"]["id"] == "turn-follow-up"
        assert [call.args[1] for call in request_mock.call_args_list] == [
            "thread/resume", "turn/start"]
        session_mock.assert_called_once_with(host_only=True)

    with mock.patch.object(codex_native, "_rpc", side_effect=[
        ({"thread": {"id": "thread-start", "cwd": "/tmp"}}, None),
        ({}, None),
    ]) as rpc_mock:
        started, error = codex_native.start_thread("/tmp", "section-1")
        assert error is None and started["section_id"] == "section-1"
        assert rpc_mock.call_args_list[0].args[1] == {
            "cwd": str(Path("/tmp").resolve())}
        assert rpc_mock.call_args_list[1].args[1] == {
            "threadId": "thread-start", "sectionId": "section-1"}

    with mock.patch.object(codex_native, "_session", return_value=(fake_proc, None)), \
            mock.patch.object(codex_native, "_session_request", side_effect=[
                ({"thread": {"id": "thread-orphan", "cwd": "/tmp"}}, None),
                (None, "turn/start rejected"),
            ]), mock.patch.object(codex_native, "_close_session"):
        partial, error = codex_native.dispatch_task("/tmp", "task")
        assert partial["thread_id"] == "thread-orphan" and partial["turn_id"] is None
        assert "thread 已创建" in error

    print("selftest ok: app-server 初始化顺序、原生窗口集合移动、turn/start 输入协议与只读历史降级通过。")


def test_native_socket_lstat():
    """socket 是 symlink 入口时也要能识别，不能把权限挡住的路径说成不存在。"""
    import importlib

    sys.path.insert(0, str(OPS))
    import codex_native
    importlib.reload(codex_native)

    real_socket = codex_native.SOCKET
    real_open = codex_native._open_session
    try:
        with tempfile.TemporaryDirectory(prefix="codex-native-socket-lstat-") as tmp:
            root = Path(tmp)
            codex_native._open_session = lambda command, timeout=30: (
                None, "Operation not permitted")

            # macOS 受限进程的真实形态：入口是 symlink，目标可被系统权限挡住。
            link = root / "codex-control.sock"
            link.symlink_to(root / "missing-target.sock")
            codex_native.SOCKET = link
            assert codex_native._socket_present(), "lstat 没识别 symlink 入口"
            state = codex_native.socket_state()
            assert state["socket_present"] is True, state
            result = codex_native.probe(timeout=1)
            assert result["socket_present"] is True, result
            assert result["connected"] is False, result
            assert "无法访问" in result["reason"], result
            assert "当前进程被系统权限挡住" in result["hint"], result

            # 普通文件与缺失路径仍要如实报“没有找到”，不能因放宽而谎报存在。
            plain = root / "plain.txt"
            plain.write_text("x", encoding="utf-8")
            codex_native.SOCKET = plain
            assert codex_native._socket_present() is False
            result = codex_native.probe(timeout=1)
            assert result["socket_present"] is False and "没有找到" in result["reason"], result

            codex_native.SOCKET = root / "absent.sock"
            assert codex_native._socket_present() is False
    finally:
        codex_native.SOCKET = real_socket
        codex_native._open_session = real_open
    print("selftest ok: socket symlink 入口按 lstat 识别，权限挡目标不再误报成不存在。")


def test_native_repair_probe():
    """显式 repair 只能修 socket 缺失，不能把启动命令成功伪造成可派活。"""
    import importlib
    from unittest import mock

    sys.path.insert(0, str(OPS))
    import codex_native
    import central_mcp
    importlib.reload(codex_native)
    importlib.reload(central_mcp)

    ok_repair = {
        "attempted": True, "ok": True, "status": "started",
        "command": "codex app-server daemon start", "exit_code": 0, "detail": "started",
    }
    failed_repair = {
        "attempted": True, "ok": False, "status": "exit_zero_unconfirmed",
        "command": "codex app-server daemon start", "exit_code": 0, "detail": "no socket",
    }

    # 默认自检绝不碰 daemon：只在用户显式点「原生自检」时才允许 repair。
    with mock.patch.object(codex_native, "_socket_present", return_value=False), \
         mock.patch.object(codex_native, "_repair_control_socket") as repair_mock:
        result = codex_native.probe(timeout=1)
        repair_mock.assert_not_called()
        assert result["connected"] is False and result["can_dispatch"] is False, result

    # 缺 socket + repair：必须尝试官方 daemon；但 daemon 说 started 后 socket 仍没出现，
    # 也只能报只读历史，不能靠 exit_code 或 repair.ok 谎报 connected。
    with mock.patch.object(codex_native, "_socket_present", return_value=False), \
         mock.patch.object(codex_native, "_repair_control_socket", return_value=ok_repair) as repair_mock, \
         mock.patch.object(codex_native, "_wait_for_control_socket", return_value=False) as wait_mock, \
         mock.patch.object(codex_native, "_history_snapshot", return_value=[]):
        result = codex_native.probe(timeout=1, repair=True)
        repair_mock.assert_called_once()
        wait_mock.assert_called_once()
        assert result["repair"]["ok"] is True, result
        assert result["socket_present"] is False, result
        assert result["connected"] is False and result["can_dispatch"] is False, result
        assert "只能只读看历史" in result["reason"], result
        assert "不能派活" in result["reason"], result

    # repair 失败时把命令原文和详情留在 hint 里，用户能复核到底是哪一步没成。
    with mock.patch.object(codex_native, "_socket_present", return_value=False), \
         mock.patch.object(codex_native, "_repair_control_socket", return_value=failed_repair), \
         mock.patch.object(codex_native, "_history_snapshot", return_value=[]):
        result = codex_native.probe(timeout=1, repair=True)
        assert "已尝试启动官方 app-server daemon" in result["hint"], result
        assert "codex app-server daemon start" in result["hint"], result
        assert result["can_dispatch"] is False, result

    schemas = {tool["name"]: tool.get("inputSchema", {}) for tool in central_mcp.TOOLS}
    schema = schemas.get("codex_native_probe") or {}
    assert "repair" in (schema.get("properties") or {}), schema
    assert schema.get("additionalProperties") is False, schema

    with mock.patch.object(central_mcp.codex_native, "probe", return_value={"connected": True}) as probe_mock, \
         mock.patch.object(central_mcp.codex_native, "record_probe"):
        result, code = central_mcp.call_tool("codex_native_probe", {"repair": True})
        assert result == {"connected": True}, result
        assert code == 0, code
        probe_mock.assert_called_once_with(repair=True)

    print("selftest ok: 原生自检 repair 只在显式触发时启动 daemon，失败或 socket 未出现都不谎报可派活。")


def test_native_status_socket_missing_is_honest():
    """socket 缺失时只说 socket 缺失，绝不误报成 Codex 没运行或已可派活。"""
    import importlib
    from unittest import mock

    sys.path.insert(0, str(OPS))
    import central_mcp
    importlib.reload(central_mcp)

    missing = {
        "socket": "/tmp/native-status-test/absent.sock",
        "socket_present": False,
        "history_db": True,
    }
    with mock.patch.object(central_mcp.codex_native, "socket_state",
                           return_value=dict(missing)), \
         mock.patch.object(central_mcp.codex_native, "last_probe",
                           return_value=None):
        state = central_mcp._native_status()
    assert state["last_probe"] is None, state
    assert "未找到桌面控制 socket" in state["label"], state
    assert "只读历史" in state["label"] and "不能派活" in state["label"], state
    assert "Codex 未运行" not in state["label"], state

    with mock.patch.object(central_mcp.codex_native, "socket_state",
                           return_value=dict(missing)), \
         mock.patch.object(central_mcp.codex_native, "last_probe", return_value={
             "connected": False, "can_dispatch": False,
             "reason": "没有找到 Codex 桌面端控制 socket",
         }):
        state = central_mcp._native_status()
    assert "未找到桌面控制 socket" in state["label"], state
    assert "已连通" not in state["label"] and "可派活到 Codex 窗口" not in state["label"], state

    with mock.patch.object(central_mcp.codex_native, "socket_state",
                           return_value=dict(missing)), \
         mock.patch.object(central_mcp.codex_native, "last_probe", return_value={
             "connected": False, "can_dispatch": False,
             "blocked_by": "remote-control-chatgpt-pairing",
         }):
        state = central_mcp._native_status()
    assert "ChatGPT 登录/配对" in state["label"], state

    with mock.patch.object(central_mcp.codex_native, "socket_state",
                           return_value={**missing, "socket_present": True}), \
         mock.patch.object(central_mcp.codex_native, "last_probe",
                           return_value=None):
        state = central_mcp._native_status()
    assert "未自检" in state["label"], state
    assert "未找到桌面控制 socket" not in state["label"], state
    print("selftest ok: 原生直连红灯如实区分未找到 socket、需配对与未自检。")


FAKE_SECTION_SERVER = """
import json, os, sys
state_path = os.environ["FAKE_STATE"]
def load():
    try:
        with open(state_path, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return {"sections": [], "moves": [], "creates": [], "threads": 0}
def save(data):
    with open(state_path, "w", encoding="utf-8") as fh:
        json.dump(data, fh)
for line in sys.stdin:
    try:
        req = json.loads(line)
    except ValueError:
        continue
    rid = req.get("id")
    if rid is None:
        continue
    method = req.get("method")
    params = req.get("params") or {}
    data = load()
    if method == "threadSection/list":
        if os.environ.get("FAKE_FAIL_SECTIONS"):
            print(json.dumps({"id": rid, "error": {"message": "section API unavailable"}}), flush=True)
            continue
        result = {"data": data["sections"]}
    elif method == "threadSection/create":
        name = params.get("name")
        data["creates"].append(name)
        section = {"id": "sec-%d" % (len(data["sections"]) + 1), "name": name}
        data["sections"].append(section)
        save(data)
        result = {"section": section}
    elif method == "thread/start":
        data["threads"] = data.get("threads", 0) + 1
        save(data)
        result = {"thread": {"id": "thread-%d" % data["threads"], "cwd": params.get("cwd")}}
    elif method == "thread/section/move":
        data["moves"].append({"threadId": params.get("threadId"), "sectionId": params.get("sectionId")})
        save(data)
        result = {}
    elif method == "turn/start":
        result = {"turn": {"id": "turn-1"}}
    else:
        result = {}
    print(json.dumps({"id": rid, "result": result}), flush=True)
"""

def test_native_section_grouping():
    """派活自动归入项目窗口集合：同名复用、不重复建；集合失败不拦派活但要如实记。

    用户要的是「窗口拉太多时自动给它们一个文件夹」。这里用真的 app-server 协议
    形状（threadSection/list + create + move）跑两遍，锁住「不是每次派活都新开一个」。
    """
    import importlib
    import json as _json

    sys.path.insert(0, str(OPS))
    import codex_native
    importlib.reload(codex_native)
    real_socket = codex_native.SOCKET
    codex_native.SOCKET = Path("/definitely/not/a/socket")

    with tempfile.TemporaryDirectory(prefix="codex-native-section-") as tmp:
        tmp_path = Path(tmp)
        server = tmp_path / "fake_app_server.py"
        server.write_text(FAKE_SECTION_SERVER, encoding="utf-8")
        state = tmp_path / "state.json"
        os.environ["FAKE_STATE"] = str(state)

        real_open = codex_native._open_session
        codex_native._open_session = lambda command, timeout=30: real_open(
            [sys.executable, str(server)], timeout=timeout)
        try:
            first, error = codex_native.dispatch_task(
                str(OPS.parent), "第一条派活", auto_section="Codex 自动挡 · 测试")
            assert error is None and first["thread_id"], first
            assert first["section_id"] == "sec-1", first
            assert first["section_note"] is None, first

            second, error = codex_native.dispatch_task(
                str(OPS.parent), "第二条派活", auto_section="Codex 自动挡 · 测试")
            assert error is None and second["section_id"] == "sec-1", second

            data = _json.loads(state.read_text(encoding="utf-8"))
            assert data["creates"] == ["Codex 自动挡 · 测试"], data["creates"]
            assert len(data["sections"]) == 1, data["sections"]
            assert [m["sectionId"] for m in data["moves"]] == ["sec-1", "sec-1"], data["moves"]

            # 集合 API 不可用时照常派活，但必须如实报出「没归组」，不能假装成功。
            os.environ["FAKE_FAIL_SECTIONS"] = "1"
            third, error = codex_native.dispatch_task(
                str(OPS.parent), "第三条派活", auto_section="Codex 自动挡 · 测试")
            assert error is None and third["thread_id"], third
            assert third["section_id"] is None, third
            assert third["section_note"] and "窗口集合" in third["section_note"], third
        finally:
            codex_native._open_session = real_open
            codex_native.SOCKET = real_socket
            os.environ.pop("FAKE_STATE", None)
            os.environ.pop("FAKE_FAIL_SECTIONS", None)

    print("selftest ok: 派活自动归入项目窗口集合、同名复用不重复建、集合失败不拦派活。")


def test_native_thread_title_contract():
    """原生子对话首行即侧栏标题：项目、泳道、台账 ID、简述按顺序可扫读。

    当前 app-server 只有 thread/start、thread/section/move、turn/start，
    没有独立 rename；Codex 侧栏标题取首条 user message。所以派活首行就是
    标题契约，完整任务正文必须仍然保留，不能把首行当正文全部替换。
    """
    import inspect
    from unittest import mock

    sys.path.insert(0, str(OPS))
    import central_mcp

    item = {
        "id": "L-0001",
        "lane": "bug",
        "project": "knowledge-graph",
        "title": "修复移动端首屏溢出",
    }
    prompt = central_mcp._native_thread_prompt(item, "请实现并验证这个任务", "/tmp")
    assert prompt.startswith("[AP][kg][bug] L-0001 · 修复移动端首屏溢出\n\n"), prompt
    assert prompt.endswith("请实现并验证这个任务"), prompt

    unsafe = central_mcp._native_thread_prompt(
        {"id": "L-0002", "lane": "arch / gate", "title": "边界"},
        "正文", "/Users/example/workspace/codex-autopilot")
    assert unsafe.startswith("[AP][ca][archgate] L-0002 · 边界\n\n"), unsafe

    fallback = central_mcp._native_thread_prompt({}, "正文", "")
    assert fallback.startswith("[AP][global][route] L-0000 · 自动挡任务\n\n"), fallback

    already = "[AP][kg][ux] L-0003 · 不要重复加前缀\n\n正文"
    assert central_mcp._native_thread_prompt(item, already, "/tmp") == already

    # 函数写对了还不够：真正的派活入口必须接它，否则侧栏标题仍是乱的。
    call_source = inspect.getsource(central_mcp.call_tool)
    assert "_native_thread_prompt(item" in call_source, \
        "codex_native_dispatch_task 没有接线程标题契约"

    # 源码文本断言只能证明“写了”，这里再跑一次真实入口，锁住实际传参。
    dispatch_result = {"thread_id": "thr-1", "turn_id": "turn-1"}
    with mock.patch.object(central_mcp.control_state, "mutation_guard",
                           return_value=None), \
         mock.patch.object(central_mcp, "_ledger_item", return_value=item), \
         mock.patch.object(central_mcp.codex_native, "dispatch_task",
                           return_value=(dispatch_result, None)) as dispatch, \
         mock.patch.object(central_mcp, "_append_native_route") as append_route, \
         mock.patch.object(central_mcp.control_state, "append_event"):
        result, code = central_mcp.call_tool("codex_native_dispatch_task", {
            "ledger_id": "L-0001",
            "cwd": "/tmp/demo",
            "prompt": "请实现并验证这个任务",
            "section_id": "sec-1",
        })
    assert code == 0 and result == dispatch_result, (result, code)
    args, kwargs = dispatch.call_args
    assert args[0] == "/tmp/demo", args
    assert args[1].startswith("[AP][kg][bug] L-0001 · 修复移动端首屏溢出\n\n"), args[1]
    assert args[1].endswith("请实现并验证这个任务"), args[1]
    assert args[2] == "sec-1", args
    assert kwargs.get("auto_section"), kwargs
    append_route.assert_called_once()
    assert append_route.call_args.args[0] == "L-0001", append_route.call_args
    assert append_route.call_args.kwargs.get("status") == "dispatched", \
        append_route.call_args
    print("selftest ok: 原生子对话首行标题按项目/泳道/ID/简述命名，正文仍完整。")


def test_native_call_budget():
    """宿主「连得上但不回话」时，状态查询与开关不能被拖住。

    真实踩到的坑：桌面宿主 socket 可连、但不回包，于是
    `_route_summary -> snapshot()` 一路等到超时，用户点一下开关要卡半分钟。
    这里锁住三件事：给了预算就按时降级、候选服务不按个数翻倍等待、
    面板/开关那条快路根本不连宿主。
    """
    import importlib
    import io
    import os as _os
    import time as _time

    sys.path.insert(0, str(OPS))
    import codex_native
    importlib.reload(codex_native)
    real_socket = codex_native.SOCKET
    codex_native.SOCKET = Path("/definitely/not/a/socket")

    class FrozenProc:
        """活着但永远不说话（不发 EOF、不写 stdout）的假宿主进程。"""

        def __init__(self):
            read_fd, self._write_fd = _os.pipe()
            error_fd, self._error_write_fd = _os.pipe()
            self.stdout = _os.fdopen(read_fd, "r")
            self.stderr = _os.fdopen(error_fd, "r")
            self.stdin = io.StringIO()

        def wait(self, timeout=None):
            return 0

        def kill(self):
            pass

        def close(self):
            self.stdout.close()
            self.stderr.close()
            _os.close(self._write_fd)
            _os.close(self._error_write_fd)

    frozen = FrozenProc()
    real_open = codex_native._open_session
    real_commands = codex_native._server_commands
    try:
        codex_native._open_session = lambda command, timeout=30: (frozen, None)
        started = _time.monotonic()
        state = codex_native.snapshot(timeout=1)
        elapsed = _time.monotonic() - started
        assert state["available"] is False, state
        assert state["reason"], "降级时必须如实说明原因，不能只说不可用"
        assert elapsed < 4, "snapshot 给了 1 秒预算却等了 %.1fs" % elapsed

        # 候选有多个时也不能按候选数翻倍：预算 1 秒就必须在 1 秒出头回来。
        attempts = []

        def slow_open(command, timeout=30):
            attempts.append(round(float(timeout), 2))
            _time.sleep(0.4)
            return None, "不回话"

        codex_native._open_session = slow_open
        codex_native._server_commands = (
            lambda include_isolated=True: [["a"], ["b"], ["c"]])
        started = _time.monotonic()
        _, error = codex_native._session(timeout=1)
        elapsed = _time.monotonic() - started
        assert error, "全都不回话时必须如实返回错误"
        assert len(attempts) < 3, "预算已经用完却还在试下一个候选：%s" % attempts
        assert attempts[1] < 0.9, "第二个候选没有拿到剩余预算：%s" % attempts
        assert elapsed < 2.5, "三个候选各等一次超时：%.1fs" % elapsed

        # 面板/开关那条快路给 0 预算：压根不连宿主，就没有「等它回话」这回事。
        connected = []
        codex_native._open_session = lambda command, timeout=30: (
            connected.append(command) or (None, "快路不该连宿主"))
        started = _time.monotonic()
        cached = codex_native.snapshot(timeout=0)
        elapsed = _time.monotonic() - started
        assert connected == [], "快路仍然去连了宿主：%s" % connected
        assert cached["available"] is False and cached["reason"], cached
        assert elapsed < 0.5, "快路不该等：%.1fs" % elapsed

        # 即使本机历史库巨大，快路也不许读它：历史兜底只在慢路降级时用。
        old_db = codex_native.HISTORY_DB
        codex_native.HISTORY_DB = Path("/definitely/not/a/small/history.sqlite")
        try:
            started = _time.monotonic()
            cached = codex_native.snapshot(timeout=0)
            elapsed = _time.monotonic() - started
            assert cached["threads"] == [], "快路读了历史兜底：%s" % cached["threads"]
            assert elapsed < 0.5, "快路被历史库拖住：%.1fs" % elapsed
        finally:
            codex_native.HISTORY_DB = old_db
    finally:
        codex_native._open_session = real_open
        codex_native._server_commands = real_commands
        codex_native.SOCKET = real_socket
        frozen.close()
    print("selftest ok: 宿主不回话时状态查询按预算降级，快路不连宿主、候选不翻倍。")


def test_real_codex_app_server():
    """真二进制协议验证：真实 codex app-server 能按我们的调用建出原生会话。

    默认跳过：换一台机器没装 codex CLI 时不该让主自检变红。设
    AUTOPILOT_SELFTEST_REAL_CODEX=1 真跑。它在一个可写的临时状态目录里跑，
    不碰用户的 ~/.codex，也不会创建用户桌面窗口，只证明协议真的对得上官方实现。
    """
    if os.environ.get("AUTOPILOT_SELFTEST_REAL_CODEX") != "1":
        print("selftest skip: 真二进制协议验证默认跳过"
              "（设 AUTOPILOT_SELFTEST_REAL_CODEX=1 开启）。")
        return

    import importlib
    import re as _re
    import shutil as _shutil

    cli = os.environ.get("CODEX_CLI", "codex")
    if not _shutil.which(cli):
        print("selftest skip: 没装 codex CLI，跳过真二进制协议验证。")
        return

    sys.path.insert(0, str(OPS))
    import codex_native

    with tempfile.TemporaryDirectory(prefix="codex-real-home-") as home:
        old_home = os.environ.get("CODEX_HOME")
        os.environ["CODEX_HOME"] = home
        try:
            importlib.reload(codex_native)
            proc, error = codex_native._open_session([cli, "app-server"])
            assert proc is not None, f"真实 codex app-server 起不来：{error}"
            try:
                started, error = codex_native._session_request(
                    proc, "thread/start", {"cwd": str(OPS.parent)})
                assert error is None, error
                thread_id = ((started or {}).get("thread") or {}).get("id")
                assert thread_id, started

                # 窗口集合真链路：创建 → 把会话移进去 → 列出来必须在。
                # 方法名或参数写错，这里会直接失败而不是在用户机器上才发现。
                created, error = codex_native._session_request(
                    proc, "threadSection/create", {"name": "Codex 自动挡 · 自检"})
                assert error is None, error
                section = (created or {}).get("section") or {}
                assert section.get("id"), created

                moved, move_error = codex_native._session_request(
                    proc, "thread/section/move",
                    {"threadId": thread_id, "sectionId": section["id"]})
                if move_error:
                    # 隔离状态目录里会话还没落盘时，服务器仍必须「认识」这个方法：
                    # 报的只能是找不到会话，绝不能是未知方法。
                    assert "unknown variant" not in move_error, move_error
                    assert "not found" in move_error.lower(), move_error

                listed, error = codex_native._session_request(
                    proc, "threadSection/list", {"limit": 100})
                assert error is None, error
                names = [s.get("name") for s in ((listed or {}).get("data") or [])]
                assert "Codex 自动挡 · 自检" in names, names

                # 项目里所有发往原生服务的方法名都必须真实存在。
                # 防的是「假服务器认识、真服务器不认」这种只在用户机器上炸的写法。
                source = (OPS / "codex_native.py").read_text(encoding="utf-8")
                used = set(_re.findall(r'_rpc\(\s*"([^"]+)"', source)) | set(
                    _re.findall(r'_session_request\(\s*proc,\s*"([^"]+)"', source))
                assert used, "没抓到任何原生方法名，检查本身失效了"
                _, unknown_error = codex_native._session_request(
                    proc, "___autopilot_unknown___", {})
                match = _re.search(r"expected one of (.+)$", unknown_error or "")
                accepted = set(_re.findall(r"`([^`]+)`", match.group(1))) if match else set()
                assert accepted, f"拿不到服务器接受的方法列表：{unknown_error}"
                unknown_methods = sorted(m for m in used if m not in accepted)
                assert not unknown_methods, \
                    f"这些原生方法名在真实服务上不存在：{unknown_methods}"
            finally:
                codex_native._close_session(proc)
        finally:
            if old_home is None:
                os.environ.pop("CODEX_HOME", None)
            else:
                os.environ["CODEX_HOME"] = old_home
            importlib.reload(codex_native)

    print("selftest ok: 真实 codex app-server 建出原生会话与窗口集合，"
          "并核对项目里所有原生方法名都真实存在。")


def test_verify_and_truth():
    """验证门禁与真相层：门禁真跑、证据真写、失败真拦；产品状态/判断逻辑可累积。"""
    import json as _json
    sys.path.insert(0, str(OPS))
    import central_config

    # verify 配置解析：None 退化 build，[] 明确无门禁，list/dict/字符串都要能接。
    assert central_config.verify_gates({"verify": [], "build": {"cmd": "npm run build"}}) == []
    assert central_config.verify_gates({"verify": None, "build": {"cmd": ""}}) == []
    assert central_config.verify_gates(
        {"verify": None, "build": {"cmd": "npm run build", "cwd": "frontend"}}) == [
        {"name": "build", "cmd": "npm run build", "cwd": "frontend"}]
    assert central_config.verify_gates({"verify": "echo hi"}) == [
        {"name": "gate1", "cmd": "echo hi", "cwd": "."}]
    assert central_config.verify_gates(
        {"verify": {"name": "t", "cmd": "true", "cwd": "."}}) == [
        {"name": "t", "cmd": "true", "cwd": "."}]
    assert central_config.verify_gates({"verify": [
        {"name": "typecheck", "cmd": "npx tsc --noEmit", "cwd": "frontend"},
        "npm run build"]}) == [
        {"name": "typecheck", "cmd": "npx tsc --noEmit", "cwd": "frontend"},
        {"name": "gate2", "cmd": "npm run build", "cwd": "."}]

    assert central_config.verify_gates({"verify": [
        {"name": "build", "cmd": "npm run build", "cwd": ".", "always": True}]}) == [
        {"name": "build", "cmd": "npm run build", "cwd": ".", "always": True}]

    by_change = central_config.verify_gates_for_changes(
        {"verify": [{"name": "build", "cmd": "npm run build", "cwd": ".", "always": True}],
         "verify_by_change": {"enabled": True, "rules": [
             {"name": "benchmark", "paths": ["backend/test/benchmark-*"],
              "cmd": "npm run verify:benchmark-quality-gate", "cwd": "backend"}]}},
        ["backend/test/benchmark-zero-source-provenance.mjs"])
    assert [g["name"] for g in by_change] == ["build", "benchmark"], by_change
    fallback = central_config.verify_gates_for_changes(
        {"verify": [{"name": "build", "cmd": "npm run build", "cwd": "."}],
         "verify_by_change": {"enabled": True, "rules": [
             {"name": "frontend", "paths": ["frontend/**"], "cmd": "npm run build", "cwd": "frontend"}]}},
        ["backend/test/other.mjs"])
    assert [g["name"] for g in fallback] == ["build"], fallback
    assert central_config.is_network_unreachable(
        "fatal: unable to access ...: SSL connection timeout")
    assert central_config.is_network_unreachable(
        "fatal: unable to access ...: Empty reply from server")
    assert central_config.is_network_unreachable(
        "fatal: unable to access ...: Error in the HTTP2 framing layer")
    assert not central_config.is_network_unreachable(
        "fatal: authentication failed")

    def fresh_fixture(base, verify):
        base.mkdir(parents=True, exist_ok=True)
        repo = base / "state"
        trunk = base / "state-trunk"
        repo.mkdir()
        (repo / "ops" / "tasks").mkdir(parents=True)
        (repo / "ops" / "truth").mkdir(parents=True)
        (repo / "ops" / "tasks" / "inbox.jsonl").write_text("", encoding="utf-8")
        for f in ("ledger", "progress", "decisions", "acceptance"):
            (repo / "ops" / "truth" / f"{f}.jsonl").write_text("", encoding="utf-8")
        (repo / "ops" / "truth" / "mainline.json").write_text("{}\n", encoding="utf-8")
        (repo / "ops" / "central.config.json").write_text(
            _json.dumps({"build": {"cmd": "", "cwd": "."}, "verify": verify}),
            encoding="utf-8")
        run(["git", "init", "-q", "-b", "main", str(repo)])
        git(repo, "config", "user.email", "selftest@example.invalid")
        git(repo, "config", "user.name", "Autopilot Selftest")
        (repo / "app.txt").write_text("main\n", encoding="utf-8")
        git(repo, "add", "app.txt", "ops/central.config.json",
            "ops/truth/mainline.json", "ops/truth/ledger.jsonl",
            "ops/truth/progress.jsonl", "ops/truth/decisions.jsonl",
            "ops/truth/acceptance.jsonl", "ops/tasks/inbox.jsonl")
        git(repo, "commit", "-q", "-m", "init")
        origin = base / "origin.git"
        run(["git", "init", "-q", "--bare", str(origin)])
        git(repo, "remote", "add", "origin", str(origin))
        git(repo, "push", "-q", "origin", "main")
        git(repo, "checkout", "-q", "-b", "codex/good")
        (repo / "good.txt").write_text("clean\n", encoding="utf-8")
        git(repo, "add", "good.txt")
        git(repo, "commit", "-q", "-m", "clean branch")
        git(repo, "checkout", "-q", "main")
        return repo, trunk

    with tempfile.TemporaryDirectory(prefix="codex-autopilot-verify-") as tmp:
        base = Path(tmp)
        repo, trunk = fresh_fixture(
            base / "ok", [{"name": "unit", "cmd": "echo verify-ok", "cwd": "."}])
        land = kgctl(repo, trunk, "land", "codex/good")
        if land.returncode != 0 or "已落盘并推送 origin" not in land.stdout:
            raise AssertionError(f"验证通过的分支未落盘:\n{land.stdout}\n{land.stderr}")
        if "验证门禁 ok" not in land.stdout:
            raise AssertionError(f"land 未报告验证门禁:\n{land.stdout}")
        acc = git(repo, "show", "main:ops/truth/acceptance.jsonl").stdout.strip()
        if not acc:
            raise AssertionError("落盘后验收台账为空")
        rec = _json.loads(acc.splitlines()[-1])
        if rec.get("status") != "verified":
            raise AssertionError(f"验收状态不是 verified: {rec.get('status')}")
        if "echo verify-ok" not in rec.get("evidence", "") or "exit 0" not in rec.get("evidence", ""):
            raise AssertionError(f"验收证据缺少真实命令/结果: {rec.get('evidence')}")
        prog = git(repo, "show", "main:ops/truth/progress.jsonl").stdout.strip()
        if not _json.loads(prog.splitlines()[-1]).get("landed"):
            raise AssertionError("进展台账没有 landed 记录")

        repo2, trunk2 = fresh_fixture(
            base / "bad", [{"name": "unit", "cmd": "echo boom && exit 3", "cwd": "."}])
        main_before = git(repo2, "rev-parse", "main").stdout.strip()
        land2 = kgctl(repo2, trunk2, "land", "codex/good")
        if "验证门禁 × 失败" not in land2.stdout:
            raise AssertionError(f"失败门禁没有被拦下:\n{land2.stdout}\n{land2.stderr}")
        if git(repo2, "rev-parse", "main").stdout.strip() != main_before:
            raise AssertionError("门禁失败后 main 仍被推进")
        if git(repo2, "show", "main:ops/truth/acceptance.jsonl").stdout.strip():
            raise AssertionError("门禁失败却写了验收台账")

        # 产品状态与判断逻辑：写入后 snapshot 里必须能看到。
        ps = truthctl(repo, "product", "set", "自动挡面板", "默认面板一眼看懂在做什么",
                      extra_env={"KG_PS_WHY": "小白先要能感知",
                                 "KG_PS_FILES": "plugin/ui/panel.html"})
        if ps.returncode != 0:
            raise AssertionError(f"product set 失败:\n{ps.stdout}\n{ps.stderr}")
        data = _json.loads((repo / "ops" / "truth" / "product_state.json").read_text(encoding="utf-8"))
        if data["modules"][0]["area"] != "自动挡面板":
            raise AssertionError(f"产品状态未写入: {data}")
        snap = truthctl(repo, "snapshot", "--print")
        if "产品状态" not in snap.stdout or "自动挡面板" not in snap.stdout:
            raise AssertionError(f"snapshot 没有渲染产品状态:\n{snap.stdout}")

        dj = truthctl(repo, "distill", "add", "落盘默认合入，不把合并决策推回用户",
                      extra_env={"KG_TRUTH_WHY": "用户没有现场信息",
                                 "KG_TRUTH_SCOPE": "process"})
        if dj.returncode != 0:
            raise AssertionError(f"distill add 失败:\n{dj.stdout}\n{dj.stderr}")
        jd = (repo / "ops" / "truth" / "judgments.jsonl").read_text(encoding="utf-8")
        if "J-0001" not in jd:
            raise AssertionError(f"判断逻辑未写回: {jd}")
        snap2 = truthctl(repo, "snapshot", "--print")
        if "判断逻辑" not in snap2.stdout or "J-0001" not in snap2.stdout:
            raise AssertionError(f"snapshot 没有渲染判断逻辑:\n{snap2.stdout}")

        # 已归档进展不能显示成在途：superseded 是终态，只是没产生空合并提交。
        archived = truthctl(repo, "add", "progress", "重复分支已归档",
                            extra_env={"KG_TRUTH_STATUS": "superseded",
                                       "KG_TRUTH_SUMMARY": "内容已全在 main"})
        if archived.returncode != 0:
            raise AssertionError(f"progress add 失败:\n{archived.stdout}\n{archived.stderr}")
        snap3 = truthctl(repo, "snapshot", "--print")
        if "[已归档]" not in snap3.stdout:
            raise AssertionError(f"snapshot 把 superseded 仍显示在途:\n{snap3.stdout}")

        # 问题闭环：新增一条 ledger -> close 标 done 并写进展 -> open 能重开。
        add = truthctl(repo, "add", "ledger", "按钮点着没反应",
                       extra_env={"KG_TRUTH_KIND": "bug", "KG_TRUTH_DETAIL": "首页按钮无响应"})
        if add.returncode != 0:
            raise AssertionError(f"ledger add 失败:\n{add.stdout}\n{add.stderr}")
        ledger = (repo / "ops" / "truth" / "ledger.jsonl").read_text(encoding="utf-8")
        lid = _json.loads(ledger.splitlines()[-1])["id"]
        cl = truthctl(repo, "close", lid, "修好并跑过门禁",
                      extra_env={"KG_TRUTH_COMMIT": "abc1234",
                                 "KG_TRUTH_EVIDENCE": "unit: cmd -> exit 0"})
        if cl.returncode != 0:
            raise AssertionError(f"close 失败:\n{cl.stdout}\n{cl.stderr}")
        latest = {}
        for line in (repo / "ops" / "truth" / "ledger.jsonl").read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = _json.loads(line)
                latest[r["id"]] = r
        if latest[lid].get("status") != "done":
            raise AssertionError(f"close 后状态不是 done: {latest[lid]}")
        prog2 = (repo / "ops" / "truth" / "progress.jsonl").read_text(encoding="utf-8")
        if "关闭 %s" % lid not in prog2:
            raise AssertionError("close 没有追加进展")
        op = truthctl(repo, "open", lid, "又复现了")
        if op.returncode != 0:
            raise AssertionError(f"open 失败:\n{op.stdout}\n{op.stderr}")

        # fail-closed：既无证据也无 commit 时，close 必须被拒，且不得把状态改成 done。
        add2 = truthctl(repo, "add", "ledger", "没有证据也想关",
                        extra_env={"KG_TRUTH_KIND": "bug", "KG_TRUTH_DETAIL": "凭空标 done"})
        if add2.returncode != 0:
            raise AssertionError(f"ledger add2 失败:\n{add2.stdout}\n{add2.stderr}")
        ledger2 = (repo / "ops" / "truth" / "ledger.jsonl").read_text(encoding="utf-8")
        lid2 = _json.loads(ledger2.splitlines()[-1])["id"]
        bad = truthctl(repo, "close", lid2, "我觉得修好了",
                       extra_env={"KG_TRUTH_EVIDENCE": "", "KG_TRUTH_COMMIT": ""})
        if bad.returncode == 0:
            raise AssertionError(f"无证据的 close 竟然成功:\n{bad.stdout}")
        if "拒绝" not in (bad.stdout + bad.stderr):
            raise AssertionError(f"无证据的 close 未给出拒绝理由:\n{bad.stdout}\n{bad.stderr}")
        latest2 = {}
        for line in (repo / "ops" / "truth" / "ledger.jsonl").read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = _json.loads(line)
                latest2[r["id"]] = r
        if latest2[lid2].get("status") == "done":
            raise AssertionError(f"无证据的 close 竟把状态写成 done: {latest2[lid2]}")
        # 只给 commit（daemon 的三处自动收口就是这样调的）必须能成功，且派生证据。
        ok_commit = truthctl(repo, "close", lid2, "靠 commit 收口",
                             extra_env={"KG_TRUTH_EVIDENCE": "", "KG_TRUTH_COMMIT": "deadbee"})
        if ok_commit.returncode != 0:
            raise AssertionError(f"仅带 commit 的 close 失败:\n{ok_commit.stdout}\n{ok_commit.stderr}")
        latest3 = {}
        for line in (repo / "ops" / "truth" / "ledger.jsonl").read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = _json.loads(line)
                latest3[r["id"]] = r
        if latest3[lid2].get("status") != "done":
            raise AssertionError(f"仅带 commit 的 close 未收口: {latest3[lid2]}")
        if "deadbee" not in str(latest3[lid2].get("evidence", "")):
            raise AssertionError(f"commit 未派生进 evidence: {latest3[lid2].get('evidence')}")

        # 综合：决策/进展/问题/验收合成产品主线，且主线文件真的落盘。
        syn = truthctl(repo, "synthesize")
        if syn.returncode != 0:
            raise AssertionError(f"synthesize 失败:\n{syn.stdout}\n{syn.stderr}")
        mainline_doc = repo / "docs" / "PRODUCT_MAINLINE.md"
        if not mainline_doc.exists():
            raise AssertionError("synthesize 没有写出 docs/PRODUCT_MAINLINE.md")
        text = mainline_doc.read_text(encoding="utf-8")
        if "现在是什么样" not in text or "还差什么" not in text:
            raise AssertionError(f"产品主线缺少关键段落:\n{text[:400]}")

        # 验收分堆：机器自证 vs 需要人拍板，steps 原样写回。
        a1 = truthctl(repo, "accept", "首页第一屏不挤", "--human",
                      "--steps", "1) 打开首页 2) 看第一屏 3) 确认不挤",
                      extra_env={"KG_TRUTH_LEVEL": "P0"})
        if a1.returncode != 0:
            raise AssertionError(f"accept --human 失败:\n{a1.stdout}\n{a1.stderr}")
        a2 = truthctl(repo, "accept", "tsc 通过",
                      extra_env={"KG_TRUTH_EVIDENCE": "npx tsc --noEmit -> exit 0"})
        if a2.returncode != 0:
            raise AssertionError(f"accept 失败:\n{a2.stdout}\n{a2.stderr}")
        arecs = [ _json.loads(x) for x in
                  (repo / "ops" / "truth" / "acceptance.jsonl").read_text(
                      encoding="utf-8").splitlines() if x.strip() ]
        human = [r for r in arecs if r.get("needs_human")]
        if not human or human[0].get("steps", "").find("打开首页") < 0:
            raise AssertionError(f"人工验收项或步骤没写回: {human}")
        if not any(r.get("evidence") for r in arecs):
            raise AssertionError("机器自证项没有证据")

        # 人工验收必须有「关闭口」：登记后能被同一 id 收敛成 verified，
        # 否则面板「需要你验收」会永远是同一批，用户被逼着反复盯盘。
        hid = human[-1].get("id")
        conv = truthctl(repo, "accept", "--id", hid, "--status", "verified",
                        "--note", "用户看过并确认", extra_env={"KG_TRUTH_SOURCE": "user"})
        if conv.returncode != 0:
            raise AssertionError(f"accept --id 收敛失败:\n{conv.stdout}\n{conv.stderr}")
        after = {}
        for x in (repo / "ops" / "truth" / "acceptance.jsonl").read_text(
                encoding="utf-8").splitlines():
            if x.strip():
                row = _json.loads(x)
                after[row.get("id")] = row
        closed = after.get(hid, {})
        if closed.get("status") != "verified" or closed.get("verified_by") != "user":
            raise AssertionError(f"验收项没有被收敛成 verified: {closed}")
        if len([r for r in after.values()
                if r.get("needs_human") and r.get("status") != "verified"]) != 0:
            raise AssertionError("人工验收项收敛后仍挂在待办里")

        # 产品路线：mainline.json 写 roadmap，synthesize 要渲染出每一步到哪了。
        (repo / "ops" / "truth" / "mainline.json").write_text(_json.dumps({
            "product": "自动挡", "stage": "v0.5",
            "roadmap": [
                {"step": "唯一入口收需求", "expected": "不再分对话/分支", "status": "done"},
                {"step": "自动实现并收口", "expected": "提一次就闭环", "status": "doing"},
            ]}), encoding="utf-8")
        syn2 = truthctl(repo, "synthesize")
        if syn2.returncode != 0:
            raise AssertionError(f"synthesize(roadmap) 失败:\n{syn2.stdout}\n{syn2.stderr}")
        text2 = mainline_doc.read_text(encoding="utf-8")
        if "产品路线" not in text2 or "唯一入口收需求" not in text2 or "自动实现并收口" not in text2:
            raise AssertionError(f"产品主线缺少路线渲染:\n{text2[:600]}")
        if "需要你验收" not in text2:
            raise AssertionError("产品主线没有拆出「需要你验收」段")
    print("selftest ok: 验证门禁真跑真写真拦；产品状态与判断逻辑可回写；问题可闭环；主线可综合。")


def test_prune_exec_blocked_landed_commit():
    """A commit already in main must close the ledger and clear stale blocking."""
    import tempfile
    with tempfile.TemporaryDirectory() as td:
        base = Path(td)
        repo = base / "repo"
        repo.mkdir()
        run(["git", "init", "-q", "-b", "main", str(repo)])
        git(repo, "config", "user.email", "selftest@example.invalid")
        git(repo, "config", "user.name", "Autopilot Selftest")
        (repo / "ops" / "truth").mkdir(parents=True)
        (repo / "ops" / "truth" / "ledger.jsonl").write_text(
            json.dumps({"id": "L-TEST", "type": "ledger", "status": "open",
                         "ts": "2026-01-01 00:00", "title": "landed"}) + "\n",
            encoding="utf-8")
        (repo / "ops" / "truth" / "progress.jsonl").write_text("", encoding="utf-8")
        (repo / "a.txt").write_text("a\n", encoding="utf-8")
        git(repo, "add", "a.txt", "ops/truth/ledger.jsonl", "ops/truth/progress.jsonl")
        git(repo, "commit", "-q", "-m", "init")
        commit = git(repo, "rev-parse", "HEAD").stdout.strip()
        old_repo = os.environ.get("KG_REPO")
        os.environ["KG_REPO"] = str(repo)
        try:
            import central_daemon
            old_git = central_daemon._git
            central_daemon._git = lambda _repo, *args, **_kw: (
                run(["git", "-C", str(repo), *args]).returncode, "", "")
            blocked = {"L-TEST": {"reason": "land_error", "commit": commit, "ts": "now"}}
            stale = central_daemon._prune_exec_blocked(blocked)
            assert "L-TEST" in stale, blocked
            assert not blocked, blocked
            central_daemon._git = old_git
            latest = {r["id"]: r for r in central_daemon._ledger_latest().values()}
            assert latest["L-TEST"]["status"] == "done", latest
        finally:
            if old_repo is None:
                os.environ.pop("KG_REPO", None)
            else:
                os.environ["KG_REPO"] = old_repo
    print("selftest ok: 已在 main 的提交会自动收口并清掉陈旧 land_error。")


def test_auto_exec():
    """自动实现闭环：台账待办 -> 独立 worktree 真跑 -> 显式提交 -> 落盘 -> 收口。

    用 KG_EXEC_CMD 指向一个假的 codex 脚本，把「真起会话」这一段确定性化。
    锁住三件曾经只能靠人盯的事：
      1. 成功后台账真的变成 done，且 main 里真的有它写的文件；
      2. 失败但产生了改动时，分支和 worktree 被保留（wip 提交 + codex_exit_N），不丢在途工作；
      3. 落盘成功但收口失败时，不删现场、不重复派同一条（防止覆盖他人工作）。
      4. 模型代理瞬时 502（「基础设施抖动」）不算需求做不出来：日志尾部命中抖动特征就
         在同一个 worktree 上重跑，重试仍失败记 codex_infra_fail，与 codex_exit_N 区分。
    """
    import importlib
    import json as _json

    sys.path.insert(0, str(OPS))

    def fixture(base, item_status="open", exec_cfg=None):
        """一个能跑 land 的最小状态根：裸远端 + main + 空门禁 + 一条台账待办。"""
        base.mkdir(parents=True, exist_ok=True)
        repo = base / "state"
        trunk = base / "state-trunk"
        home = base / "home"
        repo.mkdir()
        home.mkdir()
        (home / "control.json").write_text(
            _json.dumps({"auto_exec": True, "paused": False}), encoding="utf-8")
        (repo / "ops" / "tasks").mkdir(parents=True)
        (repo / "ops" / "truth").mkdir(parents=True)
        (repo / "ops" / "tasks" / "inbox.jsonl").write_text("", encoding="utf-8")
        for f in ("progress", "decisions", "acceptance"):
            (repo / "ops" / "truth" / f"{f}.jsonl").write_text("", encoding="utf-8")
        (repo / "ops" / "truth" / "mainline.json").write_text("{}\n", encoding="utf-8")
        (repo / "ops" / "truth" / "ledger.jsonl").write_text(
            _json.dumps({"id": "L-0001", "type": "ledger", "kind": "bug",
                         "title": "面板按钮点着没反应", "status": item_status,
                         "ts": "2026-01-01T00:00:00+08:00"},
                        ensure_ascii=False) + "\n", encoding="utf-8")
        cfg_obj = {"build": {"cmd": "", "cwd": "."}, "verify": []}
        if exec_cfg:
            cfg_obj["auto_exec"] = exec_cfg
        (repo / "ops" / "central.config.json").write_text(
            _json.dumps(cfg_obj), encoding="utf-8")
        run(["git", "init", "-q", "-b", "main", str(repo)])
        git(repo, "config", "user.email", "selftest@example.invalid")
        git(repo, "config", "user.name", "Autopilot Selftest")
        (repo / "app.txt").write_text("main\n", encoding="utf-8")
        git(repo, "add", "app.txt", "ops/central.config.json", "ops/truth/mainline.json",
            "ops/truth/ledger.jsonl", "ops/truth/progress.jsonl",
            "ops/truth/decisions.jsonl", "ops/truth/acceptance.jsonl",
            "ops/tasks/inbox.jsonl")
        git(repo, "commit", "-q", "-m", "init")
        origin = base / "origin.git"
        run(["git", "init", "-q", "--bare", str(origin)])
        git(repo, "remote", "add", "origin", str(origin))
        git(repo, "push", "-q", "origin", "main")
        return repo, trunk, home

    def fake_codex(base, name, exit_code):
        """一个最小的 codex exec 替身：写一个文件后按指定码退出。"""
        path = base / name
        path.write_text(
            "#!/bin/sh\n"
            "wt=\"\"\n"
            "while [ \"$#\" -gt 0 ]; do\n"
            "  if [ \"$1\" = \"-C\" ]; then wt=\"$2\"; shift 2; else shift; fi\n"
            "done\n"
            "printf 'fake codex\\n' > \"$wt/fake.txt\"\n"
            f"exit {exit_code}\n",
            encoding="utf-8")
        path.chmod(0o755)
        return path

    def fake_codex_flaky(base, name):
        """第一次以 502 抖动失败、第二次成功：验证在同一个 worktree 上重跑。"""
        path = base / name
        counter = base / f"{name}.count"
        wt_log = base / f"{name}.wt"
        path.write_text(
            "#!/bin/sh\n"
            "wt=\"\"\n"
            "while [ \"$#\" -gt 0 ]; do\n"
            "  if [ \"$1\" = \"-C\" ]; then wt=\"$2\"; shift 2; else shift; fi\n"
            "done\n"
            f"echo \"$wt\" >> {wt_log}\n"
            f"n=$(cat {counter} 2>/dev/null || echo 0)\n"
            "n=$((n + 1))\n"
            f"echo $n > {counter}\n"
            "if [ \"$n\" = \"1\" ]; then\n"
            "  echo 'ERROR: Reconnecting... 5/5'\n"
            "  echo 'ERROR: unexpected status 502 Bad Gateway: Unknown error, url: "
            "http://127.0.0.1:8080/v1/responses'\n"
            "  exit 1\n"
            "fi\n"
            "printf 'fake codex\\n' > \"$wt/fake.txt\"\n"
            "exit 0\n", encoding="utf-8")
        path.chmod(0o755)
        return path, wt_log

    def fake_codex_infra(base, name):
        """每次都写一半 + 打 502 文本 + 退出 1：验证重试到上限仍失败时的登记原因。"""
        path = base / name
        path.write_text(
            "#!/bin/sh\n"
            "wt=\"\"\n"
            "while [ \"$#\" -gt 0 ]; do\n"
            "  if [ \"$1\" = \"-C\" ]; then wt=\"$2\"; shift 2; else shift; fi\n"
            "done\n"
            "printf 'partial\\n' > \"$wt/partial.txt\"\n"
            "echo 'ERROR: unexpected status 502 Bad Gateway: Unknown error, url: "
            "http://127.0.0.1:8080/v1/responses'\n"
            "exit 1\n", encoding="utf-8")
        path.chmod(0o755)
        return path

    def fake_codex_throttled(base, name):
        """第一次 429 留下半成品，第二次在同一 worktree 完成。"""
        path = base / name
        counter = base / f"{name}.count"
        path.write_text(
            "#!/bin/sh\n"
            "wt=\"\"\n"
            "while [ \"$#\" -gt 0 ]; do\n"
            "  if [ \"$1\" = \"-C\" ]; then wt=\"$2\"; shift 2; else shift; fi\n"
            "done\n"
            f"n=$(cat {counter} 2>/dev/null || echo 0)\n"
            "n=$((n + 1))\n"
            f"echo $n > {counter}\n"
            "if [ \"$n\" = \"1\" ]; then\n"
            "  printf 'partial\\n' > \"$wt/partial.txt\"\n"
            "  echo 'ERROR: unexpected status 429 Too Many Requests'\n"
            "  exit 1\n"
            "fi\n"
            "printf 'complete\\n' >> \"$wt/partial.txt\"\n"
            "printf 'fake codex\\n' > \"$wt/fake.txt\"\n"
            "exit 0\n", encoding="utf-8")
        path.chmod(0o755)
        return path, counter

    def fake_codex_hang(base, name):
        """打一句 502 文本后就不退出：验证超时仍归 124，且不会被当成可重试抖动。"""
        path = base / name
        path.write_text(
            "#!/bin/sh\n"
            "echo 'ERROR: unexpected status 502 Bad Gateway: Unknown error, url: "
            "http://127.0.0.1:8080/v1/responses'\n"
            "sleep 30\n"
            "exit 0\n", encoding="utf-8")
        path.chmod(0o755)
        return path


    def load_daemon(repo, trunk, home, exec_cmd):
        """把环境切到本 fixture，并重载读取环境变量的那几个模块。"""
        os.environ["KG_REPO"] = str(repo)
        os.environ["KG_TRUNK"] = str(trunk)
        os.environ["KG_DAEMON_HOME"] = str(home)
        os.environ["KG_EXEC_CMD"] = str(exec_cmd)
        import control_state
        import central_config
        import central_daemon
        importlib.reload(control_state)
        importlib.reload(central_config)
        importlib.reload(central_daemon)
        # 宿主磁盘余量不属于这些用例的断言对象：真实低盘时它们会假失败。
        # 磁盘闸本身由 test_parallel_exec_slots 用显式 mock 单独锁住，
        # 这里只把普通派发路径固定在“余量充足”。
        central_daemon._disk_free_gb = (
            lambda: central_daemon.EXEC_DISK_RESUME_FREE_GB + 1.0)
        # 每个 fixture 的 worktree 都叫 L-0001-item；上一个 fixture 的 worker
        # 可能还在退出过程中。模块级进程缓存若不重置，会把旧 worktree 误当成本
        # fixture 的活进程，跳过派发并直接清掉新分支。
        central_daemon._LIVE_EXEC_CACHE.update(ts=0.0, slugs=frozenset())
        # ps 扫描仍可能看见上一个 fixture 正在退出的 fake codex（-C L-0001-item），
        # 让本 fixture 的派发被重复派发保护静默跳过。这里只固定测试里的探针结果；
        # 生产扫描逻辑和断言都不放宽。
        central_daemon._live_exec_slugs = lambda *a, **k: frozenset()
        return central_daemon

    def dispatch_until_done(daemon, blocked, workers=None, limit=100, pause=0.1):
        """Drive the asynchronous supervisor until it reports a finished item.

        Production intentionally returns after starting a slot and reaps it on
        a later cycle. Tests need the same two-phase lifecycle rather than the
        old assumption that one call blocks until landing.
        """
        import time as _time
        workers = workers if workers is not None else {}
        results = []
        for _ in range(limit):
            # dispatch_exec 返回 (results, workers)：只累积「收口结果」，
            # workers 由调用方持有并被本函数就地更新。
            _res, workers = daemon.dispatch_exec(False, blocked, workers)
            results.extend(_res)
            done = {"landed", "codex_fail_preserved", "codex_fail",
                    "landed_close_fail", "no_changes"}
            if any(r.get("outcome") in done for r in results):
                return results
            _time.sleep(pause)
        raise AssertionError(f"worker 在 {limit} 拍内没有完成: {results}, jobs={workers}")

    def ledger_latest(repo):
        recs = {}
        for line in (repo / "ops" / "truth" / "ledger.jsonl").read_text(
                encoding="utf-8").splitlines():
            if line.strip():
                r = _json.loads(line)
                recs[r["id"]] = r
        return recs

    with tempfile.TemporaryDirectory(prefix="codex-autopilot-exec-") as tmp:
        base = Path(tmp)

        # --- 空分支等于 main 不等于需求已完成：必须重新派 worker，不能自动收口 ---
        # 真实事故：L-0012/L-0029 等九条仍 open 的需求，被“没有独有提交”的
        # 陈旧分支误判为已落盘。这里预造一条指向 main 的同名分支，断言派发后
        # 台账仍是 open，且真的启动了执行会话。
        repo_s, trunk_s, home_s = fixture(base / "stale-branch")
        daemon_s = load_daemon(
            repo_s, trunk_s, home_s, fake_codex(base, "fake-codex-stale-branch", 0))
        stale_item = {"id": "L-0001", "kind": "bug",
                      "title": "面板按钮点着没反应"}
        stale_cfg = daemon_s.auto_exec_config()
        stale_branch, _, _ = daemon_s._exec_target(stale_item, stale_cfg, repo_s)
        git(repo_s, "branch", stale_branch, "main")
        stale_blocked = {}
        stale_started, stale_workers = daemon_s.dispatch_exec(
            False, stale_blocked, {})
        stale_latest = ledger_latest(repo_s)
        if stale_latest["L-0001"]["status"] != "open":
            raise AssertionError(
                f"陈旧空分支被误收口: {stale_latest['L-0001']}")
        if "L-0001" not in stale_workers.get("exec_jobs", {}):
            raise AssertionError(
                f"陈旧空分支没有重派真实 worker: {stale_started} {stale_workers}")
        dispatch_until_done(daemon_s, stale_blocked, stale_workers)

        # --- 派发提示必须把“小任务第一步先落盘”写进硬规则，防止只读检查冒充完成 ---
        # L-0006 真机现场：codex 退出码 0、只跑 ls/find/git status 后停手，自动挡如实记
        # no_changes。只有提示词有这条约束还不够，但提示词缺了它，模型连被要求落盘都没有。
        repo_prompt, _, _ = fixture(base / "prompt")
        daemon_prompt = load_daemon(repo_prompt, base / "prompt-trunk",
                                    base / "prompt-home",
                                    fake_codex(base, "fake-prompt.sh", 0))
        prompt_text = daemon_prompt._exec_prompt({
            "id": "L-0001", "kind": "gate", "title": "写 verify.txt"})
        for needle in ("第一步就要在当前 worktree 产出改动",
                       "只读检查不算完成",
                       "无需改动"):
            if needle not in prompt_text:
                raise AssertionError(f"派发提示缺少强制落盘规则: {needle!r}\n{prompt_text}")

        # --- 成功路径：实现 -> 提交 -> 落盘 -> 收口，台账变 done，main 里有产物 ---
        repo, trunk, home = fixture(base / "ok")
        daemon = load_daemon(repo, trunk, home, fake_codex(base, "fake-ok.sh", 0))
        blocked = {}
        results = dispatch_until_done(daemon, blocked)
        if not results or results[-1].get("outcome") != "landed":
            raise AssertionError(f"成功路径没有落成 landed: {results}\nblocked={blocked}")
        if ledger_latest(repo)["L-0001"].get("status") != "done":
            raise AssertionError(f"落盘后台账没有收口: {ledger_latest(repo)}")
        if git(repo, "show", "main:fake.txt").stdout.strip() != "fake codex":
            raise AssertionError("main 里没有执行器写下的产物")
        if blocked:
            raise AssertionError(f"成功路径不应留下 blocked: {blocked}")
        if git(repo, "branch", "--list", "codex/exec-*").stdout.strip():
            raise AssertionError("成功路径应回收执行分支")

        # --- 文件占地：两条需求声明改同一批文件时，后一条先排队，前一条落地后自动开工 ---
        # worktree 隔离只解决「同时写同一目录」，解决不了「同一件事做两遍」。这里用
        # 台账里真实的 files 字段造重叠，断言三件事：后一条真的没开工、它记的是
        # overlap_hold 而不是失败、前一条收口后它自动被放行并落成。
        repo_o, trunk_o, home_o = fixture(base / "overlap")
        with (repo_o / "ops" / "truth" / "ledger.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(_json.dumps({"id": "L-0002", "type": "ledger", "kind": "bug",
                                  "title": "同一处再改一版", "status": "open",
                                  "files": ["app.txt"],
                                  "ts": "2026-01-02T00:00:00+08:00"},
                                 ensure_ascii=False) + "\n")
        # 让第一条也声明同一个文件（fixture 里的原行没有 files）。
        with (repo_o / "ops" / "truth" / "ledger.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(_json.dumps({"id": "L-0001", "type": "ledger", "kind": "bug",
                                  "title": "面板按钮点着没反应", "status": "open",
                                  "files": ["app.txt"],
                                  "ts": "2026-01-01T00:00:00+08:00"},
                                 ensure_ascii=False) + "\n")
        git(repo_o, "add", "ops/truth/ledger.jsonl")
        git(repo_o, "commit", "-q", "-m", "two overlapping items")
        # land 会要求本地 main 与 origin/main 对齐；这条 fixture 在 origin 建好之后
        # 才追加了台账行，不推上去会让第一条死在 land_diverged，测的就不是闸门了。
        git(repo_o, "push", "-q", "origin", "main")

        per_wt = base / "fake-overlap.sh"
        per_wt.write_text(
            "#!/bin/sh\n"
            "wt=\"\"\n"
            "while [ \"$#\" -gt 0 ]; do\n"
            "  if [ \"$1\" = \"-C\" ]; then wt=\"$2\"; shift 2; else shift; fi\n"
            "done\n"
            "printf 'fake codex\\n' > \"$wt/$(basename \"$wt\").txt\"\n"
            "exit 0\n", encoding="utf-8")
        per_wt.chmod(0o755)
        daemon_o = load_daemon(repo_o, trunk_o, home_o, per_wt)
        blocked_o, workers_o = {}, {}
        daemon_o.dispatch_exec(False, blocked_o, workers_o)
        jobs_o = workers_o.get("exec_jobs") or {}
        if "L-0001" not in jobs_o:
            raise AssertionError(f"第一条没有开工: {jobs_o} blocked={blocked_o}")
        if "L-0002" in jobs_o:
            raise AssertionError(f"撞同一批文件的第二条也开了工: {jobs_o}")
        hold_o = blocked_o.get("L-0002") or {}
        if hold_o.get("reason") != "overlap_hold":
            raise AssertionError(f"第二条没有记成排队让路: {blocked_o}")
        if [h.get("id") for h in hold_o.get("holders") or []] != ["L-0001"]:
            raise AssertionError(f"排队没有说清在等谁: {hold_o}")
        if hold_o.get("files") != ["app.txt"]:
            raise AssertionError(f"排队没有说清撞了哪个文件: {hold_o}")

        results_o = []
        for _ in range(200):
            _r_o, workers_o = daemon_o.dispatch_exec(False, blocked_o, workers_o)
            results_o.extend(_r_o)
            if "L-0002" in (workers_o.get("exec_jobs") or {}):
                break
            if blocked_o.get("L-0002", {}).get("reason") not in (None, "overlap_hold"):
                raise AssertionError(f"第二条没被放行，反而记成卡住: {blocked_o}")
            _time.sleep(0.05)
        if "L-0002" not in (workers_o.get("exec_jobs") or {}):
            raise AssertionError(
                f"前一条落地后第二条没有被自动放行: blocked={blocked_o} results={results_o}")
        if ledger_latest(repo_o).get("L-0001", {}).get("status") != "done":
            raise AssertionError(
                f"第一条没有落成: {ledger_latest(repo_o)}\n"
                f"blocked={blocked_o}\nresults={results_o}\n"
                f"log={(home_o / 'daemon.log').read_text(encoding='utf-8')[-3000:]}")
        for _ in range(200):
            _r_o, workers_o = daemon_o.dispatch_exec(False, blocked_o, workers_o)
            results_o.extend(_r_o)
            if not (workers_o.get("exec_jobs") or {}):
                break
            _time.sleep(0.05)
        if ledger_latest(repo_o).get("L-0002", {}).get("status") != "done":
            raise AssertionError(
                f"第二条排队后没有落成: {ledger_latest(repo_o)} {results_o}")

        # --- 失败路径：写了一半就崩，必须保留分支和 worktree，绝不能丢在途工作 ---
        repo_f, trunk_f, home_f = fixture(base / "fail")
        daemon_f = load_daemon(repo_f, trunk_f, home_f,
                               fake_codex(base, "fake-fail.sh", 7))
        blocked_f = {}
        results_f = dispatch_until_done(daemon_f, blocked_f)
        if results_f[-1].get("outcome") != "codex_fail_preserved":
            raise AssertionError(f"失败路径没有保留成果: {results_f}")
        if blocked_f.get("L-0001", {}).get("reason") != "codex_exit_7":
            raise AssertionError(f"失败原因登记不正确: {blocked_f}")
        wt_f = Path(blocked_f["L-0001"]["worktree"])
        if not wt_f.exists():
            raise AssertionError("失败路径删掉了 worktree，丢了在途工作")
        if not git(repo_f, "branch", "--list", "codex/exec-*").stdout.strip():
            raise AssertionError("失败路径删掉了 WIP 分支")
        if ledger_latest(repo_f)["L-0001"].get("status") != "open":
            raise AssertionError("失败路径不应把台账标成 done")

        # --- 收口失败路径：落盘成功、truthctl close 挂了，保留现场且不再重复派 ---
        repo_c, trunk_c, home_c = fixture(base / "closefail")
        daemon_c = load_daemon(repo_c, trunk_c, home_c,
                               fake_codex(base, "fake-close.sh", 0))
        daemon_c._run_truthctl = lambda args, extra_env=None, timeout=120: (
            1, "forced close failure")
        blocked_c = {}
        results_c = dispatch_until_done(daemon_c, blocked_c)
        if results_c[-1].get("outcome") != "landed_close_fail":
            raise AssertionError(f"收口失败被误报成成功: {results_c}")
        if blocked_c.get("L-0001", {}).get("reason") != "landed_close_fail":
            raise AssertionError(f"收口失败原因登记不正确: {blocked_c}")
        if not Path(blocked_c["L-0001"]["worktree"]).exists():
            raise AssertionError("收口失败删掉了现场，无法复核")
        if ledger_latest(repo_c)["L-0001"].get("status") == "done":
            raise AssertionError("收口失败却把台账标成 done")
        # 只看「收口结果」：dispatch_exec 返回 (results, workers)，
        # 元组本身永远为真，直接判真会把空结果误判成重复派发。
        again, _w = daemon_c.dispatch_exec(False, blocked_c)
        if again:
            raise AssertionError(f"收口失败后台账项被重复派发: {again}")

        # --- 已收口的条目不占「实现暂缓」：台账变 done 后自愈清掉 ---
        with (repo_c / "ops" / "truth" / "ledger.jsonl").open("a", encoding="utf-8") as fh:
            fh.write(_json.dumps({"id": "L-0001", "type": "ledger", "kind": "bug",
                                  "title": "面板按钮点着没反应", "status": "done",
                                  "ts": "2026-01-02T00:00:00+08:00"},
                                 ensure_ascii=False) + "\n")
        stale = daemon_c._prune_exec_blocked(blocked_c)
        if "L-0001" not in stale:
            raise AssertionError(f"台账已收口却没清掉实现暂缓: stale={stale}")
        if blocked_c:
            raise AssertionError(f"台账已收口后 blocked 应为空: {blocked_c}")

        # --- 台账读不到时绝不误清真实的暂缓 ---
        blocked_keep = {"L-9999": {"reason": "gate_fail"}}
        orig_truth_dir = daemon_c._truth_dir
        daemon_c._truth_dir = lambda: None
        kept = daemon_c._prune_exec_blocked(blocked_keep)
        daemon_c._truth_dir = orig_truth_dir
        if kept or "L-9999" not in blocked_keep:
            raise AssertionError("台账读不到时误清了真实暂缓记录")

        # --- 分支已有未落提交、worktree 干净：直接收口，不重复实现、不删已有成果 ---
        # 复刻「上一轮改动已提交进分支、守护在 land 前退出」的现场：分支领先 main 一笔，
        # 且 worktree 已不存在。旧逻辑会把分支 -D 删掉再重建，等于丢掉已提交的成果。
        repo_p, trunk_p, home_p = fixture(base / "pending")
        daemon_p = load_daemon(repo_p, trunk_p, home_p,
                               fake_codex(base, "fake-again.sh", 0))
        slug_p = f"{daemon_p._exec_slug('L-0001')}-{daemon_p._exec_slug('面板按钮点着没反应')}"
        branch_p = f"codex/exec-{slug_p}"
        wt_p = Path(repo_p).parent / f"{Path(repo_p).name}-exec-{slug_p}"
        run(["git", "-C", str(repo_p), "worktree", "add", "-q", "-b", branch_p, str(wt_p)])
        (wt_p / "fake.txt").write_text("preserved\n", encoding="utf-8")
        git(wt_p, "add", "fake.txt")
        git(wt_p, "commit", "-q", "-m", "exec(L-0001): 面板按钮点着没反应")
        run(["git", "-C", str(repo_p), "worktree", "remove", "--force", str(wt_p)])
        blocked_p = {}
        results_p = dispatch_until_done(daemon_p, blocked_p)
        if not results_p or results_p[-1].get("outcome") != "landed":
            raise AssertionError(
                f"分支已有未落提交时没有直接收口: {results_p}\nblocked={blocked_p}")
        if git(repo_p, "show", "main:fake.txt").stdout.strip() != "preserved":
            raise AssertionError("直接收口没有把已有提交落进 main（疑似重复实现覆盖了成果）")
        if ledger_latest(repo_p)["L-0001"].get("status") != "done":
            raise AssertionError(f"直接收口后台账没有收口: {ledger_latest(repo_p)}")
        if git(repo_p, "branch", "--list", branch_p).stdout.strip():
            raise AssertionError("直接收口后执行分支没有回收")

        # --- worktree 已回收但分支还有未落提交：恢复槽不能永久占住并发空转 ---
        # 守护重启后从 state.json 还原 recover job，但上一轮 worker 的 worktree
        # 已被删除时，_hydrate_exec_jobs 应把该槽转成 detached 收口，而不是清掉后
        # 每轮重复 dispatch。锁定「分支未落 -> 直接收口」的自愈路径。
        repo_h, trunk_h, home_h = fixture(base / "hydrate-dead-recover")
        daemon_h = load_daemon(repo_h, trunk_h, home_h,
                               fake_codex(base, "fake-recover-done.sh", 0))
        slug_h = f"{daemon_h._exec_slug('L-0001')}-{daemon_h._exec_slug('面板按钮点着没反应')}"
        branch_h = f"codex/exec-{slug_h}"
        wt_h = Path(repo_h).parent / f"{Path(repo_h).name}-exec-{slug_h}"
        run(["git", "-C", str(repo_h), "worktree", "add", "-q", "-b",
             branch_h, str(wt_h)])
        (wt_h / "fake.txt").write_text("recover-preserved\n", encoding="utf-8")
        git(wt_h, "add", "fake.txt")
        git(wt_h, "commit", "-q", "-m", "exec(L-0001): 面板按钮点着没反应")
        run(["git", "-C", str(repo_h), "worktree", "remove", "--force", str(wt_h)])
        stale_jobs = {"exec_jobs": {"L-0001": {
            "id": "L-0001", "outcome": "ready",
            "item": daemon_h._exec_open_items().__next__(),
            "cfg": daemon_h.auto_exec_config(), "repo": str(repo_h),
            "branch": branch_h, "worktree": str(wt_h),
            "log": str(home_h / "exec" / "recover.log"),
            "model": "provider-a@deepseek-v4.1-flash", "recover": True,
            "result": {"id": "L-0001", "branch": branch_h,
                       "worktree": str(wt_h)}}}}
        hydrated = daemon_h._hydrate_exec_jobs(stale_jobs)
        if not hydrated["exec_jobs"]:
            raise AssertionError("recover 槽不应在分支仍有未落提交时被直接清掉")
        blocked_h = {}
        results_h = [daemon_h._reap_exec(
            list(hydrated["exec_jobs"].values())[0], blocked_h)]
        if results_h[-1].get("outcome") != "landed":
            raise AssertionError(
                f"recover 槽没有直接收口已提交成果: {results_h}\nblocked={blocked_h}")
        if git(repo_h, "show", "main:fake.txt").stdout.strip() != "recover-preserved":
            raise AssertionError("recover 槽没有把已提交成果落进 main")

        # --- _changed_paths 必须保住 porcelain 首行的前导空格，否则 git add 必失败 ---
        # 曾经的 bug：_git() 整体 strip 掉 stdout，porcelain 首行 ' M app.txt' 变成
        # 'M app.txt'，line[3:] 便切出 'pp.txt'，git add 直接 fatal，成果永远落不了盘
        # （L-0016 的 ackend/package.json 就是这么来的）。
        repo_cp, trunk_cp, home_cp = fixture(base / "changedpaths")
        (repo_cp / "app.txt").write_text("main\nsecond\n", encoding="utf-8")
        (repo_cp / "ops" / "central.config.json").write_text(
            _json.dumps({"build": {"cmd": "", "cwd": "."}, "verify": [],
                         "note": "touched"}), encoding="utf-8")
        got = daemon_p._changed_paths(repo_cp)
        if sorted(got) != ["app.txt", "ops/central.config.json"]:
            raise AssertionError(
                f"_changed_paths 解析 porcelain 首行有误（前导空格被吞）: {got}")

        # --- 基础设施抖动 vs 需求做不出来：502 日志文本判定为可重试，并在同一 worktree 重跑 ---
        # 回归日志覆盖本地模型代理的瞬时 502 + Transport channel
        # closed；这类失败不该被记成 codex_exit_1 永久暂缓。
        probe = base / "probe-infra.log"
        probe.write_text(
            "ERROR: Reconnecting... 1/5\n"
            "ERROR: rmcp::transport::worker: worker quit with fatal: Transport channel closed,"
            ' when UnexpectedServerResponse("HTTP 502: ")\n'
            "ERROR: unexpected status 502 Bad Gateway: Unknown error, url: "
            "http://127.0.0.1:8080/v1/responses\n", encoding="utf-8")
        quiet_log = base / "probe-clean.log"
        quiet_log.write_text("需求已实现，验证通过\n", encoding="utf-8")

        repo_r, trunk_r, home_r = fixture(base / "infra-retry")
        flaky, wt_log = fake_codex_flaky(base, "fake-flaky.sh")
        daemon_r = load_daemon(repo_r, trunk_r, home_r, flaky)
        daemon_r.EXEC_INFRA_BACKOFF = 0  # 退避不拖慢自测
        if not daemon_r.classify_exec_infra_failure(probe):
            raise AssertionError("502 日志文本没有被判定为可重试的基础设施失败")
        if daemon_r.classify_exec_infra_failure(quiet_log):
            raise AssertionError("普通日志被误判成基础设施抖动")
        if daemon_r.classify_exec_infra_failure(base / "no-such.log"):
            raise AssertionError("日志不存在时被误判成基础设施抖动")
        for text in ("Transport channel closed", "ECONNRESET", "connection refused"):
            probe.write_text(f"error: {text}\n", encoding="utf-8")
            if not daemon_r.classify_exec_infra_failure(probe):
                raise AssertionError(f"{text} 没有被判定为可重试的基础设施失败")

        blocked_r = {}
        results_r = dispatch_until_done(daemon_r, blocked_r)
        if results_r[-1].get("outcome") != "landed":
            raise AssertionError(f"抖动后重试没有落成 landed: {results_r}\nblocked={blocked_r}")
        if blocked_r:
            raise AssertionError(f"抖动后重试成功不应留下 blocked: {blocked_r}")
        wts = [l for l in wt_log.read_text(encoding="utf-8").splitlines() if l.strip()]
        if len(wts) != 2 or len(set(wts)) != 1:
            raise AssertionError(f"重试没有落在同一个 worktree 上: {wts}")
        if git(repo_r, "show", "main:fake.txt").stdout.strip() != "fake codex":
            raise AssertionError("重试成功后 main 里没有执行器的产物")
        slug_r = f"{daemon_r._exec_slug('L-0001')}-{daemon_r._exec_slug('面板按钮点着没反应')}"
        exec_log = (home_r / "exec" / f"{slug_r}.log").read_text(encoding="utf-8")
        if "502 Bad Gateway" not in exec_log or "重试 第 2/6 次" not in exec_log:
            raise AssertionError(f"重试没有保留第一次的现场证据: {exec_log[-600:]}")
        daemon_log = (home_r / "daemon.log").read_text(encoding="utf-8")
        if "第 2/6 次重试" not in daemon_log or str(home_r / "exec" / f"{slug_r}.log") not in daemon_log:
            raise AssertionError(f"daemon.log 没写明第几次重试 / 日志路径: {daemon_log[-800:]}")

        # --- 退出 0 但无改动：有限重试并要求真实落盘，不把只读检查当成完成 ---
        # L-0006/L-0001 真机现场：模型代理返回 0，但没有执行任何写命令，自动挡以前直接记
        # no_changes 并永久暂缓。修复后应在同一 worktree 重跑提示，第二次仍无改动才收口。
        repo_n, trunk_n, home_n = fixture(base / "no-change-retry",
                                         exec_cfg={"no_change_retries": 1})
        fake_nc = base / "fake-no-change.sh"
        fake_nc_count = base / "fake-no-change.count"
        fake_nc.write_text(
            "#!/bin/sh\n"
            "wt=\"\"\n"
            "while [ \"$#\" -gt 0 ]; do\n"
            "  if [ \"$1\" = \"-C\" ]; then wt=\"$2\"; shift 2; else shift; fi\n"
            "done\n"
            f"n=$(cat {fake_nc_count} 2>/dev/null || echo 0)\n"
            "n=$((n + 1))\n"
            f"echo $n > {fake_nc_count}\n"
            "if [ \"$n\" = \"1\" ]; then\n"
            "  exit 0\n"
            "fi\n"
            "printf 'retry wrote file\\n' > \"$wt/fake.txt\"\n"
            "exit 0\n", encoding="utf-8")
        fake_nc.chmod(0o755)
        daemon_n = load_daemon(repo_n, trunk_n, home_n, fake_nc)
        blocked_n = {}
        results_n = dispatch_until_done(daemon_n, blocked_n)
        if results_n[-1].get("outcome") != "landed" or results_n[-1].get("attempts") != 2:
            raise AssertionError(f"无改动重试没有最终落盘: {results_n}\nblocked={blocked_n}")
        if blocked_n:
            raise AssertionError(f"无改动重试成功后不应留下 blocked: {blocked_n}")
        if git(repo_n, "show", "main:fake.txt").stdout.strip() != "retry wrote file":
            raise AssertionError("无改动重试后 main 里没有第二次执行器产物")

        # --- 重试到上限仍抖动：reason 记 codex_infra_fail（与 codex_exit_1 区分）、现场保留、不重复派 ---
        repo_e, trunk_e, home_e = fixture(base / "infra-exhaust")
        daemon_e = load_daemon(repo_e, trunk_e, home_e,
                               fake_codex_infra(base, "fake-infra.sh"))
        daemon_e.EXEC_INFRA_BACKOFF = 0
        blocked_e = {}
        results_e = dispatch_until_done(daemon_e, blocked_e)
        if results_e[-1].get("outcome") != "codex_fail_preserved":
            raise AssertionError(f"抖动失败没有保留现场: {results_e}")
        if results_e[-1].get("attempts") != 4:
            raise AssertionError(f"抖动失败没有重试到默认上限（1+3）: {results_e}")
        if blocked_e.get("L-0001", {}).get("reason") != "codex_infra_fail":
            raise AssertionError(f"抖动失败原因没有与 codex_exit_N 区分: {blocked_e}")
        if "502 Bad Gateway" not in (blocked_e.get("L-0001", {}).get("detail") or ""):
            raise AssertionError(f"codex_infra_fail 没有留下抖动原文证据: {blocked_e}")
        if not Path(blocked_e["L-0001"]["worktree"]).exists():
            raise AssertionError("抖动失败丢掉了在途 worktree")
        again_e, _w = daemon_e.dispatch_exec(False, blocked_e)
        if again_e:
            raise AssertionError(f"codex_infra_fail 后被重复派发: {again_e}")

        # --- 429 是短期通道状态：不 sleeping 阻塞整条收口线程、不永久 codex_fail，
        # 退避到期后在原 worktree 重开会话并把半成品继续做完 ---
        repo_q, trunk_q, home_q = fixture(base / "infra-throttle")
        throttle_cmd, throttle_count = fake_codex_throttled(base, "fake-throttle.sh")
        daemon_q = load_daemon(repo_q, trunk_q, home_q, throttle_cmd)
        daemon_q.EXEC_CHANNEL_RETRY_SECONDS = 3600
        blocked_q, workers_q = {}, {}
        initial_results_q, workers_q = daemon_q.dispatch_exec(False, blocked_q, workers_q)
        results_q = []
        for _ in range(100):
            results_q, workers_q = daemon_q.dispatch_exec(False, blocked_q, workers_q)
            if results_q:
                break
            _time.sleep(0.1)
        if not results_q or results_q[-1].get("outcome") != "channel_unavailable":
            raise AssertionError(
                f"429 没被记成可恢复通道失败: {results_q}, blocked={blocked_q}, "
                f"initial={initial_results_q}, workers={workers_q}, "
                f"count={throttle_count.read_text().strip() if throttle_count.exists() else 'missing'}")
        if int(throttle_count.read_text().strip()) != 1:
            raise AssertionError("429 在收口线程内被重复重试，阻塞了其他 worker")
        if blocked_q.get("L-0001", {}).get("reason") != "channel_unavailable":
            raise AssertionError(f"429 被误记为永久阻塞: {blocked_q}")
        if "codex_fail" in str(results_q[-1]):
            raise AssertionError(f"429 仍被记成 codex_fail: {results_q}")
        before_due, workers_q = daemon_q.dispatch_exec(False, blocked_q, workers_q)
        if before_due or workers_q.get("exec_jobs"):
            raise AssertionError(f"429 在退避到期前被提前重派: {before_due}, {workers_q}")

        blocked_q["L-0001"]["retry_after_ts"] = 0
        retry_started, workers_q = daemon_q.dispatch_exec(False, blocked_q, workers_q)
        retry_job = (workers_q.get("exec_jobs") or {}).get("L-0001")
        if retry_started or not retry_job:
            raise AssertionError(f"429 退避到期没有重开会话: {retry_started}, {workers_q}")
        if retry_job.get("recover"):
            raise AssertionError("429 重试被误当成 recover，会绕过 Codex 直接落半成品")
        retry_results = []
        for _ in range(100):
            retry_results, workers_q = daemon_q.dispatch_exec(False, blocked_q, workers_q)
            if retry_results:
                break
            _time.sleep(0.1)
        if not retry_results or retry_results[-1].get("outcome") != "landed":
            raise AssertionError(f"429 后同一 worktree 没有继续完成并落盘: {retry_results}")
        if int(throttle_count.read_text().strip()) != 2:
            raise AssertionError("429 后没有恰好重开一次 Codex 会话")
        partial_q = git(repo_q, "show", "main:partial.txt").stdout
        if "partial" not in partial_q or "complete" not in partial_q:
            raise AssertionError(f"429 重试丢了第一次半成品或没有继续完成: {partial_q!r}")
        daemon_q_log = (home_q / "daemon.log").read_text(encoding="utf-8")
        if "不记 codex_fail，不压低全局并发" not in daemon_q_log:
            raise AssertionError("daemon.log 没有记录 429 的可恢复语义")

        # --- retries 可通过项目配置收紧；普通失败（exit 7，无抖动文本）不受影响 ---
        repo_x, trunk_x, home_x = fixture(base / "infra-retries-1",
                                         exec_cfg={"retries": 0})
        daemon_x = load_daemon(repo_x, trunk_x, home_x,
                               fake_codex_infra(base, "fake-infra-x.sh"))
        daemon_x.EXEC_INFRA_BACKOFF = 0
        blocked_x = {}
        results_x = dispatch_until_done(daemon_x, blocked_x)
        if results_x[-1].get("attempts") != 1:
            raise AssertionError(f"retries=0 时仍重试了: {results_x}")
        if blocked_x.get("L-0001", {}).get("reason") != "codex_infra_fail":
            raise AssertionError(f"retries=0 的抖动失败原因不对: {blocked_x}")

        # --- 超时护栏不变：即使日志里有 502 文本，超时仍归 codex_exit_124 且不重试 ---
        repo_t, trunk_t, home_t = fixture(base / "infra-timeout",
                                         exec_cfg={"timeout": 1})
        daemon_t = load_daemon(repo_t, trunk_t, home_t,
                               fake_codex_hang(base, "fake-hang.sh"))
        daemon_t.EXEC_INFRA_BACKOFF = 0
        original_wait = daemon_t._reap_exec
        def reap_with_timeout(job, blocked):
            # The caller's poll() gate can see the fake process as still alive.
            # Drive the production timeout/reap branch directly for this probe.
            try:
                job["proc"].wait(timeout=job["cfg"]["timeout"])
            except daemon_t.subprocess.TimeoutExpired:
                try:
                    os.killpg(os.getpgid(job["proc"].pid), 9)
                except OSError:
                    job["proc"].kill()
                job["proc"].wait()
                job["proc"].returncode = 124
                try:
                    job["fh"].close()
                except (AttributeError, OSError):
                    pass
                job.pop("fh", None)
                result = job["result"]
                result.update({"exit": 124, "attempts": 1, "outcome": "codex_exit_124"})
                daemon_t._preserve_exec(Path(job["repo"]), Path(job["worktree"]),
                                        job["branch"], job["id"], "codex_exit_124", blocked)
                return result
            return original_wait(job, blocked)
        daemon_t._reap_exec = reap_with_timeout
        blocked_t = {}
        workers_t = {}
        started_t, workers_t = daemon_t.dispatch_exec(False, blocked_t, workers_t)
        if started_t:
            raise AssertionError(f"超时 worker 不应在同拍返回结果: {started_t}")
        job_t = workers_t["exec_jobs"]["L-0001"]
        results_t = [daemon_t._reap_exec(job_t, blocked_t)]
        if results_t[-1].get("exit") != 124 or results_t[-1].get("attempts") != 1:
            raise AssertionError(f"超时没有仍归 124 / 或误重试了: {results_t}")
        if blocked_t.get("L-0001", {}).get("reason") != "codex_exit_124":
            raise AssertionError(f"超时原因登记不正确: {blocked_t}")


    print("selftest ok: 自动实现真跑并落盘、失败保留现场、收口失败不重复派、"
          "分支已有未落提交时直接收口、收口后清掉实现暂缓、"
          "502 日志判定为可重试并在同一 worktree 重跑（重试到上限记 codex_infra_fail）。")


def test_project_autonomy():
    """项目自主运行状态、队列租约和项目间隔离。"""
    import importlib

    sys.path.insert(0, str(OPS))
    import project_autonomy
    importlib.reload(project_autonomy)

    with tempfile.TemporaryDirectory(prefix="codex-autopilot-autonomy-") as tmp:
        root = Path(tmp)
        repo_a = root / "project-a"
        repo_b = root / "project-b"
        repo_a.mkdir()
        repo_b.mkdir()
        runtime = root / "runtime"
        old_home = os.environ.get("KG_DAEMON_HOME")
        os.environ["KG_DAEMON_HOME"] = str(runtime)
        try:
            initial = project_autonomy.summary(repo_a)
            assert initial["configured"] is False
            assert initial["mode"] == "enabled"

            project_autonomy.set_mode(repo_a, "running", "selftest")
            assert project_autonomy.should_dispatch(repo_a) is True
            assert project_autonomy.should_dispatch(repo_b) is False

            items = [{"id": "L-0001", "kind": "bug", "title": "a", "status": "open"}]
            synced = project_autonomy.sync_tasks(repo_a, items)
            assert synced["tasks"][0]["status"] == "queued"
            claimed = project_autonomy.claim(repo_a, "L-0001", "worker-a",
                                              "codex/exec-a", str(root / "wt-a"))
            assert claimed["status"] == "running"
            assert claimed["worker"] == "worker-a"
            assert project_autonomy.heartbeat(repo_a, "L-0001", "worker-a") is True
            assert project_autonomy.finish(repo_a, "L-0001", "done") is True
            assert project_autonomy.summary(repo_a)["counts"]["done"] == 1

            project_autonomy.set_mode(repo_a, "paused", "selftest pause")
            assert project_autonomy.should_dispatch(repo_a) is False
            assert project_autonomy.summary(repo_b)["total"] == 0
            assert not (repo_a / "ops").exists()
        finally:
            if old_home is None:
                os.environ.pop("KG_DAEMON_HOME", None)
            else:
                os.environ["KG_DAEMON_HOME"] = old_home
    print("selftest ok: 项目自主运行状态独立存储、队列同步、worker claim/heartbeat/finish、暂停闸门和项目隔离。")


def test_project_autonomy_result_sync():
    """Worker 收口后，项目队列应立即反映最终结果。"""
    import importlib

    sys.path.insert(0, str(OPS))
    import central_daemon
    import project_autonomy
    importlib.reload(project_autonomy)
    importlib.reload(central_daemon)

    with tempfile.TemporaryDirectory(prefix="codex-autopilot-autonomy-sync-") as tmp:
        repo = Path(tmp)
        repo.mkdir(exist_ok=True)
        old_home = os.environ.get("KG_DAEMON_HOME")
        os.environ["KG_DAEMON_HOME"] = str(repo / "runtime")
        try:
            project_autonomy.set_mode(repo, "running", "selftest")
            project_autonomy.sync_tasks(repo, [{"id": "L-0001", "title": "a", "kind": "bug"}])
            project_autonomy.claim(repo, "L-0001", "daemon:test", "codex/a", str(repo / "wt"))
            job = {"repo": str(repo), "branch": "codex/a", "worktree": str(repo / "wt")}
            central_daemon._record_project_results(
                [{"id": "L-0001", "outcome": "landed"}],
                {"exec_jobs": {"L-0001": job}})
            assert project_autonomy.summary(repo)["counts"]["done"] == 1
            assert project_autonomy.summary(repo)["counts"]["running"] == 0
        finally:
            if old_home is None:
                os.environ.pop("KG_DAEMON_HOME", None)
            else:
                os.environ["KG_DAEMON_HOME"] = old_home
    print("selftest ok: worker 收口结果即时回写项目队列，不残留运行中状态。")


def test_exec_model_balance_fallback():
    """403 欠费日志必须被识别为慢通道 fallback，且 fast/slow 路由可预测。"""
    import importlib
    import sys
    from pathlib import Path
    ops = Path(__file__).resolve().parent
    if str(ops) not in sys.path:
        sys.path.insert(0, str(ops))
    import central_daemon
    importlib.reload(central_daemon)
    with tempfile.TemporaryDirectory(prefix="codex-autopilot-model-fallback-") as tmp:
        probe = Path(tmp) / "403.log"
        probe.write_text(
            "ERROR: unexpected status 403 Forbidden: insufficient balance, url: "
            "http://127.0.0.1:8080/v1/responses\n", encoding="utf-8")
        if not central_daemon.classify_exec_model_fallback(probe):
            raise AssertionError("403 insufficient balance 没有被识别为模型通道额度失败")
        probe.write_text(
            "ERROR: unexpected status 403 Forbidden: insufficient balance\n"
            "===== auto_exec 模型通道额度失败，切换到 slow_model 重试 =====\n"
            "验证通过\n", encoding="utf-8")
        if central_daemon.classify_exec_model_fallback(probe):
            raise AssertionError("slow_model 重试后的旧 403 仍被误判为当前失败")
        probe.write_text(
            "ERROR: unexpected status 403 Forbidden: insufficient balance, url: "
            "http://127.0.0.1:8080/v1/responses\n", encoding="utf-8")
        job = {"model": "provider-a@deepseek-v4.1-flash"}
        cfg = {"fast_model": "provider-a@deepseek-v4.1-flash",
               "slow_model": "provider-b@deepseek-v4.1-flash"}
        if not central_daemon._should_fallback_to_slow_model(job, cfg, probe):
            raise AssertionError("fast 通道欠费后没有切到 slow_model")
        job["model"] = cfg["slow_model"]
        job["model_fallback_used"] = True
        if central_daemon._should_fallback_to_slow_model(job, cfg, probe):
            raise AssertionError("同一任务不应在 slow_model 上循环 fallback")
        quiet = Path(tmp) / "quiet.log"
        quiet.write_text("验证通过\n", encoding="utf-8")
        if central_daemon.classify_exec_model_fallback(quiet):
            raise AssertionError("普通日志被误判成模型通道额度失败")
        bug_item = {"kind": "bug"}
        gate_item = {"kind": "gate"}
        arch_item = {"kind": "arch"}
        if central_daemon._exec_model(bug_item, cfg) != cfg["fast_model"]:
            raise AssertionError("bug 泳道没有优先走 fast_model")
        if central_daemon._exec_model(gate_item, cfg) != cfg["fast_model"]:
            raise AssertionError("gate 泳道没有优先走 fast_model")
        if central_daemon._exec_model(arch_item, cfg) != cfg["slow_model"]:
            raise AssertionError("arch/其它泳道没有走 slow_model")
    print("selftest ok: 403 欠费即使退出码为 0 也切到 slow_model，且不会循环回退。")


def test_model_channel_identity_and_dead_channel_fallback():
    """fast/slow 配成同一条死通道时，降级不许变成空操作；全死则本拍不派活。

    2026-10-27 事故：central.config.json 的 fast_model 与 slow_model 都是
    provider-b@deepseek-v4.1-flash（该通道不可用）。旧判据 `job["model"] != slow_model`
    恒为 False，于是「降级」什么也不做，每条任务撞 403 SUBSCRIPTION_NOT_FOUND 之后
    被记成 codex_exit_1 永久封死 —— 机器心跳照跑，产出为零，用户只能清一轮。
    """
    import importlib
    import sys
    from unittest import mock
    from pathlib import Path

    ops = Path(__file__).resolve().parent
    if str(ops) not in sys.path:
        sys.path.insert(0, str(ops))
    import central_daemon
    importlib.reload(central_daemon)

    dead = "provider-b@deepseek-v4.1-flash"
    alive = "provider-a@deepseek-v4.1-flash"

    # --- 通道身份按 @ 前的 provider 判，不按整串模型名 -------------------
    assert central_daemon._channel_key(dead) == "provider-b"
    assert central_daemon._channel_key(alive) == "provider-a"
    assert central_daemon._channel_key(alive) != central_daemon._channel_key(dead)
    assert central_daemon._model_family(dead) == "deepseek-v4.1-flash"

    with tempfile.TemporaryDirectory(prefix="codex-autopilot-channel-") as tmp:
        logp = Path(tmp) / "403.log"
        logp.write_text(
            "ERROR: unexpected status 403 Forbidden: {\"code\":\"SUBSCRIPTION_NOT_FOUND\"}, "
            "url: http://127.0.0.1:8080/v1/responses\n", encoding="utf-8")
        assert central_daemon.classify_exec_model_fallback(logp)

        cfg_same = {"fast_model": dead, "slow_model": dead}

        # 场景 A：fast == slow 但存在别的活通道 -> 必须切到「不同通道」
        with mock.patch.dict(
                os.environ, {"KG_MODEL_FALLBACK_ORDER": "provider-a"}), \
             mock.patch.object(central_daemon, "_probe_model",
                               side_effect=lambda m: m != dead), \
             mock.patch.object(central_daemon, "_model_catalog_slugs", return_value=[]):
            nxt = central_daemon._next_fallback_model(cfg_same, dead)
            if nxt is None:
                raise AssertionError("存在活通道时降级却判定无路可走（旧 bug 回归）")
            if central_daemon._channel_key(nxt) == central_daemon._channel_key(dead):
                raise AssertionError(f"降级回到了同一条死通道: {nxt}")
            job = {"model": dead}
            if not central_daemon._should_fallback_to_slow_model(job, cfg_same, logp):
                raise AssertionError("fast==slow 时降级被判为不可行，任务将被永久封死")
            # 降级只做一轮，不许循环回退
            job["model_fallback_used"] = True
            if central_daemon._should_fallback_to_slow_model(job, cfg_same, logp):
                raise AssertionError("降级过的任务又被判定可以再降级（无限循环风险）")

        # 场景 B：所有通道都探活失败 -> 本拍不派活，且明确不是「需求做不出来」
        with mock.patch.dict(
                os.environ, {"KG_MODEL_FALLBACK_ORDER": "provider-a"}), \
             mock.patch.object(central_daemon, "_probe_model", return_value=False), \
             mock.patch.object(central_daemon, "_model_catalog_slugs", return_value=[]):
            job = {"model": dead}
            if central_daemon._should_fallback_to_slow_model(job, cfg_same, logp):
                raise AssertionError("没有可用通道时仍判定可以降级，会派出一个必死的会话")
            if central_daemon._pick_live_model(dead) is not None:
                raise AssertionError("全通道不可用时仍挑出了一个模型")
            assert central_daemon._any_live_channel(cfg_same) is False

            blocked = {}
            job2 = {"id": "L-9100", "branch": "codex/x", "worktree": str(Path(tmp)),
                    "model": dead, "cfg": cfg_same}
            if central_daemon._ensure_live_model(job2, blocked):
                raise AssertionError("全通道不可用时 _ensure_live_model 仍放行派发")
            rec = blocked.get("L-9100") or {}
            if rec.get("reason") != "channel_unavailable":
                raise AssertionError(f"全通道不可用没有记成可续跑的通道失败: {rec}")
            if not rec.get("restart_worker"):
                raise AssertionError("通道失败必须保留重启意图，否则任务会静默消失")

        # 场景 C：探活关掉（离线门禁/断网）时一律放行，不能成为新的单点故障
        with mock.patch.dict(os.environ, {"KG_MODEL_PROBE": "off"}), \
             mock.patch.object(central_daemon, "_model_catalog_slugs", return_value=[]):
            central_daemon._MODEL_PROBE_CACHE.clear()
            if central_daemon._probe_model(dead) is not None:
                raise AssertionError("探活关闭时不应返回「可用/不可用」判断")
            if central_daemon._pick_live_model(dead) != dead:
                raise AssertionError("探活关闭时应原样放行目标模型")
            central_daemon._MODEL_PROBE_CACHE.clear()

    print("selftest ok: 通道按 provider 判定；fast==slow 的死通道不再让降级变空操作；"
          "全通道不可用时本拍不派活并记成可续跑的通道失败；探活关闭时放行。")


def test_model_routes_are_user_facing_not_decorative():
    """面板上的三档任务模型必须真的决定分类、模型和推理程度。

    这三档是用户能配置的产品语义，不是摆设；但只要有一处没接到派活链路，
    用户就会以为改了配置却毫无变化。反过来，三档留空时必须继续沿用旧的
    fast_model / slow_model，避免老项目升级后派活路径突然变化。
    """
    import importlib
    import os
    import sys
    from unittest import mock
    from pathlib import Path

    ops = Path(__file__).resolve().parent
    if str(ops) not in sys.path:
        sys.path.insert(0, str(ops))
    import central_daemon
    importlib.reload(central_daemon)

    cases = [
        ({"kind": "bug"}, "quick"),
        ({"kind": "gate"}, "quick"),
        ({"kind": "visual"}, "quick"),
        ({"kind": "ux"}, "quick"),
        ({"kind": "arch"}, "deep"),
        ({"kind": "prd"}, "deep"),
        ({"kind": "research"}, "deep"),
        ({"kind": "decision"}, "deep"),
        ({"kind": "implementation"}, "standard"),
        ({}, "standard"),
    ]
    for item, expected in cases:
        actual = central_daemon._exec_route_level(item)
        assert actual == expected, f"任务分类错了：{item} -> {actual}，期望 {expected}"

    routed_cfg = {
        "model": None,
        "fast_model": "legacy-fast",
        "slow_model": "legacy-slow",
        "reasoning_effort": "medium",
        "model_routes": {
            "quick": {"model": "route-fast", "reasoning_effort": "low"},
            "standard": {"model": None, "reasoning_effort": "medium"},
            "deep": {"model": "route-deep", "reasoning_effort": "high"},
        },
    }
    assert central_daemon._exec_model({"kind": "bug"}, routed_cfg) == "route-fast"
    assert central_daemon._exec_model({"kind": "arch"}, routed_cfg) == "route-deep"
    assert central_daemon._exec_route_effort({"kind": "bug"}, routed_cfg) == "low"
    assert central_daemon._exec_route_effort({"kind": "arch"}, routed_cfg) == "high"

    legacy_cfg = {
        "model": None,
        "fast_model": "legacy-fast",
        "slow_model": "legacy-slow",
        "reasoning_effort": "medium",
        "model_routes": {},
    }
    assert central_daemon._exec_model({"kind": "bug"}, legacy_cfg) == "legacy-fast"
    assert central_daemon._exec_model({"kind": "implementation"}, legacy_cfg) == "legacy-slow"
    assert central_daemon._exec_route_effort({"kind": "bug"}, legacy_cfg) == "medium"

    job = {
        "id": "L-9300",
        "item": {"id": "L-9300", "kind": "arch", "title": "架构取舍"},
        "cfg": dict(routed_cfg, sandbox="workspace-write"),
        "worktree": "/tmp",
        "codex": ["codex"],
        "model": "route-deep",
    }
    with mock.patch.dict(os.environ, {"KG_MODEL_PROBE": "off"}), \
         mock.patch.object(central_daemon, "_exec_prompt", return_value="test prompt"):
        cmd = central_daemon._exec_command(job)
    joined = " ".join(cmd)
    assert "-m route-deep" in joined, joined
    assert 'model_reasoning_effort="high"' in joined, joined

    print("selftest ok: 用户配置的三档任务模型真实接入分类、模型和推理程度，留空时保留 legacy 通道。")


def test_relaunch_never_reuses_dead_channel():
    """每一次真起会话（含重试重挂）都必须重新确认通道活着。

    回归：探活已经改派健康通道后，运行中的任务仍可能保留
    `codex exec` 的旧模型参数，因为重试重挂走的是
    `_exec_command(job)`，用的是 job 里缓存的旧模型名，绕过了派发口的探活。
    结果一条死通道能在 6 次重试里再烧 6 遍 403。
    """
    import importlib
    import sys
    from unittest import mock
    from pathlib import Path

    ops = Path(__file__).resolve().parent
    if str(ops) not in sys.path:
        sys.path.insert(0, str(ops))
    import central_daemon
    importlib.reload(central_daemon)

    dead = "provider-b@deepseek-v4.1-flash"
    alive = "provider-a@deepseek-v4.1-flash"
    job = {
        "id": "L-9200", "item": {"id": "L-9200", "kind": "bug", "title": "t"},
        "cfg": {"fast_model": dead, "slow_model": dead, "reasoning_effort": "medium",
                "sandbox": "workspace-write"},
        "worktree": "/tmp", "codex": ["codex"], "model": dead,
    }
    # main() 里为了离线可跑把探活整体关了；本用例验的正是「探活开着时」的行为。
    with mock.patch.dict(os.environ, {
            "KG_MODEL_PROBE": "on", "KG_MODEL_FALLBACK_ORDER": "provider-a"}), \
         mock.patch.object(central_daemon, "_probe_model",
                           side_effect=lambda m: m != dead), \
         mock.patch.object(central_daemon, "_model_catalog_slugs", return_value=[]):
        cmd = central_daemon._exec_command(job)
    joined = " ".join(cmd)
    if dead in joined:
        raise AssertionError(f"重挂仍然把死通道写进了命令行: {cmd}")
    if alive not in joined:
        raise AssertionError(f"重挂没有改派到活通道: {cmd}")

    # 通道都活着时必须原样沿用，不能因为探活就无谓换模型。
    job2 = dict(job, model=alive)
    with mock.patch.dict(os.environ, {"KG_MODEL_PROBE": "on"}), \
         mock.patch.object(central_daemon, "_probe_model", return_value=True), \
         mock.patch.object(central_daemon, "_model_catalog_slugs", return_value=[]):
        cmd2 = central_daemon._exec_command(job2)
    if alive not in " ".join(cmd2):
        raise AssertionError(f"通道活着却被换掉了: {cmd2}")
    print("selftest ok: 每次起会话（含重试重挂）都重新确认通道可用，死通道不再被复用。")


def test_exec_model_fallback_relaunch_is_async():
    """A balance fallback must relaunch without blocking the daemon loop."""
    import importlib
    from unittest import mock
    import sys
    from pathlib import Path

    ops = Path(__file__).resolve().parent
    if str(ops) not in sys.path:
        sys.path.insert(0, str(ops))
    import central_daemon
    importlib.reload(central_daemon)

    with tempfile.TemporaryDirectory(prefix="codex-autopilot-async-fallback-") as tmp:
        base = Path(tmp)
        repo, wt = base / "repo", base / "worktree"
        repo.mkdir(); wt.mkdir()
        # 本用例验「fallback 重挂是异步的」，不验磁盘闸；宿主真实低盘会让它假失败。
        # 磁盘闸对重启的约束由 test_disk_hold_withholds_worker_restart 单独锁住。
        central_daemon._disk_free_gb = (
            lambda: central_daemon.EXEC_DISK_RESUME_FREE_GB + 1.0)
        log_path = base / "worker.log"
        log_path.write_text(
            "ERROR: 403 Forbidden insufficient balance\n", encoding="utf-8")

        class FinishedProc:
            pid = 111
            returncode = 0

            @staticmethod
            def poll():
                return 0

            @staticmethod
            def wait(timeout=None):
                return 0

        class RunningProc:
            pid = 222
            returncode = None

            @staticmethod
            def poll():
                return None

            @staticmethod
            def wait(timeout=None):
                return 0

        rid = "L-9001"
        job = {
            "id": rid, "item": {"id": rid, "kind": "bug", "title": "test"},
            "cfg": {"timeout": 10, "retries": 0,
                    "fast_model": "provider-a@deepseek-v4.1-flash",
                    "slow_model": "provider-b@deepseek-v4.1-flash"},
            "repo": str(repo), "worktree": str(wt), "branch": "codex/test",
            "log": str(log_path), "model": "provider-a@deepseek-v4.1-flash",
            "proc": FinishedProc(), "pid": 111, "detached": True,
            "result": {"id": rid},
        }
        workers = {"exec_jobs": {rid: job}}
        with mock.patch.object(central_daemon, "_exec_command",
                               return_value=["fake-codex"]), \
             mock.patch.object(central_daemon.subprocess, "Popen",
                               return_value=RunningProc()):
            results = central_daemon._collect_exec(workers, {})

        assert results and results[0].get("outcome") == "relaunched", results
        assert rid in workers["exec_jobs"], workers
        assert job["pid"] == 222 and job["model"].startswith("provider-b@"), job
    print("selftest ok: 额度 fallback 异步重挂 worker，不阻塞其余并发槽位派发。")


def test_parallel_exec_slots():
    """Disk admission gates new workers without interrupting running workers.

    This locks the structural property the old synchronous dispatcher lacked:
    ``dispatch_exec`` starts up to max_workers independent worktrees without
    waiting for the first Codex process to exit. The landing lock remains a
    separate serial critical section. Both the three-slot and ten-slot paths
    verify probe failure, low-disk hold, hysteresis, and automatic resume.
    """
    import importlib
    import json as _json
    import time as _time
    import central_daemon

    def exercise(slots):
        with tempfile.TemporaryDirectory(prefix=f"codex-autopilot-parallel-{slots}-") as tmp:
            base = Path(tmp)
            repo, trunk, home = base / "state", base / "state-trunk", base / "home"
            repo.mkdir(); home.mkdir()
            (repo / "ops" / "tasks").mkdir(parents=True)
            (repo / "ops" / "truth").mkdir(parents=True)
            (repo / "ops" / "tasks" / "inbox.jsonl").write_text("", encoding="utf-8")
            for name in ("progress", "decisions", "acceptance"):
                (repo / "ops" / "truth" / f"{name}.jsonl").write_text("", encoding="utf-8")
            ledger = []
            for i in range(1, slots + 1):
                ledger.append({"id": f"L-{i:04d}", "type": "ledger", "kind": "bug",
                               "title": f"并行槽位 {i}", "status": "open",
                               "ts": f"2026-01-01T00:00:{i:02d}+08:00"})
            (repo / "ops" / "truth" / "ledger.jsonl").write_text(
                "".join(_json.dumps(x, ensure_ascii=False) + "\n" for x in ledger),
                encoding="utf-8")
            (repo / "ops" / "central.config.json").write_text(_json.dumps({
                "build": {"cmd": "", "cwd": "."}, "verify": [],
                "auto_exec": {"enabled": True, "max_workers": slots,
                              "max_per_cycle": slots,
                              "fast_model": "provider-a@deepseek-v4.1-flash",
                              "slow_model": "provider-b@deepseek-v4.1-flash"}}), encoding="utf-8")
            run(["git", "init", "-q", "-b", "main", str(repo)])
            git(repo, "config", "user.email", "selftest@example.invalid")
            git(repo, "config", "user.name", "Autopilot Selftest")
            (repo / "app.txt").write_text("main\n", encoding="utf-8")
            git(repo, "add", "app.txt", "ops/central.config.json", "ops/truth/ledger.jsonl",
                "ops/truth/progress.jsonl", "ops/truth/decisions.jsonl",
                "ops/truth/acceptance.jsonl", "ops/tasks/inbox.jsonl")
            git(repo, "commit", "-q", "-m", "init")
            origin = base / "origin.git"
            run(["git", "init", "-q", "--bare", str(origin)])
            git(repo, "remote", "add", "origin", str(origin))
            git(repo, "push", "-q", "origin", "main")
            (home / "control.json").write_text(_json.dumps({
                "auto_exec": True, "paused": False}), encoding="utf-8")
            fake = base / "fake-parallel.sh"
            release = base / "parallel-release"
            fake.write_text(
                "#!/bin/sh\n"
                "wt=\"\"\n"
                "while [ \"$#\" -gt 0 ]; do\n"
                "  if [ \"$1\" = \"-C\" ]; then wt=\"$2\"; shift 2; else shift; fi\n"
                "done\n"
                "printf 'started\n' > \"$wt/started.txt\"\n"
                f"while [ ! -f '{release}' ]; do sleep 0.02; done\n"
                "printf 'parallel\\n' > \"$wt/done.txt\"\n",
                encoding="utf-8")
            fake.chmod(0o755)
            os.environ.update(KG_REPO=str(repo), KG_TRUNK=str(trunk),
                              KG_DAEMON_HOME=str(home), KG_EXEC_CMD=str(fake))
            import control_state, central_config, central_daemon
            importlib.reload(control_state); importlib.reload(central_config)
            importlib.reload(central_daemon)
            central_daemon._disk_free_gb = lambda: None
            blocked, workers = {}, {}
            real_live_slugs = central_daemon._live_exec_slugs
            # 这个用例只验并发槽位。外部残留的自检进程可能刚好带同名
            # worktree，不能让它把本 fixture 的派发静默挡掉。
            central_daemon._live_exec_slugs = lambda: frozenset()
            # 同一条门禁在 land 的完整链里跑时，临时目录和真实 git worktree add
            # 会比单独跑更拥挤；这里曾偶发一条 L-0008 拿到 worktree_fail，而
            # 独立复跑又全绿。产品准入仍由 _worktree_admission fail-closed，
            # 这个用例只钉并发槽位，所以只对「准入已通过但 git add 失败」做
            # 有界重试，并清掉 fixture 里空的残留目录/同名分支。
            real_add_admitted = central_daemon._add_worktree_admitted

            def _add_with_retry(repo, worktree, branch, base=None):
                last = None
                for attempt in range(3):
                    result = real_add_admitted(repo, worktree, branch, base=base)
                    if result.get("ok"):
                        return result
                    # 有明确准入理由时是真的被闸住，不能重试成假绿。
                    if (result.get("admission") or {}).get("reason"):
                        return result
                    last = result
                    central_daemon._git(repo, "worktree", "prune")
                    try:
                        wt_path = Path(worktree)
                        if wt_path.exists() and not any(wt_path.iterdir()):
                            wt_path.rmdir()
                    except OSError:
                        pass
                    central_daemon._git(repo, "branch", "-D", branch)
                    _time.sleep(0.05 * (attempt + 1))
                return last

            central_daemon._add_worktree_admitted = _add_with_retry
            try:
                started, workers = central_daemon.dispatch_exec(False, blocked, workers)
                assert started == [], (started, blocked, workers)
                assert not workers.get("exec_jobs"), workers
                state = _json.loads((home / "state.json").read_text(encoding="utf-8"))
                assert state["exec_disk_held"] is True, state
                assert state["exec_disk_free_gb"] is None, state

                # The held state persists through the hysteresis band.
                central_daemon._disk_free_gb = lambda: 0.01
                _, workers = central_daemon.dispatch_exec(False, blocked, workers)
                assert not workers.get("exec_jobs"), workers
                central_daemon._disk_free_gb = lambda: 8.0
                _, workers = central_daemon.dispatch_exec(False, blocked, workers)
                assert not workers.get("exec_jobs"), workers

                # Crossing the resume threshold releases the configured slots.
                central_daemon._disk_free_gb = (
                    lambda: central_daemon.EXEC_DISK_RESUME_FREE_GB + 0.01)
                started, workers = central_daemon.dispatch_exec(False, blocked, workers)
                assert started == [], started
                jobs = workers["exec_jobs"]
                assert len(jobs) == slots, jobs
                assert len({j["worktree"] for j in jobs.values()}) == slots, jobs
                deadline = _time.time() + 10
                while (_time.time() < deadline and not all(
                        (Path(j["worktree"]) / "started.txt").exists()
                        for j in jobs.values())):
                    _time.sleep(0.02)
                assert all((Path(j["worktree"]) / "started.txt").exists()
                           for j in jobs.values()), jobs
                assert all(j["proc"].poll() is None for j in jobs.values()), jobs

                # A renewed low-space condition blocks only new workers and
                # leaves all currently running processes untouched.
                central_daemon._disk_free_gb = lambda: 0.01
                _, workers = central_daemon.dispatch_exec(False, blocked, workers)
                assert len(workers["exec_jobs"]) == slots, workers
                assert all(j["proc"].poll() is None
                           for j in workers["exec_jobs"].values()), workers
                release.touch()
                # 落盘是串行的：每个 worker 都要单独跑一次 kgctl land，
                # 完整门禁套件下 10 个槽位会彼此争抢 git/CPU。固定 15 秒
                # 在单独跑时够用，在完整套件里只 landed 6/10，属于夹具
                # 预算不足，不是并发或落盘断言失效。按槽位数给有界预算，
                # 仍然要求全部 landed 且没有残留 jobs。
                land_budget = max(15, slots * 8)
                deadline = _time.time() + land_budget
                landed = []
                all_results = []
                while _time.time() < deadline and len(landed) < slots:
                    results, workers = central_daemon.dispatch_exec(False, blocked, workers)
                    all_results.extend(results)
                    landed.extend(r for r in results if r.get("outcome") == "landed")
                    _time.sleep(0.1)
                assert len(landed) == slots, (slots, landed, all_results, blocked, workers)
                assert not workers["exec_jobs"], workers

            finally:
                central_daemon._live_exec_slugs = real_live_slugs
                central_daemon._add_worktree_admitted = real_add_admitted
                release.touch()
                for job in workers.get("exec_jobs", {}).values():
                    proc = job.get("proc")
                    if proc is not None and proc.poll() is None:
                        proc.kill()

    exercise(3)
    exercise(10)
    print("selftest ok: 低盘阻断新 worker、保留在途任务，"
          f"恢复到 {central_daemon.EXEC_DISK_RESUME_FREE_GB:g}GB 后自动放行 3/10 槽位。")


def test_disk_hold_withholds_worker_restart():
    """A retry/relaunch is a new process and must obey the disk gate too.

    低盘时只拦首次派发、放过重试重启，等于让低盘现场自己把磁盘越写越满。
    这里锁住：重试重启也要过闸，被压住时不留 proc、不启 Popen、不烧重试预算。
    """
    import importlib
    import sys
    from unittest import mock

    ops = Path(__file__).resolve().parent
    if str(ops) not in sys.path:
        sys.path.insert(0, str(ops))
    import central_daemon

    with tempfile.TemporaryDirectory(prefix="codex-autopilot-disk-restart-") as tmp:
        home = Path(tmp)
        with mock.patch.dict(os.environ, {"KG_DAEMON_HOME": str(home)}, clear=False):
            importlib.reload(central_daemon)
            with mock.patch.object(central_daemon, "_disk_pressure", return_value=1), \
                 mock.patch.object(central_daemon, "_disk_free_gb", return_value=1.0):
                assert central_daemon._disk_holds_restart("L-1") is True
            with mock.patch.object(central_daemon, "_disk_pressure", return_value=0):
                assert central_daemon._disk_holds_restart("L-1") is False

            job = {"id": "L-1", "item": {"id": "L-1", "kind": "bug"},
                   "cfg": {"timeout": 5, "retries": 1, "no_change_retries": 1},
                   "repo": str(home), "worktree": str(home),
                   "branch": "codex/x", "log": str(home / "w.log"),
                   "model": "m", "attempts": 0,
                   "proc": central_daemon._finished_proc(1),
                   "result": {"id": "L-1"}}
            (home / "w.log").write_text("ERROR: unexpected status 500 boom\n",
                                        encoding="utf-8")
            with mock.patch.object(central_daemon, "_disk_pressure", return_value=1), \
                 mock.patch.object(central_daemon, "_disk_free_gb", return_value=1.0), \
                 mock.patch.object(central_daemon.subprocess, "Popen") as popen, \
                 mock.patch.object(central_daemon, "classify_exec_infra_failure",
                                   return_value=True):
                out = central_daemon._reap_exec(job, {})
                popen.assert_not_called()
                assert out.get("retry_reason") == "disk_held", out
                assert job.get("disk_held") is True, job
                assert "proc" not in job, job

    print("selftest ok: 低盘时重试/重派也不重启 worker，保留现场等空间恢复再续跑。")


def test_disk_probe_refreshes_state_even_when_gate_stays_open():
    """Persisted free space must track every probe, even without a transition."""
    import importlib
    import json as _json
    import sys

    ops = Path(__file__).resolve().parent
    if str(ops) not in sys.path:
        sys.path.insert(0, str(ops))
    import central_daemon

    with tempfile.TemporaryDirectory(prefix="codex-autopilot-disk-probe-") as tmp:
        home = Path(tmp)
        (home / "state.json").write_text(_json.dumps({
            "exec_disk_held": False,
            "exec_disk_free_gb": 20.0,
            "exec_disk_threshold_gb": 10.0,
            "exec_disk_state_at": "2000-01-01 00:00:00",
        }), encoding="utf-8")
        os.environ["KG_DAEMON_HOME"] = str(home)
        importlib.reload(central_daemon)
        free = central_daemon.EXEC_DISK_RESUME_FREE_GB + 1.0
        central_daemon._disk_free_gb = lambda: free

        assert central_daemon._disk_pressure() == 0
        state = _json.loads((home / "state.json").read_text(encoding="utf-8"))
        assert state["exec_disk_held"] is False, state
        assert state["exec_disk_free_gb"] == round(free, 2), state
        assert state["exec_disk_threshold_gb"] == (
            central_daemon.EXEC_DISK_STOP_FREE_GB), state
        assert state["exec_disk_state_at"] != "2000-01-01 00:00:00", state
    print("selftest ok: 磁盘闸未暂停时也持续刷新实测余量与当前阈值。")


def test_disk_admission_pass_refreshes_stale_state():
    """常规周期必须刷新磁盘闸，不能等 auto_exec 打开才读一次盘。"""
    import importlib
    import json as _json
    import sys
    from unittest import mock

    ops = Path(__file__).resolve().parent
    if str(ops) not in sys.path:
        sys.path.insert(0, str(ops))
    import central_daemon

    with tempfile.TemporaryDirectory(prefix="codex-autopilot-disk-admission-") as tmp:
        home = Path(tmp)
        stale_at = "2026-11-14 01:03:42"
        (home / "state.json").write_text(_json.dumps({
            "exec_disk_held": True,
            "exec_disk_free_gb": 15.1,
            "exec_disk_threshold_gb": 24.0,
            "exec_disk_state_at": stale_at,
        }), encoding="utf-8")
        with mock.patch.dict(os.environ, {"KG_DAEMON_HOME": str(home)}, clear=False):
            importlib.reload(central_daemon)
            free = central_daemon.EXEC_DISK_RESUME_FREE_GB + 1.0
            with mock.patch.object(central_daemon, "_disk_free_gb", return_value=free):
                out = central_daemon._pass_disk_admission({"deadline": None})

        state = _json.loads((home / "state.json").read_text(encoding="utf-8"))
        assert out["held"] is False, out
        assert out["free_gb"] == round(free, 2), out
        assert state["exec_disk_held"] is False, state
        assert state["exec_disk_free_gb"] == round(free, 2), state
        assert state["exec_disk_state_at"] != stale_at, state

        names = central_daemon._build_cycle_registry({"deadline": None}).names()
        assert "disk-admission" in names, names
        assert names.index("disk-admission") < names.index("exec"), names

    print("selftest ok: 常规周期先刷新磁盘闸，陈旧持有态按当前余量自动解除。")


def test_worktree_admission_fails_closed_before_creation():
    """Disk and inventory admission must reject before `git worktree add`.

    The old worker disk gate protected an existing checkout from starting a
    session, but the daemon could still create its worktree first. That kept
    200+ checkouts on disk and wrote another few hundred MB even when dispatch
    was subsequently held. Lock the cheaper invariant: a rejected admission
    performs no worktree creation at all.
    """
    import importlib
    import subprocess
    import sys
    from unittest import mock

    ops = Path(__file__).resolve().parent
    if str(ops) not in sys.path:
        sys.path.insert(0, str(ops))
    import central_daemon
    importlib.reload(central_daemon)

    with tempfile.TemporaryDirectory(prefix="codex-autopilot-worktree-cap-") as tmp:
        repo = Path(tmp) / "repo"
        repo.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
        subprocess.run(["git", "-C", str(repo), "config", "user.email",
                        "selftest@example.invalid"], check=True)
        subprocess.run(["git", "-C", str(repo), "config", "user.name",
                        "selftest"], check=True)
        (repo / "README").write_text("base\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(repo), "add", "README"], check=True)
        subprocess.run(["git", "-C", str(repo), "commit", "-qm", "base"], check=True)

        target = Path(tmp) / "blocked-worktree"
        with mock.patch.object(central_daemon, "EXEC_WORKTREE_CAP", 1), \
             mock.patch.object(central_daemon, "_disk_free_gb", return_value=100.0), \
             mock.patch.object(central_daemon, "_disk_pressure", return_value=0):
            out = central_daemon._add_worktree_admitted(
                repo, target, "codex/blocked", base="main")
            assert out["ok"] is False, out
            assert out["admission"]["reason"] == "worktree_cap", out
            assert out["admission"]["worktree_count"] == 1, out
            assert not target.exists(), target

        with mock.patch.object(central_daemon, "EXEC_WORKTREE_CAP", 2), \
             mock.patch.object(central_daemon, "_disk_free_gb", return_value=100.0), \
             mock.patch.object(central_daemon, "_disk_pressure", return_value=0):
            out = central_daemon._add_worktree_admitted(
                repo, target, "codex/allowed", base="main")
            assert out["ok"] is True, out
            assert target.is_dir(), target

        unknown = Path(tmp) / "unknown-worktree"
        with mock.patch.object(central_daemon, "_disk_free_gb", return_value=None):
            denied = central_daemon._add_worktree_admitted(
                repo, unknown, "codex/unknown", base="main")
            assert denied["ok"] is False, denied
            assert denied["admission"]["reason"] == "disk_unknown", denied
            assert not unknown.exists(), unknown

    print("selftest ok: worktree 在低盘/超量/空间未知时先拒绝，不会留下目录或分支。")


def test_git_gc_never_prunes_shared_partial_clone():
    """Autopilot must never launch an immediate object prune.

    This repo is a partial clone shared by hundreds of worktrees. A successful
    ``git gc --prune=now`` can delete an object that another process has just
    written but not yet made reachable, and a concurrent lazy fetch can make the
    next command misreport a missing local commit as "already merged". Lock the
    safety property at the process boundary so a later cleanup refactor cannot
    silently reintroduce the destructive call.
    """
    import importlib
    import sys
    from unittest import mock

    ops = Path(__file__).resolve().parent
    if str(ops) not in sys.path:
        sys.path.insert(0, str(ops))
    import central_daemon

    with tempfile.TemporaryDirectory(prefix="codex-autopilot-no-gc-") as tmp:
        home = Path(tmp)
        with mock.patch.dict(os.environ, {"KG_DAEMON_HOME": str(home)}, clear=False):
            importlib.reload(central_daemon)
            with mock.patch.object(central_daemon.subprocess, "Popen") as popen:
                with mock.patch.object(central_daemon, "load_state", return_value={}):
                    with mock.patch.object(central_daemon, "save_state"):
                        central_daemon._git_gc_maintenance()
                popen.assert_not_called()

    print("selftest ok: 自动挡不会对共享 partial clone 执行 gc --prune=now。")


def test_exec_prompt_includes_patch_recovery():
    """Sub-workers must know how to recover from wrapped apply_patch failures."""
    import importlib
    import sys
    ops = Path(__file__).resolve().parent
    if str(ops) not in sys.path:
        sys.path.insert(0, str(ops))
    import central_daemon
    importlib.reload(central_daemon)
    exec_prompt = central_daemon._exec_prompt({
        "id": "L-0001", "kind": "bug", "title": "test", "detail": "test"
    })
    resolve_prompt = central_daemon._resolve_exec_prompt({
        "id": "resolve:test", "kind": "resolve", "title": "test",
        "slug": "test", "files": ["frontend/src/App.tsx"],
    })
    for prompt in (exec_prompt, resolve_prompt):
        assert "first line of the patch" in prompt, prompt
        assert "count == 1" in prompt, prompt
    print("selftest ok: 普通与冲突 worker prompt 都包含 apply_patch 故障恢复规则。")


def test_git_scan_timeout_fails_closed_not_open():
    """A timed-out scan must block landing, never look like "no conflict".

    `conflict_files()` / `unresolved_marker_files()` 用「空列表 = 没冲突」表达
    可落盘。proc.run 的默认闸超时后返回 rc=124，如果这两个函数仍按「空」返回，
    一条根本算不完的分支就会被当成干净分支推上 main —— 这是最危险的一种假绿灯。
    这里锁住：rc=124 必须被翻译成「有阻塞」，而不是「没事」。

    在**独立子进程**里跑：selftest 主进程的 KG_REPO / kgctl 模块会被前序用例
    （test_verify_and_truth、test_publish_lock…）改成临时目录并留在那里，
    在本进程里 import kgctl 会拿到被污染的实例，断言就测不到真实代码。
    """
    import subprocess as _sp
    import sys

    ops = Path(__file__).resolve().parent
    script = r"""
import sys
sys.path.insert(0, sys.argv[1])
from unittest import mock
import kgctl

class Timeout124:
    returncode = 124
    stdout = ""
    stderr = "[proc] 命令超时"

with mock.patch.object(kgctl, "proc_run", return_value=Timeout124()):
    conf = kgctl.conflict_files("codex/some-branch")
    assert conf, "超时的 merge-tree 不能被当成『无冲突』"
    assert any("超时" in c for c in conf), conf
    markers = kgctl.unresolved_marker_files("codex/some-branch")
    assert markers, "超时的 git grep 不能被当成『无残留标记』"
    assert any("超时" in m for m in markers), markers

class GrepNoMatch:
    returncode = 1
    stdout = ""
    stderr = ""

with mock.patch.object(kgctl, "proc_run", return_value=GrepNoMatch()):
    assert kgctl.unresolved_marker_files("codex/clean-branch") == [], \
        "rc=1 是『没匹配到』，必须继续视为干净"
print("child-ok")
"""
    # 公开源码不再自带 ops/tasks 和 ops/truth，子进程必须显式绑定本次临时状态根；
    # 无状态根时 kgctl 仍应 fail-closed，不能靠清空绑定绕过这条约束。
    with tempfile.TemporaryDirectory(prefix="autopilot-git-scan-") as tmp:
        state = Path(tmp)
        _make_state_root(state)
        clean = dict(os.environ)
        clean["KG_REPO"] = str(state)
        clean["KG_TRUNK"] = str(state)
        probe = _sp.run([sys.executable, "-c", script, str(ops)],
                        capture_output=True, text=True, env=clean, cwd=str(ops.parent))
    assert "child-ok" in (probe.stdout or ""), (
        "kgctl 超时 fail-closed 断言失败：\n"
        + (probe.stdout or "")[-500:] + (probe.stderr or "")[-900:])
    print("selftest ok: git 扫描超时 fail-closed（阻塞落盘），rc=1 仍视为干净。")


def test_proc_run_never_hangs_on_inherited_pipe():
    """Lock the 2026-10-27 hang: a grandchild holding the output pipe must not block.

    tick 静默挂了 30+ 分钟、0.0% CPU：`subprocess.run(capture_output=True)` 用 pipe
    收输出，partial clone 下 git 的懒加载孙进程攥着写端不关，`communicate()` 就永远
    等不到 EOF。修法是「输出落临时文件 + 硬超时 + 超时 killpg 整组」。
    这里用真实的孙进程复刻病灶，锁住三条性质：
      1. 子进程秒退、孙进程活着时，proc.run 也必须秒回（不是等 EOF）；
      2. 超时必须 killpg 收掉整个进程组，不留存活孙进程；
      3. git 命令默认带 GIT_NO_LAZY_FETCH=1，杜绝懒加载派网络子进程。
    """
    import importlib
    import subprocess as _sp
    import sys
    import time
    from unittest import mock

    ops = Path(__file__).resolve().parent
    if str(ops) not in sys.path:
        sys.path.insert(0, str(ops))
    import proc
    importlib.reload(proc)

    # 1) 孙进程攥着 stdout 不退出：旧实现会挂满 timeout，新实现必须立刻返回。
    t0 = time.time()
    r = proc.run(["sh", "-c", "(sleep 60) & echo child-done"], text=True)
    elapsed = time.time() - t0
    assert r.returncode == 0, r
    assert "child-done" in (r.stdout or ""), r.stdout
    assert elapsed < 10, f"孙进程攥着输出时 proc.run 不该等 EOF，实测 {elapsed:.1f}s"

    # 2) 超时收整个进程组，不留活着的孙进程。
    t0 = time.time()
    try:
        proc.run(["sh", "-c", "sleep 60 & echo $$; wait"],
                 text=True, timeout=1)
        raise AssertionError("显式 timeout 命中时必须抛 TimeoutExpired")
    except _sp.TimeoutExpired:
        pass
    assert time.time() - t0 < 15, "超时回收必须迅速"

    # 3) git 命令默认禁懒加载，并把提示类环境变量钉死。
    env = proc._git_env(None)
    assert env["GIT_NO_LAZY_FETCH"] == "1", env
    assert env["GIT_TERMINAL_PROMPT"] == "0", env
    assert proc._is_network_cmd(["git", "-C", "x", "fetch", "origin", "main"]) is True
    assert proc._is_network_cmd(["git", "-C", "x", "status"]) is False
    # 网络命令拿到更长预算，本地只读拿到 60s 级预算。
    assert proc.NET_TIMEOUT >= proc.DEFAULT_TIMEOUT

    # 4) 三个模块都必须把 subprocess.run 换成受控实现 —— 只要有一处漏掉，
    #    那条路径就仍然可以静默挂死整轮 tick。
    #    这里只读源码文本、不 import：selftest 进程里的 KG_REPO 会被前序用例改到
    #    临时目录，真 import kgctl 会在 import 期因找不到状态根 sys.exit。
    for mod_name in ("kgctl", "central_daemon", "truthctl"):
        src = (ops / f"{mod_name}.py").read_text(encoding="utf-8")
        assert "proc_run = _proc.run" in src, f"{mod_name}.py 没有接入受控执行器"
        assert "subprocess.run(" not in src, (
            f"{mod_name}.py 还有裸 subprocess.run（会绕过超时闸）："
            + str(src.count("subprocess.run(")))
        # 调用点必须真的走 proc_run，而不是只挂了个名字。
        assert src.count("proc_run(") >= 3, f"{mod_name}.py 的调用点没有改走 proc_run"

    print("selftest ok: 子进程执行器有硬超时、超时收整组、禁懒加载，且三模块无裸 subprocess.run。")


def test_run_kgctl_streams_progress_live():
    """kgctl 的输出必须边跑边进日志，不许攒到进程退出才吐。

    真实踩到的坑（2026-10-27 05:48 那一拍）：tick 实测只要 60 秒，但
    run_kgctl 用 `communicate()` 把 8 个阶段的输出全攒到退出才写日志，
    daemon.log 因此出现 7 分钟一片空白。用户看到的就是「它卡住了 /
    又得清一轮」，而实际上它一直在正常干活。这里锁三件事：
    阶段行在进程还在跑的时候就已经写进日志、超时仍收整组、返回值仍是完整输出。
    """
    import importlib
    import sys as _sys
    import tempfile
    from unittest import mock

    ops = Path(__file__).resolve().parent
    if str(ops) not in _sys.path:
        _sys.path.insert(0, str(ops))
    import central_daemon
    importlib.reload(central_daemon)

    seen_mid_run = []

    with tempfile.TemporaryDirectory(prefix="kg-stream-") as tmp:
        log_path = Path(tmp) / "daemon.log"

        def fake_log(msg):
            text = str(msg)
            # 记录「进程还活着时」日志里出现了什么
            if fake_proc.poll() is None:
                seen_mid_run.append(text)
            with log_path.open("a", encoding="utf-8") as fh:
                fh.write(text + "\n")

        # 一个慢慢吐三行、每行间隔真实的子进程：攒到最后就一条都看不见。
        fake_proc = mock.Mock()
        fake_proc.poll.return_value = None
        fake_proc.wait.return_value = 0
        lines = ["[1/8] route inbox", "[2/8] refresh project status", "[3/8] synthesize"]
        fake_proc.stdout = iter([l + "\n" for l in lines])

        with mock.patch.object(central_daemon, "log", side_effect=fake_log), \
             mock.patch.object(central_daemon.subprocess, "Popen", return_value=fake_proc):
            rc, out = central_daemon.run_kgctl(["tick", "--no-converge"],
                                              env_extra={"KG_TICK_LIGHT": "1"})

        assert rc == 0, rc
        assert out.count("[") >= 3, f"返回值丢了已产出的输出：{out!r}"
        joined = "".join(seen_mid_run)
        assert "[1/8]" in joined, f"阶段行没有在运行中就写进日志：{seen_mid_run}"
        assert "[3/8]" in joined, f"最后一行也是流式写出的：{seen_mid_run}"

    print("selftest ok: kgctl 阶段输出边跑边进日志（不再攒到退出才吐），返回值仍完整。")


def test_context_packs_are_cached_and_budgeted():
    """Context Pack 的 merge-tree 探测必须缓存 + 有时间预算。

    2026-10-27 实测：tick 阶段 6 给 20 支分支各做一次 merge-tree + 全树 marker
    grep，在 load 90+ 的机器上一支 10 秒，整段 4.5 分钟 —— 这正是「日志静默
    7 分钟」背后真正的耗时。缓存键是 branch@head@main，任何一边动了才重算。
    这里锁三件事：同样的输入不打第二次 merge-tree、head/main 变了会重算、
    超预算的分支被跳过并如实报告而不是悄悄消失。
    """
    import importlib
    import sys as _sys
    import tempfile
    from unittest import mock

    ops = Path(__file__).resolve().parent
    if str(ops) not in _sys.path:
        _sys.path.insert(0, str(ops))
    import kgctl

    tmp = Path(tempfile.mkdtemp(prefix="kg-ctx-cache-"))
    real_cache = kgctl.CONTEXT_CACHE
    kgctl.CONTEXT_CACHE = tmp / "ctx-cache.json"
    calls = []
    try:
        def fake_conflict_files(branch):
            calls.append(branch)
            return ["a.ts"]

        with mock.patch.object(kgctl, "conflict_files", side_effect=fake_conflict_files), \
             mock.patch.object(kgctl, "unresolved_marker_files", return_value=[]):
            first = kgctl._context_probes("codex/x", "h1", "m1")
            assert first["conflict_files"] == ["a.ts"], first
            assert calls == ["codex/x"], calls

            # 同样的 branch/head/main：不能再打一次 merge-tree。
            second = kgctl._context_probes("codex/x", "h1", "m1")
            assert second == first, (second, first)
            assert calls == ["codex/x"], f"缓存没命中，又打了一次：{calls}"

            # head 变了（分支有新提交）必须重算，不能拿旧答案糊过去。
            kgctl._context_probes("codex/x", "h2", "m1")
            assert calls == ["codex/x", "codex/x"], calls

            # main 前进同样必须重算：旧 main 下的「无冲突」不能当成结论。
            kgctl._context_probes("codex/x", "h2", "m2")
            assert len(calls) == 3, calls
    finally:
        kgctl.CONTEXT_CACHE = real_cache
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)

    # 预算参数必须真的存在且可被环境变量调节（守护里靠它兜住一轮）。
    src = (ops / "kgctl.py").read_text(encoding="utf-8")
    assert "KG_CONTEXT_BUDGET" in src, "Context Pack 没有时间预算"
    assert "skipped.append" in src, "超预算的分支没有被如实报告"
    print("selftest ok: Context Pack 探测按 branch@head@main 缓存，且有可调时间预算。")


def test_cycle_has_hard_budget():
    """一整拍必须有硬预算，超了就不再开新步骤，并且留痕。

    单步各有时限不等于整拍有时限：tick 600s + land 600s + port + resolve 叠加，
    历史上就是「一拍吃掉半小时、日志一片空白」。这里锁三件事：
    超预算时 `_over_budget` 为真、`_run_cycle` 不再开新的 land 步骤、
    并且日志里明确写了掐在哪一步（静默是最贵的失败方式）。
    """
    import importlib
    import sys as _sys
    import tempfile
    from unittest import mock

    ops = Path(__file__).resolve().parent
    if str(ops) not in _sys.path:
        _sys.path.insert(0, str(ops))
    import central_daemon
    import time as _t

    logs = []

    # 预算未到：不拦。
    future = _t.monotonic() + 600
    assert central_daemon._over_budget(future, "任意步骤") is False
    # deadline=None（其它调用方）：表示不限，不能误拦。
    assert central_daemon._over_budget(None, "任意步骤") is False
    # 预算已过：拦，并且必须留痕。
    with mock.patch.object(central_daemon, "log", side_effect=logs.append):
        past = _t.monotonic() - 1
        assert central_daemon._over_budget(past, "下一轮 land") is True
    joined = " ".join(str(x) for x in logs)
    assert "下一轮 land" in joined, f"超预算没有写明掐在哪一步：{logs}"
    assert "预算" in joined, logs

    # 源码必须把 deadline 真的传进 _run_cycle，否则预算只是个摆设。
    src = (ops / "central_daemon.py").read_text(encoding="utf-8")
    assert "deadline=time.monotonic() + CYCLE_BUDGET" in src, \
        "_run_cycle 没有被传入整拍 deadline"
    assert "KG_CYCLE_BUDGET" in src, "整拍预算不可调"
    print("selftest ok: 整拍有硬预算，超预算不再开新步骤且留痕指明掐在哪。")


def test_worker_alive_treats_zombie_as_dead():
    """A defunct child must not occupy an auto_exec slot.

    os.kill(pid, 0) keeps succeeding for an unreaped zombie, so the daemon can
    mark a finished worker as still active and stop filling max_workers slots.
    The new _worker_alive reads the process state table and treats Z as dead.
    """
    import importlib
    import sys as _sys
    from unittest import mock

    ops = Path(__file__).resolve().parent
    if str(ops) not in _sys.path:
        _sys.path.insert(0, str(ops))
    import central_daemon
    importlib.reload(central_daemon)

    # Already-exited PID: os.kill(pid, 0) raises ProcessLookupError -> dead.
    assert not central_daemon._worker_alive(999999999), (
        "nonexistent pid must be treated as dead")

    # Zombie state: os.kill(pid, 0) succeeds but ps reports Z -> dead.
    zombie_pid = 424242
    with mock.patch("central_daemon.os.kill", return_value=None), \
         mock.patch("central_daemon.proc_run",
                    return_value=type("R", (), {"stdout": "Z+"})()):
        assert not central_daemon._worker_alive(zombie_pid), (
            "zombie state must be treated as dead")

    # Live state: os.kill succeeds and ps reports R+ -> alive.
    with mock.patch("central_daemon.os.kill", return_value=None), \
         mock.patch("central_daemon.proc_run",
                    return_value=type("R", (), {"stdout": "R+"})()):
        assert central_daemon._worker_alive(zombie_pid), (
            "live state must remain alive")

    central_daemon._worker_alive = lambda pid: pid == 111
    jobs = {
        "live": {"pid": 111},
        "dead": {"pid": 222},
        "recover": {"pid": 333, "recover": True},
    }
    assert central_daemon._active_exec_session_count(jobs) == 1, jobs
    print("selftest ok: 只有 PID 真活着的 worker 占并发槽；僵尸和待落盘槽位不占用。")


def test_dead_pid_never_fabricates_worker_success():
    """PID 已消失但 Popen 尚未返回状态时，不能把失败伪造成 exit 0。"""
    import importlib
    import subprocess
    import sys as _sys
    from unittest import mock

    ops = Path(__file__).resolve().parent
    if str(ops) not in _sys.path:
        _sys.path.insert(0, str(ops))
    import central_daemon
    importlib.reload(central_daemon)

    class StillPending:
        returncode = None

        def poll(self):
            return None

        def wait(self, timeout=None):
            raise subprocess.TimeoutExpired("codex", timeout)

    class ExitedWithFailure:
        returncode = None

        def poll(self):
            return None

        def wait(self, timeout=None):
            self.returncode = 7
            return 7

    pending = StillPending()
    with mock.patch("central_daemon._worker_alive", return_value=False), \
         mock.patch("central_daemon._reap_exec") as reap:
        job = {"id": "L-0001", "pid": 424242, "proc": pending}
        results = central_daemon._collect_exec({"exec_jobs": {"L-0001": job}}, {})
    assert results == [], results
    assert job["proc"] is pending, job
    reap.assert_not_called()

    failed = ExitedWithFailure()
    with mock.patch("central_daemon._worker_alive", return_value=False), \
         mock.patch("central_daemon._reap_exec",
                    return_value={"id": "L-0001", "outcome": "codex_fail_preserved"}) as reap:
        job = {"id": "L-0001", "pid": 424242, "proc": failed}
        central_daemon._collect_exec({"exec_jobs": {"L-0001": job}}, {})
    assert job["proc"].poll() == 7, job
    assert job["proc"].wait() == 7, job
    reap.assert_called_once()
    print("selftest ok: PID 消失时先取真实退出码，取不到就等待，绝不伪造成成功。")


def test_hydrate_drops_unverifiable_exec_slots():
    """Restart must not resurrect jobs that no live worktree can finish."""
    import importlib
    import json as _json
    with tempfile.TemporaryDirectory(prefix="codex-autopilot-hydrate-") as tmp:
        base = Path(tmp)
        repo, trunk, home = base / "state", base / "state-trunk", base / "home"
        repo.mkdir(); home.mkdir(); (repo / "ops" / "truth").mkdir(parents=True)
        ledger = [{"id": "L-0001", "type": "ledger", "kind": "bug",
                   "title": "open but no worktree", "status": "open",
                   "ts": "2026-01-01T00:00:00+08:00"}]
        (repo / "ops" / "truth" / "ledger.jsonl").write_text(
            "".join(_json.dumps(x, ensure_ascii=False) + "\n" for x in ledger),
            encoding="utf-8")
        os.environ.update(KG_REPO=str(repo), KG_TRUNK=str(trunk),
                          KG_DAEMON_HOME=str(home))
        import control_state, central_config, central_daemon
        importlib.reload(control_state); importlib.reload(central_config)
        importlib.reload(central_daemon)
        workers = {"exec_jobs": {"L-0001": {
            "id": "L-0001", "outcome": "ready", "worktree": ""}}}
        hydrated = central_daemon._hydrate_exec_jobs(workers)
        assert hydrated["exec_jobs"] == {}, hydrated
    print("selftest ok: 无 worktree 的旧 worker 槽在重启时不会复活。")


def test_resolve_exec_parallel():
    """Resolve tasks are filled into the same parallel codex worker slots.

    kgctl resolve creates an isolated resolve worktree with markers. The daemon
    must reuse that worktree for a real paid worker, then commit and hand the
    branch back to kgctl resolve --finish instead of creating a second
    codex/exec-* worktree and losing the registered resolve task.
    """
    import importlib
    import json as _json
    import time as _time
    with tempfile.TemporaryDirectory(prefix="codex-autopilot-resolve-exec-") as tmp:
        root = Path(tmp)
        repo = root / "state"
        trunk = root / "state-trunk"
        home = root / "home"
        repo.mkdir(); home.mkdir()
        (repo / "ops" / "tasks").mkdir(parents=True)
        (repo / "ops" / "truth").mkdir(parents=True)
        (repo / "ops" / "tasks" / "inbox.jsonl").write_text("", encoding="utf-8")
        for f in ("ledger", "progress", "decisions", "acceptance"):
            (repo / "ops" / "truth" / f"{f}.jsonl").write_text("", encoding="utf-8")
        (repo / "ops" / "truth" / "mainline.json").write_text("{}\n", encoding="utf-8")
        (repo / "ops" / "central.config.json").write_text(_json.dumps({
            "build": {"cmd": "", "cwd": "."}, "verify": [],
            "auto_exec": {"enabled": True, "max_workers": 2,
                          "fast_model": "provider-a@deepseek-v4.1-flash",
                          "slow_model": "provider-b@deepseek-v4.1-flash"}}), encoding="utf-8")
        (home / "control.json").write_text(_json.dumps({
            "auto_exec": True, "paused": False}), encoding="utf-8")
        run(["git", "init", "-q", "-b", "main", str(repo)])
        git(repo, "config", "user.email", "selftest@example.invalid")
        git(repo, "config", "user.name", "Autopilot Selftest")
        (repo / "doc.txt").write_text("base\n", encoding="utf-8")
        git(repo, "add", "doc.txt", "ops/central.config.json", "ops/truth/mainline.json",
            "ops/truth/ledger.jsonl", "ops/truth/progress.jsonl",
            "ops/truth/decisions.jsonl", "ops/truth/acceptance.jsonl",
            "ops/tasks/inbox.jsonl")
        git(repo, "commit", "-q", "-m", "init")
        origin = root / "origin.git"
        run(["git", "init", "-q", "--bare", str(origin)])
        git(repo, "remote", "add", "origin", str(origin))
        git(repo, "push", "-q", "origin", "main")
        base = git(repo, "rev-parse", "HEAD").stdout.strip()

        git(repo, "checkout", "-q", "-b", "codex/light", base)
        (repo / "doc.txt").write_text("light\n", encoding="utf-8")
        git(repo, "commit", "-qam", "codex/light")
        git(repo, "checkout", "-q", "main")
        (repo / "doc.txt").write_text("mainline\n", encoding="utf-8")
        git(repo, "commit", "-qam", "main advances")
        git(repo, "push", "-q", "origin", "main")

        go = kgctl(repo, trunk, "resolve", "--auto", "--go")
        if "outcome=needs_agent" not in (go.stdout + go.stderr):
            raise AssertionError(f"resolve 没建出待解任务:\n{go.stdout}\n{go.stderr}")
        wt = root / "state-resolve-light"
        if not wt.is_dir():
            raise AssertionError(f"resolve 没建出 worktree {wt}")

        fake = root / "fake-resolve.sh"
        fake.write_text(
            "#!/bin/sh\n"
            "wt=\"\"\n"
            "while [ \"$#\" -gt 0 ]; do\n"
            "  if [ \"$1\" = \"-C\" ]; then wt=\"$2\"; shift 2; else shift; fi\n"
            "done\n"
            "sed -i '' '/^<<<<<<< /d;/^=======$/d;/^>>>>>>> /d' \"$wt/doc.txt\"\n"
            "printf 'light\\nmainline\\n' > \"$wt/doc.txt\"\n"
            "exit 0\n", encoding="utf-8")
        fake.chmod(0o755)

        os.environ.update(KG_REPO=str(repo), KG_TRUNK=str(trunk),
                          KG_DAEMON_HOME=str(home), KG_EXEC_CMD=str(fake))
        import control_state, central_config, central_daemon
        importlib.reload(control_state); importlib.reload(central_config)
        importlib.reload(central_daemon)

        # 本用例只验证 resolve 派发，不验证磁盘闸；宿主真实低盘会让它假失败。
        central_daemon._disk_free_gb = (
            lambda: central_daemon.EXEC_DISK_RESUME_FREE_GB + 1.0)
        # 当前门禁沙箱禁止读取宿主的全部进程表，_resolve_worktree_owned 会
        # fail-closed 成 True；本用例要验证的是「无 worker 时重新入队」，
        # 占用探测由 _resolve_open_items 的独立行为和真实 daemon 负责。
        central_daemon._resolve_worktree_owned = lambda _wt: False
        # 模型路由由独立用例覆盖；这里固定探活为可用，避免宿主的真实模型
        # 目录与通道健康度改变“fast 通道”断言。
        central_daemon._probe_model = lambda _model: None
        original = (wt / "doc.txt").read_text(encoding="utf-8")
        (wt / "doc.txt").write_text("manual external edit\n", encoding="utf-8")
        if central_daemon._resolve_open_items():
            raise AssertionError("worktree 已有无冲突标记的外部改动时仍被当作可派任务")
        (wt / "doc.txt").write_text(original, encoding="utf-8")
        open_ids = [i["id"] for i in central_daemon._resolve_open_items()]
        if open_ids != ["resolve:light"]:
            raise AssertionError(f"仍有冲突标记且无 worker 时没有重新进入可派队列: {open_ids!r}")

        stale_workers = {"exec_jobs": {"resolve:light": {
            "id": "resolve:light",
            "item": central_daemon._resolve_task_item("light"),
            "cfg": central_daemon.auto_exec_config(),
            "repo": str(repo), "branch": "codex/resolve-light",
            "worktree": str(wt), "codex": ["codex"],
            "log": str(home / "exec" / "stale-resolve.log"),
            "pid": 999999, "detached": True, "proc": None,
            "result": {"id": "resolve:light"}}}}
        stale_results = central_daemon._collect_exec(stale_workers, {})
        if not stale_results or stale_workers["exec_jobs"]:
            raise AssertionError(
                f"重启后已死 resolve worker 仍占槽: {stale_results!r} {stale_workers!r}")

        blocked, workers = {}, {}
        # dispatch_exec 返回 (results, workers)：results 是本轮「已收口结果」，
        # 首次派发时还没有任何 worker 完成，所以必须为空；新起的 worker 在
        # workers["exec_jobs"] 里，由下面几行断言。断言意图没变，只是跟上签名。
        started, workers = central_daemon.dispatch_exec(False, blocked, workers)
        assert started == [], started
        jobs = workers["exec_jobs"]
        assert list(jobs) == ["resolve:light"], jobs
        job = jobs["resolve:light"]
        assert job["branch"] == "codex/resolve-light", job
        assert Path(job["worktree"]).resolve() == wt.resolve(), job
        assert job["model"] == "provider-a@deepseek-v4.1-flash", job
        assert job["proc"].poll() is None, job

        deadline = _time.time() + 15
        landed = []
        while _time.time() < deadline and not landed:
            results, workers = central_daemon.dispatch_exec(False, blocked, workers)
            landed.extend(r for r in results if r.get("outcome") == "landed")
            _time.sleep(0.1)
        assert landed, (results, blocked, workers)
        assert not workers["exec_jobs"], workers
        merged = git(repo, "show", "main:doc.txt").stdout
        if "light" not in merged or "mainline" not in merged:
            raise AssertionError(f"resolve-exec 落盘内容不对: {merged!r}")
    print("selftest ok: resolve 冲突任务进入同一并行 codex worker，复用 resolve worktree 并由 kgctl finish 串行落盘。")


def test_collect_exec_keeps_reaping_after_nonlanding_failure():
    """A failed resolve must not hide other completed workers in the same cycle."""
    import central_daemon

    class _DoneProc:
        def poll(self):
            return 0

    real_reap = central_daemon._reap_exec
    try:
        def fake_reap(job, blocked):
            return {"id": job["id"], "outcome": job["test_outcome"]}

        central_daemon._reap_exec = fake_reap
        workers = {"exec_jobs": {
            "r1": {"id": "r1", "test_outcome": "resolve_gate_fail", "proc": _DoneProc()},
            "r2": {"id": "r2", "test_outcome": "no_changes", "proc": _DoneProc()},
            "r3": {"id": "r3", "test_outcome": "landed", "proc": _DoneProc()},
        }}
        results = central_daemon._collect_exec(workers, {})
        assert [r["id"] for r in results] == ["r1", "r2", "r3"], results

        workers = {"exec_jobs": {
            "r1": {"id": "r1", "test_outcome": "resolve_gate_fail", "proc": _DoneProc()},
            "r2": {"id": "r2", "test_outcome": "land_conflict", "proc": _DoneProc()},
            "r3": {"id": "r3", "test_outcome": "landed", "proc": _DoneProc()},
        }}
        results = central_daemon._collect_exec(workers, {})
        assert [r["id"] for r in results] == ["r1", "r2"], results
    finally:
        central_daemon._reap_exec = real_reap
    print("selftest ok: resolve gate_fail 不阻塞同轮其他已完成 worker；真正 land/冲突仍保持串行边界。")


def test_resolve_gate_fail_auto_retry():
    """A resolve gate_fail must retry finish on the next cycle, not start codex again.

    A committed clean resolve worktree can hit gate_fail once because the remote
    moved between validation and push. The daemon previously wrote it into
    exec_blocked and never retried it, so an already-solved conflict stayed
    stuck forever. This locks the retry path: the next dispatch calls
    resolve --finish directly and removes the block on success.
    """
    import importlib
    import json as _json
    with tempfile.TemporaryDirectory(prefix="codex-autopilot-resolve-retry-") as tmp:
        root = Path(tmp)
        repo = root / "state"
        trunk = root / "state-trunk"
        home = root / "home"
        repo.mkdir(); home.mkdir()
        (repo / "ops" / "tasks").mkdir(parents=True)
        (repo / "ops" / "truth").mkdir(parents=True)
        (repo / "ops" / "tasks" / "inbox.jsonl").write_text("", encoding="utf-8")
        for f in ("ledger", "progress", "decisions", "acceptance"):
            (repo / "ops" / "truth" / f"{f}.jsonl").write_text("", encoding="utf-8")
        (repo / "ops" / "truth" / "mainline.json").write_text("{}\n", encoding="utf-8")
        (repo / "ops" / "central.config.json").write_text(_json.dumps({
            "build": {"cmd": "", "cwd": "."}, "verify": [],
            "auto_exec": {"enabled": True, "max_workers": 2,
                          "fast_model": "provider-a@deepseek-v4.1-flash",
                          "slow_model": "provider-b@deepseek-v4.1-flash"}}), encoding="utf-8")
        (home / "control.json").write_text(_json.dumps({
            "auto_exec": True, "paused": False}), encoding="utf-8")
        run(["git", "init", "-q", "-b", "main", str(repo)])
        git(repo, "config", "user.email", "selftest@example.invalid")
        git(repo, "config", "user.name", "Autopilot Selftest")
        (repo / "doc.txt").write_text("base\n", encoding="utf-8")
        git(repo, "add", "doc.txt", "ops/central.config.json", "ops/truth/mainline.json",
            "ops/truth/ledger.jsonl", "ops/truth/progress.jsonl",
            "ops/truth/decisions.jsonl", "ops/truth/acceptance.jsonl",
            "ops/tasks/inbox.jsonl")
        git(repo, "commit", "-q", "-m", "init")
        origin = root / "origin.git"
        run(["git", "init", "-q", "--bare", str(origin)])
        git(repo, "remote", "add", "origin", str(origin))
        git(repo, "push", "-q", "origin", "main")
        base = git(repo, "rev-parse", "HEAD").stdout.strip()

        git(repo, "checkout", "-q", "-b", "codex/light", base)
        (repo / "doc.txt").write_text("light\n", encoding="utf-8")
        git(repo, "commit", "-qam", "codex/light")
        git(repo, "checkout", "-q", "main")
        (repo / "doc.txt").write_text("mainline\n", encoding="utf-8")
        git(repo, "commit", "-qam", "main advances")
        git(repo, "push", "-q", "origin", "main")

        go = kgctl(repo, trunk, "resolve", "--auto", "--go")
        if "outcome=needs_agent" not in (go.stdout + go.stderr):
            raise AssertionError(f"resolve 没建出待解任务:\n{go.stdout}\n{go.stderr}")
        wt = root / "state-resolve-light"
        if not wt.is_dir():
            raise AssertionError(f"resolve 没建出 worktree {wt}")

        (wt / "doc.txt").write_text("light\nmainline\n", encoding="utf-8")
        git(wt, "add", "doc.txt")
        git(wt, "commit", "-q", "-m", "resolve: keep both intents")
        commit = git(wt, "rev-parse", "HEAD").stdout.strip()

        rp = repo / "ops" / "tasks" / "resolve.json"
        data = _json.loads(rp.read_text(encoding="utf-8"))
        for rec in data.get("tasks") or []:
            if rec.get("slug") == "light":
                rec["status"] = "gate_fail"
                rec["updated"] = "2026-10-20T00:00:00+08:00"
        rp.write_text(_json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")

        os.environ.update(KG_REPO=str(repo), KG_TRUNK=str(trunk),
                          KG_DAEMON_HOME=str(home), KG_EXEC_CMD="/bin/true")
        import control_state, central_config, central_daemon
        importlib.reload(control_state); importlib.reload(central_config)
        importlib.reload(central_daemon)
        # 当前门禁沙箱不能读全进程表，占用探测会 fail-closed；本用例验证的是
        # 已提交的 resolve 现场直接重试 finish，而不是重新启动 worker。
        central_daemon._resolve_worktree_owned = lambda _wt: False

        blocked = {"resolve:light": {
            "reason": "resolve_gate_fail", "_id": "resolve:light",
            "branch": "codex/resolve-light", "worktree": str(wt),
            "commit": commit, "ts": "2026-10-20T00:00:00+08:00"}}
        workers = {}
        # dispatch_exec 会启动真实 kgctl/truthctl 子进程；编号高水位也必须留在
        # 本次临时根，不能继承宿主目录或上一组已删除的临时目录。
        previous_id_root = os.environ.get("KG_TRUTH_ID_STATE_ROOT")
        os.environ["KG_TRUTH_ID_STATE_ROOT"] = str(root / "truth-ids")
        try:
            results, workers = central_daemon.dispatch_exec(False, blocked, workers)
        finally:
            if previous_id_root is None:
                os.environ.pop("KG_TRUTH_ID_STATE_ROOT", None)
            else:
                os.environ["KG_TRUTH_ID_STATE_ROOT"] = previous_id_root
        landed = [r for r in results if r.get("outcome") == "landed"]
        if not landed:
            raise AssertionError(f"gate_fail 没有下轮直接收口: {results} {blocked} {workers}")
        if "resolve:light" in blocked:
            raise AssertionError(f"落盘成功后仍保留 exec_blocked: {blocked}")
        if workers.get("exec_jobs"):
            raise AssertionError(f"重试 finish 不应新派 codex worker: {workers}")
        merged = git(repo, "show", "main:doc.txt").stdout
        if "light" not in merged or "mainline" not in merged:
            raise AssertionError(f"resolve 重试落盘内容不对: {merged!r}")
    print("selftest ok: resolve gate_fail 下一轮直接重试 finish 并落地，不重新派 codex。")


def test_resolve_gate_fail_not_retried_same_cycle():
    """A gate_fail written by _collect_exec must wait for the next cycle.

    Retrying resolve --finish in the same cycle can race a second resolve
    worker that was already dispatched for the same slug. The dispatcher
    should recognize a failure produced in this exact call and leave the task
    for the next cycle.
    """
    import importlib
    import json as _json
    with tempfile.TemporaryDirectory(prefix="codex-autopilot-resolve-no-same-cycle-") as tmp:
        root = Path(tmp)
        repo = root / "state"
        trunk = root / "state-trunk"
        home = root / "home"
        repo.mkdir(); home.mkdir()
        (repo / "ops" / "tasks").mkdir(parents=True)
        (repo / "ops" / "truth").mkdir(parents=True)
        (repo / "ops" / "tasks" / "inbox.jsonl").write_text("", encoding="utf-8")
        for f in ("ledger", "progress", "decisions", "acceptance"):
            (repo / "ops" / "truth" / f"{f}.jsonl").write_text("", encoding="utf-8")
        (repo / "ops" / "truth" / "mainline.json").write_text("{}\n", encoding="utf-8")
        (repo / "ops" / "central.config.json").write_text(_json.dumps({
            "build": {"cmd": "", "cwd": "."}, "verify": [],
            "auto_exec": {"enabled": True, "max_workers": 2,
                          "fast_model": "provider-a@deepseek-v4.1-flash",
                          "slow_model": "provider-b@deepseek-v4.1-flash"}}), encoding="utf-8")
        (home / "control.json").write_text(_json.dumps({
            "auto_exec": True, "paused": False}), encoding="utf-8")
        run(["git", "init", "-q", "-b", "main", str(repo)])
        git(repo, "config", "user.email", "selftest@example.invalid")
        git(repo, "config", "user.name", "Autopilot Selftest")
        (repo / "doc.txt").write_text("base\n", encoding="utf-8")
        git(repo, "add", "doc.txt", "ops/central.config.json", "ops/truth/mainline.json",
            "ops/truth/ledger.jsonl", "ops/truth/progress.jsonl",
            "ops/truth/decisions.jsonl", "ops/truth/acceptance.jsonl",
            "ops/tasks/inbox.jsonl")
        git(repo, "commit", "-q", "-m", "init")
        origin = root / "origin.git"
        run(["git", "init", "-q", "--bare", str(origin)])
        git(repo, "remote", "add", "origin", str(origin))
        git(repo, "push", "-q", "origin", "main")
        base = git(repo, "rev-parse", "HEAD").stdout.strip()

        git(repo, "checkout", "-q", "-b", "codex/light", base)
        (repo / "doc.txt").write_text("light\n", encoding="utf-8")
        git(repo, "commit", "-qam", "codex/light")
        git(repo, "checkout", "-q", "main")
        (repo / "doc.txt").write_text("mainline\n", encoding="utf-8")
        git(repo, "commit", "-qam", "main advances")
        git(repo, "push", "-q", "origin", "main")

        go = kgctl(repo, trunk, "resolve", "--auto", "--go")
        if "outcome=needs_agent" not in (go.stdout + go.stderr):
            raise AssertionError(f"resolve 没建出待解任务:\n{go.stdout}\n{go.stderr}")
        wt = root / "state-resolve-light"
        if not wt.is_dir():
            raise AssertionError(f"resolve 没建出 worktree {wt}")
        (wt / "doc.txt").write_text("light\nmainline\n", encoding="utf-8")
        git(wt, "add", "doc.txt")
        git(wt, "commit", "-q", "-m", "resolve: keep both intents")
        commit = git(wt, "rev-parse", "HEAD").stdout.strip()

        rp = repo / "ops" / "tasks" / "resolve.json"
        data = _json.loads(rp.read_text(encoding="utf-8"))
        for rec in data.get("tasks") or []:
            if rec.get("slug") == "light":
                rec["status"] = "gate_fail"
                rec["updated"] = "2026-10-20T00:00:00+08:00"
        rp.write_text(_json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")

        os.environ.update(KG_REPO=str(repo), KG_TRUNK=str(trunk),
                          KG_DAEMON_HOME=str(home), KG_EXEC_CMD="/bin/true")
        import control_state, central_config, central_daemon
        importlib.reload(control_state); importlib.reload(central_config)
        importlib.reload(central_daemon)

        blocked = {"resolve:light": {
            "reason": "resolve_gate_fail", "_id": "resolve:light",
            "branch": "codex/resolve-light", "worktree": str(wt),
            "commit": commit, "ts": "2026-10-20T00:00:00+08:00"}}
        workers = {}
        # Simulate _collect_exec having just produced this cycle's failure.
        # dispatch must see it in results and not immediately run finish again.
        original_collect = central_daemon._collect_exec
        central_daemon._collect_exec = lambda workers, blocked: [{
            "id": "resolve:light", "outcome": "resolve_gate_fail",
            "branch": "codex/resolve-light", "worktree": str(wt),
            "commit": commit}]
        try:
            results, workers = central_daemon.dispatch_exec(False, blocked, workers)
        finally:
            central_daemon._collect_exec = original_collect
        retried = [r for r in results if r.get("outcome") == "landed"]
        if retried:
            raise AssertionError(f"同一轮不应立即重试 finish: {results}")
        if workers.get("exec_jobs"):
            raise AssertionError(f"同一轮失败后不应再派 worker: {workers}")
    print("selftest ok: resolve gate_fail 当轮不立即重试，留到下一轮再 finish。")


def test_conflict_decision_hold_survives_existing_markers():
    """A human-decision hold must not be cleared by the same conflict markers."""
    import importlib
    from unittest import mock
    import sys
    from pathlib import Path

    ops = Path(__file__).resolve().parent
    if str(ops) not in sys.path:
        sys.path.insert(0, str(ops))
    import central_daemon
    importlib.reload(central_daemon)

    rid = "resolve:stuck"
    item = {
        "id": rid, "kind": "resolve", "slug": "stuck", "title": "stuck",
        "repo": "/tmp", "worktree": "/tmp/stuck", "branch": "codex/stuck",
    }
    blocked = {rid: {"reason": "resolve_conflict_needs_decision",
                     "ts": "2099-01-01 00:00:00"}}
    cfg = {"enabled": True, "max_workers": 3, "max_per_cycle": 3}
    with mock.patch.object(central_daemon, "auto_exec_config", return_value=cfg), \
         mock.patch.object(central_daemon, "_codex_bin", return_value=["fake"]), \
         mock.patch.object(central_daemon, "_hydrate_exec_jobs", side_effect=lambda w: w), \
         mock.patch.object(central_daemon, "_collect_exec", return_value=[]), \
         mock.patch.object(central_daemon, "_exec_open_items", return_value=[item]), \
         mock.patch.object(central_daemon, "_live_exec_slugs", return_value=frozenset()), \
         mock.patch.object(central_daemon, "_resolve_auto_allowed", return_value=True), \
         mock.patch.object(central_daemon, "_resolve_task", return_value={"worktree": "/tmp/stuck"}), \
         mock.patch.object(central_daemon, "_resolve_worktree_has_markers", return_value=True), \
         mock.patch.object(central_daemon, "_retry_resolve_finish",
                           side_effect=AssertionError("人工停手期间不应重试 finish")):
        results, workers = central_daemon.dispatch_exec(False, blocked, {})

    assert results == [], results
    assert blocked[rid]["reason"] == "resolve_conflict_needs_decision", blocked
    assert workers.get("exec_jobs") == {}, workers
    print("selftest ok: 同一冲突标记不会绕过人工裁决停手，6h 内不再空转重试。")


def test_resolve_waiting_human_hold_survives_dispatch():
    """人工验收未签的 resolve 必须停手，不能被下一拍当成普通 gate_fail 重试。"""
    import importlib
    from unittest import mock
    import sys
    from pathlib import Path

    ops = Path(__file__).resolve().parent
    if str(ops) not in sys.path:
        sys.path.insert(0, str(ops))
    import central_daemon
    importlib.reload(central_daemon)

    rid = "resolve:human-held"
    item = {
        "id": rid, "kind": "resolve", "slug": "human-held", "title": "human-held",
        "repo": "/tmp", "worktree": "/tmp/human-held", "branch": "codex/human-held",
    }
    blocked = {rid: {"reason": "resolve_waiting_human", "ts": "2099-01-01 00:00:00"}}
    cfg = {"enabled": True, "max_workers": 3, "max_per_cycle": 3}
    with mock.patch.object(central_daemon, "auto_exec_config", return_value=cfg), \
         mock.patch.object(central_daemon, "_codex_bin", return_value=["fake"]), \
         mock.patch.object(central_daemon, "_hydrate_exec_jobs", side_effect=lambda w: w), \
         mock.patch.object(central_daemon, "_collect_exec", return_value=[]), \
         mock.patch.object(central_daemon, "_exec_open_items", return_value=[item]), \
         mock.patch.object(central_daemon, "_live_exec_slugs", return_value=frozenset()), \
         mock.patch.object(central_daemon, "_resolve_auto_allowed", return_value=True), \
         mock.patch.object(central_daemon, "_resolve_task",
                           return_value={"worktree": "/tmp/human-held"}), \
         mock.patch.object(central_daemon, "_resolve_worktree_has_markers", return_value=True), \
         mock.patch.object(central_daemon, "_retry_resolve_finish",
                           side_effect=AssertionError("人工验收未签时不应重试 finish")):
        results, workers = central_daemon.dispatch_exec(False, blocked, {})

    assert results == [], results
    assert blocked[rid]["reason"] == "resolve_waiting_human", blocked
    assert workers.get("exec_jobs") == {}, workers
    print("selftest ok: 人工验收未签的 resolve 停在 waiting_human，不再空转重试。")


def test_resolve_waiting_human_is_never_auto_dispatched():
    """waiting_human 是人工闸口，不是「派给另一个 worker 再试一次」。"""
    import importlib
    import sys
    from pathlib import Path
    from unittest import mock

    ops = Path(__file__).resolve().parent
    if str(ops) not in sys.path:
        sys.path.insert(0, str(ops))
    import central_daemon
    importlib.reload(central_daemon)

    item = {"id": "resolve:human-held", "slug": "human-held", "kind": "resolve"}
    with mock.patch.object(central_daemon, "_resolve_task",
                           return_value={"status": "waiting_human"}):
        assert central_daemon._resolve_auto_allowed(item) is False

    # blocked_reason 是兼容旧台账的第二道闸；只靠它会在状态遗漏时失效。
    with mock.patch.object(central_daemon, "_resolve_task",
                           return_value={"status": "needs_agent",
                                         "blocked_reason": "do NOT auto-resolve"}):
        assert central_daemon._resolve_auto_allowed(item) is False

    with mock.patch.object(central_daemon, "_resolve_task",
                           return_value={"status": "needs_agent"}):
        assert central_daemon._resolve_auto_allowed(item) is True
    print("selftest ok: waiting_human 状态直接禁止自动派活，不再把人工闸口当可重试任务。")


def test_resolve_candidate_scan_skips_marker_grep():
    """Finding conflict candidates must not run marker greps on unrelated CLEAN branches."""
    import importlib
    from pathlib import Path
    from unittest import mock

    ops = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory(prefix="kgctl-marker-scan-") as tmp:
        root = Path(tmp)
        repo = root / "state"
        trunk = root / "state-trunk"
        (repo / "ops" / "tasks").mkdir(parents=True)
        (repo / "ops" / "truth").mkdir(parents=True)
        with mock.patch.dict(os.environ, {
            "KG_REPO": str(repo),
            "KG_TRUNK": str(trunk),
        }):
            spec = importlib.util.spec_from_file_location(
                "kgctl_marker_scan_selftest", ops / "kgctl.py")
            kgctl = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(kgctl)

            with mock.patch.object(kgctl, "codex_branches",
                                   return_value=["codex/exec-busy"]), \
                 mock.patch.object(kgctl, "counts", return_value=(2, 1)), \
                 mock.patch.object(kgctl, "git", return_value="1790000000"), \
                 mock.patch.object(kgctl, "changed_files", return_value=["backend/a.ts"]), \
                 mock.patch.object(kgctl, "conflict_files", return_value=["backend/a.ts"]), \
                 mock.patch.object(kgctl, "unresolved_marker_files",
                                   side_effect=AssertionError(
                                       "resolve 候选扫描不应做全树 marker grep")):
                rows = kgctl.scan(light=True, check_markers=False)

    assert len(rows) == 1 and rows[0]["kind"] == "CONFLICT", rows
    assert rows[0]["markers"] == [], rows
    print("selftest ok: resolve 候选扫描跳过无关的全树 marker grep，真落盘仍保留 marker 门禁。")


def test_scan_batches_branch_metadata():
    """The long-lived 461-branch checkout must not spawn per-branch count/log calls."""
    import importlib
    from pathlib import Path
    from unittest import mock

    ops = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory(prefix="kgctl-batch-scan-") as tmp:
        root = Path(tmp)
        repo = root / "state"
        trunk = root / "state-trunk"
        (repo / "ops" / "tasks").mkdir(parents=True)
        (repo / "ops" / "truth").mkdir(parents=True)
        with mock.patch.dict(os.environ, {
            "KG_REPO": str(repo),
            "KG_TRUNK": str(trunk),
        }):
            spec = importlib.util.spec_from_file_location(
                "kgctl_batch_scan_selftest", ops / "kgctl.py")
            kgctl = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(kgctl)

            index = {
                "codex/merged": {
                    "ahead": 0, "behind": 12, "ts": 1790000000,
                    "subject": "already landed",
                },
                "codex/pending": {
                    "ahead": 2, "behind": 3, "ts": 1790000100,
                    "subject": "pending work",
                },
            }
            with mock.patch.object(kgctl, "branch_index", return_value=index), \
                 mock.patch.object(
                     kgctl, "counts",
                     side_effect=AssertionError("batched metadata must not call counts")), \
                 mock.patch.object(
                     kgctl, "git",
                     side_effect=AssertionError("batched metadata must not call git log")), \
                 mock.patch.object(kgctl, "changed_files", return_value=["backend/a.ts"]), \
                 mock.patch.object(kgctl, "conflict_files", return_value=[]), \
                 mock.patch.object(kgctl, "unresolved_marker_files", return_value=[]):
                rows = kgctl.scan(check_markers=False)

    by_branch = {row["branch"]: row for row in rows}
    assert by_branch["codex/merged"]["kind"] == "MERGED", rows
    assert by_branch["codex/merged"]["files"] == [], rows
    assert by_branch["codex/pending"]["kind"] == "CLEAN", rows
    assert by_branch["codex/pending"]["files"] == ["backend/a.ts"], rows
    print("selftest ok: 大批量分支快照一次读取 ahead/behind，已合并分支不再白跑 diff。")


def test_resolve_orphan_container_is_adopted_not_blocked_forever():
    """resolve 容器分支的遗留态必须能自愈，不能永远报同一个 blocked。

    真实故障（2026-10-27 07:24 与 07:38 连续两拍）：`resolve --auto --go` 挑中一条
    冲突分支后打印「codex/resolve-<slug> 已存在（可能上次留下的任务）」并 blocked。
    可这条路的两个出口（--finish / --abandon）都只认 needs_agent 记录；worktree 被回收
    或登记丢失之后，两条路都进不去，于是每拍都挑同一条、报同一个 blocked——冲突队列
    的数字永远不减，守护看着在跑、实际原地踏步。

    这条门禁钉住三条：
      1) worktree 还在 -> 接管成 needs_agent，不再 blocked；
      2) worktree 不在、树里还是原始 marker -> 撤掉容器分支重拆；
      3) worktree 不在、但树里已经没有 marker（有人真解过）-> 绝不自动删，交给 land。
    """
    import importlib.util
    from pathlib import Path
    from unittest import mock

    ops = Path(__file__).resolve().parent

    def _load(tmp):
        root = Path(tmp)
        repo = root / "state"
        (repo / "ops" / "tasks").mkdir(parents=True, exist_ok=True)
        (repo / "ops" / "truth").mkdir(parents=True, exist_ok=True)
        with mock.patch.dict(os.environ, {"KG_REPO": str(repo),
                                          "KG_TRUNK": str(root / "trunk")}):
            spec = importlib.util.spec_from_file_location(
                "kgctl_resolve_orphan_selftest", ops / "kgctl.py")
            kgctl = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(kgctl)
        return root, repo, kgctl

    printed = []

    def run_case(*, worktree_exists, markers, existing_record, container_ahead=1,
                 committed_tasks=()):
        with tempfile.TemporaryDirectory(prefix="kgctl-resolve-orphan-") as tmp:
            root, repo, kgctl = _load(tmp)
            kgctl.RESOLVE = repo / "ops" / "tasks" / "resolve.json"
            kgctl.RESOLVE_DIR = repo / "ops" / "tasks" / "resolve"
            wt = root / "state-resolve-hover-power-remove-feedback"
            if worktree_exists:
                wt.mkdir()
            written, deleted = [], []
            committed_json = json.dumps({"tasks": list(committed_tasks)})

            def fake_write(rec):
                written.append(rec)

            def fake_proc(cmd, **kw):
                class R:
                    returncode = 0
                    stdout = ""
                    stderr = ""
                if cmd[:2] == ["git", "-C"] and "branch" in cmd and "-D" in cmd:
                    deleted.append(cmd[-1])
                if cmd[:2] == ["git", "-C"] and "diff" in cmd and "--diff-filter=U" in cmd:
                    R.stdout = "frontend/src/components/NodeActionTray.tsx\n"
                if cmd[0] == "git" and "rev-parse" in cmd and "--verify" in cmd:
                    R.returncode = 0
                    R.stdout = "b75c7dd3dc\n"
                return R()

            printed.clear()
            with mock.patch.object(kgctl, "PROC_PRINT", lambda *a, **k: printed.append(" ".join(map(str, a))), create=True), \
                 mock.patch.object(kgctl, "_write_resolve_record", fake_write), \
                 mock.patch.object(kgctl, "_write_resolve_task_md", lambda rec: written.append(rec)), \
                 mock.patch.object(kgctl, "_find_resolve_task", side_effect=lambda t: existing_record), \
                 mock.patch.object(kgctl, "_lock_blocked", return_value=False), \
                 mock.patch.object(kgctl, "_align_main", lambda: None), \
                mock.patch.object(kgctl, "git", side_effect=lambda *a, **k: (
                    committed_json if "show" in a else
                    "b75c7dd3dc" if "rev-parse" in a else "")), \
                 mock.patch.object(kgctl, "counts", return_value=(container_ahead, 0)), \
                 mock.patch.object(kgctl, "conflict_files", return_value=["a.ts"]), \
                 mock.patch.object(kgctl, "conflict_burden", return_value=1), \
                 mock.patch.object(kgctl, "unlanded_diff_size", return_value=(1, 10)), \
                 mock.patch.object(kgctl, "unresolved_marker_files", return_value=markers), \
                 mock.patch.object(kgctl, "unlanded_commits", return_value=[]), \
                 mock.patch.object(kgctl, "_resolve_worktree_path", return_value=wt), \
                 mock.patch.object(kgctl, "proc_run", side_effect=fake_proc), \
                 mock.patch("builtins.print", lambda *a, **k: printed.append(" ".join(map(str, a)))):
                kgctl._resolve_prepare(["codex/hover-power-remove-feedback", "--go",
                                        "--max-files", "8", "--max-lines", "1200"])
            return written, deleted, list(printed)

    # 1) worktree 还在：接管成 needs_agent。
    written, deleted, out = run_case(worktree_exists=True, markers=["a.ts"], existing_record=None)
    assert written and written[0]["status"] == "needs_agent", written
    assert written[0].get("adopted") is True, written
    assert deleted == [], f"不该删任何分支：{deleted}"

    # 2) worktree 不在、树里还是 marker：撤掉容器分支重拆。
    written, deleted, out = run_case(worktree_exists=False, markers=["a.ts"], existing_record=None)
    assert deleted == ["codex/resolve-hover-power-remove-feedback"], deleted

    # 3) worktree 不在、但已经没有 marker：绝不自动删。
    written, deleted, out = run_case(worktree_exists=False, markers=[], existing_record=None)
    assert deleted == [], f"有人真解过的容器分支被自动删掉了：{deleted}"
    assert any("没有冲突标记" in line for line in out), out

    # 3b) 容器分支已经整条在 main 里（ahead=0）：留下只会堵住队列，撤掉重拆。
    written, deleted, out = run_case(worktree_exists=False, markers=[], existing_record=None,
                                     container_ahead=0)
    assert deleted == ["codex/resolve-hover-power-remove-feedback"], (
        f"已合入 main 的残留容器分支应当被清掉：{deleted}")

    # 4) 已有 open 记录：仍然 blocked（交给 --finish/--abandon，不抢）。
    written, deleted, out = run_case(worktree_exists=True, markers=["a.ts"],
                                     existing_record={"slug": "hover-power-remove-feedback",
                                                      "status": "needs_agent"})
    assert not written, f"已有任务时不该重复登记：{written}"
    assert any("outcome=blocked" in line for line in out), out

    # 5) 工作树台账被旧进程写回 needs_agent，committed 已是 abandoned：绝不再接管。
    settled_abandoned = {
        "slug": "hover-power-remove-feedback",
        "branch": "codex/hover-power-remove-feedback",
        "resolve_branch": "codex/resolve-hover-power-remove-feedback",
        "status": "abandoned",
        "updated": "2026-11-24 06:51:26",
    }
    written, deleted, out = run_case(
        worktree_exists=True, markers=["a.ts"],
        existing_record={"slug": "hover-power-remove-feedback", "status": "needs_agent"},
        committed_tasks=[settled_abandoned])
    assert not written, f"committed 已裁决时不该重新登记：{written}"
    assert deleted == [], f"committed 已裁决时不该删任何分支：{deleted}"
    assert any("outcome=settled" in line for line in out), out

    # 6) 同样旧台账 + 容器分支 ahead=0：committed 终态优先，不能顺手删容器分支。
    written, deleted, out = run_case(
        worktree_exists=False, markers=[], existing_record=None, container_ahead=0,
        committed_tasks=[settled_abandoned])
    assert deleted == [], f"committed 已裁决时 ahead=0 容器分支也不该删：{deleted}"
    assert any("outcome=settled" in line for line in out), out

    print("selftest ok: resolve 遗留容器分支会被接管/重拆，已解过的绝不自动删，"
          "有 open 记录不抢，committed 终态不被旧台账重开。")


def test_resolve_prepare_raises_controlled_error_not_sysexit():
    """`_resolve_prepare` 的前置错误必须抛受控异常，不能 sys.exit 截断同进程调用者。

    与 `_resolve_land` 同一个病根：resolve 家族是**库函数**，却被 selftest 以进程内
    方式直接调用（`kgctl._resolve_prepare([...])`）。只要它内部任一条前置检查走
    `sys.exit`（非法分支名、找不到分支、锁占用、建 worktree 失败），整个 selftest
    进程就被截断，门禁再次变成「静默红」。这里锁住：这些路径抛 `KgctlError`
    （带可用的退出码），且 CLI 边界能把它翻译成「stderr + 非零退出」。
    """
    import importlib.util
    from pathlib import Path
    from unittest import mock

    ops = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory(prefix="kgctl-resolve-prepare-error-") as tmp:
        root = Path(tmp)
        repo = root / "state"
        (repo / "ops" / "tasks").mkdir(parents=True)
        (repo / "ops" / "truth").mkdir(parents=True)
        with mock.patch.dict(os.environ, {"KG_REPO": str(repo),
                                          "KG_TRUNK": str(root / "trunk")}):
            spec = importlib.util.spec_from_file_location(
                "kgctl_resolve_prepare_selftest", ops / "kgctl.py")
            kgctl = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(kgctl)

        assert issubclass(kgctl.KgctlError, Exception), "必须有一个受控异常类型"

        def _expect_error(args, what):
            with mock.patch("builtins.print", lambda *a, **k: None):
                try:
                    kgctl._resolve_prepare(args)
                except SystemExit as exc:
                    raise AssertionError(
                        f"{what} 不该终止进程，却抛了 SystemExit({exc.code})") from exc
                except kgctl.KgctlError as exc:
                    assert exc.code and isinstance(exc.code, int), \
                        f"{what} 的受控异常必须带非零退出码：{exc.code!r}"
                    return
            raise AssertionError(f"{what} 竟然没报错")

        _expect_error(["not-a-codex-branch", "--go"], "非法分支名")

    print("selftest ok: resolve prepare 前置错误抛受控异常，不 sys.exit 截断调用者。")


def test_resolve_land_reports_exit_code_without_killing_caller():
    """`_resolve_land` 门禁失败必须返回非零码，绝不能 sys.exit 切断同进程调用者。

    2026-11-09 实测：`ops/selftest.py` 只打印 21 条 ok 就静默 exit 1、stderr 全空，
    整条 land 链路跟着堵死。根因是 `_resolve_land` 在 gate_fail 分支写
    `sys.exit(res.returncode or 1)` —— 它是库函数，却被设计成终止整个解释器。任何
    同进程调用者（selftest、import kgctl 的脚本、守护收尾）都会被它截断，自己的断言
    来不及跑完，门禁于是变成「静默红」。这里锁住：失败返回非零码、成功返回 0，
    两条路都不许抛 SystemExit。
    """
    import importlib.util
    from pathlib import Path
    from unittest import mock

    ops = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory(prefix="kgctl-resolve-land-returncode-") as tmp:
        root = Path(tmp)
        repo = root / "state"
        (repo / "ops" / "tasks").mkdir(parents=True)
        (repo / "ops" / "truth").mkdir(parents=True)
        with mock.patch.dict(os.environ, {"KG_REPO": str(repo),
                                          "KG_TRUNK": str(root / "trunk")}):
            spec = importlib.util.spec_from_file_location(
                "kgctl_resolve_land_selftest", ops / "kgctl.py")
            kgctl = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(kgctl)

        rec = {"slug": "probe", "branch": "codex/probe",
               "resolve_branch": "codex/resolve-probe", "worktree": str(root / "wt")}

        class _FailProc:
            returncode = 1
            stdout = "\u00d7 \u95e8\u7981\u672a\u901a\u8fc7\uff1aselftest \u7ea2\u4e86\n"
            stderr = ""

        class _OkProc:
            returncode = 0
            stdout = "  main \u63a8\u8fdb abcd1234 \u2192 efgh5678\uff08\u5df2\u843d\u76d8\u5e76\u63a8\u9001 origin\uff09\n"
            stderr = ""

        printed = []

        def _run(res):
            with mock.patch.object(kgctl, "proc_run", return_value=res), \
                 mock.patch.object(kgctl, "_write_resolve_record", lambda r: None), \
                 mock.patch.object(kgctl, "_write_resolve_task_md", lambda r: None), \
                 mock.patch("builtins.print",
                            lambda *a, **k: printed.append(" ".join(map(str, a)))):
                try:
                    return kgctl._resolve_land(dict(rec), Path(rec["worktree"]))
                except SystemExit as exc:
                    raise AssertionError(
                        f"_resolve_land 不该终止进程，却抛了 SystemExit({exc.code})") from exc

        rc = _run(_FailProc())
        assert isinstance(rc, int) and rc != 0, f"门禁失败必须返回非零退出码，实际 {rc!r}"
        assert any("outcome=gate_fail" in line for line in printed), printed

        printed.clear()
        rc = _run(_OkProc())
        assert rc == 0, f"门禁通过必须返回 0，实际 {rc!r}"
        assert any("outcome=landed" in line for line in printed), printed

    print("selftest ok: resolve 门禁失败只返回非零码，不再 sys.exit 切断同进程调用者。")


def test_resolve_candidate_caches_branch_sizes():
    """`resolve --auto` 不许对每条冲突分支都重跑 merge-base + diff。

    真实故障（2026-10-27 07:12）：守护每拍的 resolve 步骤报 rc=124 超时、整拍空转。
    根因不是死锁，是体量闸门的顺序——84 条冲突分支，每条先跑一次
    `merge-base` + `diff --numstat`（本机 0.4s/支，全量 33s），才轮到"冲突文件
    超闸门就跳过"这种几乎免费的判断。顺序颠倒后同样的候选结论，从 56s 降到 10s。
    这条门禁把两件事钉住：预算先筛后量，且 head/main 没变时不重算。
    """
    import importlib.util
    from pathlib import Path
    from unittest import mock

    ops = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory(prefix="kgctl-resolve-cache-") as tmp:
        root = Path(tmp)
        repo = root / "state"
        (repo / "ops" / "tasks").mkdir(parents=True)
        (repo / "ops" / "truth").mkdir(parents=True)
        with mock.patch.dict(os.environ, {"KG_REPO": str(repo),
                                          "KG_TRUNK": str(root / "trunk")}):
            spec = importlib.util.spec_from_file_location(
                "kgctl_resolve_cache_selftest", ops / "kgctl.py")
            kgctl = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(kgctl)

            kgctl.DIFF_CACHE = root / "diff_probe_cache.json"
            rows = [
                # 冲突文件 20 个 > 闸门 8：必须在量 diff 之前就被筛掉。
                {"branch": "codex/too-many-files", "kind": "CONFLICT", "conflicts": [f"f{i}" for i in range(20)]},
                {"branch": "codex/ok", "kind": "CONFLICT", "conflicts": ["a.ts"]},
                {"branch": "codex/clean", "kind": "CLEAN", "conflicts": []},
            ]
            calls = []

            def fake_size(branch):
                calls.append(branch)
                return (1, 40)

            with mock.patch.object(kgctl, "scan", return_value=rows),                  mock.patch.object(kgctl, "_open_resolve_sources", return_value=set()),                  mock.patch.object(kgctl, "_decided_resolve_branches", return_value=set()),                  mock.patch.object(kgctl, "_is_generated_branch", return_value=False),                  mock.patch.object(kgctl, "conflict_burden_map",
                                   return_value={"codex/too-many-files": 20, "codex/ok": 1}),                  mock.patch.object(kgctl, "git",
                                   side_effect=lambda *a, **k: "deadbeef" if a[:2] == ("rev-parse", "--verify") or a[:2] == ("rev-parse", "main") else ""),                  mock.patch.object(kgctl, "unlanded_diff_size", side_effect=fake_size):
                cands, oversize = kgctl._pick_resolve_candidate(8, 1200)
                assert calls == ["codex/ok"], (
                    f"体量闸门顺序错了：给 {calls} 都量了 diff，超闸门的分支本该先被跳过")
                assert [c[3] for c in cands] == ["codex/ok"], cands
                assert oversize == [], oversize

                # 第二次：head/main 未变，必须命中缓存、不再跑 diff。
                calls.clear()
                kgctl._pick_resolve_candidate(8, 1200)
                assert calls == [], f"缓存没生效，又量了一遍：{calls}"

            # 缓存是纯缓存，不许无限长。
            cache = {f"b{i}@h@m": {"files": 1, "lines": 1} for i in range(900)}
            kgctl._diff_cache_save(cache)
            assert len(cache) <= 600, f"diff 缓存没有剪枝，还有 {len(cache)} 条"
    print("selftest ok: resolve 候选先过体量闸门再量 diff，且分支规模走缓存不重算。")


def test_status_conflict_cache_is_read_only():
    """`kgctl status` 是只读诊断，缓存未命中也不能改写被 Git 跟踪的缓存文件。"""
    import ast
    import importlib.util
    from pathlib import Path
    from unittest import mock

    ops = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory(prefix="kgctl-status-readonly-") as tmp:
        root = Path(tmp)
        repo = root / "state"
        (repo / "ops" / "tasks").mkdir(parents=True)
        (repo / "ops" / "truth").mkdir(parents=True)
        run(["git", "init", "-q", "-b", "main", str(repo)])
        git(repo, "config", "user.email", "selftest@example.invalid")
        git(repo, "config", "user.name", "Autopilot Selftest")
        (repo / "conflict.txt").write_text("base\n", encoding="utf-8")
        git(repo, "add", "conflict.txt")
        git(repo, "commit", "-q", "-m", "init")
        git(repo, "checkout", "-q", "-b", "codex/conflict")
        (repo / "conflict.txt").write_text("branch\n", encoding="utf-8")
        git(repo, "commit", "-qam", "branch")
        git(repo, "checkout", "-q", "main")
        (repo / "conflict.txt").write_text("main\n", encoding="utf-8")
        git(repo, "commit", "-qam", "main")

        with mock.patch.dict(os.environ, {"KG_REPO": str(repo),
                                          "KG_TRUNK": str(root / "trunk")}):
            spec = importlib.util.spec_from_file_location(
                "kgctl_status_readonly_selftest", ops / "kgctl.py")
            kgctl = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(kgctl)
            cache = kgctl.OPS / "conflict_burden.json"
            cache.write_text("{}\n", encoding="utf-8")
            before = cache.read_bytes()
            rows = [{"branch": "codex/conflict", "kind": "CONFLICT"}]
            burden = kgctl.conflict_burden_map(rows, persist=False)
            assert burden == {"codex/conflict": 1}, burden
            assert cache.read_bytes() == before, "只读查询仍改写了冲突缓存"

            source = (ops / "kgctl.py").read_text(encoding="utf-8")
            status_fn = next(node for node in ast.parse(source).body
                             if isinstance(node, ast.FunctionDef)
                             and node.name == "cmd_status")
            calls = [node for node in ast.walk(status_fn)
                     if isinstance(node, ast.Call)
                     and isinstance(node.func, ast.Name)
                     and node.func.id == "conflict_burden_map"]
            assert calls and all(
                any(kw.arg == "persist" and isinstance(kw.value, ast.Constant)
                    and kw.value.value is False for kw in call.keywords)
                for call in calls
            ), "cmd_status 没有以只读模式调用冲突缓存"

    print("selftest ok: status 冲突缓存查询不再把只读诊断变成工作树改动。")


def test_zero_file_branches_do_not_occupy_land_queue():
    """0 文件空壳必须避开 land 队列，并在 supersede --fast 中直接归档。"""
    import contextlib
    import importlib
    import io
    from pathlib import Path
    from unittest import mock

    ops = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory(prefix="kgctl-zero-file-") as tmp:
        root = Path(tmp)
        repo = root / "state"
        trunk = root / "state-trunk"
        (repo / "ops" / "tasks").mkdir(parents=True)
        (repo / "ops" / "truth").mkdir(parents=True)
        (repo / "ops" / "truth" / "progress.jsonl").write_text("", encoding="utf-8")
        with mock.patch.dict(os.environ, {
            "KG_REPO": str(repo),
            "KG_TRUNK": str(trunk),
        }):
            spec = importlib.util.spec_from_file_location(
                "kgctl_zero_file_selftest", ops / "kgctl.py")
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)

            rows = [
                {"branch": "codex/empty", "ahead": 40, "behind": 500,
                 "nfiles": 0, "age": 10, "subject": "net-zero history",
                 "kind": "CLEAN", "files": [], "conflicts": [], "markers": []},
                {"branch": "codex/real", "ahead": 1, "behind": 2,
                 "nfiles": 1, "age": 1, "subject": "real change",
                 "kind": "CLEAN", "files": ["app.ts"], "conflicts": [], "markers": []},
            ]
            with mock.patch.object(module, "scan", return_value=rows):
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    module.cmd_queue([])
            queue_text = output.getvalue()
            assert "kgctl land codex/real" in queue_text, queue_text
            assert "kgctl land codex/empty" not in queue_text, queue_text
            assert "1 个 0 文件空分支" in queue_text, queue_text

            checked = []
            def cherry(branch):
                checked.append(branch)
                return ["deadbeef"]

            with mock.patch.object(module, "scan", return_value=rows), \
                 mock.patch.object(module, "already_superseded", return_value=set()), \
                 mock.patch.object(module, "unlanded_commits", side_effect=cherry):
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    module.cmd_supersede(["--fast"])
            supersede_text = output.getvalue()
            assert "codex/empty" in supersede_text, supersede_text
            assert "codex/real" not in supersede_text.split("可自动归档", 1)[1], supersede_text
            assert checked == ["codex/real"], checked

            with mock.patch.object(module, "changed_files", return_value=[]), \
                 mock.patch.object(
                     module, "unlanded_commits",
                     side_effect=AssertionError("0 文件分支不应调用 git cherry")):
                ok, notes = module.branch_content_landed("codex/empty")
            assert ok is True and notes == ["净零文件：分支相对自身基线没有文件级改动"], notes

    print("selftest ok: 0 文件空壳不占 land 队列，supersede 不再为它们跑 git cherry。")


def test_failed_preflight_gate_branches_are_paused_not_landable():
    """门禁预跑明确失败的干净分支必须暂缓，不能每拍重复 land 同一批分支。"""
    import contextlib
    import importlib.util
    import io
    from unittest import mock

    ops = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory(prefix="kgctl-gate-paused-") as tmp:
        root = Path(tmp)
        (root / "ops" / "truth").mkdir(parents=True)
        (root / "ops" / "tasks").mkdir(parents=True)
        (root / "ops" / "truth" / "progress.jsonl").write_text("", encoding="utf-8")
        with mock.patch.dict(os.environ, {"KG_REPO": str(root), "KG_TRUNK": str(root / "trunk")}):
            spec = importlib.util.spec_from_file_location("kgctl_gate_paused", ops / "kgctl.py")
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)

            rows = [
                {"branch": "codex/gate-failed", "ahead": 4, "behind": 158,
                 "nfiles": 14, "age": 0.5, "subject": "failed preflight",
                 "kind": "CLEAN", "files": ["a.ts"], "conflicts": [], "markers": []},
                {"branch": "codex/ready", "ahead": 1, "behind": 2,
                 "nfiles": 1, "age": 1, "subject": "ready",
                 "kind": "CLEAN", "files": ["b.ts"], "conflicts": [], "markers": []},
            ]
            acc = {
                "codex/gate-failed": {
                    "status": "void",
                    "evidence": "experience-contract: committed contract validation (cwd=.) -> exit 非0",
                    "note": "未落盘门禁预跑失败，仅保留证据；状态 void 不等于 verified 或门禁通过",
                    "ts": "2026-12-03 01:34:48",
                },
                "codex/ready": {"status": "verified", "evidence": "exit 0", "note": ""},
            }
            with mock.patch.object(module, "scan", return_value=rows), \
                 mock.patch.object(module, "_acceptance_by_lane", return_value=acc):
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    module.cmd_queue([])
            text = output.getvalue()
            assert "kgctl land codex/ready" in text, text
            assert "kgctl land codex/gate-failed" not in text, text
            assert "1 个门禁预跑失败分支" in text, text
            assert module.row_is_landable(rows[0], acc) is False
            assert module.row_is_gate_paused(rows[0], acc) is True

    print("selftest ok: 门禁预跑失败分支暂缓落盘，守护不再反复 land 同一批人工闸口分支。")


def test_superseded_branches_are_settled_not_landable():
    """已 superseded 的 clean 分支必须归到已裁决，不能继续占 land 队列。"""
    import contextlib
    import importlib.util
    import io
    from unittest import mock

    ops = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory(prefix="kgctl-superseded-") as tmp:
        root = Path(tmp)
        (root / "ops" / "truth").mkdir(parents=True)
        (root / "ops" / "tasks").mkdir(parents=True)
        (root / "ops" / "truth" / "progress.jsonl").write_text("", encoding="utf-8")
        with mock.patch.dict(os.environ, {
            "KG_REPO": str(root),
            "KG_TRUNK": str(root / "state-trunk"),
        }):
            spec = importlib.util.spec_from_file_location(
                "kgctl_superseded_selftest", ops / "kgctl.py")
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)

            now = int(_time.time())
            index = {
                "codex/archived-clean": {
                    "ahead": 3, "behind": 900, "ts": now, "subject": "superseded clean",
                },
                "codex/live-clean": {
                    "ahead": 1, "behind": 2, "ts": now, "subject": "real change",
                },
            }
            with mock.patch.object(module, "branch_index", return_value=index), \
                 mock.patch.object(module, "changed_files", return_value=["app.ts"]), \
                 mock.patch.object(module, "conflict_files", return_value=[]), \
                 mock.patch.object(module, "unresolved_marker_files", return_value=[]), \
                 mock.patch.object(module, "_decided_resolve_branches", return_value=set()), \
                 mock.patch.object(
                     module, "already_superseded",
                     return_value={"codex/archived-clean"}):
                rows = module.scan()

            by_branch = {r["branch"]: r for r in rows}
            assert by_branch["codex/archived-clean"]["kind"] == "SETTLED", by_branch
            assert by_branch["codex/live-clean"]["kind"] == "CLEAN", by_branch

            output = io.StringIO()
            with mock.patch.object(module, "scan", return_value=rows), \
                 contextlib.redirect_stdout(output):
                module.cmd_queue([])
            queue_text = output.getvalue()
            assert "kgctl land codex/live-clean" in queue_text, queue_text
            assert "kgctl land codex/archived-clean" not in queue_text, queue_text
            assert "1 个已裁决/已归档" in queue_text, queue_text

    print("selftest ok: superseded clean 分支归到已裁决，不再冒充可落盘在途。")


def test_convergence_adopts_unregistered_worktree():
    """收敛分支存在但台账缺失时，必须认领真实 worktree 并补齐台账。"""
    import contextlib
    import importlib.util
    import io
    from unittest import mock

    ops = Path(__file__).resolve().parent
    with tempfile.TemporaryDirectory(prefix="kgctl-converge-orphan-") as tmp:
        root = Path(tmp)
        (root / "ops" / "tasks").mkdir(parents=True)
        (root / "ops" / "truth").mkdir(parents=True)
        actual_wt = root / "elsewhere-converge-abc12345"
        actual_wt.mkdir()
        group = {
            "id": "abc12345",
            "branches": ["codex/src-a"],
            "files": ["common.txt"],
        }

        class Result:
            def __init__(self, returncode, stdout, stderr=""):
                self.returncode = returncode
                self.stdout = stdout
                self.stderr = stderr

        with mock.patch.dict(os.environ, {
            "KG_REPO": str(root),
            "KG_TRUNK": str(root / "trunk"),
        }):
            spec = importlib.util.spec_from_file_location(
                "kgctl_converge_orphan_selftest", ops / "kgctl.py")
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)

            proc_calls = []

            def fake_proc_run(args, **kwargs):
                cmd = [str(x) for x in args]
                proc_calls.append(cmd)
                if "fetch" in cmd:
                    return Result(0, "", "")
                if "grep" in cmd and "-l" in cmd:
                    return Result(0, "", "")
                if "rev-parse" in cmd and cmd[-1] == "HEAD":
                    return Result(0, "headsha\n", "")
                if "worktree" in cmd and "add" in cmd:
                    raise AssertionError(f"已有 worktree 不应被重建：{cmd}")
                return Result(0, "", "")

            def fake_git(*args, check=False):
                if args and args[0] == "rev-parse":
                    return "sha"
                return ""

            written = []
            with mock.patch.object(module, "scan", return_value=[]), \
                 mock.patch.object(module, "conflict_groups", return_value=[group]), \
                 mock.patch.object(module, "load_convergence", return_value={"groups": []}), \
                 mock.patch.object(module, "_adopt_stable_ids", lambda *a, **k: None), \
                 mock.patch.object(module, "_lock_take", lambda *a, **k: None), \
                 mock.patch.object(module, "_lock_drop", lambda *a, **k: None), \
                 mock.patch.object(
                     module, "worktree_map",
                     return_value={"codex/converge-abc12345": str(actual_wt)}), \
                 mock.patch.object(module, "git", side_effect=fake_git), \
                 mock.patch.object(module, "proc_run", side_effect=fake_proc_run), \
                 mock.patch.object(module, "_abort_stale_merge", return_value=False), \
                 mock.patch.object(module, "_branch_contained", return_value=True), \
                 mock.patch.object(module, "_clean_orphan_convergences", return_value=[]), \
                 mock.patch.object(
                     module, "_write_convergence_record",
                     side_effect=lambda record: written.append(dict(record))):
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    module.cmd_converge(["--go"])

            text = output.getvalue()
            assert "认领既有 worktree" in text, text
            assert "续跑未合入的源分支" in text, text
            assert not any("worktree" in c and "add" in c for c in proc_calls), proc_calls
            assert len(written) == 1, written
            record = written[0]
            assert record["worktree"] == str(actual_wt), record
            assert record["status"] == "ready", record
            assert record["unresolved_files"] == [], record

    print("selftest ok: 未登记但有真实 worktree 的收敛分支会被认领并补齐台账，不再永久跳过。")


def test_prune_keeps_open_resolve_hold():
    """Restart cleanup must not erase a hold for a gate_fail resolve task."""
    import importlib
    from unittest import mock
    import sys
    from pathlib import Path

    ops = Path(__file__).resolve().parent
    if str(ops) not in sys.path:
        sys.path.insert(0, str(ops))
    import central_daemon
    importlib.reload(central_daemon)

    rid = "resolve:stuck"
    blocked = {rid: {"reason": "resolve_conflict_needs_decision",
                     "ts": "2099-01-01 00:00:00"}}
    with tempfile.TemporaryDirectory(prefix="codex-autopilot-hold-prune-") as tmp, \
         mock.patch.object(central_daemon, "RUNTIME", Path(tmp)), \
         mock.patch.object(central_daemon, "_ledger_latest", return_value={}), \
         mock.patch.object(central_daemon, "_resolve_records_all",
                           return_value=[{"slug": "stuck", "status": "gate_fail"}]), \
         mock.patch.object(central_daemon, "_state_repo", return_value=None):
        stale = central_daemon._prune_exec_blocked(blocked)

    assert rid not in stale, stale
    assert rid in blocked, blocked
    print("selftest ok: 重启清理不会把仍 gate_fail 的 resolve 停手记录误删。")


def test_pressure_reap_engages_even_when_regular_reaping_is_on():
    """磁盘紧张时必须走压力节奏，哪怕常规回收本来就是开着的。

    2026-10-27 根因：_pressure_reap 只在「常规回收被关掉」的分支里才置 True。
    safety.json 默认 reap_worktrees=true，于是压力分支整个被跳过 —— 一直用
    常规 25s 预算 / 600s 间隔，日志反复「达时间预算 25s（已回收 0 个）」，
    回收永远追不上派工写入，磁盘周期性被写爆。
    """
    import importlib
    import sys
    from unittest import mock

    ops = Path(__file__).resolve().parent
    if str(ops) not in sys.path:
        sys.path.insert(0, str(ops))
    import central_daemon
    importlib.reload(central_daemon)

    with tempfile.TemporaryDirectory(prefix="codex-autopilot-pressure-on-") as tmp:
        home = Path(tmp)
        ws = home / "ws"
        ws.mkdir()
        saved = {}

        def fake_save(book):
            saved.clear()
            saved.update(book)

        with mock.patch.object(central_daemon, "RUNTIME", home), \
             mock.patch.object(central_daemon, "_workspace_root", return_value=ws), \
             mock.patch.object(central_daemon, "_knob", return_value=True), \
             mock.patch.object(central_daemon, "_disk_free_gb", return_value=5.0), \
             mock.patch.object(central_daemon, "_live_exec_slugs", return_value=[]), \
             mock.patch.object(central_daemon, "_load_reap_state", return_value={}), \
             mock.patch.object(central_daemon, "_save_reap_state", side_effect=fake_save):
            central_daemon._reap_dead_worktrees()
            # 压力模式必须真的进入扫描并写状态（常规节奏在节流后才会走到这里）
            assert saved.get("last_ts"), saved

        # 低盘 + 常规回收开着 -> 仍走压力节奏与压力预算
        src = __import__("inspect").getsource(central_daemon._reap_dead_worktrees)
        assert "_disk_tight" in src, "紧张度必须独立判断，不能只在常规回收关闭时才成立"
        assert "REAP_INTERVAL_PRESSURE_S if _pressure_reap" in src
        assert "REAP_TIME_BUDGET_PRESSURE_S if _pressure_reap" in src

    print("selftest ok: 盘紧时即使常规回收开着，也走压力节奏与压力预算。")


def test_reap_pressure_threshold_never_below_admission_stop_line():
    """回收压力阈值不能低于准入停止线，否则就是「准入已关、回收器以为没压力」的死区。

    2026-11-12 根因（用户反复撞的那次）：准入闸在 EXEC_DISK_STOP_FREE_GB=20 以下
    关闭新派发、到 EXEC_DISK_RESUME_FREE_GB=24 才恢复；而 REAP_PRESSURE_FREE_GB
    默认 12，远低于停止线。磁盘落在 12~20GiB 时，工作已经停摆，回收器却仍按
    600s 常规节奏慢扫 —— 这正是「周期性爆盘叠着周期性停摆」。

    本门禁钉死两点，防止默认值回退：
      1) 压力阈值必须 >= 准入停止线（不然回收压力区就被准入关闸区甩在后面）；
      2) 默认必须跟随准入恢复线，做到「准入一关，回收立刻进入紧张节奏」。
    安全判据不受影响：调高压力阈值只让回收器更早进入紧张节奏，判据一条没放松。
    """
    import importlib
    import os
    import sys

    ops = Path(__file__).resolve().parent
    if str(ops) not in sys.path:
        sys.path.insert(0, str(ops))
    import central_daemon

    saved_env = os.environ.pop("KG_REAP_PRESSURE_FREE_GB", None)
    try:
        importlib.reload(central_daemon)
        assert central_daemon.REAP_PRESSURE_FREE_GB >= (
            central_daemon.EXEC_DISK_STOP_FREE_GB
        ), (central_daemon.REAP_PRESSURE_FREE_GB,
            central_daemon.EXEC_DISK_STOP_FREE_GB)
        assert central_daemon.REAP_PRESSURE_FREE_GB == (
            central_daemon.EXEC_DISK_RESUME_FREE_GB
        ), (central_daemon.REAP_PRESSURE_FREE_GB,
            central_daemon.EXEC_DISK_RESUME_FREE_GB)
    finally:
        if saved_env is not None:
            os.environ["KG_REAP_PRESSURE_FREE_GB"] = saved_env
        importlib.reload(central_daemon)

    # 覆盖开关必须仍然有效（用户可显式设 KG_REAP_PRESSURE_FREE_GB）
    os.environ["KG_REAP_PRESSURE_FREE_GB"] = "13.5"
    try:
        importlib.reload(central_daemon)
        assert central_daemon.REAP_PRESSURE_FREE_GB == 13.5, (
            central_daemon.REAP_PRESSURE_FREE_GB)
    finally:
        os.environ.pop("KG_REAP_PRESSURE_FREE_GB", None)
        importlib.reload(central_daemon)

    print("selftest ok: 回收压力阈值不低于准入停止线，12~20GiB 死区被钉死。")


def test_disk_reap_pressure_threshold_follows_admission_resume_line():
    """独立的 disk_reap.py 也必须跟着准入恢复线，不能再留自己的 15GB。

    2026-11-12 第二段死区：准入闸在 20 以下关、24 才恢复，而每小时独立跑的
    ops/disk_reap.py 把「压力」写死在 15GB。磁盘落在 15~24GiB 时，工作已经
    停摆，这个 60s 一次的回收器却仍用 6 小时闲置窗口慢扫 kg tmp —— 与
    central_daemon 里已修的那段是同一类病灶，只是换了一个进程。

    本门禁钉死：默认（无覆盖环境变量）必须 >= 准入停止线；覆盖开关仍然有效。
    """
    import importlib
    import os
    import sys

    ops = Path(__file__).resolve().parent
    if str(ops) not in sys.path:
        sys.path.insert(0, str(ops))
    import central_daemon
    import disk_reap

    saved = os.environ.pop("KG_TMP_PRESSURE_FREE_GB", None)
    try:
        importlib.reload(disk_reap)
        # 两边单位不同（本模块 GB=1e9，central 是 GiB=1024**3），必须按字节
        # 比。只比数字会留下 1.65GiB 的盲区：准入已关、回收器还以为没压力。
        reap_bytes = disk_reap.KG_TMP_PRESSURE_FREE_GB * 1000 ** 3
        stop_bytes = central_daemon.EXEC_DISK_STOP_FREE_GB * 1024 ** 3
        resume_bytes = central_daemon.EXEC_DISK_RESUME_FREE_GB * 1024 ** 3
        assert reap_bytes >= stop_bytes, (
            disk_reap.KG_TMP_PRESSURE_FREE_GB,
            central_daemon.EXEC_DISK_STOP_FREE_GB)
        assert abs(reap_bytes - resume_bytes) < 1.0, (
            disk_reap.KG_TMP_PRESSURE_FREE_GB,
            central_daemon.EXEC_DISK_RESUME_FREE_GB,
            reap_bytes, resume_bytes)
    finally:
        if saved is not None:
            os.environ["KG_TMP_PRESSURE_FREE_GB"] = saved
        importlib.reload(disk_reap)

    # 覆盖开关必须仍然有效（用户可以显式设 KG_TMP_PRESSURE_FREE_GB）
    os.environ["KG_TMP_PRESSURE_FREE_GB"] = "13.5"
    try:
        importlib.reload(disk_reap)
        assert disk_reap.KG_TMP_PRESSURE_FREE_GB == 13.5, (
            disk_reap.KG_TMP_PRESSURE_FREE_GB)
    finally:
        os.environ.pop("KG_TMP_PRESSURE_FREE_GB", None)
        importlib.reload(disk_reap)

    print("selftest ok: disk_reap 压力阈值跟随准入恢复线，15~24GiB 死区被钉死。")


def test_pressure_reap_gets_its_own_time_budget():
    """压力回收必须有自己的时间预算，否则永远追不上派工写入。

    2026-10-27 实测：守护日志连续出现「worktree 回收达时间预算 25s（已回收 0 个）」。
    切片 40 个现场、每个还要跑 4~6 次 git 子进程，25s 常常连一个都删不掉；而
    每个 worker 现场 ~200MB，磁盘就这样一路滑到 5GB 告急、反复把人卡死。
    常规轮必须保留短预算（别把派活拖住），压力轮必须给足。
    """
    import sys

    ops = Path(__file__).resolve().parent
    if str(ops) not in sys.path:
        sys.path.insert(0, str(ops))
    import central_daemon

    assert central_daemon.REAP_TIME_BUDGET_PRESSURE_S > (
        central_daemon.REAP_TIME_BUDGET_S
    ), (central_daemon.REAP_TIME_BUDGET_PRESSURE_S,
        central_daemon.REAP_TIME_BUDGET_S)
    assert central_daemon.REAP_TIME_BUDGET_PRESSURE_S >= 60, (
        "压力预算必须覆盖一整片现场的实际扫描与删除成本"
    )
    import inspect
    src = inspect.getsource(central_daemon._reap_dead_worktrees)
    assert "REAP_TIME_BUDGET_PRESSURE_S if _pressure_reap" in src, src[:400]
    print("selftest ok: 压力回收有独立且更大的时间预算，常规轮仍用短预算。")


def test_reap_scan_is_sliced_and_throttled():
    """回收不能再「每拍全扫」：那是它自己制造负载和反复爆盘的根因。

    实测 2026-10-27：242 个 worktree，每个还要跑 4~6 次 git 子进程；守护每 15 秒
    全扫一遍，单独就把 load 顶到 191，机器越跑越卡，人只能反复清一轮。
    这里锁住三条结构属性：
      1. 一次只扫一片（KG_REAP_SCAN_SLICE），游标逐轮前进，最终全部扫到；
      2. 两次扫描之间有节流，不会每拍都动；
      3. 回收账本单独文件，不覆盖 state.json 里派发阶段刚写的磁盘闸状态。
    """
    import importlib
    from unittest import mock
    import sys
    from pathlib import Path

    ops = Path(__file__).resolve().parent
    if str(ops) not in sys.path:
        sys.path.insert(0, str(ops))
    import central_daemon
    importlib.reload(central_daemon)

    with tempfile.TemporaryDirectory(prefix="codex-autopilot-reap-slice-") as tmp:
        base = Path(tmp)
        home = base / "home"
        workspace = base / "ws"
        home.mkdir(); workspace.mkdir()
        # 造 60 个假现场，远多于单次切片；mtime 拨到 5 小时前，
        # 否则会被「刚动过」的廉价预筛正确跳过。
        old_ts = _time.time() - 5 * 3600
        for i in range(60):
            d = workspace / f"kg-fake-{i:03d}"
            d.mkdir()
            os.utime(d, (old_ts, old_ts))

        calls = []

        def fake_worktree_repo(wt):
            calls.append(wt.name)
            return None          # 不是 worktree -> 跳过，不实际删除任何东西

        with mock.patch.object(central_daemon, "RUNTIME", home), \
             mock.patch.object(central_daemon, "REAP_STATE", home / "reap_state.json"), \
             mock.patch.dict(os.environ, {
                 "KG_WORKSPACE_ROOT": str(workspace),
                 "KG_REAP_SCAN_SLICE": "7",
                 "KG_REAP_MIN_INTERVAL_S": "600",
                 "KG_REAP_BACKENDS": "0"}, clear=False), \
             mock.patch.object(central_daemon, "_live_exec_slugs",
                               return_value=frozenset()), \
             mock.patch.object(central_daemon, "_disk_free_gb",
                               return_value=20.0), \
             mock.patch.object(central_daemon, "_knob",
                               side_effect=lambda n, d=True: n == "reap_worktrees"), \
             mock.patch.object(central_daemon.workspace_guard,
                               "worktree_removable", return_value={"ok": False}), \
             mock.patch.object(central_daemon, "_worktree_repo",
                               side_effect=fake_worktree_repo):
            importlib.reload(central_daemon)
            central_daemon.REAP_STATE = home / "reap_state.json"
            central_daemon.REAP_SCAN_SLICE = 7
            central_daemon.REAP_MIN_INTERVAL_S = 600.0
            central_daemon._knob = lambda n, d=True: n == "reap_worktrees"
            central_daemon._worktree_repo = fake_worktree_repo
            central_daemon._live_exec_slugs = lambda *a, **k: frozenset()
            central_daemon._disk_free_gb = (
                lambda: central_daemon.EXEC_DISK_RESUME_FREE_GB + 1.0)

            first = central_daemon._reap_dead_worktrees()
            assert first == 0, first
            first_n = len(calls)
            assert first_n == 7, f"单次扫描没有按切片限制（扫了 {first_n} 个）"

            # 节流：立刻再跑一次必须直接返回，不再扫
            calls.clear()
            central_daemon._reap_dead_worktrees()
            assert calls == [], f"节流失效，立刻又扫了 {calls}"

            # 把时间戳拨回过去，模拟下一次窗口：游标必须前进到新的一片
            import json as _json
            book = _json.loads((home / "reap_state.json").read_text())
            assert book["last_scan_n"] == 7, book
            assert book["last_scan_total"] == 60, book
            book["last_ts"] = 0
            (home / "reap_state.json").write_text(_json.dumps(book))
            calls.clear()
            central_daemon._reap_dead_worktrees()
            assert len(calls) == 7, f"第二次扫描也没按切片: {calls}"

            # 回收账本不能写进 state.json（否则覆盖磁盘闸状态）
            state_path = home / "state.json"
            if state_path.exists():
                state = _json.loads(state_path.read_text())
                assert "reap_cursor" not in state, state
                assert "reap_last_ts" not in state, state

    print("selftest ok: 回收按游标切片 + 节流，账本独立，不再每拍全扫拖垮机器。")


def test_regenerable_tracked_restore_is_opt_in_and_lossless():
    """可重建的「已跟踪产物」只在显式 opt-in 时从 HEAD 恢复，且绝不丢内容。

    2026-10-27 根因：backend/evidence 这类目录被门禁脚本写入，但历史上被
    commit 过，于是每个 worktree 都 checkout 一份（实测 50+ 现场 x 131MB，
    约 6GB 完全重复），而只要删了它 git status 就报 dirty，现场永远
    回收不了。修复：显式 opt-in 时用 `git checkout -- <dir>` 从 HEAD 还原。

    本测试守住三条不变式：
      1. 默认（restore_regenerable=False）不碰现场，仍然返回 dirty；
      2. opt-in 后，唯一脏源是可重建产物时，现场变干净、可回收；
      3. 恢复只还原「内容」，人间真实改动（未跟踪的新文件）依然算脏，
         绝不被抹掉 —— 这是「不丢失任何合理进度」的底线。
    """
    import sys
    from pathlib import Path
    ops = Path(__file__).resolve().parent
    if str(ops) not in sys.path:
        sys.path.insert(0, str(ops))
    import workspace_guard as wg

    def _git(cwd, *a):
        return subprocess.run(["git", "-C", str(cwd), *a],
                              capture_output=True, text=True)

    with tempfile.TemporaryDirectory(prefix="wg-regen-") as tmp:
        repo = Path(tmp) / "repo"
        repo.mkdir()
        _git(repo, "init", "-q", "-b", "main")
        _git(repo, "config", "user.email", "t@t")
        _git(repo, "config", "user.name", "t")
        (repo / "backend" / "evidence").mkdir(parents=True)
        (repo / "backend" / "evidence" / "a.json").write_text('{"k":1}')
        (repo / "README.md").write_text("x\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", "init")

        wt = Path(tmp) / "wt"
        _git(repo, "worktree", "add", "-q", "-b", "codex/x", str(wt))
        (wt / "backend" / "evidence" / "a.json").unlink()
        assert wg.status(wt), "前置条件失败：删除后应显示 dirty"

        # 1) 默认：不许改写现场，仍然 dirty
        a = wg.worktree_removable(repo, wt, "codex/x", "main", commands="")
        assert a["ok"] is False and a["reason"] == "dirty", a
        assert not (wt / "backend" / "evidence" / "a.json").exists(), \
            "默认模式下不该恢复现场"

        # 2) opt-in：可重建产物从 HEAD 还原，现场干净、可回收
        a = wg.worktree_removable(repo, wt, "codex/x", "main", commands="",
                                  restore_regenerable=True)
        assert a["ok"] is True, a
        assert (wt / "backend" / "evidence" / "a.json").read_text() == '{"k":1}', \
            "恢复必须与 HEAD 一致"

        # 3) 人间真实改动不受影响：未跟踪新文件仍让现场算脏
        (wt / "backend" / "evidence" / "human-note.md").write_text("人工备注")
        a = wg.worktree_removable(repo, wt, "codex/x", "main", commands="",
                                  restore_regenerable=True)
        assert a["ok"] is False and a["reason"] == "dirty", a
        assert (wt / "backend" / "evidence" / "human-note.md").exists(), \
            "未跟踪的人间产物绝不能被抹掉"

    print("selftest ok: 可重建已跟踪产物只在 opt-in 时从 HEAD 恢复，人间改动不受影响。")



def test_strip_regenerable_duplicate_is_opt_in_and_lossless():
    """剥离「已跟踪但可重建」的重复副本：零信息损失，且只动纯重复。

    2026-11-09 根因：backend/evidence 被 git 跟踪，每个 worktree 都物化一份
    235MB，本机 86 棵树合计约 15.6GB 完全重复。旧逻辑只会 `git checkout --`
    把副本「还原」回来 —— 每轮把同样的字节再写一遍，从不释放，磁盘于是反复
    被填满。修复：单开一条剥离通道，把与 HEAD 逐字节相同的副本真正删掉
    （`git checkout --` 可原样还原），并把已剥离的树视为「可回收」。

    本测试守住五条不变式：
      1. 干净副本判为 pristine，可剥离；有未跟踪文件或真实改动 -> 不可剥离；
      2. `strip_regenerable_tracked` 只删 pristine 的，返回释放字节数；
      3. 剥离后可无损还原回 HEAD 的内容；
      4. 已剥离的树在 opt-in 下仍可回收，且 `remove_worktree` 能安全强删；
      5. 可再生产物之外有真实改动时，副本一律不动、树也不回收。
    """
    import sys
    from pathlib import Path
    ops = Path(__file__).resolve().parent
    if str(ops) not in sys.path:
        sys.path.insert(0, str(ops))
    import workspace_guard as wg

    def _git(cwd, *a):
        return subprocess.run(["git", "-C", str(cwd), *a],
                              capture_output=True, text=True)

    with tempfile.TemporaryDirectory(prefix="wg-strip-") as tmp:
        repo = Path(tmp) / "repo"
        repo.mkdir()
        _git(repo, "init", "-q", "-b", "main")
        _git(repo, "config", "user.email", "t@t")
        _git(repo, "config", "user.name", "t")
        (repo / "backend" / "evidence").mkdir(parents=True)
        (repo / "backend" / "evidence" / "a.json").write_text('{"k":1}')
        (repo / "src").mkdir()
        (repo / "src" / "app.ts").write_text("v1\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", "init")

        wt = Path(tmp) / "wt"
        _git(repo, "worktree", "add", "-q", "-b", "codex/y", str(wt))

        # 1) 干净副本 -> pristine
        assert wg.regenerable_dirs_state(wt)["backend/evidence"] == "pristine"

        # 2) 剥离，返回释放字节数；内容可从 HEAD 无损还原
        freed = wg.strip_regenerable_tracked(wt)
        assert "backend/evidence" in freed and freed["backend/evidence"] > 0, freed
        assert not (wt / "backend" / "evidence").exists(), "应当真正剥离"
        _git(wt, "checkout", "--", "backend/evidence")
        assert (wt / "backend" / "evidence" / "a.json").read_text() == '{"k":1}', \
            "剥离的内容必须能从 HEAD 原样还原"

        # 3) 未跟踪文件 -> 不可剥离
        (wt / "backend" / "evidence" / "human-note.md").write_text("人工备注")
        st = wg.regenerable_dirs_state(wt)["backend/evidence"]
        assert st == "untracked", st
        assert wg.strip_regenerable_tracked(wt) == {}, "有未跟踪文件时不得剥离"
        assert (wt / "backend" / "evidence" / "human-note.md").exists(), \
            "未跟踪的人间产物绝不能被删"
        (wt / "backend" / "evidence" / "human-note.md").unlink()

        # 4) 已剥离的树：opt-in 下仍可回收，且能安全强删
        wg.strip_regenerable_tracked(wt)
        assert wg.only_regenerable_deletions(wt), "剥离后应判为纯可再生产物删除"
        a = wg.worktree_removable(repo, wt, "codex/y", "main", commands="",
                                  accept_stripped_regenerable=True)
        assert a["ok"] is True, a
        ok, detail = wg.remove_worktree(repo, wt, force_regenerable=True)
        assert ok, detail
        assert not wt.exists(), "剥离后的树应当能被安全回收"
        _git(wt, "checkout", "--", "backend/evidence")

        # 5) 可再生产物之外有真实改动 -> 副本不动、树不回收
        wt2 = Path(tmp) / "wt2"
        _git(repo, "worktree", "add", "-q", "-b", "codex/z", str(wt2))
        (wt2 / "src" / "app.ts").write_text("v2 human edit\n")
        a = wg.worktree_removable(repo, wt2, "codex/z", "main", commands="",
                                  accept_stripped_regenerable=True)
        assert a["ok"] is False and a["reason"] == "dirty", a
        assert (wt2 / "backend" / "evidence" / "a.json").exists(), \
            "有真实改动时，可再生产物副本也不能被剥离"

    print("selftest ok: 重复的可重建副本可剥离、可无损还原，人间改动全保留。")


def test_strip_duplicate_decouples_from_tree_dirtiness():
    """剥离重复副本必须与「整棵树要不要回收」解耦（2026-11-13 死结）。

    为什么单列这条：剥离通道的 docstring 一直写着它「与回收整棵树解耦」，
    但代码里却挂着 `dirty_outside_regenerable` 这道「整棵树」的闸。后果实测在
    这台机器上：163 棵 kg-* 树里，凡是**别处**有任何真实改动的，整棵直接被跳过，
    它那份 235MB 的 evidence 副本于是永远不释放 —— 回收器连续几小时
    「剥离重复副本 0 棵树（0.00GB）」，磁盘又满。144/152 棵闲置树都卡在这里。

    本测试钉住解耦后的三条语义：
      1. 副本本身 pristine、树别处有真实改动 -> **副本照剥**（树本身当然不动）；
      2. 副本自己里出现未跟踪的人间文件 -> 该副本绝不剥（安全判据没放松）；
      3. 「整棵树回收」的闸没被放松：别处有真实改动时 worktree_removable 仍拒绝。
    """
    import importlib.util
    import os
    import sys
    import tempfile
    from pathlib import Path
    ops = Path(__file__).resolve().parent
    if str(ops) not in sys.path:
        sys.path.insert(0, str(ops))
    import workspace_guard as wg

    spec = importlib.util.spec_from_file_location("dr_decouple", ops / "disk_reap.py")
    dr = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(dr)

    def _git(cwd, *a):
        return subprocess.run(["git", "-C", str(cwd), *a],
                              capture_output=True, text=True)

    with tempfile.TemporaryDirectory(prefix="strip-decouple-") as tmp:
        root = Path(tmp) / "workspace"
        root.mkdir()
        repo = Path(tmp) / "repo"
        repo.mkdir()
        _git(repo, "init", "-q", "-b", "main")
        _git(repo, "config", "user.email", "t@t")
        _git(repo, "config", "user.name", "t")
        (repo / "backend" / "evidence").mkdir(parents=True)
        (repo / "backend" / "evidence" / "head.json").write_text('{"k":"head"}')
        (repo / "src").mkdir()
        (repo / "src" / "app.ts").write_text("v1\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", "init")

        # 1) 树别处有真实改动，但 evidence 副本仍与 HEAD 相同 -> 副本照剥。
        wt = root / "kg-real-edit-elsewhere"
        _git(repo, "worktree", "add", "-q", "-b", "codex/elsewhere", str(wt))
        (wt / "src" / "app.ts").write_text("v2 human edit\n")
        assert wg.regenerable_dirs_state(wt)["backend/evidence"] == "pristine"
        assert wg.dirty_outside_regenerable(wt), "本棵必须在「别处」有脏，才测得到解耦"

        old_root = os.environ.get("KG_WORKSPACE_ROOT")
        os.environ["KG_WORKSPACE_ROOT"] = str(root)
        os.environ["KG_STRIP_DUPLICATES"] = "1"
        try:
            n, freed = dr.reap_regenerable_duplicates(dry=False, guard=wg, idle_h=0.0)
        finally:
            if old_root is None:
                os.environ.pop("KG_WORKSPACE_ROOT", None)
            else:
                os.environ["KG_WORKSPACE_ROOT"] = old_root

        assert n >= 1 and freed > 0, (n, freed)
        assert not (wt / "backend" / "evidence").exists(), \
            "别处有真实改动时，副本仍应被剥离（这正是死结的修复）"
        # 人的真实改动一个字都不能丢，且可从 HEAD 原样还原被剥的副本。
        assert (wt / "src" / "app.ts").read_text() == "v2 human edit\n", \
            "人间改动绝不能被碰"
        _git(wt, "checkout", "--", "backend/evidence")
        assert (wt / "backend" / "evidence" / "head.json").read_text() == '{"k":"head"}', \
            "被剥离的副本必须能从 HEAD 无损还原"

        # 2) 副本自己里出现未跟踪的人间文件 -> 该副本绝不剥。
        wt2 = root / "kg-copy-has-human-file"
        _git(repo, "worktree", "add", "-q", "-b", "codex/copyhuman", str(wt2))
        (wt2 / "backend" / "evidence" / "human-note.md").write_text("人工备注")
        state2 = wg.regenerable_dirs_state(wt2)["backend/evidence"]
        assert state2 != "pristine", state2
        os.environ["KG_WORKSPACE_ROOT"] = str(root)
        try:
            assert wg.strip_regenerable_tracked(wt2) == {}, "副本内有未跟踪文件时不得剥离"
        finally:
            if old_root is None:
                os.environ.pop("KG_WORKSPACE_ROOT", None)
            else:
                os.environ["KG_WORKSPACE_ROOT"] = old_root
        assert (wt2 / "backend" / "evidence" / "human-note.md").exists(), \
            "副本内的人间产物绝不能被删"

        # 3) 反向断言：整棵树回收的闸没被放松 —— 别处有真实改动仍拒绝回收。
        a = wg.worktree_removable(repo, wt, "codex/elsewhere", "main", commands="",
                                  accept_stripped_regenerable=True)
        assert a["ok"] is False and a["reason"] == "dirty", a

    print("selftest ok: 剥离副本与整树回收解耦，但安全边界一条没放松。")


def test_task_worktree_name_predicate_is_shared_and_complete():
    """工作树名字判据必须只有一份，且覆盖工具真正产出的拼法（2026-11-12）。

    为什么单列这条：剥离通道（disk_reap）与 dev-server 判活扫描（central_daemon）
    各自硬写了一份 `startswith("kg-")`，孤儿残留通道又用第三份正则。三份里有两份
    漏掉 `kg29-` 这种不带短横线的拼法 —— 实测这台机器上 `kg29-mainchk`、
    `kg29-t01c` 都是注册 worktree，各带一份 262MB、pristine、闲置很久的
    `backend/evidence`+`evidence`，而没有任何通道会去看它们。这正是
    2026-11-13 那个「容量明明存在、分类器拒绝承认」死结的同一类病因。

    本测试钉住：
      1. 谓词认 `kg-` / `kg_` / `kg29-` / `kg29-t01c` / `knowledge-graph-*`；
      2. 谓词认 `kg-live-3000`（由各个调用点用 PROTECTED_* 另行拒绝，
         谓词本身只回答「这是不是机器建的任务树」）；
      3. 谓词拒绝别的东西：`kg` 裸名、`kgx-1`、`my-kg-1`、`knowledge`；
      4. 两处调用点确实走同一个谓词，不再各留一份前缀字面量。
    """
    from pathlib import Path
    ops = Path(__file__).resolve().parent
    import sys as _sys
    if str(ops) not in _sys.path:
        _sys.path.insert(0, str(ops))
    import workspace_guard as wg

    for good in ("kg-1", "kg_1", "kg29-mainchk", "kg29-t01c", "kg-live-3000",
                 "kg-trunk", "knowledge-graph-trunk", "knowledge-graph-resolve-x",
                 "kg-36题质量证据复跑闭环"):
        assert wg.is_task_worktree_name(good), f"应认出任务树：{good}"
    # `knowledge-graph`（裸名）是主仓名，靠 PROTECTED_NAMES 保护，而不是靠
    # 谓词认出来 —— 旧正则同样不认它，所以这不是回归。
    for bad in ("kg", "kgx-1", "my-kg-1", "knowledge", "knowledge-graph",
                "", "ka-1", "KG-1"):
        assert not wg.is_task_worktree_name(bad), f"不应认出：{bad!r}"

    # 谓词与孤儿残留分类器必须同源：一份编译好的正则，不能再各写各的。
    assert wg.MACHINE_TASK_DIR_RE is wg.TASK_WORKTREE_NAME_RE,         "MACHINE_TASK_DIR_RE 必须复用同一份正则，避免再次漂移"

    # 两处调用点不得再出现各自的前缀字面量。
    for name in ("disk_reap.py", "central_daemon.py"):
        text = (ops / name).read_text()
        # 只看会真正执行的代码行：注释里提到旧写法属于历史说明，不算回归。
        code = "\n".join(ln.split("#", 1)[0] for ln in text.splitlines())
        needle = "startswith(" + chr(34) + "kg-" + chr(34) + ")"
        assert needle not in code, name + " 的代码里不该再有硬写的前缀字面量"
        assert "is_task_worktree_name(" in text, name + " 必须走共享谓词"

    print("selftest ok: 工作树名字判据单一化，kg29-* 这类拼法不再漏扫。")


def test_strip_regenerable_files_is_per_file_and_lossless():
    """逐文件剥离：一个未跟踪小文件不再钉死整份 ~250MB 可还原副本（2026-11-13）。

    2026-11-13 实测：15 棵在用 worktree 各押着一份 byte-identical 的
    `backend/evidence`（约 250MB），却因为同一目录里有一个未跟踪/已改动的文件，
    被整目录判据整块挡住。逐文件口径可多回收 2.39GB，字节全在 HEAD 里。

    本测试钉住四条不变式：
      1. 干净跟踪文件逐个可剥；同目录的未跟踪文件保留、连目录都留着；
      2. 已改动/已暂存/已删除的跟踪文件绝不剥；
      3. 剥离后可 `git checkout -- <dir>` 原样还原；
      4. 整目录 pristine 时，逐文件口径与旧口径释放的字节一致（不退化）。
    """
    import sys
    from pathlib import Path
    ops = Path(__file__).resolve().parent
    if str(ops) not in sys.path:
        sys.path.insert(0, str(ops))
    import workspace_guard as wg

    def _git(cwd, *a):
        return subprocess.run(["git", "-C", str(cwd), *a],
                              capture_output=True, text=True)

    with tempfile.TemporaryDirectory(prefix="wg-perfile-") as tmp:
        repo = Path(tmp) / "repo"
        repo.mkdir()
        _git(repo, "init", "-q", "-b", "main")
        _git(repo, "config", "user.email", "t@t")
        _git(repo, "config", "user.name", "t")
        ev = repo / "backend" / "evidence"
        ev.mkdir(parents=True)
        (ev / "a.json").write_text('{"a":1}')
        (ev / "b.json").write_text('{"b":2}')
        (repo / "src").mkdir()
        (repo / "src" / "app.ts").write_text("v1\n")
        _git(repo, "add", "-A")
        _git(repo, "commit", "-qm", "init")

        # 1) 副本里放一个人间未跟踪文件 -> 那份 250MB 副本仍应可剥（干净的部分）
        wt = Path(tmp) / "wt"
        _git(repo, "worktree", "add", "-q", "-b", "codex/pf", str(wt))
        (wt / "backend" / "evidence" / "human-note.md").write_text("人工备注")
        strippable = wg.regenerable_strippable_files(wt)
        assert "backend/evidence" in strippable, strippable
        assert set(strippable["backend/evidence"]) == {
            "backend/evidence/a.json", "backend/evidence/b.json"}, strippable
        freed = wg.strip_regenerable_files(wt)
        assert freed.get("backend/evidence", 0) > 0, freed
        assert not (wt / "backend" / "evidence" / "a.json").exists(), "干净文件应被剥离"
        assert (wt / "backend" / "evidence" / "human-note.md").exists(), \
            "人间未跟踪文件绝不能被删"
        _git(wt, "checkout", "--", "backend/evidence")
        assert (wt / "backend" / "evidence" / "a.json").read_text() == '{"a":1}', \
            "被剥离的字节必须能从 HEAD 原样还原"

        # 2) 已改动的跟踪文件绝不剥
        wt2 = Path(tmp) / "wt2"
        _git(repo, "worktree", "add", "-q", "-b", "codex/pf2", str(wt2))
        (wt2 / "backend" / "evidence" / "b.json").write_text('{"b":"EDIT"}')
        s2 = wg.regenerable_strippable_files(wt2)
        names2 = s2.get("backend/evidence", [])
        assert "backend/evidence/b.json" not in names2, "已改动文件绝不能被列入可剥"
        assert "backend/evidence/a.json" in names2, names2
        wg.strip_regenerable_files(wt2)
        assert (wt2 / "backend" / "evidence" / "b.json").read_text() == '{"b":"EDIT"}', \
            "已改动文件的一个字节都不能丢"

        # 3) 整目录 pristine 时，逐文件口径 == 旧口径的字节数
        wt3 = Path(tmp) / "wt3"
        _git(repo, "worktree", "add", "-q", "-b", "codex/pf3", str(wt3))
        whole = sum(f.stat().st_size for f in (wt3 / "backend" / "evidence").rglob("*")
                    if f.is_file())
        got = wg.strip_regenerable_files(wt3)
        assert got["backend/evidence"] == whole, (got, whole)

    print("selftest ok: 逐文件剥离只动与 HEAD 相同的跟踪文件，人间产物与改动一律保留。")


def test_mcp_contract():
    """MCP 合约：resources 能力、面板资源可读、状态/控制/渲染工具可用。"""
    import json as _json
    home = tempfile.mkdtemp(prefix="kg-mcp-")
    project = Path(tempfile.mkdtemp(prefix="kg-mcp-proj-"))
    (project / "ops" / "truth").mkdir(parents=True)
    (project / "ops" / "truth" / "ledger.jsonl").write_text("", encoding="utf-8")
    # 预验收门禁现在要求四类自检全部 pass；测试项目必须显式提供证据，
    # 否则人工验收项会按设计停在 pre_acceptance_blocked，永远进不了 human_acceptance。
    (project / "ops" / "truth" / "pre_acceptance.jsonl").write_text(
        "".join(_json.dumps({
            "check_id": check_id,
            "status": "pass",
            "evidence_types": evidence_types,
            "summary": "预验收证据已确认",
        }, ensure_ascii=False) + "\n" for check_id, evidence_types in (
            ("engineering", ["machine", "backend", "integration", "rollback"]),
            ("frontend", ["browser", "screenshot", "interaction", "responsive"]),
            ("comprehension", ["comprehension", "user_walkthrough"]),
            ("alignment", ["prd", "expectations", "acceptance", "risk"]),
        )), encoding="utf-8")
    env = os.environ.copy()
    env["KG_DAEMON_HOME"] = home
    env["KG_REPO"] = str(project)
    proc = subprocess.Popen([sys.executable, str(OPS / "central_mcp.py")],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, env=env,
                            cwd=str(OPS.parent))
    try:
        def send(o):
            proc.stdin.write(_json.dumps(o, ensure_ascii=False) + "\n")
            proc.stdin.flush()

        def recv():
            return _json.loads(proc.stdout.readline())

        send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
              "params": {"protocolVersion": "2025-06-18"}})
        init = recv()["result"]
        assert "resources" in init["capabilities"], "initialize 未声明 resources"

        send({"jsonrpc": "2.0", "id": 2, "method": "resources/list", "params": {}})
        resources = recv()["result"]["resources"]
        uri = resources[0]["uri"]
        assert uri == "ui://autopilot/panel-v2.html"

        send({"jsonrpc": "2.0", "id": 3, "method": "resources/read",
              "params": {"uri": uri}})
        contents = recv()["result"]["contents"][0]
        assert contents["mimeType"] == "text/html;profile=mcp-app"
        assert "项目进度会在这里汇总" in contents["text"], "面板没讲清首屏定位"
        assert "需要你的决定" in contents["text"], "面板没给出用户决策入口"
        for anchor in ("productList", "judgmentList", "verifyBox", "mainlineBox",
                       "roadmapBox", "acceptBox", "progressBox", "pmBriefingBox"):
            assert anchor in contents["text"], f"面板缺少 {anchor}"
        assert 'data-key="auto_exec"' in contents["text"], "面板缺少 auto_exec 开关"

        send({"jsonrpc": "2.0", "id": 30, "method": "tools/list", "params": {}})
        tool_names = {t["name"] for t in recv()["result"]["tools"]}
        missing = {"product_state", "product_update", "distill_review",
                   "distill_add", "synthesize_mainline", "close_item",
                   "reopen_item", "register_acceptance",
                   "constraints_add", "constraints_list",
                   "codex_native_dispatch_task", "codex_native_follow_up",
                   "project_autonomy_status", "project_autonomy_control"} - tool_names
        assert not missing, f"缺少自动挡工具: {sorted(missing)}"

        send({"jsonrpc": "2.0", "id": 36, "method": "tools/call",
              "params": {"name": "project_autonomy_status", "arguments": {}}})
        autonomy = recv()["result"]["structuredContent"]
        assert autonomy["configured"] is False, "新项目不应误显示为已配置"
        assert autonomy["mode"] == "enabled", "未配置项目应保持兼容的 enabled 默认态"

        send({"jsonrpc": "2.0", "id": 37, "method": "tools/call",
              "params": {"name": "project_autonomy_control",
                         "arguments": {"action": "run"}}})
        run_result = recv()["result"]
        assert not run_result.get("isError"), "项目自主运行 run 调用失败"
        assert run_result["structuredContent"]["project_autonomy"]["mode"] == "running"

        send({"jsonrpc": "2.0", "id": 38, "method": "tools/call",
              "params": {"name": "project_autonomy_control",
                         "arguments": {"action": "pause"}}})
        pause_result = recv()["result"]
        assert not pause_result.get("isError"), "项目自主运行 pause 调用失败"
        assert pause_result["structuredContent"]["project_autonomy"]["mode"] == "paused"
        autonomy_file = Path(home) / "projects" / autonomy["project_key"] / "autonomy.json"
        assert autonomy_file.exists(), "项目状态未写入项目隔离 runtime"
        assert not (project / "ops" / "project_autonomy.json").exists(), "项目工作区不应出现运行状态文件"

        send({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
              "params": {"name": "autopilot_status", "arguments": {"fast": True}}})
        sc = recv()["result"]["structuredContent"]
        assert "state" in sc and "switches" in sc
        assert "product_state" in sc and "judgments" in sc and "last_verification" in sc, \
            "状态快照缺少产品状态/判断逻辑/最近验证"
        assert "mainline" in sc, "状态快照缺少产品主线摘要"
        assert "route" in sc and sc["route"]["commander"]["label"] == "主司令窗", \
            "状态快照缺少主司令窗路线"
        for key in ("roadmap", "doing_items", "todo_items", "todo_count",
                    "human_acceptance", "machine_verified", "project_health",
                    "pm_briefing"):
            assert key in sc, f"状态快照缺少 {key}"
        assert sc["project_health"].get("status") in ("ok", "unknown"), \
            f"项目健康结论状态不对: {sc['project_health']}"
        assert sc["pm_briefing"].get("status") in ("ok", "attention", "unknown"), \
            f"PM 简报状态不对: {sc['pm_briefing']}"

        send({"jsonrpc": "2.0", "id": 31, "method": "tools/call",
              "params": {"name": "product_update",
                         "arguments": {"area": "面板", "behavior": "一眼看懂在做什么",
                                       "why": "小白先要能感知",
                                       "files": ["plugin/ui/panel.html"]}}})
        assert not recv()["result"].get("isError"), "product_update 调用失败"
        send({"jsonrpc": "2.0", "id": 32, "method": "tools/call",
              "params": {"name": "product_state", "arguments": {}}})
        assert "面板" in recv()["result"]["content"][0]["text"], "product_state 读不到刚写入的行为"
        send({"jsonrpc": "2.0", "id": 33, "method": "tools/call",
              "params": {"name": "distill_add",
                         "arguments": {"statement": "落盘默认合入", "scope": "process"}}})
        assert not recv()["result"].get("isError"), "distill_add 调用失败"

        send({"jsonrpc": "2.0", "id": 34, "method": "tools/call",
              "params": {"name": "register_acceptance",
                         "arguments": {"title": "首页第一屏不挤", "needs_human": True,
                                       "steps": "1) 打开首页 2) 看第一屏", "level": "P0",
                                       "screenshots": ["/tmp/acceptance-shot.png"]}}})
        assert not recv()["result"].get("isError"), "register_acceptance 调用失败"
        send({"jsonrpc": "2.0", "id": 35, "method": "tools/call",
              "params": {"name": "autopilot_status", "arguments": {"fast": True}}})
        sc35 = recv()["result"]["structuredContent"]
        hum = sc35.get("human_acceptance") or []
        pend = sc35.get("self_check_acceptance") or []
        # 刚登记的人工验收项还没跑过任何机器自验：必须留在「待自验」，
        # 不许直接进「需要你验收」。这条是反向断言——去掉顺序闸门就会变红。
        assert not hum, f"没自验的人工项直接进了等你验收: {hum}"
        assert pend and pend[0].get("title") == "首页第一屏不挤", \
            f"人工验收没进待自验: {pend}"
        assert pend[0].get("screenshots") == ["/tmp/acceptance-shot.png"], \
            f"截图附件没进待自验台账: {pend}"

        # 补上单项自验证据之后，它只证明这一个验收项跑过；产品级 92 条预验收
        # 尚未 ready，所以仍不能敲用户的门。用户不能被拿来补全系统漏跑的自检。
        _aid = pend[0]["id"]
        send({"jsonrpc": "2.0", "id": 36, "method": "tools/call",
              "params": {"name": "resolve_acceptance",
                         "arguments": {"id": _aid, "status": "wip",
                                       "evidence": "panel-render: python3 ops/panel_render_check.py -> exit 0"}}})
        assert not recv()["result"].get("isError"), "补自验证据失败"
        send({"jsonrpc": "2.0", "id": 37, "method": "tools/call",
              "params": {"name": "autopilot_status", "arguments": {"fast": True}}})
        sc37 = recv()["result"]["structuredContent"]
        hum2 = sc37.get("human_acceptance") or []
        blocked2 = sc37.get("pre_acceptance_blocked") or []
        assert not hum2, \
            f"产品级预验收未 ready 却进了等你验收: {hum2}"
        assert blocked2 and blocked2[0].get("id") == _aid, \
            f"单项自验证据未留在产品级预验收阻断区: {blocked2}"
        assert "panel_render_check" in (blocked2[0].get("evidence") or ""), \
            f"自验证据没带给预验收阻断区: {blocked2[0]}"
        assert blocked2[0].get("screenshots") == ["/tmp/acceptance-shot.png"], \
            f"预验收阻断状态时截图附件丢失: {blocked2[0]}"

        send({"jsonrpc": "2.0", "id": 5, "method": "tools/call",
              "params": {"name": "autopilot_control", "arguments": {"action": "pause"}}})
        assert recv()["result"]["structuredContent"]["paused"] is True

        send({"jsonrpc": "2.0", "id": 6, "method": "tools/call",
              "params": {"name": "autopilot_control",
                         "arguments": {"action": "run_once"}}})
        assert recv()["result"]["isError"] is True, "暂停时 run_once 不应放行"

        send({"jsonrpc": "2.0", "id": 7, "method": "tools/call",
              "params": {"name": "autopilot_control", "arguments": {"action": "resume"}}})
        assert recv()["result"]["structuredContent"]["paused"] is False
        send({"jsonrpc": "2.0", "id": 8, "method": "tools/call",
              "params": {"name": "autopilot_control", "arguments": {"action": "disable"}}})
        off = recv()["result"]["structuredContent"]
        assert off["enabled"] is False and off["lifecycle"] == "off"
        send({"jsonrpc": "2.0", "id": 9, "method": "tools/call",
              "params": {"name": "intake_request",
                         "arguments": {"text": "must reject while off"}}})
        refused = recv()["result"]
        assert refused["isError"] is True
        assert "AUTOPILOT_DISABLED" in _json.dumps(refused, ensure_ascii=False)
        send({"jsonrpc": "2.0", "id": 10, "method": "tools/call",
              "params": {"name": "autopilot_control", "arguments": {"action": "enable"}}})
        on = recv()["result"]["structuredContent"]
        assert on["enabled"] is True and on["lifecycle"] == "on"
        proc.stdin.close()
    finally:
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()
        proc.stderr.close()
        import shutil
        shutil.rmtree(home, ignore_errors=True)
        shutil.rmtree(project, ignore_errors=True)
    print("selftest ok: MCP resources 合约、暂停闸门、状态/控制工具全部通过。")


def test_closure_rate():
    """北极星首问闭环率：必须算得出真数，算不出必须红，不许冒充 0%。"""
    import closure_rate
    import json as _json
    with tempfile.TemporaryDirectory(prefix="autopilot-closure-rate-") as tmp:
        truth = Path(tmp) / "ops" / "truth"
        truth.mkdir(parents=True)
        ledger = truth / "ledger.jsonl"

        def write(rows):
            ledger.write_text(
                "\n".join(_json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
                encoding="utf-8")

        # 3 条：1 条带证据闭环、1 条仍 open、1 条标 done 却没有证据。
        write([
            {"id": "L-0001", "type": "ledger", "status": "done",
             "evidence": "python3 ops/selftest.py -> exit 0"},
            {"id": "L-0002", "type": "ledger", "status": "open"},
            {"id": "L-0003", "type": "ledger", "status": "done",
             "evidence": "   "},
        ])
        res = closure_rate.compute(tmp)
        assert res["status"] == "ok", res
        assert res["denominator"] == 3 and res["numerator"] == 1, res
        assert res["rate_pct"] == 33.3, res
        assert res["done_without_evidence"] == ["L-0003"], \
            "标 done 却没有证据的必须按未闭环并单独报出来"
        assert "33.3%" in closure_rate.human_line(res), closure_rate.human_line(res)

        # 台账只追加 + 同 id 后写覆盖：同一条需求重开再关，只能算一条需求。
        # 直接数物理行会把分母虚高（实测 knowledge-graph 851 行只有 317 个 id）。
        write([
            {"id": "L-0001", "type": "ledger", "status": "open"},
            {"id": "L-0001", "type": "ledger", "status": "done",
             "evidence": "cmd -> exit 0"},
            {"id": "L-0002", "type": "ledger", "status": "open"},
        ])
        res = closure_rate.compute(tmp)
        assert res["denominator"] == 2, \
            f"分母必须按 id 收敛，不能数物理行: {res}"
        assert res["numerator"] == 1, res
        assert res["rate_pct"] == 50.0, res

        # 分母为 0：必须是 no_data +「取不到」，绝不能算成 0% 或「正常」。
        write([])
        res = closure_rate.compute(tmp)
        assert res["status"] == "no_data" and res["rate_pct"] is None, res
        assert "取不到" in closure_rate.human_line(res), closure_rate.human_line(res)

        # 台账损坏：unreadable 行会让比例失真，必须 fail-closed 成 unknown。
        ledger.write_text("{\"broken\":\n", encoding="utf-8")
        res = closure_rate.compute(tmp)
        assert res["status"] == "unknown" and res["rate_pct"] is None, res
        assert "取不到" in closure_rate.human_line(res), closure_rate.human_line(res)

        # 台账缺失：同样是 unknown，不能静默成「没有问题」。
        ledger.unlink()
        res = closure_rate.compute(tmp)
        assert res["status"] == "unknown", res

        # 门禁退出码：算得出=0，算不出=2（先放回一条正常台账，再删掉验红）。
        write([{"id": "L-0009", "type": "ledger", "status": "done",
                "evidence": "cmd -> exit 0"}])
        assert closure_rate.main(["--repo", tmp]) == 0
        ledger.unlink()
        assert closure_rate.main(["--repo", tmp]) == 2

    # 面板与状态文本必须带上这个字段，否则首屏看不到北极星。
    import central_mcp
    payload = central_mcp._status_payload(fast=True)
    assert "closure_rate" in payload, "状态快照缺少 closure_rate"
    line = central_mcp._closure_rate_line(payload.get("closure_rate"))
    assert "首问闭环率" in line, line
    print("selftest ok: 北极星首问闭环率三态、fail-closed 退出码与面板接线全部通过。")


def test_budget_gate():
    """预算闸门：越线判定 / 不打扰在用窗口 / 熔断与恢复 / 一键关 / 预演零副作用。

    全部在临时目录里伪造数据源（automations + codex 线程库 + 代理账本），
    不碰真实的 ~/.codex、不换代、不发通知、不写真实状态。
    """
    import json as _json
    import sqlite3
    import time as _time
    import importlib

    sys.path.insert(0, str(OPS))
    bg = importlib.import_module("budget_gate")

    with tempfile.TemporaryDirectory(prefix="codex-autopilot-budget-") as tmp:
        root = Path(tmp)
        home = root / "home"
        codex = home / ".codex"
        runtime = root / "runtime"
        (codex / "automations" / "fake").mkdir(parents=True)
        runtime.mkdir(parents=True)

        # 目标线程的 rollout：峰值 19 万（谷底 4.6 万）+ 近 1 小时压缩 3 次
        rollout = root / "rollout.jsonl"
        now_iso = _time.strftime("%Y-%m-%dT%H:%M:%S", _time.gmtime())
        lines = []
        for i, v in enumerate([46_000, 120_000, 190_000]):
            lines.append(_json.dumps({"timestamp": now_iso, "type": "response_item",
                                      "payload": {"type": "token_usage_record",
                                                  "usage": {"input_tokens": v}}}))
        for i in range(3):
            lines.append(_json.dumps({"timestamp": now_iso, "type": "compacted",
                                      "payload": {"message": "summary"}}))
        rollout.write_text("\n".join(lines) + "\n", encoding="utf-8")

        db = codex / "state_5.sqlite"
        c = sqlite3.connect(db)
        c.execute("create table threads (id text primary key, rollout_path text, "
                  "tokens_used integer, updated_at integer)")
        c.execute("insert into threads values (?,?,?,?)", ("fake-thread", str(rollout), 1_000, 0))
        c.commit()
        c.close()

        proxy = home / ".codex" / "stats.db"
        proxy.parent.mkdir(parents=True, exist_ok=True)
        p = sqlite3.connect(proxy)
        p.execute("create table requests (id integer primary key, ts integer, provider text, "
                  "model text, input_tokens integer, output_tokens integer, "
                  "cache_hit_tokens integer, status integer)")
        p.execute("insert into requests (ts, provider, model, input_tokens, output_tokens, "
                  "cache_hit_tokens, status) values (?,?,?,?,?,?,?)",
                  (int(_time.time()) - 60, "fake", "fake-model", 10_000_000, 1000, 9_000_000, 200))
        p.commit()
        p.close()

        (codex / "automations" / "fake" / "automation.toml").write_text(
            'version = 1\nid = "fake"\nkind = "heartbeat"\nname = "fake"\n'
            'prompt = "x"\nstatus = "ACTIVE"\nrrule = "RRULE:FREQ=MINUTELY;INTERVAL=15"\n'
            'target_thread_id = "fake-thread"\ncreated_at = 1\nupdated_at = 1\n',
            encoding="utf-8")

        # 把模块里的路径指向伪造环境（测完在 finally 里还原）
        real = {k: getattr(bg, k) for k in
                ("AUTOMATIONS", "CODEX_DB", "PROXY_DB", "RUNTIME", "STATE", "LOG",
                 "ROTATE_LOG", "OFF_FILES", "CONFIG_PATH")}
        started = []
        real_popen = subprocess.Popen

        class _NoPopen:
            def __init__(self, *a, **k):
                started.append(a[0] if a else k.get("args"))
                raise OSError("selftest: 换代被拦住（本测试不允许真换代）")

        try:
            bg.AUTOMATIONS, bg.CODEX_DB, bg.PROXY_DB = (codex / "automations", db, proxy)
            bg.RUNTIME, bg.STATE = runtime, runtime / "budget-gate.json"
            bg.LOG, bg.ROTATE_LOG = runtime / "budget-gate.log", runtime / "rotate.log"
            bg.OFF_FILES = (runtime / "BUDGET_GATE_OFF", codex / "budget-gate.off")
            bg.CONFIG_PATH = codex / "nonexistent.json"
            bg.notify = lambda *a, **k: None          # 不发桌面通知
            bg._event = lambda *a, **k: None          # 不写真实流水
            subprocess.Popen = _NoPopen

            # 1) 越线判定：只看「最后一轮」（4.6 万，谷底）会漏，峰值/压缩必须抓住
            info = bg.measure_thread("fake-thread", bg.DEFAULTS)
            level, reasons = bg.verdict(info, bg.DEFAULTS)
            if level != "over":
                raise AssertionError(f"峰值 19 万 + 压缩 3 次应判 over，实得 {level}：{reasons}")
            if info.get("peak_input_recent") != 190_000:
                raise AssertionError(f"峰值读错：{info.get('peak_input_recent')}")
            if info.get("compactions_recent") != 3:
                raise AssertionError(f"压缩次数读错：{info.get('compactions_recent')}")

            # 2) 窗口刚动过（有人在用）→ 不换代，只等
            rep = bg.run(dry=False)
            acts = [a["action"] for a in rep["actions"]]
            if "rotate-wait" not in acts or started:
                raise AssertionError(f"在用窗口不该被换代，实得动作 {acts}，换代调用 {started}")

            # 3) 窗口空闲 10 分钟 + 允许换代 → 才会真的排一次换代（Popen 被测试拦住）
            old = _time.time() - 600
            os.utime(rollout, (old, old))
            rep = bg.run(dry=False)
            acts = [a["action"] for a in rep["actions"]]
            if "rotate" not in acts or len(started) != 1:
                raise AssertionError(f"空闲且越线应排一次换代，实得动作 {acts}，换代调用 {started}")
            if "--force" not in list(started[0]):
                raise AssertionError(f"换代必须带 --force 才越过 cockpit_rotate 自带的粗线：{started[0]}")

            # 4) 熔断与恢复：用量越线停「派活」，回落自动恢复
            bg._maybe_pause_dispatch({"input": 9_000_000_000, "fresh": 9_000_000_000,
                                      "requests": 1, "window_minutes": 60}, bg.DEFAULTS)
            if not bg.dispatch_paused()[0]:
                raise AssertionError("用量越线没有暂停派活")
            import central_daemon as _cd
            real_ac, real_state = _cd.auto_exec_config, _cd.control_state.load
            try:
                _cd.control_state.load = lambda: {"auto_exec": True}
                if _cd.auto_exec_config().get("enabled"):
                    raise AssertionError("熔断后自动挡仍在派活（auto_exec 没被关掉）")
            finally:
                _cd.control_state.load = real_state
            bg._maybe_pause_dispatch({"input": 1_000_000, "fresh": 100_000,
                                      "requests": 5, "window_minutes": 60}, bg.DEFAULTS)
            if bg.dispatch_paused()[0]:
                raise AssertionError("用量回落后没有自动恢复派活")

            # 5) 状态文件坏掉 → fail-open（不误停、不抛）
            bg.STATE.write_text("{ 坏 json", encoding="utf-8")
            if bg.dispatch_paused()[0]:
                raise AssertionError("状态文件坏掉时不应误停派活")

            # 6) 一键关：存在开关文件 → 整体跳过，零动作
            bg.STATE.unlink()
            (runtime / "BUDGET_GATE_OFF").write_text("", encoding="utf-8")
            rep = bg.run(dry=False)
            if not rep["off"] or any(a["action"] not in ("skip",) for a in rep["actions"]):
                raise AssertionError(f"一键关没有生效：{rep['actions']}")
            (runtime / "BUDGET_GATE_OFF").unlink()

            # 7) 预演零副作用：不写状态、不换代
            before = bg.STATE.exists()
            started.clear()
            bg.run(dry=True)
            if started:
                raise AssertionError("预演模式下发生了换代")
            if bg.STATE.exists() != before and not before:
                raise AssertionError("预演模式不应写状态文件")
        finally:
            subprocess.Popen = real_popen
            for k, v in real.items():
                setattr(bg, k, v)

    print("selftest ok: 预算闸门抓住峰值/压缩越线、不打扰在用窗口、只对空闲越线窗口换代（带 --force）；"
          "用量熔断可停派活并自动恢复；状态坏掉 fail-open；一键关与预演零副作用。")


def test_rotation_streaming():
    """轮换只等 thread.started，不等首次长回复结束。

    真不变量是「子进程仍在跑首次长回复时就返回」，不是某个墙钟秒数。旧判据用
    `elapsed < 2.0` 当代理：单跑时约 0.5s，但这台机器上有负载时实测到 2.00-2.92s，
    于是它变成偶发假红——2026-11-09 两轮门禁各被它挡下一次（`ops/selftest.py` 是
    build 与 verify[0] 门禁，偶发红等于 land 间歇性被堵）。现在直接钉结构：
      1) 返回时子进程必须还活着（首次回复都没结束，就说明没在等它，与负载无关）；
      2) 假回复拉到 60s 且上限给到 30s——若实现退化成「等整段回复」，必然超时红。
    这比原判据判别力更强：负载再高也不会假绿，退化必假红。
    """
    import importlib
    import signal

    sys.path.insert(0, str(OPS))
    cr = importlib.import_module("cockpit_rotate")

    child_pid = None
    with tempfile.TemporaryDirectory(prefix="codex-autopilot-rotate-") as tmp:
        root = Path(tmp)
        fake = root / "codex"
        fake.write_text(
            "#!/usr/bin/env python3\n"
            "import json, os, time\n"
            "print(json.dumps({'type':'thread.started',"
            "'thread_id':'01a12345-6789-7abc-8def-0123456789ab','pid':os.getpid()}),"
            " flush=True)\n"
            "time.sleep(60)\n",
            encoding="utf-8",
        )
        fake.chmod(0o755)
        real_cli, real_runs = cr._resolve_codex_cli, cr.ROTATE_RUNS
        cr._resolve_codex_cli = lambda: (str(fake), "fake codex")
        cr.ROTATE_RUNS = root / "rotate-runs"
        try:
            started = _time.monotonic()
            tid, log_path = cr.new_thread("handoff", str(root), None)
            elapsed = _time.monotonic() - started
            assert tid == "01a12345-6789-7abc-8def-0123456789ab", (tid, log_path)
            log = Path(log_path).read_text(encoding="utf-8")
            row = next(line for line in log.splitlines() if '"thread.started"' in line)
            child_pid = json.loads(row)["pid"]
            # 子进程还在 sleep(60)：它没退出就说明轮换没等首次回复。用 kill(pid, 0)
            # 活性探测代替秒数比较，机器再忙也不会假红。
            try:
                os.kill(child_pid, 0)
            except ProcessLookupError:
                raise AssertionError(
                    "轮换返回时子进程已退出——说明它其实等到了首次长回复结束") from None
            assert elapsed < 30, (
                f"轮换等待了 {elapsed:.2f}s；实现可能退化成等整段回复（子进程本该还在跑 60s）")
        finally:
            if child_pid is not None:
                try:
                    os.killpg(child_pid, signal.SIGTERM)
                except OSError:
                    pass
            cr._resolve_codex_cli, cr.ROTATE_RUNS = real_cli, real_runs

    print("selftest ok: 窗口轮换在 thread.started 后立即返回，不受首次长回复阻塞。")


def test_disk_reap_reaps_stale_code_sign_clones():
    """签名临时副本只清旧副本，活跃副本和探针失败时必须保留。"""
    import importlib.util
    import os
    import tempfile
    import time

    reap_path = Path(__file__).resolve().parent / "disk_reap.py"
    spec = importlib.util.spec_from_file_location("disk_reap_codesign_probe", reap_path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    with tempfile.TemporaryDirectory(prefix="codex-sign-clones-") as tmp:
        xdir = Path(tmp) / "X" / "com.google.Chrome.code_sign_clone"
        stale = xdir / "code_sign_clone.stale"
        active = xdir / "code_sign_clone.active"
        fresh = xdir / "code_sign_clone.fresh"
        for path in (stale, active, fresh):
            path.mkdir(parents=True)
            (path / "payload").write_text("x" * 32, encoding="utf-8")
        old = time.time() - 3600
        os.utime(stale, (old, old))
        os.utime(active, (old, old))

        mod._code_sign_clone_xdirs = lambda: iter([str(Path(tmp) / "X")])
        mod._open_paths_snapshot = lambda: [str(active / "payload")]
        removed, freed = mod.reap_code_sign_clones(dry=True)
        assert removed == 1 and freed > 0, (removed, freed)
        assert stale.exists() and active.exists() and fresh.exists()

        removed, freed = mod.reap_code_sign_clones(dry=False)
        assert removed == 1 and freed > 0, (removed, freed)
        assert not stale.exists(), "旧副本应被删除"
        assert active.exists(), "活跃副本不能被删除"
        assert fresh.exists(), "未过 grace 的新副本不能被删除"

        mod._open_paths_snapshot = lambda: None
        mod._open_paths_for_roots = lambda roots: None
        another = xdir / "code_sign_clone.another"
        another.mkdir(parents=True)
        os.utime(another, (old, old))
        removed, _ = mod.reap_code_sign_clones(dry=False)
        assert removed == 0 and another.exists(), "引用探针不确定时必须保留"

    with tempfile.TemporaryDirectory(prefix="codex-sign-clones-scoped-") as tmp:
        xdir = Path(tmp) / "X" / "com.google.Chrome.code_sign_clone"
        stale = xdir / "code_sign_clone.stale"
        active = xdir / "code_sign_clone.active"
        for path in (stale, active):
            path.mkdir(parents=True)
            (path / "payload").write_text("x" * 32, encoding="utf-8")
        old = time.time() - 3600
        os.utime(stale, (old, old))
        os.utime(active, (old, old))

        mod._code_sign_clone_xdirs = lambda: iter([str(Path(tmp) / "X")])
        mod._open_paths_snapshot = lambda: None
        mod._open_paths_for_roots = lambda roots: [str(active / "payload")]
        removed, _ = mod.reap_code_sign_clones(dry=False)
        assert removed == 1 and not stale.exists(), "范围探测成功时旧副本应能回收"
        assert active.exists(), "范围探测认出的活跃副本不能被删除"

        mod._open_paths_for_roots = lambda roots: None
        another = xdir / "code_sign_clone.another"
        another.mkdir(parents=True)
        os.utime(another, (old, old))
        removed, _ = mod.reap_code_sign_clones(dry=False)
        assert removed == 0 and another.exists(), "两级探针都失败时必须整轮保留"

    print("selftest ok: 签名临时副本只回收旧且无引用的目录，活跃副本受保护。")

def test_daemon_liveness_shared_judge():
    """守护进程「开关显示开、进程早没了」这类静默死亡，判据只有一份。

    2026-11-10 实测：control.json 里 enabled=true、daemon_enabled=true，面板显示
    「后台常驻=开」，但 launchd 里那个 job 早没了，state.json 的 last_cycle_iso 停在
    八天前。开关全绿、界面正常、什么异常都不抛，自动挡其实一步都没动。

    这里锁三件事：
      1. 纯解析：从 launchctl print 文本取出 state / pid / 绑定项目；
      2. 三态判定：running / not_installed / loaded_not_running，且用户级开关关掉时
         不得把「没装」误报成需要处理的问题；
      3. 判据共用：面板 central_mcp 与 CLI 走同一份 daemon_liveness，不再各写一套
         launchctl 正则（否则 CLI 报「未安装」、面板还显示「在跑」）。
    """
    import importlib
    import sys

    ops = Path(__file__).resolve().parent
    if str(ops) not in sys.path:
        sys.path.insert(0, str(ops))
    from unittest import mock

    import daemon_liveness
    importlib.reload(daemon_liveness)

    # 1) 纯解析
    parsed = daemon_liveness.parse_launchctl_print(
        "\tstate = running\n\tpid = 4321\n\t\tKG_REPO => /tmp/proj-a\n")
    assert parsed["state"] == "running" and parsed["pid"] == 4321
    assert parsed["bound_repo"] == str(Path("/tmp/proj-a").resolve())

    # 2) running 且绑定当前项目
    run_a = lambda argv: (0, "\tstate = running\n\tpid = 4321\n\t\tKG_REPO => /tmp/proj-a\n")
    st = daemon_liveness.daemon_liveness("/tmp/proj-a", launcher=run_a)
    assert st["status"] == "running" and st["live"] is True and st["pid"] == 4321
    assert st["matches_repo"] is True, "绑定当前项目却没判成一致"
    assert daemon_liveness.liveness_problem(st, True) is None

    # running 但绑定的是别的项目：必须报「它在替别的账本干活」
    st_other = daemon_liveness.daemon_liveness("/tmp/proj-b", launcher=run_a)
    assert st_other["matches_repo"] is False
    msg = daemon_liveness.liveness_problem(st_other, True)
    assert msg and "别的账本" in msg, msg
    headline, detail = daemon_liveness.liveness_need_action(st_other, True)
    assert headline and "系统在服务另一个项目" in headline, headline
    assert "暂时不需要你操作" in headline, headline
    assert detail and "别的账本" in detail and "/tmp/proj-b" in detail, detail
    assert "/tmp/proj-b" not in headline, "首屏结论不该塞工程路径"

    # 3) not_installed：launchctl 非零返回
    gone = lambda argv: (113, "")
    st_gone = daemon_liveness.daemon_liveness("/tmp/proj-a", launcher=gone)
    assert st_gone["status"] == "not_installed" and st_gone["live"] is False
    # 用户级开关也关着 -> 符合预期，不误报
    assert daemon_liveness.liveness_problem(st_gone, False) is None, \
        "开关关着还把「没装」当问题，就是误报"
    # 开关显示开却没有 job -> 必须报，且给出装回命令
    msg = daemon_liveness.liveness_problem(st_gone, True)
    assert msg and "central_daemon.py --install" in msg, msg
    headline, detail = daemon_liveness.liveness_need_action(st_gone, True)
    assert headline and "常驻没接上" in headline, headline
    assert detail and "central_daemon.py --install" in detail, detail
    assert "central_daemon.py --install" not in headline, "首屏结论不该塞修复命令"
    line = daemon_liveness.liveness_line(st_gone, True)
    assert "未运行" in line and "没有这个 job" in line, line

    # loaded_not_running：job 在但 pid 缺失
    stuck = lambda argv: (0, "\tstate = not running\n")
    st_stuck = daemon_liveness.daemon_liveness("/tmp/proj-a", launcher=stuck)
    assert st_stuck["status"] == "loaded_not_running"
    assert daemon_liveness.liveness_problem(st_stuck, True)

    # 判据共用：面板不得自己再写一份 launchctl 正则
    mcp_src = (ops / "central_mcp.py").read_text(encoding="utf-8")
    assert "launchctl" not in mcp_src, \
        "面板又自己拼 launchctl 了，会和 CLI 各说各话；应复用 daemon_liveness"
    assert "daemon_liveness" in mcp_src

    # 面板 _daemon_live 必须委托给同一份判据
    import central_mcp
    importlib.reload(central_mcp)
    with mock.patch.object(daemon_liveness, "daemon_liveness",
                          return_value={"live": True, "pid": 4321,
                                        "bound_repo": str(Path("/tmp/proj-a").resolve())}):
        live, pid, project = central_mcp._daemon_live()
    assert live is True and pid == 4321 and project == str(Path("/tmp/proj-a").resolve()), \
        (live, pid, project)
    print("selftest ok: 守护存活判据只有一份，面板与 CLI 共用；没装且开关关着不误报。")

    # 状态面（模型通过 autopilot_status 读到的那段文本）不许把配置位当现实念。
    # 2026-11-11 实测：daemon_enabled=true 但 launchd 无 job、无进程，文本仍印
    # 「后台常驻=开」。这一格必须反映「是不是真在跑」。
    label = central_mcp._daemon_switch_label
    assert label(False, {"live": True}) == "关", "用户关了就报关，不能被 live 带跑"
    assert label(True, {"live": True}) == "开", "真在跑就报开"
    off = label(True, {"live": False})
    assert off != "开", "开关位为真但进程不在时，不能只报「开」"
    assert "没进程" in off, off
    assert label(True, None) != "开", "连 daemon 字段都没有时也不许报「开」"



def test_product_eval():
    """对外发布评估闭环：五条判据必须能红、能绿，且阴性对照全部按预期变红。

    本项目踩过的坑：所有开关全绿、面板显示「后台常驻=开」，但插件 .mcp.json 把
    KG_REPO 指到一个空目录，真实项目里一条需求都没落 —— 装上跟没装一样。这类失效
    不会抛异常，只会「静默地什么都不干」，所以评估本身必须是一个闭环：
      1. 每条判据都配阴性对照，喂坏现场必须变红（不然判据等于没写）；
      2. 好现场必须能绿（不然判据太吵，没人信）；
      3. 结论收敛成一份会红的认证物，差哪几条、差多少都写清楚。
    全程在临时目录里造现场，绝不碰真实安装 / 真实项目 / 真实 launchd。
    """
    import importlib
    import json as _json

    ops = Path(__file__).resolve().parent
    if str(ops) not in sys.path:
        sys.path.insert(0, str(ops))
    import product_eval
    importlib.reload(product_eval)

    # 1) 阴性对照：五条判据喂已知坏现场，必须全部变红。
    rows = product_eval.negative_controls()
    assert len(rows) >= 5, rows
    bad = [c for c, ok, _n in rows if not ok]
    assert not bad, f"这些判据的阴性对照没能变红，等于判据失效：{bad}"

    with tempfile.TemporaryDirectory(prefix="product-eval-test-") as tmp:
        tmp = Path(tmp)

        # 2) 判据 1：好安装目录必须绿，缺文件必须红。
        good_install = tmp / "install-good"
        rel = good_install / "releases" / "1.2.3"
        for sub in ("ops", ".codex-plugin", "skills"):
            (rel / sub).mkdir(parents=True, exist_ok=True)
        (rel / "ops" / "central_mcp.py").write_text("# fake\n", encoding="utf-8")
        (rel / ".mcp.json").write_text("{}", encoding="utf-8")
        (rel / ".codex-plugin" / "plugin.json").write_text("{}", encoding="utf-8")
        (good_install / "install-state.json").write_text(
            _json.dumps({"version": "1.2.3"}), encoding="utf-8")
        assert product_eval.crit_installable(good_install)["status"] == "pass"
        broken = tmp / "install-broken"
        (broken / "releases" / "1.2.3").mkdir(parents=True)
        (broken / "install-state.json").write_text(
            _json.dumps({"version": "1.2.3"}), encoding="utf-8")
        assert product_eval.crit_installable(broken)["status"] == "fail"

        # 3) 判据 3：绑定到真实期望仓库必须绿；绑到别处必须红。
        real_repo = tmp / "real-repo"
        real_repo.mkdir()
        (real_repo / "ops" / "tasks").mkdir(parents=True)
        (real_repo / "ops" / "truth").mkdir(parents=True)
        run(["git", "init", "-q", "-b", "main", str(real_repo)])
        git(real_repo, "config", "user.email", "t@example.com")
        git(real_repo, "config", "user.name", "t")
        (real_repo / "app.txt").write_text("x\n", encoding="utf-8")
        git(real_repo, "add", "app.txt")
        git(real_repo, "commit", "-q", "-m", "init")
        git(real_repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        ci = tmp / "install-bound"
        crel = ci / "releases" / "1.2.3"
        crel.mkdir(parents=True)
        (ci / "install-state.json").write_text(
            _json.dumps({"version": "1.2.3"}), encoding="utf-8")
        (crel / ".mcp.json").write_text(_json.dumps({"mcpServers": {
            "codex-autopilot": {"env": {"KG_REPO": str(real_repo)}}}}),
            encoding="utf-8")
        ok = product_eval.crit_targets(ci, expected_repo=str(real_repo))
        assert ok["status"] == "pass", ok
        wr = product_eval.crit_targets(ci, expected_repo=str(tmp / "other"))
        assert wr["status"] == "fail", wr

        # 4) 判据 4：好台账绿；全 open 红；台账缺失红（取不到分母，不是 0%）。
        proj = tmp / "proj"
        (proj / "ops" / "truth").mkdir(parents=True)
        (proj / "ops" / "truth" / "ledger.jsonl").write_text("\n".join(
            _json.dumps({"id": "L-%04d" % i, "type": "ledger",
                         "status": "done",
                         "evidence": "cmd -> exit 0"}) for i in range(8)) + "\n",
            encoding="utf-8")
        assert product_eval.crit_effective(proj)["status"] == "pass"
        (proj / "ops" / "truth" / "ledger.jsonl").write_text("\n".join(
            _json.dumps({"id": "L-%04d" % i, "type": "ledger",
                         "status": "open"}) for i in range(8)) + "\n",
            encoding="utf-8")
        assert product_eval.crit_effective(proj)["status"] == "fail"

        # 5) 判据 5：安装 / 缓存 / 本地主干 / 远端主干一致 + 有回滚点才绿。
        vi = tmp / "install-v"
        (vi / "releases" / "1.2.3").mkdir(parents=True)
        (vi / "releases" / "1.2.2").mkdir(parents=True)
        (tmp / "cache-v" / "1.2.3").mkdir(parents=True)
        released_commit = git(real_repo, "rev-parse", "HEAD").stdout.strip()
        (vi / "install-state.json").write_text(_json.dumps(
            {"version": "1.2.3", "source_commit": released_commit,
             "previous_source": str(vi / "releases" / "1.2.2")}),
            encoding="utf-8")
        cok = product_eval.crit_consistent(vi, tmp / "cache-v", real_repo)
        assert cok["status"] == "pass", cok

        # 5b) 发布提交只进本地主干、没进 origin/main：必须红，且红在远端锚点。
        (real_repo / "app.txt").write_text("local-only\n", encoding="utf-8")
        git(real_repo, "commit", "-q", "-am", "local-only release")
        local_only_commit = git(real_repo, "rev-parse", "HEAD").stdout.strip()
        assert local_only_commit != released_commit
        (vi / "install-state.json").write_text(_json.dumps(
            {"version": "1.2.3", "source_commit": local_only_commit,
             "previous_source": str(vi / "releases" / "1.2.2")}),
            encoding="utf-8")
        remote_bad = product_eval.crit_consistent(vi, tmp / "cache-v", real_repo)
        assert remote_bad["status"] == "fail", remote_bad
        assert any("远端权威主干" in s for s in remote_bad["shortfall"]), remote_bad
        (vi / "install-state.json").write_text(_json.dumps(
            {"version": "1.2.3", "source_commit": released_commit,
             "previous_source": str(vi / "releases" / "1.2.2")}),
            encoding="utf-8")

        # 6) 认证物结构 + 人读报告必须带会红的结论。
        import os as _os
        saved = {k: _os.environ.get(k) for k in
                 ("KG_EVAL_INSTALL_DIR", "KG_EVAL_CACHE_DIR", "KG_EVAL_TRUNK")}
        try:
            _os.environ["KG_EVAL_INSTALL_DIR"] = str(good_install)
            _os.environ["KG_EVAL_CACHE_DIR"] = str(tmp / "cache-v")
            _os.environ["KG_EVAL_TRUNK"] = str(real_repo)
            cert = product_eval.certify(str(real_repo))
            assert set(cert["summary"]) >= {"passed", "total", "failed",
                                            "release_ready"}
            assert cert["summary"]["total"] == 5
            assert isinstance(cert["summary"]["release_ready"], bool)
            text = product_eval.human_report(cert)
            assert "对外发布评估" in text and "结论" in text, text
            assert "不能对外" in text or "可以对外" in text, text
        finally:
            for k, v in saved.items():
                if v is None:
                    _os.environ.pop(k, None)
                else:
                    _os.environ[k] = v

    # 7) 锚点回归：从安装目录跑时，「期望项目」必须来自 .mcp.json 的 KG_REPO，
    #    不是脚本所在的代码目录。否则判据 3 会把「绑定正确」误判成假红。
    #    真现场：曾从 releases/<ver>/ 跑，期望项目被判成 release 目录本身。
    with tempfile.TemporaryDirectory(prefix="product-eval-anchor-") as tmp:
        tmp = Path(tmp)
        idir = tmp / "install"
        rel = idir / "releases" / "9.9.9"
        rel.mkdir(parents=True)
        (idir / "install-state.json").write_text(
            _json.dumps({"version": "9.9.9"}), encoding="utf-8")
        served = tmp / "served-project"
        served.mkdir()
        (rel / ".mcp.json").write_text(_json.dumps({"mcpServers": {
            "codex-autopilot": {"env": {"KG_REPO": str(served)}}}}),
            encoding="utf-8")
        saved = {k: _os.environ.get(k) for k in
                 ("KG_EVAL_INSTALL_DIR", "KG_REPO")}
        try:
            _os.environ["KG_EVAL_INSTALL_DIR"] = str(idir)
            _os.environ.pop("KG_REPO", None)
            got, src_note = product_eval.resolve_expected_repo(None)
            assert got == served.resolve(), (got, served)
            assert src_note == ".mcp.json", src_note
            # 无 .mcp.json 绑定时才退回代码目录兜底
            (rel / ".mcp.json").write_text("{}", encoding="utf-8")
            got2, src_note2 = product_eval.resolve_expected_repo(None)
            assert got2 == product_eval.DEFAULT_REPO.resolve(), got2
            assert "兜底" in src_note2, src_note2
        finally:
            for k, v in saved.items():
                if v is None:
                    _os.environ.pop(k, None)
                else:
                    _os.environ[k] = v

    # 8) 判据 5 主干锚点回归：source_commit 是**插件仓库**的提交，能被比的只有
    #    插件自己的主干。曾拿被服务项目的 trunk 去比 —— 跨库，永远不可能绿。
    with tempfile.TemporaryDirectory(prefix="product-eval-trunk-") as tmp:
        tmp = Path(tmp)
        idir = tmp / "install"
        rel = idir / "releases" / "7.7.7"
        (rel / "ops").mkdir(parents=True)
        (idir / "install-state.json").write_text(
            _json.dumps({"version": "7.7.7"}), encoding="utf-8")
        plugin_trunk = tmp / "plugin-source-trunk"
        (rel / "ops" / "central.config.json").write_text(
            _json.dumps({"trunk_dir": str(plugin_trunk)}), encoding="utf-8")
        saved = {k: _os.environ.get(k) for k in
                 ("KG_EVAL_INSTALL_DIR", "KG_EVAL_TRUNK", "KG_TRUNK")}
        try:
            _os.environ["KG_EVAL_INSTALL_DIR"] = str(idir)
            _os.environ.pop("KG_EVAL_TRUNK", None)
            _os.environ.pop("KG_TRUNK", None)
            got = product_eval.trunk_dir(tmp / "served-project")
            assert got == plugin_trunk, (got, plugin_trunk)
        finally:
            for k, v in saved.items():
                if v is None:
                    _os.environ.pop(k, None)
                else:
                    _os.environ[k] = v

    print("selftest ok: 对外发布评估五条判据能红能绿，阴性对照 %d/%d 全部按预期变红。"
          % (len(rows) - len(bad), len(rows)))

def test_compact_session_logs_is_lossless_and_under_pressure_only():
    import tempfile
    from unittest import mock
    # Keep the fixture above the mocked minimum-size gate while avoiding tens
    # of megabytes of temporary writes on a nearly full developer disk.
    fixture_lines = 40_000
    fixture_min_mb = 1.0
    with tempfile.TemporaryDirectory(
            prefix="codex-autopilot-session-compact-") as tmp:
        root = Path(tmp)
        sessions = root / ".codex/sessions/2026/01/01"
        sessions.mkdir(parents=True)
        old = sessions / "old.jsonl"
        old.write_bytes(b'{"type":"event","payload":"keep me"}\n' * fixture_lines)
        old.touch()
        import os as _os
        _old = old.stat().st_mtime
        _os.utime(old, (_old - 7 * 3600, _old - 7 * 3600))
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "disk_reap_test", Path(__file__).with_name("disk_reap.py"))
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        # 这条夹具的 old.jsonl 是合成文件；compact 的 log() 写的是模块级全局 LOG，
        # 不重定向就会把合成夹具的压缩记录写进真实的
        # ~/.codex-autopilot/disk-reap.log —— 实测 2026-11-11 该行反复出现，全是测试产物。
        mod.LOG = root / "disk-reap-test.log"
        mod.SESSION_COMPACT_MIN_MB = fixture_min_mb
        with mock.patch.dict("os.environ", {"CODEX_HOME": str(root / ".codex")}), \
             mock.patch.object(mod, "free_gb", return_value=20.0):
            _os.environ.pop("KG_SESSION_COMPACT", None)
            _os.environ.pop("KG_SESSION_COMPACT_ALLOW_DANGEROUS", None)
            assert mod.compact_session_logs() == (0, 0)
            assert old.exists() and not old.with_name(old.name + ".zst").exists()
        with mock.patch.dict("os.environ", {"CODEX_HOME": str(root / ".codex")}), \
             mock.patch.object(mod, "free_gb", return_value=1.0):
            _os.environ.pop("KG_SESSION_COMPACT", None)
            _os.environ.pop("KG_SESSION_COMPACT_ALLOW_DANGEROUS", None)
            assert mod.compact_session_logs() == (0, 0)
            assert old.exists() and not old.with_name(old.name + ".zst").exists()
        with mock.patch.dict("os.environ",
                             {"CODEX_HOME": str(root / ".codex"),
                              "KG_SESSION_COMPACT": "1",
                              "KG_SESSION_COMPACT_ALLOW_DANGEROUS": "0"}), \
             mock.patch.object(mod, "free_gb", return_value=1.0), \
             mock.patch.object(mod, "SESSION_COMPACT_QUIET_H", 1.0), \
             mock.patch.object(mod, "SESSION_COMPACT_RECENT_WRITE_MIN", 0.0):
            assert mod.compact_session_logs() == (0, 0)
        assert old.is_file() and not old.with_name(old.name + ".zst").exists()
        with mock.patch.dict("os.environ",
                             {"CODEX_HOME": str(root / ".codex"),
                              "KG_SESSION_COMPACT": "1",
                              "KG_SESSION_COMPACT_ALLOW_DANGEROUS": "1"}), \
             mock.patch.object(mod, "free_gb", return_value=1.0), \
             mock.patch.object(mod, "SESSION_COMPACT_QUIET_H", 1.0), \
             mock.patch.object(mod, "SESSION_COMPACT_RECENT_WRITE_MIN", 0.0):
            n, freed = mod.compact_session_logs()
        archive = root / ".codex/session-archive/2026/01/01/old.jsonl.zst"
        assert n == 1 and freed > 0
        assert not old.exists()
        assert not old.with_name(old.name + ".zst").exists()
        assert archive.is_file()

        # 活跃会话不能被归档；压缩后、删除前的复查失败也必须保留原文件。
        active = sessions / "active.jsonl"
        active.write_bytes(b'{"type":"event","payload":"active"}\n' * fixture_lines)
        active_ts = active.stat().st_mtime
        _os.utime(active, (active_ts - 7 * 3600, active_ts - 7 * 3600))
        with mock.patch.dict("os.environ",
                             {"CODEX_HOME": str(root / ".codex"),
                              "KG_SESSION_COMPACT": "1",
                              "KG_SESSION_COMPACT_ALLOW_DANGEROUS": "1"}), \
             mock.patch.object(mod, "free_gb", return_value=1.0), \
             mock.patch.object(mod, "_path_is_open", side_effect=[False, True]), \
             mock.patch.object(mod, "SESSION_COMPACT_QUIET_H", 1.0), \
             mock.patch.object(mod, "SESSION_COMPACT_RECENT_WRITE_MIN", 0.0):
            assert mod.compact_session_logs() == (0, 0)
        assert active.is_file() and not active.with_name(active.name + ".zst").exists()


def test_portable_serve_requires_token():
    """跨机移植的 serve 必须把包锁在一次性令牌后面。

    为什么锁这条：`serve` 起的是明文 HTTP、绑 0.0.0.0，而包里有
    `.codex/config.toml`（各 provider 配置）；登录凭据默认排除，只有显式
    `--include-auth` 才包含。裸路径的话，同一个 WiFi 下任何人扫到 8899 端口，
    GET 一次就把整包拿走 —— 用户问的正是「同一个 WiFi 怎么传」，所以这就是
    他要用的那条路径上的洞。

    这里在临时目录造场景，只对源码与 handler 判据断言，不起真服务、不碰真 HOME。
    """
    import importlib.util
    import inspect
    import tempfile

    ops = Path(__file__).resolve().parent
    pm = ops / "portable_migrate.py"
    assert pm.exists(), "移植工具必须入库，否则无法评审与回归"
    src = pm.read_text(encoding="utf-8")

    # 令牌必须来自每次运行现取的随机值，不能写死、不能是固定文件名。
    assert "secrets.token_urlsafe" in src, "serve 必须用每轮随机令牌，不能裸路径"
    assert "def cmd_serve" in src

    spec = importlib.util.spec_from_file_location("portable_probe", pm)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    body = inspect.getsource(mod.cmd_serve)

    # 求值后的请求路径必须带令牌段：这里是 /{token}/codex-portable.tar.gz。
    assert "{token}" in body, "serve 播报的 URL 必须含令牌段"
    # 判据必须是「请求路径 != 带令牌路径 即 404」，而不是放行空路径或裸名。
    assert 'self.path.rstrip("/") != path' in body, (
        "serve 必须对缺令牌/错令牌/裸名一律 404，不能只拦非空路径")

    # 反面：只要源码里出现「裸名即放行」的旧写法，这条就得报出来。
    assert 'not in ("", f"/{SERVE_NAME}")' not in src, (
        "旧的裸路径放行写法还在，等于令牌形同虚设")

    # 凭据默认不能进包：B1 的默认安全边界是「不传 auth.json」。显式
    # --include-auth 是另一条授权路径，必须仍能打包，否则跨机登录态迁移被误删。
    assert "--include-auth" in src, "移植工具缺少显式包含凭据的开关"
    with tempfile.TemporaryDirectory(prefix="portable-auth-boundary-") as raw:
        fake_home = Path(raw)
        (fake_home / ".codex").mkdir()
        (fake_home / ".codex" / "auth.json").write_text("secret-fixture\n", encoding="utf-8")
        (fake_home / ".codex" / "config.toml").write_text("[model]\n", encoding="utf-8")
        original_home = mod.HOME
        try:
            mod.HOME = fake_home
            plain = mod._entries(type("Args", (), {
                "tier": "standard", "include_auth": False,
            })())
            with_auth = mod._entries(type("Args", (), {
                "tier": "standard", "include_auth": True,
            })())
        finally:
            mod.HOME = original_home
    assert ".codex/auth.json" not in plain, "默认移植包不该包含登录凭据"
    assert ".codex/config.toml" in plain, "默认移植包仍应包含 provider 配置"
    assert ".codex/auth.json" in with_auth, "--include-auth 应显式包含登录凭据"
    print("selftest ok: 跨机移植默认排除登录凭据，serve 走一次性令牌，缺/错令牌一律 404。")


def test_human_verdict_close_gate():
    """「done」这一格只能由人翻：人判类停在 awaiting_human，机器可证的照旧 done。

    背景：agent 循环里执行层（磨「离目标多远」）归机器，判断层（「这个目标本身对不对」）
    归人。视觉/体验这类条目，机器跑再多命令也判不了「够不够好看 / 顺不顺手」；
    让 close 直接翻成 done，等于删掉高层反馈 —— 它会又快又狠地奔向一个没人质疑过的
    错误目标，而且台账上看起来「全部完成」。

    同时必须保住另一头：bug/gate/arch 有客观判据（退出码、断言、diff），它们的收口
    必须仍然直达 done，否则 auto_exec 的自动闭环会断在这里。
    """
    import json as _json
    with tempfile.TemporaryDirectory(prefix="codex-autopilot-gate-") as tmp:
        repo = Path(tmp) / "state"
        (repo / "ops" / "tasks").mkdir(parents=True)
        (repo / "ops" / "truth").mkdir(parents=True)
        for name in ("inbox.jsonl", "ledger.jsonl", "progress.jsonl",
                     "decisions.jsonl", "acceptance.jsonl"):
            (repo / "ops" / ("tasks" if name == "inbox.jsonl" else "truth")
             / name).write_text("", encoding="utf-8")
        (repo / "ops" / "truth" / "mainline.json").write_text("{}\n", encoding="utf-8")
        run(["git", "init", "-q", "-b", "main", str(repo)])
        git(repo, "config", "user.email", "selftest@example.invalid")
        git(repo, "config", "user.name", "Autopilot Selftest")
        (repo / "app.txt").write_text("main\n", encoding="utf-8")
        git(repo, "add", "app.txt")
        git(repo, "commit", "-q", "-m", "init")

        def latest_ledger():
            out = {}
            for line in (repo / "ops" / "truth" / "ledger.jsonl").read_text(
                    encoding="utf-8").splitlines():
                if line.strip():
                    r = _json.loads(line)
                    out[r["id"]] = r
            return out

        # 视觉类：close 必须停在 awaiting_human，不能自称完成。
        add = truthctl(repo, "add", "ledger", "首屏按钮挤在一起",
                       extra_env={"KG_TRUTH_KIND": "visual"})
        if add.returncode != 0:
            raise AssertionError(f"ledger add 失败:\n{add.stdout}\n{add.stderr}")
        v_id = _json.loads((repo / "ops" / "truth" / "ledger.jsonl")
                           .read_text(encoding="utf-8").splitlines()[-1])["id"]
        cl = truthctl(repo, "close", v_id, "已调整间距",
                      extra_env={"KG_TRUTH_COMMIT": "abc1234"})
        if cl.returncode != 0:
            raise AssertionError(f"视觉类 close 失败:\n{cl.stdout}\n{cl.stderr}")
        rec = latest_ledger()[v_id]
        if rec.get("status") != "awaiting_human":
            raise AssertionError(
                f"视觉类 close 不该直接 done（应停在 awaiting_human）: {rec}")
        if rec.get("closed"):
            raise AssertionError(
                f"停等确认时不该写 closed 时间戳 —— 那等于宣称已完成: {rec}")
        if "等你确认" not in cl.stdout:
            raise AssertionError(f"close 输出没有告诉用户要做什么:\n{cl.stdout}")

        # 人看过了再翻：--confirm-human 才允许 done。
        cl2 = truthctl(repo, "close", v_id, "看过，可以", "--confirm-human")
        if cl2.returncode != 0:
            raise AssertionError(f"confirm-human close 失败:\n{cl2.stdout}\n{cl2.stderr}")
        rec2 = latest_ledger()[v_id]
        if rec2.get("status") != "done":
            raise AssertionError(f"人已确认后应翻成 done: {rec2}")
        if not rec2.get("closed"):
            raise AssertionError(f"确认完成后应写 closed 时间戳: {rec2}")

        # bug 类：有客观判据，收口必须直达 done，否则自动派发闭环断掉。
        add2 = truthctl(repo, "add", "ledger", "导出按钮报错",
                        extra_env={"KG_TRUTH_KIND": "bug"})
        if add2.returncode != 0:
            raise AssertionError(f"bug add 失败:\n{add2.stdout}\n{add2.stderr}")
        b_id = _json.loads((repo / "ops" / "truth" / "ledger.jsonl")
                           .read_text(encoding="utf-8").splitlines()[-1])["id"]
        cl3 = truthctl(repo, "close", b_id, "修好并跑过门禁",
                       extra_env={"KG_TRUTH_COMMIT": "def5678",
                                  "KG_TRUTH_EVIDENCE": "pytest -> exit 0"})
        if cl3.returncode != 0:
            raise AssertionError(f"bug close 失败:\n{cl3.stdout}\n{cl3.stderr}")
        rec3 = latest_ledger()[b_id]
        if rec3.get("status") != "done":
            raise AssertionError(
                f"机器可证的 bug 收口被误拦成 {rec3.get('status')}，"
                f"会打断 auto_exec 自动闭环: {rec3}")

        # 登记时就标了 needs_human 的，无论 kind 都要人签收。
        add3 = truthctl(repo, "add", "ledger", "上线前手动点一遍",
                        extra_env={"KG_TRUTH_KIND": "gate",
                                   "KG_TRUTH_NEEDS_HUMAN": "1"})
        if add3.returncode != 0:
            raise AssertionError(f"needs_human add 失败:\n{add3.stdout}\n{add3.stderr}")
        h_id = _json.loads((repo / "ops" / "truth" / "ledger.jsonl")
                           .read_text(encoding="utf-8").splitlines()[-1])["id"]
        cl4 = truthctl(repo, "close", h_id, "机器侧已就绪")
        if latest_ledger()[h_id].get("status") != "awaiting_human":
            raise AssertionError(
                f"标了 needs_human 的条目应停在 awaiting_human: {latest_ledger()[h_id]}")

        # next 里必须把「等你确认」单列，不能混进「优先处理」，
        # 否则 agent 会以为还有活要干，反复重做同一件事。
        nxt = truthctl(repo, "next")
        if nxt.returncode != 0:
            raise AssertionError(f"next 失败:\n{nxt.stdout}\n{nxt.stderr}")
        if "等你确认" not in nxt.stdout:
            raise AssertionError(f"next 没有单列等你确认的条目:\n{nxt.stdout}")

    print("selftest ok: 人判类收口停在 awaiting_human、人确认后才 done；"
          "机器可证的 bug 仍直达 done，自动派发闭环未被打断。")


def test_daemon_lock_identity():
    """锁里的 pid 被非守护进程复用时，不能把它当成活着的守护实例。"""
    if not shutil.which("ps"):
        print("selftest skip: 当前环境没有 ps，跳过守护锁身份回归。")
        return
    import importlib
    import central_daemon

    daemon = importlib.reload(central_daemon)
    with tempfile.TemporaryDirectory(prefix="codex-autopilot-lock-identity-") as tmp:
        runtime = Path(tmp)
        daemon.RUNTIME = runtime
        daemon.DAEMON_LOCK = runtime / "daemon.lock"
        sleep = subprocess.Popen(["sleep", "10"])
        try:
            daemon.DAEMON_LOCK.write_text(f"{sleep.pid} now\n", encoding="utf-8")
            if daemon._pid_is_daemon(sleep.pid):
                raise AssertionError(f"sleep 进程被误判为守护：pid={sleep.pid}")
            if daemon._lock_owner_alive():
                raise AssertionError(f"外来进程持有锁时被误判为活锁：pid={sleep.pid}")
            if not daemon.acquire_lock():
                raise AssertionError("陈旧外来锁没有被受控接管")
            if daemon.DAEMON_LOCK.read_text(encoding="utf-8").split()[0] != str(os.getpid()):
                raise AssertionError("接管后锁没有写回当前守护 pid")
        finally:
            sleep.terminate()
            sleep.wait(timeout=5)

    print("selftest ok: 守护锁复核 pid 命令行，外来进程复用不会被当成活锁。")


if __name__ == "__main__":
    test_disk_reap_reaps_stale_code_sign_clones()
    main()
    test_replan()
    test_resolve()
    test_resolve_gate_failure_surfaces_stderr()
    test_resolve_exec_parallel()
    test_collect_exec_keeps_reaping_after_nonlanding_failure()
    test_resolve_gate_fail_auto_retry()
    test_resolve_gate_fail_not_retried_same_cycle()
    test_resolve_candidate_scan_skips_marker_grep()
    test_scan_batches_branch_metadata()
    test_resolve_candidate_caches_branch_sizes()
    test_status_conflict_cache_is_read_only()
    test_resolve_orphan_container_is_adopted_not_blocked_forever()
    test_resolve_land_reports_exit_code_without_killing_caller()
    test_resolve_prepare_raises_controlled_error_not_sysexit()
    test_zero_file_branches_do_not_occupy_land_queue()
    test_failed_preflight_gate_branches_are_paused_not_landable()
    test_superseded_branches_are_settled_not_landable()
    test_convergence_adopts_unregistered_worktree()
    test_conflict_decision_hold_survives_existing_markers()
    test_resolve_waiting_human_hold_survives_dispatch()
    test_resolve_waiting_human_is_never_auto_dispatched()
    test_prune_keeps_open_resolve_hold()
    test_reset_trunk_truth_conflict()
    run([sys.executable, str(OPS / "test-push-remote-truth-conflict.py")],
        cwd=str(OPS.parent))
    # 2026-11-28 现场：本地路径远端把 main 挂在 worktree 上时，旧实现等到五次
    # push 失败才暴露，期间 merge/门禁/台账都已写。这条门禁要求写前 fail-closed，
    # 且裸远端与显式允许更新当前分支的配置不被误伤。
    run([sys.executable, str(OPS / "test-land-local-remote-worktree-guard.py")],
        cwd=str(OPS.parent))
    test_sync_trunk_truth_failclosed_non_truth()
    run([sys.executable, str(OPS / "test-tick-truth-sync-branch-guard.py")],
        cwd=str(OPS.parent))
    test_publish_lock_and_origin_containment()
    test_stale_lock_selfheals_and_never_deletes_others()
    test_daemon_lock_rejects_reused_pid()
    test_remote_benchmark_pollution_failclosed()
    test_control_state()
    test_project_auto_exec_default_is_off()
    test_installer()
    test_installer_requires_clean_source()
    test_installer_seeds_blank_project_history()
    test_installer_shell_portability()
    test_installer_first_install_daemon_is_explicit()
    test_daemon_project_binding()
    test_daemon_plist_repoints_on_upgrade()
    test_daemon_maintenance_mode_is_zero_touch()
    test_low_disk_gate_reaps_signature_clones()
    test_daemon_install_preserves_maintenance_mode()
    test_daemon_control_action()
    test_daemon_liveness_shared_judge()
    test_companion_contract()
    test_panel_contract()
    test_release_contract_includes_pm_briefing_and_acceptance_screenshots()
    test_public_beta_docs_match_release_tags()
    test_preview_check_contract()
    test_installed_copy_binding()
    test_binding_preflight_rejects_empty_shell()
    test_broken_binding_panel_contract()
    test_panel_first_screen()
    test_codex_native_bridge()
    test_native_socket_lstat()
    test_native_repair_probe()
    test_native_status_socket_missing_is_honest()
    test_native_section_grouping()
    test_native_thread_title_contract()
    test_native_call_budget()
    test_real_codex_app_server()
    test_verify_and_truth()
    test_prune_exec_blocked_landed_commit()
    test_auto_exec()
    test_project_autonomy()
    test_project_autonomy_result_sync()
    test_exec_model_balance_fallback()
    test_model_channel_identity_and_dead_channel_fallback()
    test_model_routes_are_user_facing_not_decorative()
    test_relaunch_never_reuses_dead_channel()
    test_exec_model_fallback_relaunch_is_async()
    test_parallel_exec_slots()
    test_disk_hold_withholds_worker_restart()
    test_disk_probe_refreshes_state_even_when_gate_stays_open()
    test_disk_admission_pass_refreshes_stale_state()
    test_worktree_admission_fails_closed_before_creation()
    test_git_gc_never_prunes_shared_partial_clone()
    test_proc_run_never_hangs_on_inherited_pipe()
    test_run_kgctl_streams_progress_live()
    test_context_packs_are_cached_and_budgeted()
    test_cycle_has_hard_budget()
    test_git_scan_timeout_fails_closed_not_open()
    test_exec_prompt_includes_patch_recovery()
    test_worker_alive_treats_zombie_as_dead()
    test_dead_pid_never_fabricates_worker_success()
    test_hydrate_drops_unverifiable_exec_slots()
    test_pressure_reap_gets_its_own_time_budget()
    test_pressure_reap_engages_even_when_regular_reaping_is_on()
    test_reap_pressure_threshold_never_below_admission_stop_line()
    test_disk_reap_pressure_threshold_follows_admission_resume_line()
    test_reap_scan_is_sliced_and_throttled()
    test_regenerable_tracked_restore_is_opt_in_and_lossless()
    test_strip_regenerable_duplicate_is_opt_in_and_lossless()
    test_strip_duplicate_decouples_from_tree_dirtiness()
    test_task_worktree_name_predicate_is_shared_and_complete()
    test_strip_regenerable_files_is_per_file_and_lossless()
    test_mcp_contract()
    test_closure_rate()
    test_product_eval()
    test_portable_serve_requires_token()
    test_budget_gate()
    test_daemon_lock_identity()
    test_compact_session_logs_is_lossless_and_under_pressure_only()
    test_rotation_streaming()
    test_human_verdict_close_gate()


def test_reap_ignores_untracked_machine_scratch():
    """回收器必须能穿透「未跟踪的机器残留」，但绝不动任何已跟踪内容。

    2026-10-27 实测：这台机器 244 个 worktree / 224 个判为 dirty，回收器连续
    几天每小时只能回收 0 个，磁盘反复被写爆、人只能反复清一轮。真正拦路的
    不是人的工作，而是每棵树下都有的机器残留 —— 任意一个就让 `git status`
    非空，于是 `worktree_removable` 永远返回 dirty：

        .kg-task-env            82 棵树（new-task.sh 的 121 字节端口配置）
        data/dev.db-shm/-wal    20 棵树（SQLite 的共享内存边车文件）
        frontend/.verify-tmp/   21 棵树（浏览器门禁的临时目录）

    这里锁住四条不变量：
      1. 默认 OFF：不给参数就一个字节都不删（既有调用方行为不变）；
      2. 打开后：只有「全部脏项都是未跟踪机器残留」时才清掉并放行回收；
      3. 只要有一个已跟踪改动，即使打开了也必须继续判 dirty；
      4. ops/truth/*.jsonl 这类「机器写的但已跟踪」的账本，永远不算残留。
    """
    import importlib
    import sys

    ops = Path(__file__).resolve().parent
    if str(ops) not in sys.path:
        sys.path.insert(0, str(ops))
    import workspace_guard
    importlib.reload(workspace_guard)

    with tempfile.TemporaryDirectory(prefix="codex-autopilot-scratch-") as tmp:
        base = Path(tmp)
        repo = base / "repo"
        repo.mkdir()
        git(repo, "init", "-q", "-b", "main")
        git(repo, "config", "user.email", "t@example.com")
        git(repo, "config", "user.name", "t")
        (repo / "ops" / "truth").mkdir(parents=True)
        (repo / "ops" / "truth" / "ledger.jsonl").write_text('{"id":"L-1"}\n')
        (repo / "src.txt").write_text("hi\n")
        git(repo, "add", "ops/truth/ledger.jsonl", "src.txt")
        git(repo, "commit", "-q", "-m", "seed")

        def make_wt(name):
            wt = base / name
            branch = f"codex/{name}"
            git(repo, "worktree", "add", "-q", "-b", branch, str(wt), "main")
            return wt, branch

        # --- 1. 只有未跟踪机器残留 ---
        wt1, br1 = make_wt("scratch-only")
        (wt1 / ".kg-task-env").write_text("KG_PORT_BASE=3700\n")
        (wt1 / "frontend" / ".verify-tmp").mkdir(parents=True, exist_ok=True)
        (wt1 / "frontend" / ".verify-tmp" / "h.mjs").write_text("// gate scratch\n")
        (wt1 / "data").mkdir(exist_ok=True)
        (wt1 / "data" / "dev.db-shm").write_text("sqlite shm\n")
        assert workspace_guard.status(wt1), "前置条件：这棵树应当先被判为脏"

        # 默认 OFF：必须原样保留，且仍判 dirty
        before = workspace_guard.worktree_removable(
            repo, wt1, br1, "main", commands="", backup_unique=False)
        assert before["ok"] is False and before["reason"] == "dirty", before
        assert (wt1 / ".kg-task-env").exists(), "默认必须一个字节都不删"

        # 打开后：可以回收，且残留被清掉
        after = workspace_guard.worktree_removable(
            repo, wt1, br1, "main", commands="", backup_unique=False,
            drop_scratch=True)
        assert after["ok"] is True, after
        assert after["reason"] == "scratch-only", after
        assert not (wt1 / ".kg-task-env").exists(), "残留应当被清掉"

        # --- 2. 有已跟踪改动：即使打开也必须拦住 ---
        wt2, br2 = make_wt("human-edit")
        (wt2 / ".kg-task-env").write_text("scratch\n")
        (wt2 / "src.txt").write_text("human wrote this\n")
        blocked = workspace_guard.worktree_removable(
            repo, wt2, br2, "main", commands="", backup_unique=False,
            drop_scratch=True)
        assert blocked["ok"] is False and blocked["reason"] == "dirty", blocked
        assert (wt2 / "src.txt").read_text() == "human wrote this\n", \
            "人的改动一个字都不能丢"

        # --- 3. 已跟踪的机器账本，不算残留 ---
        wt3, br3 = make_wt("tracked-ledger")
        (wt3 / "ops" / "truth" / "ledger.jsonl").write_text('{"id":"L-2"}\n')
        ledger_blocked = workspace_guard.worktree_removable(
            repo, wt3, br3, "main", commands="", backup_unique=False,
            drop_scratch=True)
        assert ledger_blocked["ok"] is False, ledger_blocked
        assert ledger_blocked["reason"] == "dirty", ledger_blocked
        assert '{"id":"L-2"}' in (wt3 / "ops" / "truth" / "ledger.jsonl").read_text()

        # --- 4. 白名单本身：已知残留命中，真实源码不命中 ---
        for good in (".kg-task-env", "data/dev.db-shm", "data/dev.db-wal",
                     "frontend/.verify-tmp/x.mjs", "ops/__pycache__/a.pyc"):
            assert workspace_guard.is_untracked_scratch(good), good
        for bad in ("src.txt", "frontend/src/App.tsx",
                    "ops/truth/ledger.jsonl", "ops/tasks/inbox.jsonl",
                    "backend/package.json", "docs/PROJECT_STATUS.md"):
            assert not workspace_guard.is_untracked_scratch(bad), bad

    print("selftest ok: 未跟踪机器残留可被回收穿透，已跟踪内容（含账本）一律拦住。")


def test_disk_reap_follows_installed_release():
    """每小时跑的磁盘回收器必须跟随当前安装版本，不能钉在化石副本上。

    2026-10-27 事故：`~/.codex-autopilot/ops/disk_reap.py` 里把运行时代码路径
    写死成 `~/plugins/codex-autopilot/ops`，那是装插件时留下的一份 ops/ 副本，
    2026-10-21 之后就冻结了 —— `install.sh` 每次发版只写
    `releases/<version>/ops/`，从不更新它。

    后果：`workspace_guard` 修好了回收判据、发了 44 个版本，这个每小时跑的
    回收器一直在跑 10-21 的旧判据，每小时回收 0 个 worktree，磁盘反复被写到
    4GB 告急，用户只能反复手工清一轮。用户的原话是「有没有一种干净机制能长期
    稳定跑」—— 机制一直是有的，但它执行的是化石代码。

    这里锁住两条：
      1. 回收器脚本进了仓库（不再只存在于 home 目录、无法评审无法回归）；
      2. 它的 ops 路径解析必须读 install-state / marketplace，而不是写死。
    """
    import sys

    ops = Path(__file__).resolve().parent
    reap = ops / "disk_reap.py"
    assert reap.exists(), "disk_reap.py 必须入库，否则它无法被评审和回归"

    src = reap.read_text(encoding="utf-8")
    assert "_resolve_ops" in src, "必须动态解析当前安装版本的 ops 目录"
    assert "install-state.json" in src, "必须读 install-state 记录的当前版本"
    assert "marketplace.json" in src, "install-state 读不到时要有 marketplace 兜底"
    # 旧的写死路径只能作为最后兜底出现，不能是唯一路径
    assert src.count("codex-autopilot/ops") >= 1

    # 端到端：把 install-state 指到一个有 central_daemon.py 的假版本，必须跟随过去
    import importlib.util
    import json
    with tempfile.TemporaryDirectory(prefix="codex-autopilot-ops-") as tmp:
        home = Path(tmp)
        rel = "plugins/codex-autopilot/releases/9.9.9-test"
        ver = home / rel / "ops"
        ver.mkdir(parents=True)
        (ver / "central_daemon.py").write_text("# fake\n")
        (ver / "workspace_guard.py").write_text("# fake\n")
        (home / "plugins/codex-autopilot/install-state.json").write_text(
            json.dumps({"version": "9.9.9-test", "source": f"./{rel}"}))
        spec = importlib.util.spec_from_file_location("disk_reap_probe", reap)
        mod = importlib.util.module_from_spec(spec)
        saved_home = Path.home

        class _FakeHome(type(home)):
            pass

        import pathlib
        orig = pathlib.Path.home
        try:
            pathlib.Path.home = classmethod(lambda cls: home)
            spec.loader.exec_module(mod)
            assert mod.OPS == ver, f"必须跟随 install-state，实际 {mod.OPS}"
        finally:
            pathlib.Path.home = orig

    print("selftest ok: 磁盘回收器跟随当前安装版本，且脚本本身已入库可回归。")

