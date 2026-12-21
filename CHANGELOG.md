# Changelog

## 0.6.0-preview.152 (2026-12-21)

第一个真正干净的公开版。此前的公开整理（README 改成面向首次访问者的产品主页、
新增公开架构说明、插件说明改为安装者视角、新项目安装改用独立空白种子、清理失效
的开发交接与临时审计文件）连同这一轮的文档面清理，第一次随本版一起发布。

- 移除公开 `main` 上的 `docs/COCKPIT_BRIEF.md`、`docs/PROJECT_CONSTITUTION.md`
  （含个人路径与内部约束台账投影）。
- `.gitignore` 补上这几份内部心跳/约束台账，从根上阻断 `tick` 的
  `chore(truth)` 再次把它们同步回 `main`（之前几次只删文件不进 ignore，被同步回来）。
- 修复 `_zstd_path()` 的硬编码路径：只认 `/opt/homebrew`、`/usr/local`、`/usr/bin`
  三处，换一台 zstd 装在 `~/.homebrew/bin` 的机器就会让总闸直接红；现在也找
  `~/.homebrew/bin`、`~/.linuxbrew/bin`。
- README 安装要求补上：目标项目必须是一个 git 仓库。
- 公开安装入口统一到本清理版 `v0.6.0-preview.152`。

> 更正：本 CHANGELOG 早前曾把这批公开整理写在 `0.6.0-preview.151 (2026-12-14)`
> 名下，但那批改动并不在真正的 `v0.6.0-preview.151` tag 里（该 tag 打于
> 2026-11-28，其 CHANGELOG 顶格仍是 `.140`，也不含公开架构说明）。这版是它们
> 首次真正发布。

## 0.6.0-preview.140 (2026-11-23)

B1 本地主链公开 beta 补丁版。

- 修复 Codex 升级后旧 MCP 进程仍在跑时的面板误导：原因、当前状态和恢复步骤现在会明确说“完全退出并重新打开 Codex”，不再先让用户重跑 `install.sh`。重跑安装不会替换已经启动的进程。
- 真正的绑定失效（缺 `KG_REPO`、状态根不是项目账本等）仍保持原有重装指引，两种故障不再混为一谈。
- `binding_health()` 现在把陈旧运行代码标记传给面板；新增 `ops/test-binding-recovery-action.py` 并登记进总闸，防止这类文案回归。

## 0.6.0-preview.139 (2026-11-23)

B1 本地主链小范围试用准备。

- 默认安装只装插件主链：不首次安装 launchd 常驻、不维护已装的本机 guards / hooks、不切换 provider。安装结束会明确打印跳过范围。
- 本机能力改为逐项 opt-in：`--enable-local-guards` 只启用资源准入 hook 并维护已存在的守护；`--install-daemon` 是唯一允许首次安装常驻的开关。
- 跨机移植默认排除 `~/.codex/auth.json`，新增 `--include-auth` 显式开关；一次性令牌与明文 HTTP 的风险提示保留。
- 修复资源准入 hook 安装路径回归：配置模板改用当前用户目录，安装器会把 `__CODEX_HOOK_HOME__` 展开到 `$HOME/.codex/hooks/resource-admission.py`，并补了源码与安装后路径回归。
- `disk_reap.py` 和 watchdog 的日志、label、plist 路径支持环境变量覆盖，便于隔离 HOME 验收，不碰本机真实 LaunchAgents。
- 新增 `docs/BETA_LOCAL_TRIAL.md`，覆盖安装、验证、回滚、API key 与 ChatGPT 订阅差异，以及 B1 的能力边界。

更早版本的历史见 Git 提交记录。
