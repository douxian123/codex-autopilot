# 预览说明

公开预览版本：`0.6.0-preview.151`

形态：Codex 插件，加上可选的 macOS 菜单栏 Companion。Companion 是一个状态入口，
不是第二套任务系统。

## 预览包包含什么

- Codex 原生会话中的 Autopilot MCP 工具
- 内联、对话侧栏或全局侧栏中的原生面板
- 项目级工作账本与独立 worktree 执行链
- 可选的 macOS 菜单栏 Companion
- 显式开启的本机守护与资源准入 hook

默认安装不会首次安装常驻守护，不会改写已有 launchd 或 hooks，也不会切换模型
provider。

## 安装与检查

在仓库根目录执行：

```bash
bash install.sh --verify /absolute/path/to/your-project
```

安装和验收可以合成一步。只想检查本机现有安装、不改动安装状态时执行：

```bash
bash preview-check.sh --no-install
```

检查会逐项报告插件目录、市场入口、Companion、原生直连和运行状态。失败项会如实
返回非零退出码。

面板还可以单独检查：

```bash
python3 ops/panel_logic_check.py
python3 ops/panel_render_check.py
```

第一条验证面板首屏的值来自真实状态；第二条需要本机 Chrome 或 Chromium，用于真实
浏览器渲染检查。

## 菜单栏 Companion

安装后可以打开：

```bash
open ~/Applications/CodexAutopilotCompanion.app
```

菜单栏图标用于查看当前项目、正在处理的任务和需要处理的事项。完整信息仍在 Codex
里的原生面板中；Companion 不复制任务逻辑。

## 权限

- 屏幕录制：只有主动使用截图派活时才调用系统框选，不在后台持续截屏。
- 辅助功能：全局快捷键不依赖辅助功能授权。
- 网络：判定、归类和落盘在本机完成；模型请求仍由 Codex 本身发出。
- 服务菜单：不同应用对系统服务菜单的支持不一致，快捷键是稳定入口。

新版本进新的版本目录，市场清单指向新目录，旧目录保留。想刷掉桌面端的插件缓存，加 `--refresh-plugin`。

## 回滚

```bash
bash install.sh --list-releases   # 看装了哪些版本
bash install.sh --rollback        # 把市场清单指回上一版
```

回滚只动「清单指向哪一版」，不删任何版本目录、不删任何账本。

## 明确不做（这一版）

- 不后台持续截屏、不自动感知屏幕
- 不默认自动实现；自动合入只对门禁通过且无冲突的分支
- 不做桌宠人格动画、不做跨平台 Electron
- 不另起一套任务系统：菜单栏和面板都只读同一条本机控制通道
