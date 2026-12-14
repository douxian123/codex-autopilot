# 项目宪法（自动投影，勿手改）

> 生成时间 2026-12-14 16:32:17　·　由 `python3 ops/truthctl.py constitution` 从约束/候选/判断台账投影
> 只有人确认过的约束才生效；候选与驳回项保留原话供追溯，不自动参与执行。

生效 6 · 待确认 13 · 已确认待落账 0 · 已驳回 0 · 判断逻辑 32

## 一、生效约束

- **C-0001** [预期/acceptance|panel · 来源 user/有机器门禁] 验收管家必须先自验再打扰用户：没有可复核证据的项不得进入需要你验收；补图必须用户确认，且只追加附件不替用户收口。
  - 验证命令：`python3 ops/test-acceptance-selfcheck.py && python3 ops/test-acceptance-screenshot.py`
- **C-0002** [预期/pm|constraints|panel · 来源 user/有机器门禁] PM 管家只聚合并呈现待确认预期、让路和追问候选；候选不能自动发消息，不能未经确认直接升成生效约束，也不能替用户决定方向、删数据或发布。
  - 验证命令：`python3 ops/test-pm-briefing.py`
- **C-0007** [决策/knowledge-graph · 来源 user/无机器门禁] 凡用户问“是否全都改好了/符合预期/闭环生效”，不能把单条已合并修复或全部自动门禁通过说成全产品闭环；必须分别报告本次问题闭环与全产品闭环，并如实列出 T23/T28/T30/T37/T38、A-0008 公开付费 Beta 等外部阻塞。公开付费 Beta 必须维持 fail-closed，不能为绿灯放宽门禁。
- **C-0008** [决策/frontend/public/browser-extension/*、frontend/src/App.tsx、frontend/src/components/MaterialReadingPanel.tsx、frontend/src/components/EvidenceColumn.tsx、frontend/src/components/SourcePanel.tsx · 来源 user/无机器门禁] 原生信源里的划线/右键信源必须直接进入提问生长入口并自动提交，马上长出图谱；侧边栏是主场。
- **C-0011** [决策/client/index.html、package.json、wrangler.toml、README.md · 来源 user/无机器门禁] 网站的名字不要拿我的名字去写，就保持原来的叫 Portfolio 就好了。
- **C-0012** [返修/client/src/pages/Home.tsx、client/index.html · 来源 user/人验收] ThoughtLoom绝对不是本机安装啊，它是可访问的公网链接啊。

## 二、待确认候选（用户说过，但尚未生效）

- **CC-0001** [高优先/工作流程/预期] 自动挡在需要用户决策、人工验收或注意时，必须主动出现明确提示；同时回到产品路线，列出总体预期、剩余工作、卡点、未推进原因和下一步，不要只展示静态状态。
  - 命中：必须
- **CC-0002** [高优先/工作流程/禁忌] 为什么这么慢？现场要对齐 29 号前的工程闭环、19 层进度百分比、下一步与卡点；主线当前 Release Gates 的口径分叉要修，36 题严格质量 RED 和 50 题真人盲评不能靠放宽门禁解决。
  - 命中：不能
- **CC-0003** [高优先/工作流程/预期] openclaw 小生主动消息爱说空话：已修根因并验证。①7 个定时脚本（agent-{morning-brief,autodraw,evening-review,goodnight,midnight-goodnight,1am-check,2am-sleep}.sh）的 --message 是硬编码模板，20:00 那条「今天推进了什么/学到了什么/明天最重要的一件事」逐字来自脚本，不是模型自由发挥。已改为统一引用 ~/.openclaw/proactive-voice.md（新写的说话规则：必须先读上下文落到具体锚点，无锚点输出 HEARTBEAT_OK）。②小生的实际工作区是 workspace-main，但 MEMORY.md/HEARTBEAT.md/CURRENT_FOCUS.md/PRODUCTS.md 历史上只写在 workspace，他根本读不到自己的记忆，USER.md 也只有 1.2KB 空模板（真实档案 4.3KB 在 workspace）。已用真实文件同步（软链会让 read 工具报 path must be a regular file），并加 bin/sync-agent-workspace.sh 双向同步、7 个脚本每次先调用。③workspace/MEMORY.md 涨到 93925 行/96KB 其中 93822 行是纯空行，来源是 bin/xiaosheng_continuity_scheduler.py 的 sync_context_to_workspace() 里 after_section.rsplit('---',1)[1] 把空行反复接回，已修（strip + \n{3,} 折叠，跑 3 次幂等）并清理文件到 103 行/7KB。④workspace-main/AGENTS.md 原为 OpenClaw 英文默认模板，与 workspace/AGENTS.md 的小生人设冲突，已合并，并把「不输出 HEARTBEAT_OK」改成正确语义。验证：喂真实素材后运行，他输出「生长那条流程，阶段事件只能由后端 progress 帧推上来…谓语读不出来也是同一个根源…应该先把数据补对」，有具体判断无寒暄；无素材时正确输出 HEARTBEAT_OK。注意：workspace 仓库有 139 项他人未提交改动，未在其中提交。
  - 命中：必须、应该、默认、每次
- **CC-0004** [高优先/工作流程/预期] 打开自动挡面板自然语言触发不稳定：用户说“打开自动挡面板”后，Codex 会话只分析入口、没有调用 render_autopilot_panel，侧栏/内联面板都没有出现；需要在触发规范里明确写“必须调用 render_autopilot_panel 工具”，并给小白用户提供可复制指令
  - 命中：必须
- **CC-0005** [高优先/项目/预期] 用户只在一个入口表达，系统负责跨项目/跨窗口路由，不让用户自己选
  - 命中：context_learning、跨会话重复
  - 重复证据：出现 6 次 / 跨 5 个会话
- **CC-0006** [高优先/项目/预期] 验收和交付必须基于真实证据与端到端闭环，不用绿字、记录或可合并替代生效
  - 命中：context_learning、跨会话重复
  - 重复证据：出现 10 次 / 跨 4 个会话
- **CC-0007** [高优先/全局/预期] 状态根解析把「停在旧分支的共享检出」当权威状态根：resolve_state_root 的候选顺序是 (main, trunk, current_worktree())，而 ops/tasks+ops/truth 已签入版本库、每个 worktree 都满足 looks_like_state_root，于是共享检出永远胜出。共享检出 ops/central.config.json 在其检出分支 1a6c56b4 上根本不存在，central_config.load 读不到就退回内置默认 build=npm run build(cwd=frontend)，本仓库没有 frontend，land 门禁必红。2026-11-10 实录：KG_REPO 指向含 config 的工作树时 land 能一路 merge→门禁 ok→落盘；默认解析到共享检出时门禁在 merge 之后必失败。需明确「配置从哪读（代码根 or 状态根）」，或让 config 缺失时 fail-closed 报错而不是静默退回 npm 默认值。
  - 命中：永远、默认
- **CC-0008** [高优先/全局/预期] 【守护起不来·机械根因】install.sh 5.5 段的守护改指被条件锁死：if [ -f "$HOME/Library/LaunchAgents/com.codex-autopilot.daemon.plist" ] 才执行 KG_REPO=.. python3 $DEST/ops/central_daemon.py --install。也就是说：只有『已经装过守护』才会重写 plist 并重启；一旦 plist 缺失（本次实录：活的 com.codex-autopilot.daemon.plist 不存在，只有 .disabled-20261105/.bak-* 一堆），install.sh 静默跳过整段，于是每次安装都成功、守护永远不装、launchctl list 里没有这个 job。product_eval 判据 2『跑得起来』因此恒红（status=not_installed），而 control.json 仍显示 enabled=true/daemon_enabled=true —— 开关绿、进程无，正是本产品最痛的那类静默失效。对照：预置 plist 里 ProgramArguments 指向 releases/0.6.0-preview.50/ops/central_daemon.py，已是旧版本路径，说明这套 repoint 逻辑本身此前也没把它修到当前版本。修法方向（需人拍板）：install.sh 缺 plist 时也应提供一条显式『首次安装守护』路径（或用 --install-daemon 显式开关），而不是把常驻与否只挂在文件是否存在上；重装后必须回读 launchctl list 作为证据。
  - 命中：必须、永远、每次、拍板
- **CC-0009** [高优先/工作流程/预期] 【既存·门禁环境】在部署目录 ~/plugins/codex-autopilot/releases/0.6.0-preview.82 里直接跑 ops/selftest.py 会 exit=1，失败点是 test_installer -> install.sh 报『--state-root 必须是 git 仓库：.../releases/0.6.0-preview.82』（release 目录不是 git 仓）。A/B 对照：换回发版源 40fc0f39 的原版 selftest.py 同样 exit=1，证明与本次 Stop 修复无关，是既存环境问题；同一份 selftest.py 在专属 worktree（git 仓）里跑全绿。影响有限：install.sh --verify 走的是 preview-check.sh 而非 selftest.py。修法方向：test_installer 在非 git 目录里应显式 skip 或造一个 git 夹具，而不是让线上部署位置的总闸恒红。
  - 命中：必须
- **CC-0010** [高优先/全局/预期] 【自治等级·observe 模式 + explicit/inferred 两级授权】现状是开关制（auto_exec on/off），要么全自动要么不动。要改成：新管家/pass 先跑 observe（只记录我本来会做什么 + 依据 + 影响面，不执行），人确认后再转 auto；把授权分 explicit（用户明确要求）与 inferred（系统推断），inferred 一律不得触发破坏性动作（合并/删除/发布/改方向）。pass_registry 已有 mode（observe/propose/auto）字段，缺的是默认 observe 起步 + 转正判据 + 面板上让人一眼看到 observe 期的建议这条链。
  - 命中：不得、一律、默认
- **CC-0011** [高优先/工作流程/禁忌] 【自动挡·防丢失】kgctl land 的真相镜像在状态根与 main 的 progress.jsonl/acceptance.jsonl 出现同 ID 不同内容时，会整文件覆盖远端当前台账：本轮 P-0080 关闭记录覆盖了上轮 P-0079 land 记录，本轮 A-0006 覆盖了上轮 A-0006 验收记录。已用新唯一 ID P-0082/A-0071 补回并记录，但根因未修。需要把 JSONL 合并改成按 identity 行级并集或禁止复用/覆盖同 ID，确保并发 land 不丢历史。
  - 命中：禁止、确保
- **CC-0012** [高优先/工作流程/禁忌] 【原生 Codex 面板设计闭环】把已调研的 @openai/apps-sdk-ui 官方设计系统、MCP Apps 协议、万法归一置顶总调度窗与子线程命名法则落成可验证的面板契约：首屏三问、原生 token 优先、最多两个动作、证据折叠、线程 section/命名与宿主能力边界，更新设计文档和门禁，禁止把缓存插件当源码，不碰共享 checkout 脏文件。
  - 命中：禁止
- **CC-0013** [高优先/模块/禁忌] 这个面板现在真的能够正常运行在运作吗？怎么全都是报红点点报错还是什么东西？而且这个面板现在的信息承载量怎么少了这么多？连最基础的施工地图、整体进度、项目文件夹这些都不见了，还有面向用户的汇报简语呢？我们之前讨论了这么多对于面板上设计的需求预期，怎么现在删减成这样了？谁让你删这么多的？我们今天讨论了这么多，整个面板的设计方案我觉得已经很清楚了呀。你能不能去找一下那个上下文？我们梳理过这么多遍，到头来还是把它当耳边风一样。
  - 命中：不能

## 三、已确认待落账

- （没有已确认但还没在生效约束里看到的候选）

## 四、已驳回（不自动复活）

- （没有已驳回条目）

## 五、判断逻辑

- **J-0001** [product-architecture] 自动挡架构按“谁能改变事实”分平面，不按愿望数量加管家；全局健康只读，PM 不自动追问，验收截图不替人收口。
  - 为什么：DeepSeek Super-agent 与开源方案已把 Router/Worker/隔离 worktree/面板做成熟；继续平铺角色只会增加注意力成本。我们的价值应集中在可验证真相、落盘防丢失和首屏注意力纪律，并把不能自动化的部分清楚交还用户。
- **J-0004** [arch] 结果代理分是产品结果的代理与审计入口，不是用户结果真值。
  - 为什么：结果代理分只读可核验的结果代理信号；首问闭环率取不到时整体 unknown，unknown 不计 0；机器命令绿灯只算运行证据，不冒充用户结果真值。
- **J-0005** [product-architecture] 跨项目长期目标必须显式登记和显式收口，聊天中的一句话不能直接升成生效目标；账本未知时如实显示 unknown，不能伪装成 0；关系细节只进高级区折叠展示，不占首屏注意力。
  - 为什么：关系层服务跨项目长期目标，自动推断会把聊天里的一次性表达变成未经确认的生效约束；显式登记、Fail-closed 读取和面板折叠展示才能同时保住连续性与用户注意力。
- **J-0006** [arch] 守护首次安装必须显式授权；安装命令成功不等于常驻生效，只有 launchctl 回读到 running+pid 才算成功。
  - 为什么：用户明确要求不影响正常工作进程，且不允许开关绿进程无；常驻属于改变后台行为，应显式授权。安装命令成功和守护真在跑是两件事，后者必须以 launchctl 回读为证。
- **J-0007** [arch] 守护脚本必须按 launchd 固定解释器做兼容门禁：snapshot_prune.py 用 typing.Optional/List/Dict/Tuple，并由 /usr/bin/python3 -m py_compile 锁定 Python 3.9 兼容。
  - 为什么：Python 3.9 是 launchd plist 固定的系统解释器；3.10+ 类型语法在编辑机可编译但在守护机上会 TypeError。守护脚本与其门禁必须用实际执行解释器验证，不能靠开发机默认 Python。
- **J-0009** [design] 面板首屏只回答要不要我、是否在干对的事、替我做成了什么；落点预览用一行浅灰提示，不新增卡片，判不清必须明说，默认落账也必须写出当前项目。
  - 为什么：首屏注意力有限；面板应是挡风玻璃而非管家工作台。先让落点可见，才能减少错账本和用户盯盘；只读预览的每一句话都必须和真实提交的落点一致。
- **J-0010** [gate] 面板新增能力必须同步进工具契约门禁和渲染状态门禁，不能只靠功能测试：功能合入不等于回归防线存在。
  - 为什么：功能合入只证明当时写对了，不证明以后不会被误删。本次发现面板已调用 route_preview，但 selftest 只断言 called <= tool_names，删掉预览仍会绿；panel_render_check 也只覆盖 resolved。规范的文字输给顺手，必须把工具调用、cwd 依据、DOM 元素和三种真实渲染文案都写成机器断言，才能让能力长期成立。
- **J-0011** [process] 修复完成后必须同步翻 ledger 状态，否则闭环率会把已修复问题算成未闭环。
  - 为什么：修复有证据但状态没翻，会让闭环率把已修复问题继续算成未闭环；状态翻转要和证据、进展记录同轮落盘。
- **J-0012** [arch] 常驻自追踪必须幂等：真相内容没变时不重写生成视图和生成时间。
  - 为什么：每拍自动综合若把生成时间当内容变化，会产生假进展、无意义脏文件和反复冲突；内容指纹必须排除时间戳，只有事实变化才允许改生成视图。
- **J-0013** [architecture] 管家是责任视图而非人类岗位表；运行时按 execute/control/evaluate 分工，状态管家的路线效用职责只做只读检测与授权后的复核闭环，不声称全局最优。
  - 为什么：按人类岗位切 Agent 会把组织协同开销搬进运行时；自动挡应复用 Codex session/worktree/skill/MCP/daemon，只把责任做成可解释、可验证的边界。最优不是全局可判定的口号，而是目标可核对、偏离可发现、纠偏有边界、纠偏后复测的闭环；判据不足必须 unknown。
- **J-0014** [arch] 路线与效用健康不是新增管家或自动纠偏器，而是 evaluate 层的只读责任视图；最优是可证伪闭环，目标是目标可核对、偏离可发现、纠偏有边界、纠偏后复测。
  - 为什么：用户明确质疑按人类职能拆管家的合理性；运行时应按 execute/control/evaluate 组织责任，路线与效用健康只做只读发现、append-only 留账和 propose_review，不能自动纠偏，也不能把 unknown 冒充正常。
- **J-0016** [process] CLI 写命令的帮助探测不得用 unsupported flag 试探；未知参数可能被子命令当成标题或正文并写入账本，先读总帮助或源码，确认支持后再调用。
  - 为什么：2026-11-20 现场误触：truthctl accept 不支持 --help，直接探测把帮助请求登记成验收项 A-0138；帮助/参数探测必须先读 --help 总览或源码，不能把未知 flag 当真实业务输入提交给写命令。
- **J-0019** [workflow] 源码合并不等于现场生效：换代必须回读 install-state、release 元数据、daemon plist 和 live PID 四重一致；取不到写 unknown，不写 0 或正常。
  - 为什么：2026-11-22 宪法页修复在源码和手工 tick 已通过，但当前安装版 .121 仍不含修复；只有受控换代并回读现场才能证明用户现场生效。
- **J-0002** [process] 原生直连派活的最后一道闸是官方 remote-control 的 ChatGPT 登录/配对，不是 socket 路径或协议；不能用 API key 冒充 ChatGPT 身份，也不应把独立 app-server 会话包装成桌面宿主实时窗口。
- **J-0003** [product] 机器闭环和人工验收不能混为一谈
- **J-0029** [process] 用户明确要求中心窗口作为产品总监/调度者时，应主动派活并监视其他窗口，而不是在一个窗口死磕；派活后中心窗口仍需负责集成、门禁、合并和四段式收口。
  - 为什么：用户在本轮直接纠正：一个窗口干不完就作为中心窗口派活、监视进度，不要死磕。
- **J-0018** [workflow] 源码合并不等于现场生效：换代必须回读四重现场证据
  - 为什么：2026-11-22 宪法页修复在源码和手工 tick 已通过，但当前安装版 .121 仍不含修复；只有受控换代并回读现场才能证明用户现场生效。
- **J-0020** [process] 诊断「部分 Codex 对话持续报 upstream_stream_cut」时，先按精确错误对象匹配 emitter，再用 proxy.log 的 ROUTE 行按 thread_id 核对实际模型线路；同一时刻其他线程正常不能排除单线程绑定坏线路。
  - 为什么：2026-11-23 实测两条截图线程均显式请求 ok8888-gpt@gpt-6.1-sol 并转发到 127.0.0.1:15723，桥日志同窗连续 read timeout；按 provider/线程分桶比按时间相关性可靠。
- **J-0023** [process] 验收问题必须先证明当前源码和当前 main 的基线，再区分本轮回归、门禁字面量漂移和主线既有红灯；冲击性措辞只作为缺陷线索，不作为已修复或已闭环的证据。
  - 为什么：本轮先被总结误导认为门禁只剩超时，实际逐项检查发现分支落后主线、两条断言漂移、一条 origin/main 自身红灯；只有现场对照才能给出可信闭环结论。
- **J-0024** [product] 真实用户走查的完成判定必须按题同时看终态、首值、内容相关性、移动端可见性和刷新后状态；done 帧出现但只有一张无证据残句，或 30 秒后出现大量跑题来源，都不能算符合预期。
  - 为什么：30 题回放中 W001 单题已通过，但 case-02 仍以一张残缺比较句收尾，case-05 出现 PMF/FGFA/概率密度函数等跑题来源，多题移动端中心卡被裁切；只盯 W001 会误判全产品闭环。
- **J-0021** [design] 原生窄面板压缩时，项目卡（含整体进度和一句汇报简语）、施工地图、项目文件夹、管家健康是信息承载底线；后台候选与历史冲突不能用橙色报错语义表达。
  - 为什么：用户明确说今天已把面板设计讨论清楚，不能再把首屏四项当耳边风；压缩只能调整密度和位置，不能移除判断项目状态所需的最小面。
- **J-0025** [process] 公开 beta 的用户可见文档只有在对应 tag/prerelease 或公开文档站更新后才算交付；源码 main 落盘只能证明工程闭环，不能写成公开用户现场已经看到。
  - 为什么：本轮把多管家加载确认说明合进源码 main 后，公开 tag 和安装态仍是 .140；三口径必须分开，避免用工程绿灯替代用户现场生效。
- **J-0026** [process] 落盘门禁必须从正在验证的目标树加载门禁模块，不能从当前已安装 runner 的 ops 目录加载；否则目标树已修好的证据会被旧 runner 否定，形成机器假红。
  - 为什么：2026-11-24 panel-design-restore 的 land gate 用已安装 .140 的旧 experience_evidence.py，重复报 focus-visible: refresh:no visible focus ring；同一棵目标树自己的 runner 连跑 5 次 0 fails，正式 gate 改用目标树模块后机器项全绿，只剩人工体验签收。
- **J-0027** [process] 当旧 runner 与当前目标树证据冲突时，以目标树可复现的机器证据为准；机器全绿但人工体验未签收时停在人工闸口，不代签也不重复跑同一失败命令。
  - 为什么：panel-design-restore-20261124: 目标树 experience_evidence PASS 48/48 fresh=True screenshots=4、panel_render_check --no-shot 全 PASS，直接 land_gate 的 machine_reason=None；只剩 A-0187..A-0192、A-0022、A-0044 人工体验项未由人确认。
- **J-0028** [process] 陈旧机器验收要看最新证据：被后续 verified/landed/superseded 或目标树复核覆盖的旧 todo 转 void，不删除历史；人工验收项保持 todo 等待真人拍板。
  - 为什么：追加式台账里的旧 todo 若已有同事项后续 verified/landed/superseded 证据，继续显示会制造假待办；但 needs_human 项即使有机器证据也不能转 verified。void 用于撤回过期机器记录，verified 用于有真实复核的证据。
- **J-0030** [process] 命题全链路是否闭环必须分层回答：普通命题主链局部闭环不等于全产品或图谱产物质量达标；判定依据是当前真相层、T37/T38/T39 状态、真实用户走查问题是否关闭，以及同运行身份的全量发布门禁证据。
  - 为什么：用户反复追问「闭环了吗/是否达到预期」，历史中多次把局部 PASS、门禁绿或远端缺失当成整体闭环；当前审计明确显示普通命题主链验收通过，但 T37/T38/T39 与多条走查质量项仍 open。
- **J-0031** [process] 用户要求专项负责人对真实运行效果负责时，中心窗口可派只读核查窗口并行验证现场身份与用户动作链路，但代码修复、门禁和落盘必须留在同一主窗口避免无人认领改动。
  - 为什么：用户明确要求中心调度窗口派活，同时项目规则要求避免共享 checkout 的在途改动。
- **J-0032** [process] product_eval 5/5 只证明机器发布判据当前为绿，不能替代官方网页授权、真人验收、持续试用或发布授权；这些缺口未闭环时保持 PRD 部分闭环判定。
  - 为什么：2026-11-30 15:34 现场 product_eval 5/5，但官方隔离档 Not logged in、can_dispatch=false、九项 A-id 与三条 L 项未签收；不能把机器判据当全量闭环。
- **J-0033** [process] 官方隔离档登录与双窗口配对需要真人完成 OAuth；API key 主档不能被代理切换，不能复用过期 OAuth 链接，只有 can_dispatch=true 才能把原生派活记为闭环。
  - 为什么：2026-11-30 15:34 官方档 Not logged in、auth.json 不存在、1455 无监听，原生探针 connected=false/can_dispatch=false；codex app 无 profile 或 CODEX_HOME 参数。
- **J-0034** [process] 冲突分支不能只看 ahead 行数；凡与 main 的 tree diff 出现大规模删除旧资产或覆盖较新 truth/resolve 快照，一律判为旧基线重复并保留不动，不能用 resolve/reset 清理带未提交产物的遗留 worktree。
  - 为什么：2026-11-30 16:15 对 9 条冲突分支复核：最轻分支的旧 resolve 快照会覆盖当前台账，guard/project-autonomy/prd/release 旧分支相对 main 分别有 3.9 万至 8.6 万行删除；这些是旧基线，不是待合入工程项。
- **J-0035** [process] 有专门判据的验收项必须由独立证据入口落账；普通发布、版本一致性或工程测试即使全绿也不能反填通过，否则会把未验证项伪装成闭环。
  - 为什么：本轮 DEP-004 从 unknown 推进到 pass 靠的是临时现场真装真回滚与回滚后入口健康探针，而不是 product_eval 五条判据；反填尝试曾被采集器单测正确拒绝。
- **J-0036** [process] 冲突任务是否存在以当前绑定状态根与 origin/main 的 resolve.json 为准；旧状态根的 needs_agent 只是回放，不能据此改文件或落盘。
  - 为什么：旧状态根 autopilot-resolve-prepare 仍列出 needs_agent 冲突任务，但新状态根与 origin/main 的 resolve.json 没有这两个 slug；旧工作树 marker 是旧绑定快照。此时先在权威状态根执行 resolve --list 与 origin/main 台账核对，避免把旧根回放当真实任务去改文件或落盘。

## 六、未接线与缺口

- `C-0007` 凡用户问“是否全都改好了/符合预期/闭环生效”，不能把单条已合并修复或全部自动门禁通过说成全产品闭环；必须分别报告本次问题闭环与全产品闭环，并如实列出 T23/T28/T30/T37/T38、A-0008 公开付费 Beta 等外部阻塞。公开付费 Beta 必须维持 fail-closed，不能为绿灯放宽门禁。 —— 未接机器门禁，靠人验收或纯记录
- `C-0008` 原生信源里的划线/右键信源必须直接进入提问生长入口并自动提交，马上长出图谱；侧边栏是主场。 —— 未接机器门禁，靠人验收或纯记录
- `C-0011` 网站的名字不要拿我的名字去写，就保持原来的叫 Portfolio 就好了。 —— 未接机器门禁，靠人验收或纯记录
- `C-0012` ThoughtLoom绝对不是本机安装啊，它是可访问的公网链接啊。 —— 未接机器门禁，靠人验收或纯记录
- `CC-0001` 自动挡在需要用户决策、人工验收或注意时，必须主动出现明确提示；同时回到产品路线，列出总体预期、剩余工作、卡点、未推进原因和下一步，不要只展示静态状态。 —— 高优先候选仍待人确认，尚未生效
- `CC-0002` 为什么这么慢？现场要对齐 29 号前的工程闭环、19 层进度百分比、下一步与卡点；主线当前 Release Gates 的口径分叉要修，36 题严格质量 RED 和 50 题真人盲评不能靠放宽门禁解决。 —— 高优先候选仍待人确认，尚未生效
- `CC-0003` openclaw 小生主动消息爱说空话：已修根因并验证。①7 个定时脚本（agent-{morning-brief,autodraw,evening-review,goodnight,midnight-goodnight,1am-check,2am-sleep}.sh）的 --message 是硬编码模板，20:00 那条「今天推进了什么/学到了什么/明天最重要的一件事」逐字来自脚本，不是模型自由发挥。已改为统一引用 ~/.openclaw/proactive-voice.md（新写的说话规则：必须先读上下文落到具体锚点，无锚点输出 HEARTBEAT_OK）。②小生的实际工作区是 workspace-main，但 MEMORY.md/HEARTBEAT.md/CURRENT_FOCUS.md/PRODUCTS.md 历史上只写在 workspace，他根本读不到自己的记忆，USER.md 也只有 1.2KB 空模板（真实档案 4.3KB 在 workspace）。已用真实文件同步（软链会让 read 工具报 path must be a regular file），并加 bin/sync-agent-workspace.sh 双向同步、7 个脚本每次先调用。③workspace/MEMORY.md 涨到 93925 行/96KB 其中 93822 行是纯空行，来源是 bin/xiaosheng_continuity_scheduler.py 的 sync_context_to_workspace() 里 after_section.rsplit('---',1)[1] 把空行反复接回，已修（strip + \n{3,} 折叠，跑 3 次幂等）并清理文件到 103 行/7KB。④workspace-main/AGENTS.md 原为 OpenClaw 英文默认模板，与 workspace/AGENTS.md 的小生人设冲突，已合并，并把「不输出 HEARTBEAT_OK」改成正确语义。验证：喂真实素材后运行，他输出「生长那条流程，阶段事件只能由后端 progress 帧推上来…谓语读不出来也是同一个根源…应该先把数据补对」，有具体判断无寒暄；无素材时正确输出 HEARTBEAT_OK。注意：workspace 仓库有 139 项他人未提交改动，未在其中提交。 —— 高优先候选仍待人确认，尚未生效
- `CC-0004` 打开自动挡面板自然语言触发不稳定：用户说“打开自动挡面板”后，Codex 会话只分析入口、没有调用 render_autopilot_panel，侧栏/内联面板都没有出现；需要在触发规范里明确写“必须调用 render_autopilot_panel 工具”，并给小白用户提供可复制指令 —— 高优先候选仍待人确认，尚未生效
- `CC-0005` 用户只在一个入口表达，系统负责跨项目/跨窗口路由，不让用户自己选 —— 高优先候选仍待人确认，尚未生效
- `CC-0006` 验收和交付必须基于真实证据与端到端闭环，不用绿字、记录或可合并替代生效 —— 高优先候选仍待人确认，尚未生效
- `CC-0007` 状态根解析把「停在旧分支的共享检出」当权威状态根：resolve_state_root 的候选顺序是 (main, trunk, current_worktree())，而 ops/tasks+ops/truth 已签入版本库、每个 worktree 都满足 looks_like_state_root，于是共享检出永远胜出。共享检出 ops/central.config.json 在其检出分支 1a6c56b4 上根本不存在，central_config.load 读不到就退回内置默认 build=npm run build(cwd=frontend)，本仓库没有 frontend，land 门禁必红。2026-11-10 实录：KG_REPO 指向含 config 的工作树时 land 能一路 merge→门禁 ok→落盘；默认解析到共享检出时门禁在 merge 之后必失败。需明确「配置从哪读（代码根 or 状态根）」，或让 config 缺失时 fail-closed 报错而不是静默退回 npm 默认值。 —— 高优先候选仍待人确认，尚未生效
- `CC-0008` 【守护起不来·机械根因】install.sh 5.5 段的守护改指被条件锁死：if [ -f "$HOME/Library/LaunchAgents/com.codex-autopilot.daemon.plist" ] 才执行 KG_REPO=.. python3 $DEST/ops/central_daemon.py --install。也就是说：只有『已经装过守护』才会重写 plist 并重启；一旦 plist 缺失（本次实录：活的 com.codex-autopilot.daemon.plist 不存在，只有 .disabled-20261105/.bak-* 一堆），install.sh 静默跳过整段，于是每次安装都成功、守护永远不装、launchctl list 里没有这个 job。product_eval 判据 2『跑得起来』因此恒红（status=not_installed），而 control.json 仍显示 enabled=true/daemon_enabled=true —— 开关绿、进程无，正是本产品最痛的那类静默失效。对照：预置 plist 里 ProgramArguments 指向 releases/0.6.0-preview.50/ops/central_daemon.py，已是旧版本路径，说明这套 repoint 逻辑本身此前也没把它修到当前版本。修法方向（需人拍板）：install.sh 缺 plist 时也应提供一条显式『首次安装守护』路径（或用 --install-daemon 显式开关），而不是把常驻与否只挂在文件是否存在上；重装后必须回读 launchctl list 作为证据。 —— 高优先候选仍待人确认，尚未生效
- `CC-0009` 【既存·门禁环境】在部署目录 ~/plugins/codex-autopilot/releases/0.6.0-preview.82 里直接跑 ops/selftest.py 会 exit=1，失败点是 test_installer -> install.sh 报『--state-root 必须是 git 仓库：.../releases/0.6.0-preview.82』（release 目录不是 git 仓）。A/B 对照：换回发版源 40fc0f39 的原版 selftest.py 同样 exit=1，证明与本次 Stop 修复无关，是既存环境问题；同一份 selftest.py 在专属 worktree（git 仓）里跑全绿。影响有限：install.sh --verify 走的是 preview-check.sh 而非 selftest.py。修法方向：test_installer 在非 git 目录里应显式 skip 或造一个 git 夹具，而不是让线上部署位置的总闸恒红。 —— 高优先候选仍待人确认，尚未生效
- `CC-0010` 【自治等级·observe 模式 + explicit/inferred 两级授权】现状是开关制（auto_exec on/off），要么全自动要么不动。要改成：新管家/pass 先跑 observe（只记录我本来会做什么 + 依据 + 影响面，不执行），人确认后再转 auto；把授权分 explicit（用户明确要求）与 inferred（系统推断），inferred 一律不得触发破坏性动作（合并/删除/发布/改方向）。pass_registry 已有 mode（observe/propose/auto）字段，缺的是默认 observe 起步 + 转正判据 + 面板上让人一眼看到 observe 期的建议这条链。 —— 高优先候选仍待人确认，尚未生效
- `CC-0011` 【自动挡·防丢失】kgctl land 的真相镜像在状态根与 main 的 progress.jsonl/acceptance.jsonl 出现同 ID 不同内容时，会整文件覆盖远端当前台账：本轮 P-0080 关闭记录覆盖了上轮 P-0079 land 记录，本轮 A-0006 覆盖了上轮 A-0006 验收记录。已用新唯一 ID P-0082/A-0071 补回并记录，但根因未修。需要把 JSONL 合并改成按 identity 行级并集或禁止复用/覆盖同 ID，确保并发 land 不丢历史。 —— 高优先候选仍待人确认，尚未生效
- `CC-0012` 【原生 Codex 面板设计闭环】把已调研的 @openai/apps-sdk-ui 官方设计系统、MCP Apps 协议、万法归一置顶总调度窗与子线程命名法则落成可验证的面板契约：首屏三问、原生 token 优先、最多两个动作、证据折叠、线程 section/命名与宿主能力边界，更新设计文档和门禁，禁止把缓存插件当源码，不碰共享 checkout 脏文件。 —— 高优先候选仍待人确认，尚未生效
- `CC-0013` 这个面板现在真的能够正常运行在运作吗？怎么全都是报红点点报错还是什么东西？而且这个面板现在的信息承载量怎么少了这么多？连最基础的施工地图、整体进度、项目文件夹这些都不见了，还有面向用户的汇报简语呢？我们之前讨论了这么多对于面板上设计的需求预期，怎么现在删减成这样了？谁让你删这么多的？我们今天讨论了这么多，整个面板的设计方案我觉得已经很清楚了呀。你能不能去找一下那个上下文？我们梳理过这么多遍，到头来还是把它当耳边风一样。 —— 高优先候选仍待人确认，尚未生效

## 七、书面宪法引用

### `docs/PROJECT_GLOBAL_RULES.md`

> # 项目全局规则
>
> 这是用户反复强调的长期诉求压缩入口。进入任何项目的实质工作前，如果项目根目录存在本文件，必须先读完并遵守；禁止让用户重复提这里已经写明的要求。
>
> 本文件是书面宪法源，不是第二套真相：生效状态仍以 `ops/truth/constraints.jsonl` 为准，候选与驳回仍以 `ops/truth/constraint_candidates.jsonl` 为准。用户说过的返修诉求或明确规则，无论针对全项目、全局还是工作流程，都必须先进入候选区，保留原话、来源、范围、优先级和证据；只有人工确认后才写入生效约束并参与门禁。
>
> ## 位置与推进
>
> 1. 位置确认一个任务只做一次：已经确认过自己在专属 worktree，后续轮次不许再把 `git rev-parse` / `git status` 当整轮工作，更不许只复述「还在专属 worktree 里」而不推进实质任务。
> 2. 确认命令必须和实质工作合在同一轮发出；任何一轮的输出都必须包含除自检之外的真实进展，读码、改码、跑验证至少其一。
> 3. 顶层是共享 checkout（`knowledge-graph`）且脏文件几十上百时，先 `./scripts/new-task.sh <任务名>` 到自己的 worktree 干活。
>
> ## 已有改动
>
> 4. 禁止「先改后搬」：已经改了的先 `git diff -- <你的文件>`，全是自己的就按整个文件搬；混着别人的就停下说明归属、等用户裁决，不要逐 hunk 硬搬。
>
> ## 读码纪律
>
> 5. 读代码先查 `docs/CODE_MAP.md` 拿行号，再 `sed -n` 只读 30–50 行；大文件（如 `aiService.ts` 2.5 万行）不整读、不反复扫同一文件。
>
> ## 长任务收尾
>
> 6. 只有当这一步任务真的做完、或确实需要用户确认才能继续时，才允许结束回合。
> 7. 结束回合前必须留下正文结论，说清做了什么、证据是什么、还差什么；只跑工具不写正文，等同于「跑着跑着停了」。
> 8. 本轮已经连续三次以上工具调用、且还有明确的下一步（读代码、改文件、跑验证），必须继续调用工具推进，不得用「我先汇报一下」「接下来我会」这类一句话总结结束回合。
> 9. 只读调查（查分支、看日志、curl 健康检查）本身就是正常推进；只要还有明确的下一步，就继续做完再结束回合。
> 10. 短问答、单次翻译、单条命令不受本节约束，直接正常回答即可。
>
> ## 机器校验
>
> - `python3 ops/test-project-constitution.py` 验证本文件被 `ops/project_constitution.py` 投影到 `docs/PROJECT_CONSTITUTION.md`，且「书面宪法文件不存在」缺口消失。
> - `python3 ops/selftest.py` 覆盖自动挡总门禁；新增或修改本文件的同一轮必须真实运行相关门禁并记录命令、cwd 与退出码。

### `docs/experience/GENERAL_EXPERIENCE_CONSTITUTION.md`

> # 通用体验宪法
>
> 这是 Codex 自动挡引用的跨产品体验原则摘要，不是自动挡的品牌方案，也不规定统一的颜色、字号、字体、圆角、栅格或间距。
>
> ## 层级
>
> 1. **正式标准**：以 WCAG 等具有明确适用范围和可测试成功条件的标准为准，作为适用产品的合规底线。
> 2. **行业共识**：从 GOV.UK、USWDS、Carbon、Primer、Fluent、Material 等成熟体系交叉提炼，用于设计判断，不冒充统一数值标准。
> 3. **项目决策**：颜色、字号、字体、栅格、间距、圆角、密度、动效和组件尺寸由项目根据用户、内容、平台和任务风险定义，并通过真实场景验证。
>
> ## 自动挡必须保留的判断
>
> - 语义先于样式，任务先于装饰。
> - 相关信息靠近，不相关信息分开；信息层级应能被扫描和解释。
> - 默认路径保持简单，低频复杂性渐进暴露。
> - 同一概念、操作和状态保持一致；差异只表达真实差异。
> - 默认、加载、空、无结果、错误、成功、禁用和权限限制等适用状态必须可见、可理解、可恢复。
> - 关键状态不能只靠颜色表达。
> - 响应式是内容和操作的重排，不是把整页机械缩小。
> - 可访问性进入组件、浏览器验证和上线验收，而不是交付后的附加检查。
> - 项目例外必须有原因、影响范围和验证证据。
>
> ## 不得伪造的结论
>
> - 不能把 8px、14px、16px、48px 或某个圆角值说成所有产品的行业标准。
> - 不能把“用了 Material、Carbon、Fluent 或 GOV.UK”说成体验质量已通过。
> - 不能把截图生成成功说成信息架构、任务完成或审美已经通过。
> - 不能用模型自评替代需要人判断的注意力顺序、信息负担和整体体验。
>
> ## 来源
>
> - W3C WCAG 2.2：https://www.w3.org/TR/WCAG22/
> - GOV.UK Design System：https://design-system.service.gov.uk/
> - U.S. Web Design System：https://designsystem.digital.gov/
> - Carbon Design System：https://carbondesignsystem.com/
> - Primer：https://primer.style/
> - Fluent 2：https://fluent2.microsoft.design/
> - Material Design 3：https://m3.material.io/
