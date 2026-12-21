# 本机安装与试用

公开 beta：`0.6.0-preview.152`

可以从 GitHub 的
[`v0.6.0-preview.152`](https://github.com/douxian123/codex-autopilot/releases/tag/v0.6.0-preview.152)
获取源码。安装器会把插件装进独立的版本目录，不覆盖旧版本。

## 安装要求

- macOS
- 已经安装并登录 Codex
- 一个准备让 Codex Autopilot 工作的本机项目目录，且它必须是一个 git 仓库（`install.sh` 会检查 `--state-root 必须是 git 仓库`）

```bash
git clone --branch v0.6.0-preview.152 --depth 1 \
  https://github.com/douxian123/codex-autopilot.git
cd codex-autopilot
./install.sh --refresh-plugin /absolute/path/to/your-project
```

默认安装只装插件主链，不接管 launchd、hooks 或模型 provider。
安装完成后，完全退出并重新打开 Codex，再新建会话，让插件和 MCP 工具重新加载。

## 验证入口

在新会话中输入：

```text
请调用 render_autopilot_panel 工具打开 Codex Autopilot 面板。
```

面板出现，并且首屏能显示当前项目、正在处理什么、下一步和需要你处理的事项，
才算入口可用。如果当前旧会话提示工具不存在，先新开会话；仍然不可用时，完全退出
Codex 后重开。

也可以从命令行核对安装状态：

```bash
cat ~/plugins/codex-autopilot/install-state.json
codex plugin list --json
```

安装状态中的 `version` 应与实际安装的版本一致，插件列表中的 Codex Autopilot 应为启用状态。

## 本机能力开关

默认安装不会改动本机常驻服务。确有需要时，逐项显式开启：

```bash
./install.sh --enable-local-guards      # 启用资源准入 hook，并维护已存在的守护
./install.sh --install-daemon           # 安装后台常驻守护
```

这两个开关都不是基础预览的必需项。尤其是后台常驻，使用前应先确认自己的本机
环境。

## 回滚

```bash
./install.sh --list-releases
./install.sh --rollback
```

回滚只还原自动挡的 marketplace 入口；项目账本与旧版本目录不会被删除。若已经显式启用过本机 guards/daemon，要按当时的 plist 状态另行评估，B1 默认安装不替你撤销这些显式选择。

## 当前能力范围

本机主链已经可以运行：需求进入、项目归属、上下文找回、独立工作区实现、验证和合入
都有对应实现。自动执行默认关闭；从一个需求稳定闭环和跨项目长期运行仍未完成。
当前适合熟悉 Codex 的用户试用，还不适合把未审查的真实工作无条件交出去。

产品方向、删除数据、发布、权限变更和不可逆外部操作仍然需要用户决定。

## 模型与账号

Codex Autopilot 不改变 Codex 的登录方式，也不要求额外配置模型 provider。
模型账号、用量和权限由 Codex 本身决定；本机插件预览不包含云端、跨设备或远端控制能力。
