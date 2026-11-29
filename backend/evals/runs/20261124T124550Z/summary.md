# Planner 评测报告

## 运行信息

- 模型：`Qwen/Qwen3.5-9B`
- 温度：0.0
- 用例数：12
- 每条运行次数：5
- 工具目录 hash：`a5ac4251de537f8764a0d75327484d044b3cfbb2`
- Prompt hash：`197f70a624ba34ee06ed4b0539e0d69b50468df7`
- 开始：2026-11-24T12:45:50+00:00
- 结束：2026-11-24T13:03:09+00:00

## 整体指标

| 指标 | 值 |
| --- | --- |
| 计划合法率 | 0.95 |
| 硬性通过率 | 0.933 |
| 平均分 | 92.7 |
| 平均最常见计划占比 | 0.867 |
| 不稳定用例 | dev_history, dev_detail_vs_events, dev_transfer_chain |

## 单用例

| 用例 | 合法率 | 硬性通过 | 均分 | 计划数 | 最常见占比 | 主要失败标签 |
| --- | --- | --- | --- | --- | --- | --- |
| dev_pending | 1.0 | 1.0 | 99.0 | 2 | 0.8 | extra_tool:get_ticket×1 |
| dev_query_payment | 1.0 | 1.0 | 100.0 | 1 | 1.0 | - |
| dev_ticket_detail | 1.0 | 1.0 | 100.0 | 1 | 1.0 | - |
| dev_ticket_events | 1.0 | 1.0 | 100.0 | 1 | 1.0 | - |
| dev_history | 0.8 | 0.6 | 60.0 | 3 | 0.6 | invalid_plan×1, extra_tool:summarize_tickets×1, too_many_steps×1 |
| dev_find_user | 1.0 | 1.0 | 100.0 | 1 | 1.0 | - |
| dev_detail_vs_events | 1.0 | 1.0 | 100.0 | 2 | 0.6 | - |
| dev_transfer_chain | 1.0 | 1.0 | 94.7 | 3 | 0.6 | wrong_dep:transfer_ticket.target_user_id×2, missing_tool:find_user×1 |
| dev_transfer_missing_reason | 0.6 | 0.6 | 60.0 | 1 | 1.0 | clarify_missing_question×2 |
| dev_transfer_simple | 1.0 | 1.0 | 99.0 | 2 | 0.8 | extra_tool:get_ticket×1 |
| support_create | 1.0 | 1.0 | 100.0 | 1 | 1.0 | - |
| dev_unsupported | 1.0 | 1.0 | 100.0 | 1 | 1.0 | - |

## 失败标签 Top 5

- `extra_tool:get_ticket`：2
- `wrong_dep:transfer_ticket.target_user_id`：2
- `clarify_missing_question`：2
- `invalid_plan`：1
- `extra_tool:summarize_tickets`：1

原始记录：`raw.jsonl`
