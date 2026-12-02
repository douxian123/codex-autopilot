# 全量 PRD 逐项实现闭环审计

> 生成时间：2026-12-03T06:01:18+0800
> 权威源：`docs/PRODUCT_CONTRACT.md`、`docs/PRE_ACCEPTANCE_STANDARD.md`、`docs/closure_plan.json`、`ops/truth/*.jsonl`、当前 `pre_acceptance` 判定。

## 结论先行

- **不能宣称全量 PRD 100% 闭环生效。** 机器发布判据 5/5、九阶段施工计划全 done，只证明工程链和发布一致性；不等于逐项预验收通过、人工签收完成或现场可用。
- 产品契约共 32 条：产品级 13 条中第 1 条仍 unknown，工程级 10 条与 PM 质量 9 条在文本上勾选，但其中「通知用户前逐项预验收 pass」被当前 `pre_acceptance=unknown` 反证。
- 预验收字典共 113 条；当前纳入范围 113 条（未纳入 0 条），证据版本锚点 `6b42708f25e6ba88d9f12082eb5ccfbea1b5c125`，逐项证据文件 `ops/truth/pre_acceptance.jsonl` 存在（68 行），状态为 unknown：通过 0 条、unknown 113 条。未纳入项不能算通过。
- 验收台账按同 id 收敛：原始 387 行、唯一 id 310 条；状态计数 {"void": 46, "verified": 255, "todo": 8, "wip": 1}。人工待签 9 条，机器 open 0 条。
- 问题台账仍开：3 条；其中 L-0020 是「完整可对外顺畅产品」诉求，L-0021 是「面板真实运行和信息承载量」诉求，L-0019 是面板自然语言入口人工待确认。
- 官方 ChatGPT 登录 / 原生 remote-control 配对仍未闭环；当前主档是自有 API key，不能替用户切登录或重启常驻服务。小白用户首次现场试用仍 unknown，发布动作未拍板。

## 一、产品契约逐项比对

「契约勾选」是 PRD 文本状态；「当前闭环判定」以本轮权威源为准。两者冲突时，本报告按当前证据写未闭环。

| 编号 | 分组 | 契约预期 | 契约勾选 | 当前闭环判定 |
| --- | --- | --- | --- | --- |
| P01 | 6.1 产品级验收 | 小白用户只需安装一次、新开会话、输入一句话即可开始，不需要理解内部管家和分支；安装、加载和首次使用步骤由产品自己说明清楚。现场证据 unknown：`python3 ops/product_eval.py` 已验证装得上、跑得起来、服务对象对，但用户小范围试用和持续使用频次尚未发生。 | 否 | 未闭环：小白首次现场试用仍为 unknown |
| P02 | 6.1 产品级验收 | 面板能明确显示插件是否加载、当前绑定项目、正在做什么、下一步、需要用户做什么和最近完成什么；缺数据显示未知，不让用户自行排查内部日志。证据：`python3 ops/panel_logic_check.py`、`python3 ops/panel_render_check.py --no-shot`。 | 是 | 机器层达成；人工签收/现场层仍受全局缺口约束 |
| P03 | 6.1 产品级验收 | 当前面板只作为中间态 renderer，最终重设计面板必须消费同一份权威渲染契约，保留注意力顺序、状态语义、缺失数据策略和人工边界；视觉布局、组件、间距和动效可替换。证据：`python3 ops/test-panel-renderer-contract.py`、`python3 ops/panel_logic_check.py`；安装后的 release 根目录也运行同一门禁，覆盖 `plugin/ui/panel.html` 与 `ui/panel.html` 两种布局。 | 是 | 机器层达成；人工签收/现场层仍受全局缺口约束 |
| P04 | 6.1 产品级验收 | renderer contract 显式声明官方 UI 复用状态：当前为 `documented_not_componentized`，最终面板组件化并定稿前不得声称完成。证据：`docs/experience/panel-renderer-contract.json`、`python3 ops/test-panel-renderer-contract.py`、面板高级区的渲染契约投影。 | 是 | 机器层达成；人工签收/现场层仍受全局缺口约束 |
| P05 | 6.1 产品级验收 | 每个交付项都能从面板或原生输入框找到真实使用入口，并能验证“已生效”而不只是“已合并”。证据：`python3 ops/test-e2e-ten-real-inputs.py` 覆盖十条原话的入口、施工包、真实入口证据与关闭回写。 | 是 | 机器层达成；人工签收/现场层仍受全局缺口约束 |
| P06 | 6.1 产品级验收 | 用户不会被要求主动发现遗漏的入口、配置、服务启动、验收步骤或收口动作；系统要么自动完成，要么明确说明唯一必要的人工动作及其原因。证据：闭环施工包九字段门禁 `python3 ops/test-closure-package.py` 与产品评估。 | 是 | 机器层达成；人工签收/现场层仍受全局缺口约束 |
| P07 | 6.1 产品级验收 | 同一窗口混合多个项目时不会把输入全部落进默认账本；无法判断时明确等待路由。证据：`python3 ops/test-project-router.py`、`python3 ops/test-request-context.py`。 | 是 | 机器层达成；人工签收/现场层仍受全局缺口约束 |
| P08 | 6.1 产品级验收 | 用户说过的已确认约束能在后续相关任务中被召回，并且只召回必要上下文。证据：`python3 ops/test-context-archive.py`、`python3 ops/test-cost-discipline.py` 与上下文缓存策略。 | 是 | 机器层达成；人工签收/现场层仍受全局缺口约束 |
| P09 | 6.1 产品级验收 | 新能力在施工前完成必要的竞品/开源研究，并留下可复核来源和 adopt/adapt/build/defer/reject 决策。证据：`python3 ops/test-pm-research-decision.py`，研究原则见 `docs/OPENSOURCE_RESEARCH.md`。 | 是 | 机器层达成；人工签收/现场层仍受全局缺口约束 |
| P10 | 6.1 产品级验收 | PM 能在实现后根据新证据重新规划，而不是让错误路线继续消耗资源。证据：`python3 ops/test-prd-evolution.py` 覆盖修订候选、决策、高影响未决项挡 execute。 | 是 | 机器层达成；人工签收/现场层仍受全局缺口约束 |
| P11 | 6.1 产品级验收 | 用户新反馈会生成 PRD 修订候选；采用/适配会同步更新 `docs/PRODUCT_CONTRACT.md`，不确定项会回到用户，不会伪装成已确认需求。证据：`python3 ops/test-prd-evolution.py`。 | 是 | 机器层达成；人工签收/现场层仍受全局缺口约束 |
| P12 | 6.1 产品级验收 | 项目可在授权范围内持续推进；遇到方向、删除、发布、权限和人工验收边界会停下并说明原因。证据：`python3 ops/test-e2e-ten-real-inputs.py` 与 `python3 ops/selftest.py` 的授权、人工边界与预算门禁。 | 是 | 机器层达成；人工签收/现场层仍受全局缺口约束 |
| P13 | 6.1 产品级验收 | 用户最终看到的是产品结果和证据，不是 worker、lease、heartbeat 或 daemon 轮次噪音。证据：面板首屏契约与 `python3 ops/panel_logic_check.py`。 | 是 | 机器层达成；人工签收/现场层仍受全局缺口约束 |
| E01 | 6.2 工程级验收 | 统一入口、路由、账本、Context Pack、PM gate、执行、验证、合并和面板有可运行门禁。证据：`python3 ops/selftest.py`、`python3 ops/test-gate-registration.py`，88 条门禁全部登记。 | 是 | 机器层达成；人工签收/现场层仍受全局缺口约束 |
| E02 | 6.2 工程级验收 | 研究采用策略与渲染契约随不可变 release 一起发布，并在安装后的 release 根目录可校验。证据：`install.sh` staging 必需文件断言、`python3 ops/test-research-adoption.py`、`python3 ops/test-panel-renderer-contract.py`。 | 是 | 机器层达成；人工签收/现场层仍受全局缺口约束 |
| E03 | 6.2 工程级验收 | 每项“已完成”都对应真实命令、cwd、退出码、提交或现场证据。证据：`python3 ops/test-acceptance-close-reopen.py` 与 `python3 ops/selftest.py` 的验收证据门禁。 | 是 | 机器层达成；人工签收/现场层仍受全局缺口约束 |
| E04 | 6.2 工程级验收 | 独立 worktree、冲突预检、文件重叠排队、失败保留和 ancestry 校验全部成立。证据：`python3 ops/selftest.py` 的 land、resolve、worktree、ancestry 回归。 | 是 | 机器层达成；人工签收/现场层仍受全局缺口约束 |
| E05 | 6.2 工程级验收 | append-only 台账不会因并发 land、陈旧状态或重复事件覆盖有效历史。证据：`python3 ops/test-mirror-truth-jsonl-union.py`、`python3 ops/test-truth-sync-index-lock.py`。 | 是 | 机器层达成；人工签收/现场层仍受全局缺口约束 |
| E06 | 6.2 工程级验收 | 项目自主运行具备暂停、等待人工、预算熔断、重试上限、空转检测和恢复路径。证据：`python3 ops/selftest.py` 的预算、worker、恢复与人工边界回归。 | 是 | 机器层达成；人工签收/现场层仍受全局缺口约束 |
| E07 | 6.2 工程级验收 | 面板缺数据时显示 `unknown` 或明确缺失，不把缺失写成 0、正常或完成。证据：`python3 ops/panel_logic_check.py`、`python3 ops/panel_render_check.py --no-shot`。 | 是 | 机器层达成；人工签收/现场层仍受全局缺口约束 |
| E08 | 6.2 工程级验收 | 原生直连缺桌面控制 socket 时，面板显示「只读历史，不能派活」，不误报「Codex 未运行」或「已连通可派活」。证据：`python3 ops/panel_logic_check.py` 覆盖 socket 缺失断言，`python3 -u ops/selftest.py` 覆盖三种状态文案；release 根目录运行 `AUTOPILOT_CHROMIUM=<headless-shell> python3 ops/panel_render_check.py --no-shot` 全部通过。 | 是 | 机器层达成；人工签收/现场层仍受全局缺口约束 |
| E09 | 6.2 工程级验收 | 安装态与已生成 release 分开表述：生成 release 不等于现场已安装；当前安装版本以 `install-state.json` / `codex plugin list --json` 为准。证据：2026-11-22 现场 `~/plugins/codex-autopilot/install-state.json` 为 `0.6.0-preview.119`，`codex plugin list` 显示同版本已安装启用，发版后应以安装态文件复查。 | 是 | 机器层达成；人工签收/现场层仍受全局缺口约束 |
| E10 | 6.2 工程级验收 | 原生直连缺控制 socket 时，显式「原生自检」会启动官方 `codex app-server daemon start` 并复验，不杀桌面端、不改 provider、不把命令退出码当成连接成功。证据：`python3 ops/codex_native.py probe --repair`、`python3 ops/panel_logic_check.py`、`python3 -u ops/selftest.py`。 | 是 | 机器层达成；人工签收/现场层仍受全局缺口约束 |
| M01 | 6.3 PM 质量验收 | 每个高风险或高新颖度需求都有研究记录、来源分层、许可证/维护信号和决策理由。证据：`python3 ops/test-pm-research-decision.py`、`docs/OPENSOURCE_RESEARCH.md`。 | 是 | 机器层达成；人工签收/现场层仍受全局缺口约束 |
| M02 | 6.3 PM 质量验收 | 自研项能说明为什么没有采用成熟轮子，且范围不超出差异化目标。证据：产品契约第 1 节与第 7 节的竞品吸收边界，以及 PM 研究决策门禁。 | 是 | 机器层达成；人工签收/现场层仍受全局缺口约束 |
| M03 | 6.3 PM 质量验收 | 施工项有依赖图、文件占地和冲突关系；重复工作不会并行覆盖。证据：`python3 ops/test-pm-closure-loop.py`、`python3 ops/selftest.py` 的 overlap 与 worker 门禁。 | 是 | 机器层达成；人工签收/现场层仍受全局缺口约束 |
| M04 | 6.3 PM 质量验收 | 验收项能从用户预期推导，机器项和人工项分开；机器先验收，人工只处理剩余判断。证据：`python3 ops/test-acceptance-criteria.py`、`python3 ops/test-acceptance-selfcheck.py`。 | 是 | 机器层达成；人工签收/现场层仍受全局缺口约束 |
| M05 | 6.3 PM 质量验收 | 验收管家在通知用户前必须完成产品级预验收：工程与后端、真实前端视觉/交互、小白可理解性、PRD 与用户预期对齐、证据审计五类基础检查，以及动态范围选中的安全、发布、AI 输出专项检查逐条 `pass`；任一失败、`unknown` 或未映射风险都先返修/补证据，不进入用户验收台。证据：`docs/PRE_ACCEPTANCE_STANDARD.md`、`python3 ops/test-pre-acceptance.py`、`python3 ops/test-specialized-acceptance-executors.py`、面板 `交付前自检` 区块。 | 是 | 当前反证：pre_acceptance=unknown，逐项证据 68 行、通过 0 条，不能按勾选认定闭环 |
| M06 | 6.3 PM 质量验收 | 产品结果不达标时，即使代码和测试通过，PM 也不能关闭项目。证据：`python3 ops/test-closure-package.py` 的真实入口证据闸门与主线的 outcome review 约定。 | 是 | 机器层达成；人工签收/现场层仍受全局缺口约束 |
| M07 | 6.3 PM 质量验收 | 每轮收口都有 outcome review：继续、修实现、重新研究、重新规划、等待用户或关闭。证据：`docs/OPENSOURCE_RESEARCH.md` 的路线内化说明与 `python3 ops/test-prd-evolution.py` 的决策闸。 | 是 | 机器层达成；人工签收/现场层仍受全局缺口约束 |
| M08 | 6.3 PM 质量验收 | PRD 修订台账有候选、决策、证据和 PRD 更新状态；高影响未决项会挡住 execute。证据：`python3 ops/test-prd-evolution.py`。 | 是 | 机器层达成；人工签收/现场层仍受全局缺口约束 |
| M09 | 6.3 PM 质量验收 | 每个关闭项都有闭环施工包和最终使用验收记录；不能只凭代码提交、机器绿灯或合并状态关闭。证据：`python3 ops/test-closure-package.py`、`python3 ops/test-e2e-ten-real-inputs.py`。 | 是 | 机器层达成；人工签收/现场层仍受全局缺口约束 |

## 二、九阶段施工计划逐项比对

九阶段 `status=done` 只证明计划内门禁在计划完成时通过。阶段 done 不覆盖后续新增的预验收逐项证据缺口、人工签收和发布动作。

| 阶段 | 标题 | 计划状态 | 门禁 | 当前判定 |
| --- | --- | --- | --- | --- |
| steward_contract | 职责契约总表 | done | python3 ops/test-steward-contract.py | 工程层 done；不覆盖逐项预验收/人工签收/发布 |
| release_foundation | 发布地基一致性 | done | python3 ops/product_eval.py --selftest && python3 ops/product_eval.py | 工程层 done；不覆盖逐项预验收/人工签收/发布 |
| context_archive | 上下文档案可查看可确认 | done | python3 ops/test-context-archive.py && python3 ops/panel_logic_check.py && python3 ops/panel_render_check.py --no-shot | 工程层 done；不覆盖逐项预验收/人工签收/发布 |
| pm_loop | PM 施工闭环 | done | python3 ops/test-pm-closure-loop.py && python3 ops/test-pm-briefing.py && python3 ops/panel_logic_check.py && python3 ops/panel_render_check.py --no-shot | 工程层 done；不覆盖逐项预验收/人工签收/发布 |
| acceptance_loop | 验收闭环 | done | python3 ops/test-acceptance-criteria.py && python3 ops/test-acceptance-close-reopen.py && python3 ops/test-acceptance-selfcheck.py && python3 ops/test-pre-acceptance.py && python3 ops/test-acceptance-screenshot.py && python3 ops/product_eval.py | 工程层 done；不覆盖逐项预验收/人工签收/发布 |
| runtime_loop | 执行与运行闭环 | done | python3 ops/test-worker-lifecycle.py && python3 ops/test-exec-lifecycle.py && python3 ops/test-wake-resume.py | 工程层 done；不覆盖逐项预验收/人工签收/发布 |
| status_health_exit | 状态管家与全局健康出口 | done | python3 ops/test-harness-health-on-panel.py && python3 ops/test-harness-tune.py && python3 ops/test-project-health.py && python3 ops/test-runtime-freshness.py | 工程层 done；不覆盖逐项预验收/人工签收/发布 |
| panel_layering | 面板信息分层 | done | python3 ops/panel_logic_check.py && python3 ops/panel_render_check.py | 工程层 done；不覆盖逐项预验收/人工签收/发布 |
| e2e_closure | 十条真实需求端到端击穿 | done | python3 ops/test-e2e-ten-real-inputs.py && python3 ops/selftest.py && python3 ops/product_eval.py | 工程层 done；不覆盖逐项预验收/人工签收/发布 |

## 三、预验收字典 113 条逐项判定

当前 `pre_acceptance.evaluate()`（全量 113 条，expected_version=`6b42708f25e6ba88d9f12082eb5ccfbea1b5c125`）：status=`unknown`，label=`验收管家：有逐项缺证据或未判定，不通知你验收`，纳入 113 条，selected categories=engineering, frontend, comprehension, alignment, evidence, security, deployment, ai_output。专项类别已纳入同一版本判定；未取得对应证据的项仍按 unknown 处理。

逐项统计：{"total_dictionary": 113, "selected": 113, "not_selected": 0, "selected_states": {"unknown": 113}}

按责任类型汇总：

| 责任类型 | 总数 | 通过 | 未知 | 失败 | 不适用 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 机器门禁 | 15 | 0 | 15 | 0 | 0 |
| 机器门禁（真实浏览器） | 34 | 0 | 34 | 0 | 0 |
| 真人走查 | 15 | 0 | 15 | 0 | 0 |
| 产品负责人对齐 | 14 | 0 | 14 | 0 | 0 |
| 机器门禁（证据审计） | 14 | 0 | 14 | 0 | 0 |
| 安全专项 | 7 | 0 | 7 | 0 | 0 |
| 发布专项 / 发布授权 | 7 | 0 | 7 | 0 | 0 |
| AI 专项 | 7 | 0 | 7 | 0 | 0 |

### engineering

| 编号 | 预期 | 验收方法 | 当前实现/证据 | 必需证据 | 缺失证据 | 当前状态 | 责任类型 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| ENG-001 | 需求、范围和完成定义已锁定 | 工程与后端 | 当前版本无逐项证据 | command, result, version | command, result, version | 未知（证据不足） | 机器门禁 |
| ENG-002 | 实现已落盘且能从当前提交定位 | 工程与后端 | 当前版本无逐项证据 | command, result, version | command, result, version | 未知（证据不足） | 机器门禁 |
| ENG-003 | 编译或类型检查通过 | 工程与后端 | 当前版本无逐项证据 | command, result, version | command, result, version | 未知（证据不足） | 机器门禁 |
| ENG-004 | 相关单元测试通过 | 工程与后端 | 当前版本无逐项证据；总闸真实执行并通过，相关测试已跑；旧证据：command, result, version | command, result, version | version_mismatch | 未知（证据不足） | 机器门禁 |
| ENG-005 | 相关集成测试通过 | 工程与后端 | 当前版本无逐项证据；十条真实输入端到端：集成、写入回读、唤醒幂等；旧证据：command, result, version | command, result, version | version_mismatch | 未知（证据不足） | 机器门禁 |
| ENG-006 | 真实入口可达 | 工程与后端 | 当前版本无逐项证据 | command, result, version | command, result, version | 未知（证据不足） | 机器门禁 |
| ENG-007 | 成功路径真实可用 | 工程与后端 | 当前版本无逐项证据 | command, result, version | command, result, version | 未知（证据不足） | 机器门禁 |
| ENG-008 | 错误路径有明确结果 | 工程与后端 | 当前版本无逐项证据 | command, result, version | command, result, version | 未知（证据不足） | 机器门禁 |
| ENG-009 | 数据写入后可真实回读 | 工程与后端 | 当前版本无逐项证据；十条真实输入端到端：集成、写入回读、唤醒幂等；旧证据：command, result, version | command, result, version | version_mismatch | 未知（证据不足） | 机器门禁 |
| ENG-010 | 权限边界正确 | 工程与后端 | 当前版本无逐项证据 | command, result, version | command, result, version | 未知（证据不足） | 机器门禁 |
| ENG-011 | 重试行为可控且幂等 | 工程与后端 | 当前版本无逐项证据；十条真实输入端到端：集成、写入回读、唤醒幂等；旧证据：command, result, version | command, result, version | version_mismatch | 未知（证据不足） | 机器门禁 |
| ENG-012 | 停止或回滚路径可用 | 工程与后端 | 当前版本无逐项证据 | command, result, version | command, result, version | 未知（证据不足） | 机器门禁 |
| ENG-013 | 并发冲突不会覆盖用户修改 | 工程与后端 | 当前版本无逐项证据 | command, result, version | command, result, version | 未知（证据不足） | 机器门禁 |
| ENG-014 | 不会影响用户当前工作进程 | 工程与后端 | 当前版本无逐项证据 | command, result, version | command, result, version | 未知（证据不足） | 机器门禁 |
| ENG-015 | 证据包含版本、命令、cwd和退出码 | 工程与后端 | 当前版本无逐项证据；采集器把真实命令结果逐项写入台账，含版本、命令、cwd 和退出码；旧证据：command, result, version | command, result, version | version_mismatch | 未知（证据不足） | 机器门禁 |

### frontend

| 编号 | 预期 | 验收方法 | 当前实现/证据 | 必需证据 | 缺失证据 | 当前状态 | 责任类型 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| FE-001 | 真实首屏加载完成 | 真实浏览器 | 当前版本无逐项证据；真实 Chrome CDP 首屏、布局、pageerror、console error 和失败请求检查；60/60 断言，截图 4 张，零浏览器错误；旧证据：browser_assertion, screenshot, console_clean, version | browser_assertion, screenshot, console_clean, version | version_mismatch | 未知（证据不足） | 机器门禁（真实浏览器） |
| FE-002 | 页面展示真实数据而非fixture | 真实浏览器 | 当前版本无逐项证据 | browser_assertion, screenshot, console_clean, version | browser_assertion, console_clean, screenshot, version | 未知（证据不足） | 机器门禁（真实浏览器） |
| FE-003 | 桌面首屏无遮挡和裁切 | 真实浏览器 | 当前版本无逐项证据；真实 Chrome CDP 首屏、布局、pageerror、console error 和失败请求检查；60/60 断言，截图 4 张，零浏览器错误；旧证据：browser_assertion, screenshot, console_clean, version | browser_assertion, screenshot, console_clean, version | version_mismatch | 未知（证据不足） | 机器门禁（真实浏览器） |
| FE-004 | 窄屏无横向溢出 | 真实浏览器 | 当前版本无逐项证据；真实 Chrome CDP 首屏、布局、pageerror、console error 和失败请求检查；60/60 断言，截图 4 张，零浏览器错误；旧证据：browser_assertion, screenshot, console_clean, version | browser_assertion, screenshot, console_clean, version | version_mismatch | 未知（证据不足） | 机器门禁（真实浏览器） |
| FE-005 | 文本完整落在父容器内 | 真实浏览器 | 当前版本无逐项证据 | browser_assertion, screenshot, console_clean, version | browser_assertion, console_clean, screenshot, version | 未知（证据不足） | 机器门禁（真实浏览器） |
| FE-006 | 动态内容不会造成布局跳动 | 真实浏览器 | 当前版本无逐项证据 | browser_assertion, screenshot, console_clean, version | browser_assertion, console_clean, screenshot, version | 未知（证据不足） | 机器门禁（真实浏览器） |
| FE-007 | 视觉层级符合用户注意力顺序 | 真实浏览器 | 当前版本无逐项证据 | browser_assertion, screenshot, console_clean, version | browser_assertion, console_clean, screenshot, version | 未知（证据不足） | 机器门禁（真实浏览器） |
| FE-008 | 字号、行高和间距可读 | 真实浏览器 | 当前版本无逐项证据 | browser_assertion, screenshot, console_clean, version | browser_assertion, console_clean, screenshot, version | 未知（证据不足） | 机器门禁（真实浏览器） |
| FE-009 | 色彩对比度和状态表达合格 | 真实浏览器 | 当前版本无逐项证据 | browser_assertion, screenshot, console_clean, version | browser_assertion, console_clean, screenshot, version | 未知（证据不足） | 机器门禁（真实浏览器） |
| FE-010 | 圆角、边界和密度符合设计系统 | 真实浏览器 | 当前版本无逐项证据 | browser_assertion, screenshot, console_clean, version | browser_assertion, console_clean, screenshot, version | 未知（证据不足） | 机器门禁（真实浏览器） |
| FE-011 | 首屏不展示worker、lease、heartbeat等工程噪音 | 真实浏览器 | 当前版本无逐项证据 | browser_assertion, screenshot, console_clean, version | browser_assertion, console_clean, screenshot, version | 未知（证据不足） | 机器门禁（真实浏览器） |
| FE-012 | 关键结果和操作容易找到 | 真实浏览器 | 当前版本无逐项证据 | browser_assertion, screenshot, console_clean, version | browser_assertion, console_clean, screenshot, version | 未知（证据不足） | 机器门禁（真实浏览器） |
| FE-013 | 空态说明当前状态和下一步 | 真实浏览器 | 当前版本无逐项证据 | browser_assertion, screenshot, console_clean, version | browser_assertion, console_clean, screenshot, version | 未知（证据不足） | 机器门禁（真实浏览器） |
| FE-014 | 错误态说明原因和恢复路径 | 真实浏览器 | 当前版本无逐项证据 | browser_assertion, screenshot, console_clean, version | browser_assertion, console_clean, screenshot, version | 未知（证据不足） | 机器门禁（真实浏览器） |
| FE-015 | 成功态有明确反馈 | 真实浏览器 | 当前版本无逐项证据 | browser_assertion, screenshot, console_clean, version | browser_assertion, console_clean, screenshot, version | 未知（证据不足） | 机器门禁（真实浏览器） |
| FE-016 | loading不会遮挡或无限等待 | 真实浏览器 | 当前版本无逐项证据 | browser_assertion, screenshot, console_clean, version | browser_assertion, console_clean, screenshot, version | 未知（证据不足） | 机器门禁（真实浏览器） |
| FE-017 | 禁用态不会误导为可操作 | 真实浏览器 | 当前版本无逐项证据 | browser_assertion, screenshot, console_clean, version | browser_assertion, console_clean, screenshot, version | 未知（证据不足） | 机器门禁（真实浏览器） |
| FE-018 | hover、focus、active、disabled完整 | 真实浏览器 | 当前版本无逐项证据 | browser_assertion, screenshot, console_clean, version | browser_assertion, console_clean, screenshot, version | 未知（证据不足） | 机器门禁（真实浏览器） |
| FE-019 | 键盘Tab顺序和Escape行为正常 | 真实浏览器 | 当前版本无逐项证据 | browser_assertion, screenshot, console_clean, version | browser_assertion, console_clean, screenshot, version | 未知（证据不足） | 机器门禁（真实浏览器） |
| FE-020 | reduced motion不会破坏体验 | 真实浏览器 | 当前版本无逐项证据 | browser_assertion, screenshot, console_clean, version | browser_assertion, console_clean, screenshot, version | 未知（证据不足） | 机器门禁（真实浏览器） |
| FE-021 | 关键按钮真实可点击 | 真实浏览器 | 当前版本无逐项证据 | browser_assertion, screenshot, console_clean, version | browser_assertion, console_clean, screenshot, version | 未知（证据不足） | 机器门禁（真实浏览器） |
| FE-022 | 输入、菜单、弹窗和跳转真实闭环 | 真实浏览器 | 当前版本无逐项证据 | browser_assertion, screenshot, console_clean, version | browser_assertion, console_clean, screenshot, version | 未知（证据不足） | 机器门禁（真实浏览器） |
| FE-023 | 刷新后状态保持 | 真实浏览器 | 当前版本无逐项证据 | browser_assertion, screenshot, console_clean, version | browser_assertion, console_clean, screenshot, version | 未知（证据不足） | 机器门禁（真实浏览器） |
| FE-024 | 后退或重新打开状态正确 | 真实浏览器 | 当前版本无逐项证据 | browser_assertion, screenshot, console_clean, version | browser_assertion, console_clean, screenshot, version | 未知（证据不足） | 机器门禁（真实浏览器） |
| FE-025 | pageerror为零 | 真实浏览器 | 当前版本无逐项证据；真实 Chrome CDP 首屏、布局、pageerror、console error 和失败请求检查；60/60 断言，截图 4 张，零浏览器错误；旧证据：browser_assertion, screenshot, console_clean, version | browser_assertion, screenshot, console_clean, version | version_mismatch | 未知（证据不足） | 机器门禁（真实浏览器） |
| FE-026 | console error为零 | 真实浏览器 | 当前版本无逐项证据；真实 Chrome CDP 首屏、布局、pageerror、console error 和失败请求检查；60/60 断言，截图 4 张，零浏览器错误；旧证据：browser_assertion, screenshot, console_clean, version | browser_assertion, screenshot, console_clean, version | version_mismatch | 未知（证据不足） | 机器门禁（真实浏览器） |
| FE-027 | 关键API无未处理4xx或5xx | 真实浏览器 | 当前版本无逐项证据 | browser_assertion, screenshot, console_clean, version | browser_assertion, console_clean, screenshot, version | 未知（证据不足） | 机器门禁（真实浏览器） |
| FE-028 | 页面结果与后端状态一致 | 真实浏览器 | 当前版本无逐项证据 | browser_assertion, screenshot, console_clean, version | browser_assertion, console_clean, screenshot, version | 未知（证据不足） | 机器门禁（真实浏览器） |
| FE-029 | 截图覆盖默认态和关键状态 | 真实浏览器 | 当前版本无逐项证据 | browser_assertion, screenshot, console_clean, version | browser_assertion, console_clean, screenshot, version | 未知（证据不足） | 机器门禁（真实浏览器） |
| FE-030 | 截图能让小白定位复核动作 | 真实浏览器 | 当前版本无逐项证据 | browser_assertion, screenshot, console_clean, version | browser_assertion, console_clean, screenshot, version | 未知（证据不足） | 机器门禁（真实浏览器） |
| FE-031 | 重要状态不只靠颜色表达 | 真实浏览器 | 当前版本无逐项证据 | browser_assertion, screenshot, console_clean, version | browser_assertion, console_clean, screenshot, version | 未知（证据不足） | 机器门禁（真实浏览器） |
| FE-032 | 页面职责和入口不重复 | 真实浏览器 | 当前版本无逐项证据 | browser_assertion, screenshot, console_clean, version | browser_assertion, console_clean, screenshot, version | 未知（证据不足） | 机器门禁（真实浏览器） |
| FE-033 | 信息密度适合重复工作 | 真实浏览器 | 当前版本无逐项证据 | browser_assertion, screenshot, console_clean, version | browser_assertion, console_clean, screenshot, version | 未知（证据不足） | 机器门禁（真实浏览器） |
| FE-034 | 没有明显视觉噪音和空转动效 | 真实浏览器 | 当前版本无逐项证据 | browser_assertion, screenshot, console_clean, version | browser_assertion, console_clean, screenshot, version | 未知（证据不足） | 机器门禁（真实浏览器） |

### comprehension

| 编号 | 预期 | 验收方法 | 当前实现/证据 | 必需证据 | 缺失证据 | 当前状态 | 责任类型 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| UX-001 | 第一次用户能说出当前状态 | 小白用户走查 | 当前版本无逐项证据 | user_walkthrough, screenshot, plain_language | plain_language, screenshot, user_walkthrough | 未知（证据不足） | 真人走查 |
| UX-002 | 第一次用户能说出系统完成了什么 | 小白用户走查 | 当前版本无逐项证据 | user_walkthrough, screenshot, plain_language | plain_language, screenshot, user_walkthrough | 未知（证据不足） | 真人走查 |
| UX-003 | 第一次用户能说出下一步 | 小白用户走查 | 当前版本无逐项证据 | user_walkthrough, screenshot, plain_language | plain_language, screenshot, user_walkthrough | 未知（证据不足） | 真人走查 |
| UX-004 | 第一次用户知道是否需要介入 | 小白用户走查 | 当前版本无逐项证据 | user_walkthrough, screenshot, plain_language | plain_language, screenshot, user_walkthrough | 未知（证据不足） | 真人走查 |
| UX-005 | 首屏不要求用户理解内部术语 | 小白用户走查 | 当前版本无逐项证据 | user_walkthrough, screenshot, plain_language | plain_language, screenshot, user_walkthrough | 未知（证据不足） | 真人走查 |
| UX-006 | 不需要读代码或日志才能使用 | 小白用户走查 | 当前版本无逐项证据 | user_walkthrough, screenshot, plain_language | plain_language, screenshot, user_walkthrough | 未知（证据不足） | 真人走查 |
| UX-007 | 入口命名符合用户心智 | 小白用户走查 | 当前版本无逐项证据 | user_walkthrough, screenshot, plain_language | plain_language, screenshot, user_walkthrough | 未知（证据不足） | 真人走查 |
| UX-008 | 首次路径能按步骤完成 | 小白用户走查 | 当前版本无逐项证据 | user_walkthrough, screenshot, plain_language | plain_language, screenshot, user_walkthrough | 未知（证据不足） | 真人走查 |
| UX-009 | 关键错误能自助恢复或明确求助 | 小白用户走查 | 当前版本无逐项证据 | user_walkthrough, screenshot, plain_language | plain_language, screenshot, user_walkthrough | 未知（证据不足） | 真人走查 |
| UX-010 | 用户不会误以为机器替他完成了人工判断 | 小白用户走查 | 当前版本无逐项证据 | user_walkthrough, screenshot, plain_language | plain_language, screenshot, user_walkthrough | 未知（证据不足） | 真人走查 |
| UX-011 | 截图和实际页面一致 | 小白用户走查 | 当前版本无逐项证据 | user_walkthrough, screenshot, plain_language | plain_language, screenshot, user_walkthrough | 未知（证据不足） | 真人走查 |
| UX-012 | 能区分完成、进行中、待确认和失败 | 小白用户走查 | 当前版本无逐项证据 | user_walkthrough, screenshot, plain_language | plain_language, screenshot, user_walkthrough | 未知（证据不足） | 真人走查 |
| UX-013 | 重要信息位于首屏注意力区域 | 小白用户走查 | 当前版本无逐项证据 | user_walkthrough, screenshot, plain_language | plain_language, screenshot, user_walkthrough | 未知（证据不足） | 真人走查 |
| UX-014 | 次要信息不会抢主任务注意力 | 小白用户走查 | 当前版本无逐项证据 | user_walkthrough, screenshot, plain_language | plain_language, screenshot, user_walkthrough | 未知（证据不足） | 真人走查 |
| UX-015 | 说明面向用户而非内部实现 | 小白用户走查 | 当前版本无逐项证据 | user_walkthrough, screenshot, plain_language | plain_language, screenshot, user_walkthrough | 未知（证据不足） | 真人走查 |

### alignment

| 编号 | 预期 | 验收方法 | 当前实现/证据 | 必需证据 | 缺失证据 | 当前状态 | 责任类型 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| PRD-001 | 当前PRD版本明确 | 产品对齐审查 | 当前版本无逐项证据 | prd, decision, traceability | decision, prd, traceability | 未知（证据不足） | 产品负责人对齐 |
| PRD-002 | 需求原话和来源可追溯 | 产品对齐审查 | 当前版本无逐项证据 | prd, decision, traceability | decision, prd, traceability | 未知（证据不足） | 产品负责人对齐 |
| PRD-003 | 已确认约束已加载 | 产品对齐审查 | 当前版本无逐项证据 | prd, decision, traceability | decision, prd, traceability | 未知（证据不足） | 产品负责人对齐 |
| PRD-004 | 相关用户反馈已处理或标记不适用 | 产品对齐审查 | 当前版本无逐项证据 | prd, decision, traceability | decision, prd, traceability | 未知（证据不足） | 产品负责人对齐 |
| PRD-005 | 验收标准已确认 | 产品对齐审查 | 当前版本无逐项证据 | prd, decision, traceability | decision, prd, traceability | 未知（证据不足） | 产品负责人对齐 |
| PRD-006 | 非目标已明确 | 产品对齐审查 | 当前版本无逐项证据 | prd, decision, traceability | decision, prd, traceability | 未知（证据不足） | 产品负责人对齐 |
| PRD-007 | 新能力已完成竞品或开源研究 | 产品对齐审查 | 当前版本无逐项证据 | prd, decision, traceability | decision, prd, traceability | 未知（证据不足） | 产品负责人对齐 |
| PRD-008 | adopt、adapt、build、defer或reject决策已记录 | 产品对齐审查 | 当前版本无逐项证据 | prd, decision, traceability | decision, prd, traceability | 未知（证据不足） | 产品负责人对齐 |
| PRD-009 | 不确定项保持unknown或进入ask_user | 产品对齐审查 | 当前版本无逐项证据 | prd, decision, traceability | decision, prd, traceability | 未知（证据不足） | 产品负责人对齐 |
| PRD-010 | 实现路线与产品目标一致 | 产品对齐审查 | 当前版本无逐项证据 | prd, decision, traceability | decision, prd, traceability | 未知（证据不足） | 产品负责人对齐 |
| PRD-011 | 结果回写产品状态 | 产品对齐审查 | 当前版本无逐项证据 | prd, decision, traceability | decision, prd, traceability | 未知（证据不足） | 产品负责人对齐 |
| PRD-012 | 需求变化生成PRD修订候选 | 产品对齐审查 | 当前版本无逐项证据 | prd, decision, traceability | decision, prd, traceability | 未知（证据不足） | 产品负责人对齐 |
| PRD-013 | 没有证据的产品结论不写成完成 | 产品对齐审查 | 当前版本无逐项证据 | prd, decision, traceability | decision, prd, traceability | 未知（证据不足） | 产品负责人对齐 |
| PRD-014 | 质量问题生成返修或重规划项 | 产品对齐审查 | 当前版本无逐项证据 | prd, decision, traceability | decision, prd, traceability | 未知（证据不足） | 产品负责人对齐 |

### evidence

| 编号 | 预期 | 验收方法 | 当前实现/证据 | 必需证据 | 缺失证据 | 当前状态 | 责任类型 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| EVD-001 | 每个必检项都有证据 | 证据审计 | 当前版本无逐项证据 | evidence, version, provenance | evidence, provenance, version | 未知（证据不足） | 机器门禁（证据审计） |
| EVD-002 | 证据能关联工程项和验收项 | 证据审计 | 当前版本无逐项证据 | evidence, version, provenance | evidence, provenance, version | 未知（证据不足） | 机器门禁（证据审计） |
| EVD-003 | 证据有时间和版本 | 证据审计 | 当前版本无逐项证据；采集器把真实命令结果逐项写入台账，含版本、命令、cwd 和退出码；旧证据：evidence, version, provenance | evidence, version, provenance | version_mismatch | 未知（证据不足） | 机器门禁（证据审计） |
| EVD-004 | 证据含命令、cwd、退出码或现场记录 | 证据审计 | 当前版本无逐项证据；采集器把真实命令结果逐项写入台账，含版本、命令、cwd 和退出码；旧证据：evidence, version, provenance | evidence, version, provenance | version_mismatch | 未知（证据不足） | 机器门禁（证据审计） |
| EVD-005 | 截图是当前版本真实产物 | 证据审计 | 当前版本无逐项证据；截图哈希与当前面板一致；60/60 断言，截图 4 张，零浏览器错误；旧证据：evidence, version, provenance | evidence, version, provenance | version_mismatch | 未知（证据不足） | 机器门禁（证据审计） |
| EVD-006 | 截图覆盖关键状态 | 证据审计 | 当前版本无逐项证据 | evidence, version, provenance | evidence, provenance, version | 未知（证据不足） | 机器门禁（证据审计） |
| EVD-007 | 失败证据不会被覆盖 | 证据审计 | 当前版本无逐项证据；失败证据追加保留，不被后续成功覆盖；旧证据：evidence, version, provenance | evidence, version, provenance | version_mismatch | 未知（证据不足） | 机器门禁（证据审计） |
| EVD-008 | unknown不计为pass | 证据审计 | 当前版本无逐项证据；预验收单测证明 unknown 不会被改判 pass；旧证据：evidence, version, provenance | evidence, version, provenance | version_mismatch | 未知（证据不足） | 机器门禁（证据审计） |
| EVD-009 | 证据不是fixture-only | 证据审计 | 当前版本无逐项证据 | evidence, version, provenance | evidence, provenance, version | 未知（证据不足） | 机器门禁（证据审计） |
| EVD-010 | 发布、提交和测试对象一致 | 证据审计 | 当前版本无逐项证据 | evidence, version, provenance | evidence, provenance, version | 未知（证据不足） | 机器门禁（证据审计） |
| EVD-011 | 用户入口可以重复验证 | 证据审计 | 当前版本无逐项证据 | evidence, version, provenance | evidence, provenance, version | 未知（证据不足） | 机器门禁（证据审计） |
| EVD-012 | 发布动作与工程完成分离 | 证据审计 | 当前版本无逐项证据 | evidence, version, provenance | evidence, provenance, version | 未知（证据不足） | 机器门禁（证据审计） |
| EVD-013 | 人工验收只接收预验收后的剩余项 | 证据审计 | 当前版本无逐项证据；人工验收必须先有机器自验证据；旧证据：evidence, version, provenance | evidence, version, provenance | version_mismatch | 未知（证据不足） | 机器门禁（证据审计） |
| EVD-014 | 验收失败可重开并保留历史 | 证据审计 | 当前版本无逐项证据；重开保留历史，不覆盖旧证据；旧证据：evidence, version, provenance | evidence, version, provenance | version_mismatch | 未知（证据不足） | 机器门禁（证据审计） |

### security

| 编号 | 预期 | 验收方法 | 当前实现/证据 | 必需证据 | 缺失证据 | 当前状态 | 责任类型 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| SEC-001 | 认证边界已在真实入口验证 | 安全与权限专项 | 当前版本无逐项证据 | command, result, security_scan, version | command, result, security_scan, version | 未知（证据不足） | 安全专项 |
| SEC-002 | 授权边界已在真实入口验证 | 安全与权限专项 | 当前版本无逐项证据 | command, result, security_scan, version | command, result, security_scan, version | 未知（证据不足） | 安全专项 |
| SEC-003 | 敏感数据不进入日志或面板 | 安全与权限专项 | 当前版本无逐项证据 | command, result, security_scan, version | command, result, security_scan, version | 未知（证据不足） | 安全专项 |
| SEC-004 | 密钥和令牌没有进入代码或证据附件 | 安全与权限专项 | 当前版本无逐项证据 | command, result, security_scan, version | command, result, security_scan, version | 未知（证据不足） | 安全专项 |
| SEC-005 | 越权访问被拒绝且错误可理解 | 安全与权限专项 | 当前版本无逐项证据 | command, result, security_scan, version | command, result, security_scan, version | 未知（证据不足） | 安全专项 |
| SEC-006 | 失败闭环不会泄露内部实现 | 安全与权限专项 | 当前版本无逐项证据 | command, result, security_scan, version | command, result, security_scan, version | 未知（证据不足） | 安全专项 |
| SEC-007 | 安全扫描或等价命令有当前版本结果 | 安全与权限专项 | 当前版本无逐项证据 | command, result, security_scan, version | command, result, security_scan, version | 未知（证据不足） | 安全专项 |

### deployment

| 编号 | 预期 | 验收方法 | 当前实现/证据 | 必需证据 | 缺失证据 | 当前状态 | 责任类型 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| DEP-001 | 发布对象与验收版本一致 | 发布与恢复专项 | 当前版本无逐项证据 | command, result, deployment, health_check, version | command, deployment, health_check, result, version | 未知（证据不足） | 发布专项 / 发布授权 |
| DEP-002 | 部署命令和退出码可复核 | 发布与恢复专项 | 当前版本无逐项证据 | command, result, deployment, health_check, version | command, deployment, health_check, result, version | 未知（证据不足） | 发布专项 / 发布授权 |
| DEP-003 | 生产健康检查真实通过 | 发布与恢复专项 | 当前版本无逐项证据 | command, result, deployment, health_check, version | command, deployment, health_check, result, version | 未知（证据不足） | 发布专项 / 发布授权 |
| DEP-004 | 回滚路径经过验证或明确不适用 | 发布与恢复专项 | 当前版本无逐项证据 | command, result, deployment, health_check, version | command, deployment, health_check, result, version | 未知（证据不足） | 发布专项 / 发布授权 |
| DEP-005 | 灰度或切换边界对用户明确 | 发布与恢复专项 | 当前版本无逐项证据 | command, result, deployment, health_check, version | command, deployment, health_check, result, version | 未知（证据不足） | 发布专项 / 发布授权 |
| DEP-006 | 发布后关键入口真实可达 | 发布与恢复专项 | 当前版本无逐项证据 | command, result, deployment, health_check, version | command, deployment, health_check, result, version | 未知（证据不足） | 发布专项 / 发布授权 |
| DEP-007 | 监控和告警能覆盖本次发布风险 | 发布与恢复专项 | 当前版本无逐项证据 | command, result, deployment, health_check, version | command, deployment, health_check, result, version | 未知（证据不足） | 发布专项 / 发布授权 |

### ai_output

| 编号 | 预期 | 验收方法 | 当前实现/证据 | 必需证据 | 缺失证据 | 当前状态 | 责任类型 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| AIO-001 | 输出结构符合约定 schema | AI 输出质量专项 | 当前版本无逐项证据 | command, result, source_trace, ai_output, version | ai_output, command, result, source_trace, version | 未知（证据不足） | AI 专项 |
| AIO-002 | 事实性有可复核来源 | AI 输出质量专项 | 当前版本无逐项证据 | command, result, source_trace, ai_output, version | ai_output, command, result, source_trace, version | 未知（证据不足） | AI 专项 |
| AIO-003 | 引用和材料可以回到原始出处 | AI 输出质量专项 | 当前版本无逐项证据 | command, result, source_trace, ai_output, version | ai_output, command, result, source_trace, version | 未知（证据不足） | AI 专项 |
| AIO-004 | 未知或取不到时明确 unknown | AI 输出质量专项 | 当前版本无逐项证据 | command, result, source_trace, ai_output, version | ai_output, command, result, source_trace, version | 未知（证据不足） | AI 专项 |
| AIO-005 | 降级路径不会伪装成成功 | AI 输出质量专项 | 当前版本无逐项证据 | command, result, source_trace, ai_output, version | ai_output, command, result, source_trace, version | 未知（证据不足） | AI 专项 |
| AIO-006 | 提示变更已比较代表性输入 | AI 输出质量专项 | 当前版本无逐项证据 | command, result, source_trace, ai_output, version | ai_output, command, result, source_trace, version | 未知（证据不足） | AI 专项 |
| AIO-007 | 输出不含未授权敏感信息 | AI 输出质量专项 | 当前版本无逐项证据 | command, result, source_trace, ai_output, version | ai_output, command, result, source_trace, version | 未知（证据不足） | AI 专项 |

## 四、当前台账开放项

### 验收台账：人工待签

| 编号 | 状态 | 标题 |
| --- | --- | --- |
| A-0022 | todo | 需要用户决策/验收时主动提醒并说明下一步 |
| A-0044 | todo | preview.11 真实桌面宿主原生派活与 Companion 进程就绪（机器自证，人工验收仍待确认） |
| A-0187 | todo | Codex Autopilot 面板人工验收：注意力顺序 |
| A-0188 | todo | Codex Autopilot 面板人工验收：信息密度 |
| A-0189 | todo | Codex Autopilot 面板人工验收：任务完成感 |
| A-0190 | todo | Codex Autopilot 面板人工验收：注意力顺序 |
| A-0191 | todo | Codex Autopilot 面板人工验收：信息密度 |
| A-0192 | todo | Codex Autopilot 面板人工验收：任务完成感 |
| A-0261 | wip | 小红书短选区断流现场：诚实失败且短词不成为身份主体 |

### 验收台账：机器 open

无。历史门禁预跑/探针项按误登记标为 `void`，不是 `verified`；历史行保留。

### 问题台账开放项

| 编号 | 状态 | 类型 | 标题 |
| --- | --- | --- | --- |
| L-0019 | awaiting_human | visual | 打开自动挡面板自然语言触发不稳定：用户说“打开自动挡面板”后，Codex 会话只分析入口、没有调用 render_autopilot_panel |
| L-0021 | open | ux | 这个面板现在真的能够正常运行在运作吗？怎么全都是报红点点报错还是什么东西？而且这个面板现在的信息承载量怎么少了这么多？连最基础的施工地图、整体进度、项目文件夹这 |
| L-0023 | open | bug | 安装期磁盘写入修复已在 main，但现场 release 0.6.0-preview.152 未换代，land 门禁仍 ENOSPC |

## 五、本轮现场证据

```text
python3 /Users/danta/plugins/codex-autopilot/releases/0.6.0-preview.152/ops/product_eval.py
OK   1 装得上  安装版本 0.6.0-preview.152
OK   2 跑得起来  常驻守护       OK（pid 16080，绑定 /Users/danta/.newmax/workspace/autopilot-resolve-prepare）
OK   3 服务对象对  绑定 /Users/danta/.newmax/workspace/autopilot-resolve-prepare；期望 /Users/danta/.newmax/workspace/autopilot-resolve-prepare
OK   4 有效  首问闭环率 84.2%（16/19 已闭环）
OK   5 一致可回滚  安装 0.6.0-preview.152 / 缓存 0.6.0-preview.152 / 本地主干 49cc7aed / 远端主干 d5254262
阴性对照  8/8 条判据确认能变红
结论  可以对外（5/5 通过）
```

这条证据只覆盖装得上、跑得起来、服务对象对、有效、一致可回滚；它不能替代 113 条逐项预验收、9 条人工待签、官方登录配对和发布决策。

## 六、还差什么工作

1. 给 113 条预验收项补真实逐项证据，并按 `acceptance_dictionary.py` 要求的证据类型绑定当前版本；安全、发布、AI 输出专项要么显式纳入并给证据，要么按标准写明不适用的理由和版本证据。
2. 让用户签收人工待签项：菜单栏 Companion、面板首屏、跨应用入口、真实需求端到端、提醒与决策入口、面板注意力/信息密度/完成感、现场短选区断流。
3. 关闭 L-0020、L-0021，并把 L-0019 的人工入口判断翻牌；这些不能由机器代签。
4. 完成首次小白用户现场试用：安装一次、新开会话、一句话开始，能看到加载和下一步。
5. 若需要官方原生派活，由用户决定是否切到 ChatGPT 登录并完成 remote-control 配对；当前自有 API key 档保持只读历史，不能派活。
6. 发布动作单独拍板。机器 5/5 是发布就绪判据，不是实际发布，也不是完整愿景对外 Beta。

## 七、复核命令

```bash
python3 ops/build_full_prd_audit.py
python3 ops/pre_acceptance.py show --full
python3 /Users/danta/plugins/codex-autopilot/releases/0.6.0-preview.152/ops/product_eval.py
```

