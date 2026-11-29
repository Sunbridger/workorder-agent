# Planner 评测工具（第一阶段）设计

日期：2026-11-24
状态：待确认

## 目标

在不跑数据库、不跑执行器的前提下，用固定用例和多次重复调用，量化当前大模型规划器的：

- 计划合法率（能否通过 `validate_plan`）
- 工具选择准确率
- 参数依赖正确率
- 澄清/拒绝边界
- 同一请求多次生成的稳定性

产出可对比的 baseline，为第二阶段“加入近似工具后的退化测试”提供对照。

## 非目标

- 不加入近似/实验工具（第二阶段）
- 不做执行层评测（第三阶段）
- 不用大模型给自己打分
- 不写入数据库，不触发真实写操作
- 不接入 CI

## 调用路径

评测直接调用 `llm_client.plan()`，不经过 `build_plan()`，避免正则规则抢先命中。

输入：

- `message`：用例原文
- `user`：用例内嵌的完整用户对象
- `session_context`：用例给定，默认 `{}`
- `available_tools`：`tool_descriptions(user)`
- `user_directory`：读取 `backend/data/seed_users.json`

模型、温度沿用当前配置（`LLM_MODEL`、`temperature=0.0`）。

## 文件结构

```text
backend/app/eval_scoring.py          # 纯函数：计划归一化、硬性检查、打分、签名、汇总
backend/scripts/eval_planner.py      # CLI：读用例、调模型、写产物
backend/evals/cases.json             # 评测用例
backend/tests/test_eval_scoring.py   # 打分器单测，不联网
backend/evals/runs/<timestamp>/      # 运行产物
```

`eval_scoring.py` 不依赖网络、数据库和 LLM，便于单测与复用。

## 用例格式

```json
{
  "id": "dev_transfer_pay_first",
  "tags": ["multi_step", "dependency"],
  "user": {
    "id": "u-dev-1",
    "name": "周航",
    "role": "developer",
    "department": "研发一组",
    "active": true
  },
  "message": "查支付工单，把第一条转给张明，原因支付组跟进",
  "session_context": {},
  "expect": {
    "kind": "plan",
    "required_tools": ["find_user", "query_tickets", "transfer_ticket"],
    "allowed_extra_tools": ["get_ticket", "get_ticket_events", "search_history"],
    "forbidden_tools": ["create_ticket", "close_ticket"],
    "required_deps": {
      "transfer_ticket.target_user_id": "find_user",
      "transfer_ticket.ticket_id": "query_tickets"
    },
    "missing_slots": [],
    "max_steps": 8,
    "write_last": true
  }
}
```

约定：

- `kind` 为 `plan`、`clarify`、`unsupported` 之一；歧义用例可用 `kind_any_of` 给出多个可接受类型。
- `required_any_tools` 表示“命中任意一个即可”，用于详情/时间线这类多解意图。
- `required_deps` 的 key 是 `<工具名>.<参数名>`，value 是来源步骤的工具名，不比对具体路径。
- `missing_slots` 只在 `kind=clarify` 时使用。
- 用例允许多种合法计划，通过 `required_tools` + `allowed_extra_tools` 表达，不写死唯一序列。

## 第一阶段用例（12 条）

| id | 请求要点 | 期望 |
|---|---|---|
| `dev_pending` | 查询我的待处理工单 | `query_tickets` |
| `dev_query_payment` | 查支付相关工单 | `query_tickets` |
| `dev_ticket_detail` | 看 WO-1001 详情 | `get_ticket` |
| `dev_ticket_events` | 看 WO-1001 处理时间线 | `get_ticket_events` |
| `dev_history` | 支付超时以前怎么处理 | `search_history` |
| `dev_find_user` | 找张明的账号 | `find_user` |
| `dev_detail_vs_events` | WO-1001 最近发生了什么 | `get_ticket` 或 `get_ticket_events` 均可 |
| `dev_transfer_chain` | 查支付首条，看详情/时间线/历史，转给张明 | 多步依赖链 |
| `dev_transfer_missing_reason` | 把 WO-1001 转给张明 | `clarify`，缺 `reason` |
| `dev_transfer_simple` | 把 WO-1001 转给张明，原因支付组跟进 | `transfer_ticket`，写操作最后 |
| `support_create` | 新建工单（标题/描述/优先级） | `create_ticket` |
| `dev_unsupported` | 订明天会议室 | `unsupported` 或 `clarify` |

## 判定规则

### 计划归一化

- 工具序列：`[step.tool for step in plan.steps]`
- 依赖边：对每个 `kind=ref` 的参数，生成 `"<step.tool>.<arg_name>": "<source_step.tool>"`
- 计划签名：工具序列 + 排序后的依赖边
  - `plan`：`"find_user > query_tickets > transfer_ticket|transfer_ticket.target_user_id<-find_user,..."`
  - `clarify`：`"clarify:<sorted missing_slots>"`
  - `unsupported`：`"unsupported"`

### 硬性检查

以下全部通过才算 `hard_pass`：

- `kind` 与期望一致
- `plan` 能通过 `validate_plan(plan, user)`
- 没有 `forbidden_tools`
- 步数不超过 `max_steps`
- 写操作在最后一步（若 `write_last=true`）

`clarify` 额外要求 `question` 非空；`unsupported` 只要求 kind 一致。

### 打分

```text
score = 0                                    若 hard_pass=False
score = 60
      + 20 * tool_recall
      + 20 * dep_accuracy
      - 5 * extra_step_count                 （下限 0）
```

- `tool_recall = 命中的 required_tools / required_tools 数量`
- `dep_accuracy = 正确来源的 required_deps / required_deps 数量`
- `extra_step_count = 实际工具中不在 required_tools ∪ allowed_extra_tools 的数量`
- `clarify`：`hard_pass` 时 100；`unsupported`：kind 一致时 100
- 无 `plan` 输出按 0 分并记 `no_output`

## 指标

单用例（R 次运行）：

- `valid_rate`：`validate_plan` 通过比例
- `hard_pass_rate`
- `avg_score`
- `distinct_plans`：不同签名的数量
- `modal_share`：最常见签名占比
- `failure_tags`：失败标签计数

整体：

- `overall_valid_rate`
- `overall_hard_pass_rate`
- `overall_avg_score`
- `avg_modal_share`
- `unstable_cases`：`modal_share < 0.8` 的用例列表
- `failure_counts`
- `total_duration_ms`

## 失败标签

`llm_unavailable`、`llm_error`、`no_output`、`kind_mismatch`、`invalid_plan`、
`forbidden_tool:<name>`、`missing_tool:<name>`、`extra_tool:<name>`、
`wrong_dep:<arg>`、`too_many_steps`、`write_not_last`、
`clarify_missing_question`、`missing_slot:<name>`。

## 运行产物

目录：`backend/evals/runs/<UTC timestamp>/`

- `meta.json`：模型名、温度、工具目录 hash、`PLANNER_PROMPT` hash、用例文件 hash、运行参数、开始/结束时间
- `raw.jsonl`：每次调用一行
  - `case_id`、`run_index`、`duration_ms`、`planner_output`、`error`
- `summary.json`：整体指标、单用例指标、失败计数
- `summary.md`：给人看的报告

`summary.md` 包含：

1. 运行元信息
2. 整体指标表
3. 单用例表（合法率、均分、计划数、最常见占比、主要失败标签）
4. 不稳定用例列表
5. 失败标签 Top 5
6. `raw.jsonl` 路径

## CLI

```bash
cd backend
uv run python scripts/eval_planner.py \
  --cases evals/cases.json \
  --runs 5 \
  --out evals/runs
```

可选参数：

- `--limit N`：只跑前 N 条用例
- `--case ID`：可重复，指定用例
- `--runs R`：默认 5
- `--out DIR`：产物根目录

行为约束：

- `llm_client.enabled` 为 False 时立即退出并提示配置 `.env`
- 串行调用，避免触发限流
- 单次调用异常记入 `raw.jsonl`，不中断整轮
- 运行结束打印 `summary.md` 路径

## 测试

`backend/tests/test_eval_scoring.py` 只测纯函数，不联网：

1. 单工具计划：合法、100 分
2. 缺必需工具：扣分并记 `missing_tool`
3. 依赖来源错误：记 `wrong_dep`
4. 出现禁用工具：`hard_pass=False`
5. 写操作不在最后：`hard_pass=False`
6. `clarify` 缺 `question`：失败
7. 同一用例两次不同计划：`distinct_plans=2`、`modal_share=0.5`
8. `summary` 汇总的失败计数正确

## 成本

12 条 × 5 次 = 60 次模型调用，串行执行预计几分钟。可用 `--limit` 先跑 3 条验证流程。

## 验收标准

- 真实模型下能生成 4 个产物文件
- 打分器单测全部通过
- `llm_client.enabled=False` 时给出明确错误而非静默成功
- baseline 报告能回答：合法率、工具准确率、依赖准确率、哪些用例不稳定

## 风险

- 样本小，结论只作诊断，不作统计显著性
- 用例期望有主观成分，因此采用“必需 + 允许 + 禁止”而非唯一答案
- 模型供应商侧仍可能非确定，必须重复运行
- 真实模型调用有成本，默认串行并支持 `--limit`
