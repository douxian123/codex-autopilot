---
name: setup
description: Codex Autopilot 的入门引导。用户第一次装好、问“这个怎么用 / 在哪里打开 / 怎么开怎么关 / 现在开着吗”时使用。用大白话把一件事讲清楚：继续用原来的 Codex 输入框，其余交给 Autopilot。
---

# Codex Autopilot · 入门

## 一句话

继续使用 Codex 原来的输入框。视觉问题、体验问题、软件缺陷和新的工作要求都可以直接
说出来，不必先选择对话、分支或角色。

## 第一次安装

在 Codex Autopilot 仓库中运行：

```bash
./install.sh --refresh-plugin /absolute/path/to/your-project
```

将路径替换为准备交给 Codex Autopilot 的项目目录。默认安装只装插件主链，不会安装
后台常驻服务、改写 hooks、迁移密钥或切换模型 provider。

安装后完全退出并重新打开 Codex，再新建一个会话，让插件和 MCP 工具重新加载。

## 打开原生面板

在新会话中输入：

```text
请调用 render_autopilot_panel 工具打开 Codex Autopilot 面板。
```

原生面板出现，并能显示当前项目、正在处理什么、下一步和需要你处理的事项，才算
入口可用。如果当前旧会话中没有这个工具，请新建会话；仍然不可用时，完全退出
Codex 后重开。

不得把任何浏览器页面当作“Codex Autopilot 面板”交付，也不得用浏览器中的控制台页面
代替原生面板。只有
MCP App / 内联卡片 /
对话侧栏 / 全局侧栏出现时，才算“面板已打开”。

当用户说“打开 Codex Autopilot 面板”时，助手必须马上调用
   `render_autopilot_panel` 工具；不要只解释入口在哪里，也不要只去侧栏里找按钮。

工具能被 `tool_search` 搜到，不等于当前会话能直接调用。如果调用原样返回
`unsupported call: mcp__codex_autopilot__render_autopilot_panel`，不要继续尝试
`.`、`::`、`__` 等命名空间变体；先新开 Codex 会话，仍不可用时完全退出并重开
Codex，让插件工具重新注入。

## 它负责什么

- 把零散反馈收进唯一入口，并记录项目归属、目标和当前状态。
- 在独立 worktree 中实现改动，先验证，再合入。
- 把失败、风险和仍需人工判断的事项写回项目，不把未验证的结果说成完成。

产品方向、删除数据、发布、权限变更和不可逆外部操作仍由用户决定。

## 当前边界

本机主链已经可以运行，自动执行默认关闭。从一个需求稳定闭环和跨项目长期运行仍未
完成，当前版本适合熟悉 Codex 的用户在本机试用。
