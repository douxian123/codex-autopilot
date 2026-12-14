# Codex Autopilot

Codex Autopilot 装在 Codex 原有的工作方式之上，让普通人不必先学会管理 AI，
也能把真实工作托付出去自主闭环。

目标、问题、视觉反馈、bug 和判断继续从 Codex 原来的输入框进入。系统记住工作要求，
在独立工作区推进实现、验证结果并合入，再把真实状态、风险和仍待决定的事写回项目。
产品方向、删除数据、发布、权限变更和其他不可逆操作仍然由用户决定。

它是 Codex 插件，不是新的模型、IDE 或任务管理系统，也不修改 Codex 本体。
完整产品说明、架构和当前实现边界见仓库 [README](../README.md)。

## 安装

需要 macOS，并已安装和登录 Codex。在仓库源码目录中运行：

```bash
./install.sh --refresh-plugin /absolute/path/to/your-project
```

把最后一个参数替换成准备让 Codex Autopilot 工作的项目目录。安装器只补项目缺失的工作文件，
不覆盖已有记录；插件进入独立版本目录，不覆盖旧版本。

默认安装只启用插件主链，不接管后台常驻服务、hooks、密钥或模型 provider。
安装完成后，完全退出并重新打开 Codex，再新建会话，让插件和 MCP 工具重新加载。

## 第一次使用

继续在 Codex 输入框里直接说需求，例如：

> 左边导航排版坏了，顺便这个按钮点着没反应，首页也有点慢。

不需要先选择项目、对话、分支或角色。系统会接住输入，判断归属并保存工作要求和当前状态。

需要查看状态时，在新会话里输入：

```text
请调用 render_autopilot_panel 工具打开 Codex Autopilot 面板。
```

原生面板出现，并显示当前项目、正在处理什么、下一步和需要你处理的事项，才算入口可用。
只打开网页或内部诊断页面，不算面板已经加载。

## 当前能力

本机主链已经能够运行：需求进入、项目归属、上下文找回、独立工作区实现、验证和合入
都有对应实现。自动执行默认关闭；从一个需求稳定闭环和跨项目长期运行仍未完成。
当前适合熟悉 Codex 的用户在本机试用，还不能把未经审查的真实工作无条件交出去。

仓库源码版本和公开安装入口以根目录 [README](../README.md) 为准。

## 面板打不开

插件工具在新会话启动时注入，刷新插件前创建的旧会话不会热更新。

1. 先新建 Codex 会话，再调用一次 `render_autopilot_panel`。
2. 仍然不可用时，完全退出 Codex 后重新打开。
3. 检查安装状态：

```bash
cat ~/plugins/codex-autopilot/install-state.json
codex plugin list --json
```

安装状态中的 `version` 应与实际安装的版本一致，Codex Autopilot 应为启用状态。
如果工具仍不可见，重新运行：

```bash
./install.sh --refresh-plugin --verify /absolute/path/to/your-project
```

## 升级与回滚

```bash
./install.sh --list-releases
./install.sh --rollback
```

升级会进入新的不可变版本目录。回滚只改变插件入口指向，不删除旧版本目录、项目工作记录
或用户明确启用的本机服务。

完整安装、验证、权限说明和回滚步骤见
[本机安装与试用](../docs/BETA_LOCAL_TRIAL.md)。

## License

MIT。见仓库根目录 [LICENSE](../LICENSE)。
