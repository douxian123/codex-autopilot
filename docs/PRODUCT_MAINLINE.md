# 产品主线（自动综合，勿手改）

> 生成时间 2026-12-10 22:42:39　·　由 `python3 ops/truthctl.py synthesize` 从真相层综合
> 产品方向以 `ops/truth/mainline.json` 为准（人拍板）；这一页是 Agent 从决策/进展/问题/验收里综合出来的现状。

## Codex 自动挡

给 Codex 装一个总输入框：零散需求进一个口，归类、落盘、合并、验证、问题收口由它自己串起来。

- 阶段：内部可用
- 北极星：用户提一次需求就闭环的比例
- 路径：输入归一：零散需求进唯一入口 → 真相沉淀：主线/决策/问题/进展/验收落盘 → 自运行：能合的自动合、能收口的自己收口 → 自追踪：产品主线自动综合
- 当前焦点：问题一次提出就闭环；产品讨论自动长成主线；机器闭环与真实桌面人工验收分界明确
- 本阶段不做：自建多 agent 框架（编排复用 Codex 会话 / worktree / skill）；改动共享 checkout 里别人的在途工作

## 产品路线（每一步到哪了）

- ✓ 唯一入口收需求：用户只在一个输入框里提零散问题，不用选对话、分支或角色　（已完成）
- ✓ 自动归类并写进项目真相：问题、决策、进展、验收都有稳定台账，跨会话不丢　（已完成）
- ✓ 安全分支自动落盘与冲突收口：能合的自动合，真冲突拆成任务，不再让用户逐条裁决　（已完成）
- ● 自动实现并收口：用户提一次需求后，系统自己实现、验证、落盘、关闭台账　（进行中）
- ● 路线与人机验收可见：面板说清产品路线、当前工作、还差什么，以及哪些需要人验收　（进行中）
- ✓ 常驻自追踪：没有对话时也持续同步项目主线、决策、进展与卡点；守护启停入口已实现并机器验证，真机常驻需安装验收　（已完成）
- ✓ 总开关与统一本机控制面：一个总闸决定外挂是否工作；关掉就回到 Codex 原生状态，所有入口共用一个控制通道，不各自维护任务　（已完成）
- ✓ Codex 原生风格侧栏面板：首屏只回答：开没开、当前绑定哪个项目、正在处理什么、下一步、是否需要我介入、最近完成了什么；路线与证据收进二级（首屏数据流已机器验证，观感仍需人眼过一遍）　（已完成）
- ● 跨应用入口：在任何工作上下文都能把问题交进来：全局快捷键、截图、附件、系统服务菜单，全部落到同一个入口　（进行中）
- ● 菜单栏 Companion 状态锚点：永远知道自动挡在哪、开没开、有没有事需要我处理；它只做锚点，不复制第二套路线管理　（进行中）
- ✓ 版本化安装与回滚：升级只切版本指针，旧版本目录与旧账本一律保留，失败可一键回退　（已完成）
- ● 原生 thread 直连派活：用 Codex 官方 app-server 协议建原生对话、自动归入本项目的窗口集合、持续 follow-up；协议已用真实 codex 二进制验证（含窗口集合创建与移动方法名），派进用户桌面窗口需在不受限环境验收　（进行中）
- ● 真实端到端演示与预览发布：一条真实需求从入口走到收口，每一步留下命令、cwd、退出码、commit　（进行中）

## 现在是什么样

- **唯一入口**：零散需求（视觉/体验/bug/架构/门禁/多分支）说一次即进唯一入口，由系统路由到固定泳道，不需要用户选对话、选分支、选角色。
- **真相沉淀与真实验收**：主线/决策/问题/进展/验收/判断逻辑落进 ops/truth；验收证据必须是真实跑过的命令+cwd+退出码，不允许用结论代替证据。
- **问题闭环**：bug/视觉/体验/架构进台账后由 agent 推进：修复 -> 验证 -> close 并追加进展；回归用 reopen 重开。
- **产品主线综合**：每轮收口跑 synthesize，把决策/进展/问题/验收/产品状态综合成 docs/PRODUCT_MAINLINE.md；人在 mainline.json 只拍板方向。
- **合并编排**：每个任务独立 worktree；合并前用 git merge-tree 预演，门禁通过且无冲突时自动 land 并同步 main 引用，不把要不要合推回用户。
- **常驻守护与面板**：面板显示运行状态、当前处理的分支合并逻辑、开关与必要信息；支持暂停/自动合入/自动拆冲突/常驻。
- **视觉/设计方案提示词**：做视觉/设计前先当产品经理+产品设计师，尊重用户、保护注意力：先截图看现状再改，改完再截图对比，只允许正向改动，不能更丑、更乱、更难读。
- **主动注意提醒**：出现人工验收、需要拍板或异常时，主面板显示明确待处理状态，菜单栏切换警示图标并通过 macOS 通知中心提醒；同一批待办只提醒一次。
- **自动挡合并队列与真相投影**：已归档（superseded）的分支不再出现在落盘队列或一屏在途项，队列会单列已裁决/已归档数量；真相快照把这类进展显示为「已归档」而不是「在途」。
- **绑定漂移**：插件绑定旧脏 worktree、当前会话在同仓库干净状态根时，binding_health 报漂移；capture_request、intake_request、route_preview 在写入前返回 AUTOPILOT_BINDING_DRIFT，并提示重跑 install.sh <当前状态根> 后重开 Codex；干净多 worktree 和安装自检不误报。
- **验收结论口径**：当前知识图谱走查修复分支已提交推送但尚未合入 main；真实浏览器复放和 30 条全量重跑未完成，因此不能宣称符合预期或全产品闭环生效。
- **中心调度闭环**：当前知识图谱走查中，P01 首值定义修复、P01 当前合并复放证据、验收台账去重均已合入本地与远端 main；E-014 运行身份两条门禁已在干净副本实跑为绿，但 T37 全量 Release Gates、T38/T39 发布证据包、P07 移动端窄屏裁切仍未闭环。
- **浏览器插件现场可用性专项**：用户反馈插件实际上用不了；当前不再以 main 合并或旧门禁绿作为完成证据，必须同时证明入口可达、安装包预填正确、真实 Chromium 装载、划线/右键自动提交并当场生长。
- **发布与守护现场**：0.6.0-preview.152 已安装并进入插件缓存；常驻守护 pid 16080 指向 release 152 且绑定状态根。2026-12-01T23:05:15+08:00 现场跑 python3 /Users/danta/plugins/codex-autopilot/releases/0.6.0-preview.152/ops/product_eval.py -> 可以对外（5/5 通过），阴性对照 8/8 变红；PRD 九阶段门禁与 16 条专项门禁全部 exit 0。ops/truth/acceptance.jsonl 仍有人工待签 9 项未签收，预验收结论为状态 unknown；官方隔离登录/原生直连 ChatGPT 配对仍属人工边界。机器 5/5 不等于全量 PRD 人工签收闭环，也不代表已发布。
- **个人站全站审阅与移动端验收**：全站最新实现已统一到 main 的 e29ff55：区块顺序、标题与经历图标、Codex Autopilot 正式项目、ThoughtLoom/Open Soul 数字生命叙事、自媒体最终文案与链接、概念视频及响应式灯箱均已验证；390/768/1440 三档无整页横向溢出，正式域名仍待发布授权。
- **侧栏 Agent 改图**：低风险的新增节点、新增关系会由 Agent 直接写入当前图谱，生成可对比、可撤销的 revision；删除、合并、中心替换、层级调整等中高风险操作仍先展示方案并要求用户确认。

## 决策脉络

- 自动挡架构收敛为两平面七管家与一层全局健康 —— 继续横向加管家会把职责变成角色堆叠，无法说清谁拥有事实、谁执行、谁能改状态。两平面先分真相与执行，再以四层契约处理关系、规划、执行、运行，能保留万法归一入口，同时把写权限和人工介入边界写硬。
- 受控换代边界与 MCP 重载策略 —— 用户授权 A 是换代并重载自动挡自身运行面，不是授权扩大到宿主全局服务。必须把发布一致性、现场生效和会话内工具未热加载分开记账。
- 北极星首问闭环率的唯一口径 —— 北极星一直是文案不是数字：被统计的是 landed/resolved/superseded 这类机器动作数，产品价值所在的比例没有分子分母、不会红，这是「做着做着达不到预期」的结构性根因。把它变成会红、可复现的数字，行为才会从「刷动作数」转向「真把需求做闭环」。
- B1 路线已定：公开 beta 保持 .140 —— 用户原话 2026-11-23T02:30:03.032Z 选 b，2026-11-23T02:35:12.824Z 说按推荐做闭环；当时推荐明确为 B1 本地主链小范围试用。

## PRD 修订索引

- 修订 0 条，需收敛 0 条

## 最近在推进

- [已落盘] @ 6659a9c427 codex/tick-truth-sync-branch-guard-20261203 验证门禁通过，已落盘 main @ 6659a9c427；改动 4 个文件：ops/kgctl.py（+92/-11）、ops/selftest.py（+2/-0）、ops/test-tick-truth-sync-branch-guard.py（+155/-0）、ops/test-truth-sync-stale-head-fake-dirty.py（+5/-1）｜4 files changed, 254 insertions(+), 12 deletions(-)｜门禁：experience-contract exit 0；selftest exit 0；panel-logic exit 0；panel-render exit 0｜对应验收项：A-0391
- [已归档] @ dd0b7f92a0 dd0b7f92a 是旧 tick 在功能分支上生成的真相层污染快照；该分支主体 d3c6e1698 已落盘 main，污染快照含会删除 A-0387 的旧 acceptance 状态。标记 superseded，源分支保留不删除、不合并。
- [已完成] 分支 codex/port-preacceptance-evidence-full-20261203 已把当前版本焦点截图绑定到 A-0187..A-0192 六条人工验收项，状态保持 todo，未代签；审计刷新为 86 pass/0 fail/20 unknown/113 total，提交 36786b0f2 与 28d90d517。预验收仍 carded by 15 UX + 4 PRD + DEP-005 人工确认。L-0023 只读核验：live install-state 为 0.6.0-preview.152，其 source_commit e15502880 不包含安装期修复 b761dd0e4；origin/main 包含该修复；磁盘仅 419MiB 可用，换代/重启未获授权，不改现场。
- [已落盘] @ cd22184033 codex/tick-truth-sync-branch-guard-20261203 验证门禁通过，已落盘 main @ cd22184033；改动 2 个文件：ops/kgctl.py（+146/-18）、ops/test-resolve-truth-baseline.py（+45/-0）｜2 files changed, 191 insertions(+), 18 deletions(-)｜门禁：experience-contract exit 0；selftest exit 0；panel-logic exit 0；panel-render exit 0｜对应验收项：A-0391、A-0393、A-0397
- [在途] 逐项人工签收底稿（禁止 agent 代签，当前 86 pass / 0 fail / 20 unknown / 7 not_applicable / 113 total）：面板体验三组为 attention-order=A-0187/A-0190、information-density=A-0188/A-0191、task-completion=A-0189/A-0192，两批旧登记均保持 todo，真人可签收其中一批，另一批是否 void 由用户裁决；小白走查 UX-001 到 UX-015 需 user_walkthrough + screenshot + plain_language；产品对齐 PRD-003/004/005/009 需 prd + decision + traceability 的产品负责人确认；DEP-005 需明确灰度或切换覆盖用户与项目、用户可见边界、回滚条件、执行人，以及本次仅补证据还是同时授权发布。复核材料为四张当前截图与 docs/FULL_PRD_CLOSURE_AUDIT.md；没有真人确认前不写 verified、不重跑同一失败门禁、不 land、不发布。
- [已落盘] @ 6670b031eb codex/queue-gate-preflight-pause-20261203 验证门禁通过，已落盘 main @ 6670b031eb；改动 2 个文件：ops/kgctl.py（+70/-12）、ops/selftest.py（+51/-0）｜2 files changed, 121 insertions(+), 12 deletions(-)｜门禁：experience-contract exit 0；selftest exit 0；panel-logic exit 0；panel-render exit 0｜对应验收项：A-0403
- [在途] 用户报“在空转啊”。定位为现场守护 pid 913 每 60-90 秒 cycle_done 但 landed/ported/superseded/resolved 全空；当前状态根仅 2 个 Open Items，6 条 resolve_blocked，队列为空。已用 autopilot_control pause 暂停（05:40:47），daemon.log 05:40:51 记录 [pause] 本轮不启动新工作。根因：release 0.6.0-preview.152 旧 kgctl 无 _failed_preflight_gate/row_is_gate_paused 修复，且 plugin .mcp.json KG_REPO 仍指旧根 /Users/danta/.newmax/workspace/autopilot-resolve-prepare（15 项脏）；新闸门已在 origin/main 2f2dbd5ba，但未换代/重载不能现场生效。真实阻塞：39 项 33 verified；T23/T28/T30 blocked，T25 in_progress，T38/T39 todo；GitHub runner thoughloom-mac offline，Release Gates 46894472218/46894016445 queued/pending，Production Health Probe 46848848546 failure（/health、/api/health、/api/auth/providers 均 404 Application not found）；本地卷仅 592MiB。证据 /Users/danta/.newmax/workspace/evidence/closure-dispatch-20261203/github-release-chain.txt。未代签人工验收，未切 provider，未重启常驻服务。
- [在途] 根因：land 的 trunk 合并会同步旧 pre_acceptance.jsonl，最新 ENG-001 version 与 expected_version 不一致；evaluate_item 判 unknown 但 missing_evidence 为空，导致报告显示“已取得/无缺失”，test-full-prd-audit 的 unknown 断言失败。已修判定器、渲染与单测；源分支 test-acceptance-dictionary.py 与 test-full-prd-audit.py 真绿。
- [已落盘] @ 921879418b codex/pause-idle-cycle-evidence-20261203 验证门禁通过，已落盘 main @ 921879418b；改动 4 个文件：docs/FULL_PRD_CLOSURE_AUDIT.md（+27/-27）、ops/acceptance_dictionary.py（+10/-0）、ops/build_full_prd_audit.py（+11/-2）、ops/test-acceptance-dictionary.py（+5/-2）｜4 files changed, 53 insertions(+), 31 deletions(-)｜门禁：experience-contract exit 0；selftest exit 0；panel-logic exit 0；panel-render exit 0｜对应验收项：A-0405、A-0406
- [已落盘] @ 9ebd24f31f codex/pause-idle-cycle-evidence-20261203 验证门禁通过，已落盘 main @ 9ebd24f31f；改动：本次合并未带进新内容（分支内容已在主干，属空合并）｜门禁：experience-contract exit 0；selftest exit 0；panel-logic exit 0；panel-render exit 0｜对应验收项：A-0405、A-0406

## 关键验收证据（核对用，不替代 mainline.json）

- `A-0391` [P1] codex/tick-truth-sync-branch-guard-20261203 门禁预跑（未落盘）
  - 证据：experience-contract: committed contract validation (cwd=.) -> exit 0
- `A-0393` [P1] codex/tick-truth-sync-branch-guard-20261203 落盘验收
  - 证据：experience-contract: committed contract validation (cwd=.) -> exit 0
- `A-0397` [P1] codex/tick-truth-sync-branch-guard-20261203 门禁预跑（未落盘）
  - 证据：experience-contract: committed contract validation (cwd=.) -> exit 0
- `A-0398` [P1] codex/tick-truth-sync-branch-guard-20261203 落盘验收
  - 证据：experience-contract: committed contract validation (cwd=.) -> exit 0
- `A-0403` [P1] codex/queue-gate-preflight-pause-20261203 门禁预跑（未落盘）
  - 证据：experience-contract: committed contract validation (cwd=.) -> exit 0
- `A-0404` [P1] codex/queue-gate-preflight-pause-20261203 落盘验收
  - 证据：experience-contract: committed contract validation (cwd=.) -> exit 0
- `A-0405` [P1] codex/pause-idle-cycle-evidence-20261203 门禁预跑（未落盘）
  - 证据：experience-contract: committed contract validation (cwd=.) -> exit 0
- `A-0406` [P1] codex/pause-idle-cycle-evidence-20261203 门禁预跑（未落盘）
  - 证据：experience-contract: committed contract validation (cwd=.) -> exit 0
- `A-0407` [P1] codex/pause-idle-cycle-evidence-20261203 落盘验收
  - 证据：experience-contract: committed contract validation (cwd=.) -> exit 0
- `A-0408` [P1] codex/pause-idle-cycle-evidence-20261203 落盘验收
  - 证据：experience-contract: committed contract validation (cwd=.) -> exit 0
- `A-0420` [P1] 桌面与手机首屏无文本重叠、横向裁切
  - 证据：Chrome DevTools 375x812: viewport [375,812], scrollWidth 375, bodyScrollWidth 375; contact bottom 946.8 < experience top 997.9; desktop screenshot mokworks-harness-desktop-v3.png shows no ov…
- `A-0421` [P1] #harness 分享链接可直达 Harness 区块
  - 证据：Chrome DevTools navigate http://localhost:4173/#harness => hash #harness, scrollY 3888, harnessTop 32.3, heading 给复杂任务装一套可复核的策略系统; screenshot mokworks-harness-deep-v3.png

## 还差什么

**bug（1 待处理）**
- `L-0023` 安装期磁盘写入修复已在 main，但现场 release 0.6.0-preview.152 未换代，land 门禁仍 ENOSPC

**ux（1 待处理）**
- `L-0021` 这个面板现在真的能够正常运行在运作吗？怎么全都是报红点点报错还是什么东西？而且这个面板现在的信息承载量怎么少了这么多？连最基础的施工地图、整体进度、项目文件夹这

## 需要你验收

- `A-0022` [P0] 需要用户决策/验收时主动提醒并说明下一步
  - 1) 在正常 macOS 终端安装并打开 Companion 2) 制造或等待一项人工验收/需要拍板事项 3) 确认菜单栏出现警示图标和 macOS 通知 4) 打开 Codex 面板确认写清具体动作 5) 清掉事项后确认不再重复提醒
- `A-0044` [P0] preview.11 真实桌面宿主原生派活与 Companion 进程就绪（机器自证，人工验收仍待确认）
  - 1) 打开菜单栏 Companion 2) 看到自动挡图标 3) 点开看到总开关/当前任务/派活入口 4) ⌥⌘D 回到 Codex 完整面板
- `A-0190` [P1] Codex Autopilot 面板人工验收：注意力顺序
  - 人看首屏默认截图，确认当前项目、进度、责任状态、实施进度的阅读顺序符合预期
- `A-0191` [P1] Codex Autopilot 面板人工验收：信息密度
  - 人看首屏默认截图，确认信息不过密、不过空，无无名圆点、无橙色提醒块、无重复折叠入口
- `A-0192` [P1] Codex Autopilot 面板人工验收：任务完成感
  - 人看首屏默认截图，确认当前目标、总体进度、最近完成和当前步骤能支撑判断任务是否在推进
- `A-0187` [P1] Codex Autopilot 面板人工验收：注意力顺序
  - 人看首屏默认截图，确认当前项目、进度、责任状态、实施进度的阅读顺序符合预期
- `A-0188` [P1] Codex Autopilot 面板人工验收：信息密度
  - 人看首屏默认截图，确认信息不过密、不过空，无无名圆点、无橙色提醒块、无重复折叠入口
- `A-0189` [P1] Codex Autopilot 面板人工验收：任务完成感
  - 人看首屏默认截图，确认当前目标、总体进度、最近完成和当前步骤能支撑判断任务是否在推进
- `A-0261` [P0] 小红书短选区断流现场：诚实失败且短词不成为身份主体
  - 1) Chrome 加载当前 frontend/public/browser-extension 或工件包 frontend/artifacts/soga-extension-live-20261127.zip
  - 2) 打开小红书页面，选中「鲁豫」两字，点 Soga 浮条「提问」
  - 3) 看侧栏首屏是否显示「正文没读到，不能判断身份」且提问范围不为「鲁豫」
  - 4) 刷新侧栏后状态仍在。

## 已机器验收

- `A-0002` [P1] codex/pm-truth-closure-20261118 门禁预跑（未落盘）
- `A-0003` [P1] codex/pm-truth-closure-20261118 门禁预跑（未落盘）
- `A-0004` [P1] codex/truth-close-pm-truth-closure-20261118 门禁预跑（未落盘）
- `A-0005` [P1] codex/truth-close-pm-truth-closure-20261118 门禁预跑（未落盘）
- `A-0006` [P1] codex/release-lineage-gate-20261118 门禁预跑（未落盘）
- `A-0007` [P1] codex/truth-sync-union-20261118 门禁预跑（未落盘）
- `A-0008` [P1] codex/truth-restore-union-20261118 门禁预跑（未落盘）
- `A-0009` [P1] codex/gate-selftest-release-dir-20261118 门禁预跑（未落盘）
- `A-0139` [P1] codex/resolve-autopilot-parallel-runtime-fix-20261019 落盘验收
- `A-0140` [P1] codex/cli-help-guard-20261120 门禁预跑（未落盘）
- `A-0141` [P1] codex/resolve-autopilot-exec-recover-min-20261020 落盘验收
- `A-0071` [P1] 补记 codex/daemon-first-install-20261118 落盘验收（原 A-0006 被覆盖）
- `A-0072` [P1] codex/truth-restore-land-record-20261118 落盘验收
- `A-0073` [P1] codex/jsonl-truth-no-overwrite-20261118 落盘验收
- `A-0074` [P1] codex/state-root-freshness-20261118 落盘验收
- `A-0075` [P1] codex/truth-restore-union-20261118 落盘验收
- `A-0076` [P1] codex/gate-selftest-release-dir-20261118 落盘验收
- `A-0077` [P1] codex/tmp-owner-cleanup-20261118 门禁预跑（未落盘）
- `A-0078` [P1] codex/tmp-owner-cleanup-20261118 落盘验收
- `A-0081` [P1] codex/tmp-owner-cleanup-20261118 门禁预跑（未落盘）
- `A-0082` [P1] codex/tmp-owner-cleanup-20261118 落盘验收
- `A-0083` [P1] codex/panel-windshield-20261119 落盘验收
- `A-0084` [P1] codex/guard-release-version-20261119 门禁预跑（未落盘）
- `A-0088` [P1] codex/guard-release-version-20261119 门禁预跑（未落盘）
- `A-0085` [P1] codex/guard-release-version-20261119 落盘验收
- `A-0086` [P1] codex/guard-release-version-20261119 落盘验收
- `A-0087` [P1] codex/panel-route-contract-20261119 落盘验收
- `A-0089` [P1] codex/guard-release-version-20261119 门禁预跑（未落盘）
- `A-0090` [P1] codex/truth-close-open-ledger-20261119 落盘验收
- `A-0091` [P1] codex/guard-release-version-20261119 门禁预跑（未落盘）
- `A-0092` [P1] codex/guard-release-version-20261119 落盘验收
- `A-0094` [P1] codex/selftrack-mainline-20261119 落盘验收
- `A-0095` [P1] codex/panel-interaction-design-20261119 落盘验收
- `A-0096` [P1] codex/panel-compact-health-20261119 落盘验收
- `A-0097` [P1] codex/route-health-20261119 落盘验收
- `A-0098` [P1] codex/panel-attention-funnel-20261119 落盘验收
- `A-0099` [P1] codex/context-self-learning-20261119 落盘验收
- `A-0100` [P1] codex/panel-attention-hierarchy-20261119 落盘验收
- `A-0101` [P1] codex/panel-human-copy-20261119 落盘验收
- `A-0102` [P1] codex/authorized-followup-20261119 落盘验收
- `A-0103` [P1] codex/context-self-learning-20261119 落盘验收
- `A-0104` [P1] codex/panel-attention-final-copy-20261119 落盘验收
- `A-0105` [P1] codex/preview103-live-release-truth-20261119 落盘验收
- `A-0107` [P1] codex/authorized-followup-20261119 落盘验收
- `A-0108` [P1] codex/arch-boundaries-port-20261119 落盘验收
- `A-0109` [P1] codex/steward-contract-20261119 落盘验收
- `A-0110` [P1] codex/context-learning-remote-identity-20261119 落盘验收
- `A-0111` [P1] codex/context-learning-noise-guard-20261119 落盘验收
- `A-0112` [P1] codex/release-selftest-fixture-20261119 落盘验收
- `A-0113` [P1] codex/route-review-20261119 落盘验收
- `A-0114` [P1] codex/release-docs-fixture-20261119 落盘验收
- `A-0115` [P1] codex/runtime-docs-assets-20261119 落盘验收
- `A-0116` [P1] codex/cross-project-constraint-guard-20261119 落盘验收
- `A-0117` [P1] codex/panel-experience-design-20261119 落盘验收
- `A-0118` [P1] codex/context-archive-20261119 落盘验收
- `A-0119` [P1] codex/install-clean-source-fixture-20261119 落盘验收
- `A-0120` [P1] codex/resolve-route-review-20261119 落盘验收
- `A-0121` [P1] codex/runtime-freshness-20261119b 落盘验收
- `A-0123` [P1] codex/pm-closure-loop-20261119 落盘验收
- `A-0124` [P1] codex/native-panel-design-contract-20261119 落盘验收
- `A-0125` [P1] codex/acceptance-loop-20261119 落盘验收
- `A-0126` [P1] codex/native-panel-truth-close-20261119 落盘验收
- `A-0127` [P1] codex/release-contract-final-20261119b 落盘验收
- `A-0128` [P1] codex/runtime-freshness-20261119c 落盘验收
- `A-0129` [P1] codex/release-preview-104-20261119 落盘验收
- `A-0130` [P1] codex/runtime-loop-20261119 落盘验收
- `A-0131` [P1] codex/context-release-104-20261120 落盘验收
- `A-0132` [P1] codex/release-contract-layout-20261119 落盘验收
- `A-0133` [P1] codex/resolve-runtime-freshness-20261119b 落盘验收
- `A-0122` [P1] codex/release-contract-layout-20261119 落盘验收
- `A-0134` [P1] codex/resolve-install-architecture-doc-20261119 落盘验收
- `A-0135` [P1] codex/global-routing-review-20261120 落盘验收
- `A-0136` [P1] codex/resolve-snapshot-budget-archive-20261113 落盘验收
- `A-0137` [P1] codex/resolve-autopilot-close-gate-20261026 落盘验收
- `A-0142` [P1] codex/resolve-autopilot-resolve-stderr 落盘验收
- `A-0147` [P1] codex/resolve-autopilot-routing-context-20261119 落盘验收
- `A-0148` [P1] codex/resolve-eval-loop-judge-20261110 落盘验收
- `A-0149` [P1] codex/resolve-resource-admission-verify-narrowing-20261115 落盘验收
- `A-0151` [P1] codex/resolve-reap-branch-preserve-20261111 落盘验收
- `A-0155` [P1] codex/cross-entry-route-control-20261120 门禁预跑（未落盘）
- `A-0093` [P1] codex/guard-release-version-20261119 门禁预跑（未落盘）
- `A-0153` [P1] codex/resolve-autopilot-truth-sync-failclosed 落盘验收
- `A-0152` [P1] codex/pm-research-decision-20261120 门禁预跑（未落盘）
- `A-0154` [P1] codex/pm-research-decision-20261120 落盘验收
- `A-0156` [P1] codex/cross-entry-route-control-20261120 门禁预跑（未落盘）
- `A-0157` [P1] codex/cross-entry-route-control-20261120 落盘验收
- `A-0158` [P1] codex/resolve-guard-release-version-20261119 落盘验收
- `A-0159` [P1] codex/resolve-ledger-normalization-20261120 落盘验收
- `A-0161` [P1] 0.6.0-preview.105 换代验证
- `A-0162` [P1] codex/resolve-dedupe-load-20261120 落盘验收
- `A-0164` [P1] codex/project-autonomy-main-port-20261121 门禁预跑（未落盘）
- `A-0165` [P1] codex/project-autonomy-main-port-20261121 落盘验收
- `A-0170` [P1] codex/experience-evidence-gate-20261121 落盘验收
- `A-0172` [P1] codex/context-projection-stale-wt-20261122 门禁预跑（未落盘）
- `A-0174` [P1] codex/context-projection-stale-wt-20261122 门禁预跑（未落盘）
- `A-0173` [P1] codex/codesign-clone-reap-resilience-20261122 落盘验收
- `A-0175` [P1] codex/context-projection-stale-wt-20261122 落盘验收
- `A-0176` [P1] codex/context-projection-stale-wt-20261122 门禁预跑（未落盘）
- `A-0177` [P1] codex/context-projection-stale-wt-20261122 落盘验收
- `A-0178` [P1] codex/installer-source-provenance-20261122 落盘验收
- `A-0179` [P1] codex/disk-gate-immediate-reap-20261122 落盘验收
- `A-0180` [P1] codex/truthctl-runtime-precedence-20261122 门禁预跑（未落盘）
- `A-0181` [P1] codex/truthctl-runtime-precedence-20261122 落盘验收
- `A-0182` [P1] codex/release-124-truthctl-runtime-20261122 落盘验收
- `A-0183` [P1] 动态验收专项执行器远端合入门禁验收
- `A-0011` [P0] 全量自检 20 组通过（覆盖 A-0002 的组数）
- `A-0012` [P0] 面板首屏（含关闭态）每个值都来自真实控制层数据
- `A-0013` [P0] 装出来的副本自带绑定：kgctl 认得出项目、MCP 能应答（不带任何环境变量）
- `A-0014` [P0] 全量自检 22 组通过（含后台常驻开关真启停）
- `A-0015` [P0] 全量自检 22 组通过（含后台常驻开关真启停，机器自证）
- `A-0016` [P0] 派活自动归入项目窗口集合：同名复用、不重复创建、失败不拦派活
- `A-0017` [P0] 原生协议与真实 codex 二进制对齐：修正窗口集合移动方法名并真机验证
- `A-0018` [P0] 全量自检 23 组通过（含真二进制开关 24 组）
- `A-0019` [P0] 面板按官方嵌套字段显示窗口集合内的子对话
- `A-0020` [P1] 菜单栏完整面板回到 Codex 本体，HTML 驾驶舱降为备用
- `A-0021` [P0] 原生方法名全量对真实服务器核对（6/6 存在）
- `A-0023` [P1] codex/panel-project-followup 落盘验收
- `A-0024` [P0] 北极星首问闭环率会算、算不出就红、且首屏可见
- `A-0026` [P1] 本机已安装 0.6.0-preview.6，marketplace/install-state/Codex 缓存全部指向 preview.6
- `A-0029` [P1] 本机已安装 0.6.0-preview.8，marketplace/install-state/Codex 缓存/Companion 配置全部指向 preview.8
- `A-0028` [P1] codex/port-panel-route-closure-2 落盘验收
- `A-0030` [P1] preview.9 发布树机器验收：Companion 真编译 + 真实 codex 协议
- `A-0031` [P1] codex/verify-preview9-real-codex 落盘验收
- `A-0032` [P0] 真实需求 auto_exec 机器闭环：入口->归类->独立 worktree->真实 codex->门禁->land->收口
- `A-0033` [P1] codex/release-preview10 落盘验收
- `A-0034` [P0] 真实桌面宿主原生派活：dispatch 建 native thread/turn/section
- `A-0036` [P0] preview.10 机器全量验收：自检/面板逻辑/真实渲染/原生直连/安装产物全部通过
- `A-0037` [P1] Companion 真机运行与环境入口就绪（进程、服务菜单、通知、截图快捷键、拖拽入口均有真实注册）
- `A-0038` [P1] Companion 真机运行与环境入口就绪（机器自证已验）
- `A-0039` [P1] codex/release-preview10 落盘验收
- `A-0041` [P0] preview.11 原生直连与全量预览验收通过
- `A-0042` [P0] preview.11 真实桌面宿主原生派活（thread/turn/section）通过
- `A-0043` [P1] codex/native-socket-lstat-v7 落盘验收
- `A-0045` [P1] 真实入口端到端机器闭环：Companion 派需求->归类->台账->面板逻辑检查->收口
- `A-0046` [P1] Companion 作为 UIElement 菜单栏应用在系统注册且驾驶舱可打开（机器自证）
- `A-0184` [P1] codex/resolve-land-clean-worktree-gate-20261122 落盘验收
- `A-0185` [P1] codex/panel-native-surface-20261123 门禁预跑（未落盘）
- `A-0186` [P1] codex/panel-native-surface-20261123 门禁预跑（未落盘）
- `A-0197` [P1] codex/route-ownership-contract-20261123 落盘验收
- `A-0198` [P1] 面板首屏四项恢复的机器门禁验收
- `A-0201` [P1] codex/rollback-install-state-20261124 落盘验收
- `A-0206` [P1] codex/release-doc-truth-alignment-20261124 落盘验收
- `A-0207` [P1] codex/project-health-mainline-freshness-20261124 落盘验收
- `A-0208` [P1] codex/acceptance-id-collision-20261124 落盘验收
- `A-0209` [P1] codex/experience-evidence-focus-measure-20261124 落盘验收
- `A-0210` [P1] codex/fix-superseded-queue-20261124 落盘验收
- `A-0212` [P1] codex/fix-converge-orphan-adopt-20261124 落盘验收
- `A-0214` [P1] codex/truth-closure-audit-20261124 门禁预跑（未落盘）
- `A-0215` [P1] codex/truth-closure-audit-20261124 落盘验收
- `A-0216` [P1] codex/fix-stale-resolve-abandon-20261124 落盘验收
- `A-0219` [P1] codex/fix-gate-experience-base-20261124 落盘验收
- `A-0221` [P1] codex/truth-gate-false-green-correction-20261124 落盘验收
- `A-0230` [P1] codex/port-identity-guard-20261124 门禁预跑（未落盘）
- `A-0231` [P1] codex/port-identity-guard-20261124 落盘验收
- `A-0202` [P1] 面板秘书简报与工具一致性机器验收
- `A-0203` [P1] codex/fix-resolve-stale-adopt-guard-20261124 门禁预跑（未落盘）
- `A-0204` [P1] codex/fix-resolve-stale-adopt-guard-20261124 门禁预跑（未落盘）
- `A-0232` [P1] codex/fix-resolve-stale-adopt-guard-20261124 落盘验收
- `A-0233` [P1] codex/public-beta-docs-closure-20261124 门禁预跑（未落盘）
- `A-0234` [P1] codex/public-beta-docs-closure-20261124 落盘验收
- `A-0235` [P1] codex/resolve-panel-design-restore-20261124 门禁预跑（未落盘）
- `A-0237` [P1] codex/experience-gate-target-runner-20261124 落盘验收
- `A-0240` [P1] codex/acceptance-id-worktrees-20261124 门禁预跑（未落盘）
- `A-0241` [P1] codex/acceptance-id-worktrees-20261124 落盘验收
- `A-0243` [P1] codex/b1-final-closure-20261124 门禁预跑（未落盘）
- `A-0244` [P1] codex/b1-final-closure-20261124 落盘验收
- `A-0245` [P1] codex/final-progress-closure-20261124 落盘验收
- `A-0246` [P1] 绑定漂移 fail-closed 机器验收
- `A-0247` [P1] codex/truth-sync-clean-20261124 落盘验收
- `A-0248` [P1] codex/synthesize-status-gate-20261125 落盘验收
- `A-0249` [P1] codex/truth-sync-clean-20261124 落盘验收
- `A-0250` [P1] codex/session-compact-danger-switch-20261125 落盘验收
- `A-0251` [P1] codex/fix-truth-sync-stale-checkout-20261125 落盘验收
- `A-0252` [P1] codex/fix-truth-push-stale-head-20261125 落盘验收
- `A-0253` [P1] codex/fix-headless-chrome-browser-name-20261125 落盘验收
- `A-0254` [P1] codex/resolve-truth-sync-covered-20261125 落盘验收
- `A-0255` [P1] codex/fix-stale-resolve-worktree-20261125 落盘验收
- `A-0256` [P1] codex/resolve-reap-identical-tracked-20261027 落盘验收
- `A-0257` [P1] codex/resolve-truth-baseline-20261125 门禁预跑（未落盘）
- `A-0258` [P1] codex/resolve-truth-baseline-20261125 落盘验收
- `A-0259` [P1] codex/land-resolve-task-status-20261126 门禁预跑（未落盘）
- `A-0260` [P1] codex/land-resolve-task-status-20261126 落盘验收
- `A-0313` [P1] codex/selftest-land-budget-20261129b 门禁预跑（未落盘）
- `A-0317` [P1] codex/resolve-prepare-no-sysexit-20261109 门禁预跑（未落盘）
- `A-0274` [P1] codex/controlled-release-151-pushfix-20261128 门禁预跑（未落盘）
- `A-0275` [P1] codex/controlled-release-151-pushfix-20261128 门禁预跑（未落盘）
- `A-0276` [P1] codex/release151-authoritative-convergence-20261128 门禁预跑（未落盘）
- `A-0277` [P1] codex/release151-authoritative-convergence-20261128 门禁预跑（未落盘）
- `A-0278` [P1] codex/release151-authoritative-convergence-20261128 落盘验收
- `A-0279` [P1] codex/release151-authoritative-convergence-20261128 落盘验收
- `A-0282` [P1] codex/panel-render-fixture-radar-20261129 门禁预跑（未落盘）
- `A-0283` [P1] codex/panel-render-fixture-radar-20261129 落盘验收
- `A-0284` [P1] codex/panel-render-fixture-radar-20261129 落盘验收
- `A-0285` [P1] codex/daemon-lock-pid-reuse-20261129 门禁预跑（未落盘）
- `A-0286` [P1] codex/daemon-lock-pid-reuse-20261129 落盘验收
- `A-0287` [P1] codex/release152-daemon-lock-fix-20261129 门禁预跑（未落盘）
- `A-0288` [P1] codex/release152-daemon-lock-fix-20261129 落盘验收
- `A-0290` [P1] codex/land-align-main-before-precheck-20261129 门禁预跑（未落盘）
- `A-0291` [P1] codex/land-align-main-before-precheck-20261129 落盘验收
- `A-0298` [P1] codex/gate-paused-zstd-origin-20261130 门禁预跑（未落盘）
- `A-0300` [P1] codex/gate-paused-zstd-origin-20261130 门禁预跑（未落盘）
- `A-0301` [P1] codex/gate-paused-zstd-origin-20261130 落盘验收
- `A-0302` [P1] codex/closure-package-init-20261130 门禁预跑（未落盘）
- `A-0303` [P1] codex/closure-package-init-20261130 落盘验收
- `A-0305` [P1] 历史项施工包 ready 的当前主干 runner 门禁复核（更正 A-0304）
- `A-0306` [P1] codex/closure-package-ready-ledger-20261130 门禁预跑（未落盘）
- `A-0307` [P1] codex/closure-package-ready-ledger-20261130 落盘验收
- `A-0308` [P1] codex/acceptance-a0305-verify-20261130 门禁预跑（未落盘）
- `A-0309` [P1] codex/acceptance-a0305-verify-20261130 落盘验收
- `A-0310` [P1] codex/headless-browser-clone-fix-20261130 门禁预跑（未落盘）
- `A-0311` [P1] codex/headless-browser-clone-fix-20261130 落盘验收
- `A-0318` [P1] codex/gate-fixes-clean-20261130 门禁预跑（未落盘）
- `A-0319` [P1] codex/gate-fixes-clean-20261130 落盘验收
- `A-0320` [P1] codex/panel-shot-timeout-20261201 门禁预跑（未落盘）
- `A-0321` [P1] codex/panel-shot-timeout-20261201 落盘验收
- `A-0322` [P1] codex/panel-shot-timeout-20261201 落盘验收
- `A-0323` [P1] codex/resolve-conflict-burden-refresh-20261201 落盘验收
- `A-0324` [P1] codex/conflict-burden-refresh-20261201 落盘验收
- `A-0325` [P1] codex/full-prd-audit-20261201 落盘验收
- `A-0328` [P1] codex/pre-acceptance-evidence-20261202 门禁预跑（未落盘）
- `A-0329` [P1] codex/pre-acceptance-evidence-20261202 落盘验收
- `A-0332` [P1] codex/acceptance-version-binding-20261202b 门禁预跑（未落盘）
- `A-0333` [P1] codex/acceptance-version-binding-20261202b 落盘验收
- `A-0334` [P1] codex/acceptance-full-scope-version-anchor-20261202 门禁预跑（未落盘）
- `A-0335` [P1] codex/acceptance-full-scope-version-anchor-20261202 落盘验收
- `A-0336` [P1] codex/pre-acceptance-evidence-anchor-20261202d 门禁预跑（未落盘）
- `A-0337` [P1] codex/pre-acceptance-evidence-anchor-20261202d 落盘验收
- `A-0338` [P1] codex/status-readonly-conflict-cache-20261202 门禁预跑（未落盘）
- `A-0339` [P1] codex/status-readonly-conflict-cache-20261202 落盘验收
- `A-0340` [P1] codex/preacceptance-current-evidence-20261202 落盘验收
- `A-0349` [P1] codex/preacceptance-install-evidence-fixes-20261202 门禁预跑（未落盘）
- `A-0350` [P1] codex/preacceptance-install-evidence-fixes-20261202 落盘验收
- `A-0354` [P1] codex/resolve-selftest-land-budget-20261129b 落盘验收
- `A-0357` [P1] codex/gate-precheck-void-20261203 门禁预跑（未落盘）
- `A-0358` [P1] codex/gate-precheck-void-20261203 落盘验收
- `A-0364` [P1] codex/resolve-human-gate-waiting-20261203 落盘验收
- `A-0366` [P1] codex/waiting-human-adopt-guard-20261203 落盘验收
- `A-0371` [P1] codex/preacceptance-install-evidence-fixes-20261202 门禁预跑（未落盘）
- `A-0372` [P1] codex/converge-d218251f8b 落盘验收
- `A-0373` [P1] codex/fix-orphan-residue-hash-flake-20261203 落盘验收
- `A-0375` [P1] codex/truth-l0020-gate-evidence-20261203 落盘验收
- `A-0377` [P1] codex/resolve-guard-release-abandon-20261203 落盘验收
- `A-0378` [P1] codex/resolve-release124-abandon-20261203 落盘验收
- `A-0379` [P1] codex/resolve-autonomy-mode-abandon-20261203 落盘验收
- `A-0382` [P1] codex/resolve-salvage-preserve-dirty-20261203 落盘验收
- `A-0383` [P1] codex/resolve-abandon-autonomy-main-port-20261203 落盘验收
- `A-0386` [P1] codex/status-other-project-pending-20261203 门禁预跑（未落盘）
- `A-0387` [P1] codex/status-other-project-pending-20261203 落盘验收
- `A-0391` [P1] codex/tick-truth-sync-branch-guard-20261203 门禁预跑（未落盘）
- `A-0393` [P1] codex/tick-truth-sync-branch-guard-20261203 落盘验收
- `A-0397` [P1] codex/tick-truth-sync-branch-guard-20261203 门禁预跑（未落盘）
- `A-0398` [P1] codex/tick-truth-sync-branch-guard-20261203 落盘验收
- `A-0403` [P1] codex/queue-gate-preflight-pause-20261203 门禁预跑（未落盘）
- `A-0404` [P1] codex/queue-gate-preflight-pause-20261203 落盘验收
- `A-0405` [P1] codex/pause-idle-cycle-evidence-20261203 门禁预跑（未落盘）
- `A-0406` [P1] codex/pause-idle-cycle-evidence-20261203 门禁预跑（未落盘）
- `A-0407` [P1] codex/pause-idle-cycle-evidence-20261203 落盘验收
- `A-0408` [P1] codex/pause-idle-cycle-evidence-20261203 落盘验收

## 你已确认

- `A-0420` [P1] 桌面与手机首屏无文本重叠、横向裁切
- `A-0421` [P1] #harness 分享链接可直达 Harness 区块

## 进度概览

- 累计关闭问题：17 条
- 累计落盘：187 条
- 未决问题：2 条
- 已验收：260 条

