# 项目状态文件

安装器只创建运行所需的最小状态文件，不复制开发仓库的历史记录。

| 文件 | 用途 |
| --- | --- |
| `mainline.json` | 当前产品方向和路线 |
| `ledger.jsonl` | 问题与工作项 |
| `progress.jsonl` | 可审计的进展 |
| `decisions.jsonl` | 已确认的产品与工程决定 |
| `acceptance.jsonl` | 验收项和证据 |
| `acceptance_criteria_candidates.jsonl` | 尚待确认的验收标准候选 |
| `constraints.jsonl` | 已生效的项目约束 |
| `constraint_candidates.jsonl` | 尚待确认的约束候选 |
| `judgments.jsonl` | 可复用的判断逻辑 |
| `context_patterns.jsonl` | 从实际讨论中收敛的上下文模式 |
| `product_state.json` | 产品当前实际行为 |
| `project_folders.json` | 项目目录与模块索引 |
| `closure_rate.json` | 交付闭环统计 |

`pre_acceptance.jsonl`、缓存、任务拆解和仓库自身的开发账本不进入安装种子。
