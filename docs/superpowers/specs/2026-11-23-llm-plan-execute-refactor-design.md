# 工单 Agent：LLM 层与动态计划执行改造技术方案

- 日期：2026-11-23
- 范围：`backend/app` 的 LLM 调用、计划生成、参数校验、执行编排、运行状态存储
- 状态：已实施（2026-11-23）

---

## 1. 摘要

本方案解决五个问题：

1. **LLM 出入参手工管理**：用 `openai` SDK 替换手写 httpx 传输，用 `instructor` 替换手写 JSON 提取与解析。
2. **多步计划中的参数依赖**：引入统一 `Plan` IR，参数支持字面量与 `$ref` 引用，执行时从上游工具结果解析，不再要求用户一次性说全。
3. **中途发现缺参 / 参数错误**：把“计划级静态校验”和“步骤级运行时校验”分开；工具执行错误先按 `ErrorPolicy` 决定 retry / skip / explain / fail，需要用户介入时再交给 `ErrorExplainer`；不自动修复参数，不自动重规划。
4. **运行状态存储**：不做一个大 workflow 对象，按用途拆分 Redis key；MySQL 仍是持久真相。
5. **失败续跑**：工具失败时整个 run 暂停，`RunState` 保留在 Redis；用户说“接着重试”时从失败 step 继续，不重跑已完成步骤。

核心原则：

> LLM 负责生成可静态校验的 Plan，执行器负责确定性执行；顺序由代码保证，参数依赖由引用解析保证。

---

## 2. 背景与现状

### 2.1 现状

| 能力 | 当前实现 | 位置 |
|---|---|---|
| 模型调用 | 手写 `httpx` 请求 `/chat/completions`、Bearer、超时、3 次重试 | `app/llm.py:19-68` |
| JSON 解析 | 手剥 code fence、截取 `{}`、`json.loads` | `app/llm.py:70-85` |
| 意图分类 | 一段长 prompt 约束五类意图、工具名、参数，再手写解析 `steps` | `app/llm.py:87-170` |
| 摘要 / 复盘 / 改写 | 三份重复的请求 + 解析 + 兜底 | `app/llm.py:172-274` |
| 多步编排 | 固定 `route.steps`，`plan → call_tool → observe` 循环，最多 4 步 | `app/agent.py:91-207`、`app/agent.py:932-939` |
| 参数校验 | 执行前对所有步骤一次性 `validate_tool_args` | `app/agent.py:484-509` |
| 工具 schema | 手动把 `model_json_schema()` 塞进 prompt | `app/tools.py:83-96` |
| 最终回答 | 按工具名拼字符串模板 | `app/agent.py:733-801` |
| 运行状态 | 请求内存中的 `AgentState`，结束后丢弃 | `app/agent.py:910-977` |
| 工具结果 | Redis，1 小时 TTL，失败降级内存 | `app/result_store.py` |
| 异步任务状态 | Redis，1 天 TTL | `app/task_store.py` |
| 会话 / 消息 / 待确认动作 | MySQL | `app/db.py` |

### 2.2 当前的具体问题

1. **依赖参数无法表达**
   用户说“查一下支付工单，把第一个转给张明”，`transfer_ticket.ticket_id` 要等 `query_tickets` 执行后才知道。
   当前 `RouteDecision.steps` 只接受字面量，模型只能：
   - 缺 `ticket_id` → `_validate` 预校验失败，整单不执行；
   - 输出 `clarify` → 反问用户工单号，但用户本来就不需要提供；
   - 猜一个工单号 → 预校验能过，但可能转错。

2. **预校验一刀切**
   `_validate` 在执行前校验所有步骤，任一步缺必填字段就 `status=failed`，一个工具都不跑。

3. **中途不能追问**
   执行循环中没有重新调用 LLM 的节点；`plan_next_action` 从不产出 `ask_clarify`。
   工具执行中发现参数问题只会返回 `ToolResult(ok=False)`，不会转成澄清。

4. **LLM 层胶水重复**
   四个方法各自处理请求、解析、兜底；没有 schema 校验、没有自动重试、没有 usage 统计。

5. **运行状态不可恢复**
   执行中的状态只在内存；进程崩溃或需要跨请求恢复时无法继续。

### 2.3 工具失败与参数错误的当前行为

1. **静态参数错误**
   `_validate` 在执行前对所有步骤调用 `validate_tool_args`；任一步失败即 `status=failed`，不会执行任何工具，也不会把错误交给模型修复。

2. **运行时工具错误**
   `ToolService.execute` 捕获异常后返回 `ToolResult(ok=False, summary="工具执行失败", error=str(exc))`；`_execute_tool` 把结果追加到 observations，循环继续执行下一步，不重试、不修复。

3. **没有步骤级修复**
   整个 `run_agent` 只在开头调用一次分类模型；执行循环中没有再调用 LLM 的节点，因此错误不会反馈给模型。

4. **错误展示不稳定**
   `_format_answer` 主要按工具名和 `records` 拼模板，未优先检查 `ok`。例如 `query_tickets` 执行失败但 `records` 为空时，可能显示“没有找到符合条件的待处理工单”，掩盖真实错误。

5. **Pydantic 默认会做宽松转换**
   `"12"` 通常会被转成 `12`，不一定报错；`str` 字段收到 `12`、`Literal` 收到“高”、日期格式错误等才会失败。若需要严格类型，应使用 `ConfigDict(strict=True)` 或 `StrictInt` / `StrictStr`。

---

## 3. 目标与非目标

### 3.1 目标

- 用 `openai` SDK 统一模型传输，保留硅基流动 `base_url`。
- 用 `instructor` 为所有结构化输出提供 Pydantic 契约、校验和失败重试。
- 引入 `Plan` IR：步骤、静态参数、引用参数、只读/写属性。
- 执行器严格按 Plan 顺序执行；引用参数在步骤执行前解析。
- 缺参分两类处理：静态缺参由 Planner 请求澄清；引用解析失败、参数校验失败交给 `ErrorExplainer`；工具执行失败先按 `ErrorPolicy` 处理。
- `ErrorPolicy` 支持 `retry` / `skip` / `explain` / `fail`，由工具注册表默认配置，步骤可覆盖。
- `ErrorExplainer` 只在 policy 选择 `explain` / `fail` 时调用，只理解错误并生成用户可读说明，不修改参数、不重试、不重规划。
- 步数不设固定上限，由 `max_tool_calls`、总时长和 token 预算约束；写操作确认后禁止任何计划变更。
- 工具失败且 policy 选择 `explain` 时整体暂停，`RunState` 保留在 Redis；用户说“接着重试”时从失败 step 续跑，不重跑已完成步骤。
- 运行状态按用途拆分存储：Redis 存热状态，MySQL 存持久真相。
- 保留现有规则快路径、角色权限、写操作确认、审计 trace。

### 3.2 非目标

- 不引入 Claude Agent SDK。
- 不把 OpenAI Agents SDK 作为顶层编排器。
- 不做全量 ReAct（每步都让 LLM 重新决策）。
- 不要求预定义 workflow；但 Plan IR 兼容未来模板来源。
- 不把业务数据、对话消息、待确认动作迁移到 Redis。
- 第一阶段不做步骤并行执行。
- 不自动执行写操作；确认链路保持不变。

---

## 4. 关键决策

| 编号 | 决策 | 理由 |
|---|---|---|
| D1 | 传输层用 `openai` SDK，不用 `anthropic` / Claude Agent SDK | 当前供应商是硅基流动，OpenAI 兼容；Claude Agent SDK 绑定 Claude 模型与 Claude Code 运行时 |
| D2 | 结构化输出用 `instructor` | 项目已全面使用 Pydantic；可复用模型、自动校验与重试 |
| D3 | 统一 `Plan` IR，LLM 与未来模板共用 | 执行器不关心计划来源；便于静态校验与测试 |
| D4 | 引用参数用结构化 `ArgRef`，不用裸字符串 eval | 可静态校验路径与类型，避免模型写出不可控表达式 |
| D5 | 计划级静态校验 + 步骤级运行时校验 | 静态错误尽早拒绝；依赖值在执行时解析 |
| D6 | 工具执行错误先按 `ErrorPolicy`（retry / skip / explain / fail）处理；只有 explain / fail 才调用 `ErrorExplainer`；不自动修复参数；`max_tool_calls` 默认 8，可配置；不设固定 4 步上限 | 网络波动可自动重试，可忽略的步骤可跳过；避免一有错误就打扰用户；预算防止无限循环 |
| D7 | 写操作确认后冻结参数，禁止任何计划变更 | 保证用户确认的内容与实际执行一致 |
| D8 | Redis 按用途拆 key，不做大 workflow 对象 | TTL、失败域、并发、体积都可控 |
| D9 | MySQL 是持久真相；Redis 只是热状态 | 业务写、审计、待确认动作不能依赖易失存储 |
| D10 | 保留规则快路径 | 确定性查询更快、更稳、更省 token |
| D11 | 工具失败暂停，支持从失败 step 续跑 | 避免网络波动导致整单重来；已完成步骤不重跑 |

---

## 5. 总体架构

```
POST /api/chat
    │
    ├─ ResumeRouter（“接着重试”）──→ 加载 Redis 中的 paused RunState
    │
    ├─ RuleRouter（正则快路径）──────────────┐
    │                                        │
    └─ Planner（LLM + Instructor）──→ Plan ──┤
                                             ▼
                                   PlanValidator（静态）
                                             │
                                             ▼
                                   PlanExecutor
                                   ├─ RefResolver
                                   ├─ ToolService（Pydantic 校验 + 权限）
                                   ├─ ErrorPolicy（retry / skip / explain / fail）
                                   ├─ ErrorExplainer（错误 → 用户说明）
                                   ├─ ObservationStore（Redis）
                                   ├─ RunStore（Redis，热状态）
                                   ├─ PendingAction（MySQL）
                                   └─ TraceCollector
                                             │
                                             ▼
                                   ResponseBuilder / ChatResponse
```

分层职责：

- **ResumeRouter**：识别续跑指令，加载当前会话最新的 `paused` RunState，校验后从失败步骤继续。
- **Planner**：只生成 `Plan`，不执行工具。
- **PlanValidator**：只做静态检查，不解析实际值。
- **PlanExecutor**：按顺序执行，负责引用解析、运行时校验、错误解释、澄清。
- **ErrorPolicy**：按步骤/工具配置决定自动重试、跳过、解释或失败。
- **ErrorExplainer**：只解释错误，不修改参数、不重试、不重规划。
- **ToolService**：现有工具实现与权限校验。
- **RunStore**：保存执行中的热状态；最终归档 MySQL。

---

## 6. 数据模型

### 6.1 Plan IR

```python
from typing import Any, Literal, Union
from pydantic import BaseModel, Field
from typing_extensions import Annotated


class ArgLiteral(BaseModel):
    kind: Literal["literal"]
    value: Any


class ArgRef(BaseModel):
    kind: Literal["ref"]
    step: str
    path: str
    select: Literal["unique", "first", "all"] = "unique"


Arg = Annotated[Union[ArgLiteral, ArgRef], Field(discriminator="kind")]


class ErrorPolicy(BaseModel):
    action: Literal["retry", "skip", "explain", "fail"] = "explain"
    retry_count: int = 0
    retry_delay_seconds: float = 0.5
    backoff: Literal["fixed", "exponential"] = "exponential"
    on_exhausted: Literal["explain", "skip", "fail"] = "explain"


class PlanStep(BaseModel):
    id: str
    tool: str
    args: dict[str, Arg]
    description: str = ""
    error_policy: ErrorPolicy | None = None


class Plan(BaseModel):
    goal: str
    steps: list[PlanStep]
```

说明：

- `step` 使用稳定的步骤 id，而不是下标；如果后续引入重规划，旧 id 不重用。
- `path` 只支持受限语法：`field`、`field.subfield`、`records[0].id`、`records[*].id`。
- `select` 语义：
  - `unique`：路径解析结果必须恰好一个，否则 `REF_AMBIGUOUS`；
  - `first`：取第一个，来源工具必须声明稳定排序；
  - `all`：返回列表，目标字段必须是列表类型。
- 禁止对写操作步骤的输出建立引用。
- 禁止向前引用（只能引用 `index < current` 的步骤）。
- `error_policy` 优先取 `PlanStep.error_policy`，未配置时取 `TOOL_SPECS[tool]["error_policy"]`。
- `skip` 只允许只读工具；写工具不能跳过。
- 写工具配置 `retry` 时，必须同时声明 `idempotent=True`。
- `retry_count` 上限由全局 `max_step_retries` 控制，默认 3。

示例：

```json
{
  "goal": "把支付类待处理工单转给张明",
  "steps": [
    {
      "id": "s0",
      "tool": "query_tickets",
      "args": {
        "keyword": {"kind": "literal", "value": "支付"},
        "status": {"kind": "literal", "value": "open"}
      },
      "error_policy": {"action": "retry", "retry_count": 2}
    },
    {
      "id": "s1",
      "tool": "transfer_ticket",
      "args": {
        "ticket_id": {
          "kind": "ref",
          "step": "s0",
          "path": "records[0].id",
          "select": "unique"
        },
        "target_name": {"kind": "literal", "value": "张明"},
        "reason": {"kind": "literal", "value": "让支付组继续跟进"}
      }
    }
  ]
}
```

### 6.2 工具输出契约

当前 `ToolResult.records` 是 `List[Dict]`，无法静态校验引用路径。需要为每个工具增加 `output_model`。

```python
class TicketBrief(BaseModel):
    id: str
    title: str
    status: str
    priority: str | None = None
    category: str | None = None
    assignee_id: str | None = None
    updated_at: str


class QueryTicketsOutput(BaseModel):
    records: list[TicketBrief]
    total: int


class GetTicketOutput(BaseModel):
    ticket: TicketBrief | None


class HistoryTicket(BaseModel):
    ticket_id: str
    title: str
    category: str | None = None
    resolution: str | None = None
    score: float = 0.0


class SearchHistoryOutput(BaseModel):
    records: list[HistoryTicket]
    mode: str


class WriteTicketOutput(BaseModel):
    ok: bool
    message: str
    ticket_id: str | None = None
```

`TOOL_SPECS` 扩展：

```python
TOOL_SPECS = {
    "query_tickets": {
        "description": "按处理人、状态、关键词和时间范围查询工单",
        "input_model": QueryTicketsArgs,
        "output_model": QueryTicketsOutput,
        "read_only": True,
        "idempotent": True,
        "roles": ["developer", "support"],
        "error_policy": ErrorPolicy(
            action="retry",
            retry_count=2,
            on_exhausted="explain",
        ),
    },
    "transfer_ticket": {
        "description": "将工单转交给其他研发；必须经过用户确认",
        "input_model": TransferTicketArgs,
        "output_model": WriteTicketOutput,
        "read_only": False,
        "idempotent": True,   # 否则不允许 retry
        "roles": ["developer"],
        "error_policy": ErrorPolicy(
            action="explain",
            retry_count=0,
            on_exhausted="explain",
        ),
    },
    # ...
}
```

`ToolResult` 增加：

```python
class ToolResult(BaseModel):
    ok: bool
    summary: str
    retryable: bool = True   # 工具可显式标记业务错误不可重试
    output: BaseModel | None = None
    # ...
```

`retryable=False` 时，即使 `ErrorPolicy.action="retry"` 也直接进入 `on_exhausted`。

`tool_descriptions(user)` 同时返回：

```python
{
    "name": "query_tickets",
    "description": "...",
    "input_schema": QueryTicketsArgs.model_json_schema(),
    "output_schema": QueryTicketsOutput.model_json_schema(),
    "read_only": True,
}
```

Planner 必须看到 `output_schema`，否则模型无法可靠写 `records[0].id`。

### 6.3 RunState

```python
class Observation(BaseModel):
    step_id: str
    tool: str
    summary: str
    output: dict[str, Any]
    data_ref: str | None = None
    citations: list[dict[str, Any]] = []
    ok: bool = True
    skipped: bool = False
    retry_attempt: int = 0
    error: str | None = None


class ResumeInfo(BaseModel):
    from_step: str
    cursor: int
    resolved_args: dict[str, Any]
    attempt: int = 1
    retry_attempts: int = 0
    error_code: str | None = None
    created_at: str


class RunState(BaseModel):
    schema_version: int = 1
    version: int = 0

    run_id: str
    session_id: str
    user_id: str
    status: Literal[
        "running",
        "paused",
        "need_confirmation",
        "need_clarification",
        "completed",
        "failed",
        "cancelled",
    ]

    plan: Plan
    plan_version: int = 1
    cursor: int = 0
    step_status: dict[str, str] = {}

    slots: dict[str, Any] = {}
    observations: list[Observation] = []
    resolution_log: list[dict[str, Any]] = []

    tool_calls: int = 0
    replans: int = 0
    attempt: int = 1
    step_retries: dict[str, int] = {}
    resume: ResumeInfo | None = None
    last_error: dict[str, Any] | None = None

    pending_action_id: str | None = None
    frozen_args: dict[str, Any] | None = None
```

### 6.4 解析结果与错误类型

```python
class RefResolutionError(Exception):
    code: Literal["REF_MISSING", "REF_AMBIGUOUS", "REF_TYPE_MISMATCH"]
    step_id: str
    path: str
    candidates: list[Any] = []
```

错误码只用于日志和 trace，**不参与自动修复决策**。工具执行错误先按 `ErrorPolicy` 处理；需要用户介入时再交给 `ErrorExplainer`。参数/引用错误直接交给 `ErrorExplainer`。

| 错误码 | 含义 |
|---|---|
| `PLAN_INVALID` | 计划静态校验失败 |
| `REF_MISSING` | 来源结果为空或字段为 null |
| `REF_AMBIGUOUS` | 期望唯一但得到多条 |
| `REF_TYPE_MISMATCH` | 解析值与目标字段类型不符 |
| `PERMISSION` | 角色无权或工具不存在 |
| `TOOL_ERROR` | 工具执行失败，保留原始错误文本 |
| `CONFIRMATION_REQUIRED` | 写操作需要确认，不是错误 |

---

## 7. 计划生成

### 7.1 Planner 输入

- 用户当前消息；
- 会话摘要与最近消息（沿用 `build_model_context`）；
- 用户与角色；
- 可用工具列表，包含 `input_schema` 与 `output_schema`；
- 规则约束：
  - 步骤数不设固定上限，受 `max_tool_calls`（默认 8）与总时长/token 预算约束；
  - 写操作最多一个，且必须最后；
  - 只能引用更早的只读步骤；
  - 静态必填参数必须提供字面量或引用；
  - 不确定时输出 `clarify` 意图或减少步骤。

### 7.2 Planner 输出

`instructor` 直接返回 `Plan` 或一个带 `clarify` 分支的包装模型：

```python
class PlannerOutput(BaseModel):
    kind: Literal["plan", "clarify", "unsupported"]
    plan: Plan | None = None
    question: str | None = None
    missing_slots: list[str] = []
    reason: str = ""
```

建议用 `PlannerOutput` 而不是裸 `Plan`，因为“需要追问”不是计划的一部分。

### 7.3 调用方式

```python
import instructor
from openai import OpenAI

client = instructor.from_openai(
    OpenAI(
        base_url=settings.llm_base_url,
        api_key=settings.llm_api_key,
        timeout=60.0,
        max_retries=3,
    ),
    mode=instructor.Mode.TOOLS,
)

result = client.chat.completions.create(
    model=settings.llm_model,
    response_model=PlannerOutput,
    max_retries=2,
    messages=[
        {"role": "system", "content": PLANNER_SYSTEM_PROMPT},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
    ],
)
```

`Mode.TOOLS` 优先；若硅基流动端点的工具调用不稳定，降级到 `Mode.JSON` + 校验重试。

---

## 8. 静态校验

`PlanValidator.validate(plan, user)` 必须全部通过才进入执行。

### 8.1 计划级

- `len(steps) >= 1`，且不超过 `max_tool_calls` 预算（默认 8）；
- `step.id` 唯一且非空；
- 工具存在；
- 用户角色在 `TOOL_SPECS[tool]["roles"]` 中；
- 写操作最多一个，且必须是最后一步；
- 不允许写操作出现在中间；
- 不允许引用写操作步骤的输出；
- 所有引用只能指向更早的步骤；
- `error_policy.action` 只能是 `retry / skip / explain / fail`；
- `retry_count` 不超过 `max_step_retries`（默认 3）；
- `skip` 只允许只读工具，且该步骤输出没有被后续步骤引用；
- 写工具配置 `retry` 时，`TOOL_SPECS[tool]["idempotent"]` 必须为 `True`。

### 8.2 参数级

对每个参数：

- **字面量**：
  - 计入静态参数；
  - 必填字段必须有字面量或引用；
  - 类型必须匹配目标字段。
- **引用**：
  - `step` 存在且在当前步骤之前；
  - 来源工具是只读；
  - `path` 语法合法；
  - `path` 首字段存在于来源 `output_model`；
  - 路径中的列表下标合法；
  - 叶子字段存在；
  - 叶子类型与目标字段类型兼容；
  - `select=all` 时目标字段必须是列表；
  - `select=first` 时来源工具必须声明稳定排序。

### 8.3 不校验的内容

静态阶段**不解析实际值**，因此不检查：

- 查询结果是否为空；
- 用户指定的工单是否存在；
- 目标用户是否存在；
- 结果是否多条。

这些放到步骤执行前。

---

## 9. 执行器

### 9.1 主流程

```python
def execute_plan(plan: Plan, user: User, session_id: str, run_id: str) -> RunResult:
    state = RunState(run_id=run_id, session_id=session_id, user_id=user.id,
                     status="running", plan=plan)
    validate_plan_static(plan, user)

    for index, step in enumerate(plan.steps):
        state.cursor = index
        state.step_status[step.id] = "running"
        save_state(state)

        resolved = resolve_step_args(step, state.observations)

        if not TOOL_SPECS[step.tool]["read_only"]:
            validate_tool_args(step.tool, resolved)
            pending = create_pending_action(
                run_id=run_id,
                session_id=session_id,
                user_id=user.id,
                tool=step.tool,
                arguments=resolved,
                plan_version=state.plan_version,
                step_id=step.id,
                args_hash=hash_args(resolved),
            )
            state.pending_action_id = pending["action_id"]
            state.frozen_args = resolved
            state.status = "need_confirmation"
            save_state(state)
            return RunResult.need_confirmation(state, pending)

        validate_tool_args(step.tool, resolved)
        result = tool_service.execute(
            tool_name=step.tool,
            arguments=resolved,
            user=user,
            run_id=run_id,
            step=index + 1,
            allow_write=False,
            session_id=session_id,
        )
        if not result.ok:
            # 保存 paused + ResumeInfo，调用 ErrorExplainer，结束当前 run
            return handle_tool_error(state, step, result)

        observation = Observation(
            step_id=step.id,
            tool=step.tool,
            summary=result.summary,
            output=result.output.model_dump(mode="json"),
            data_ref=result.data_ref,
            citations=result.citations,
        )
        state.observations.append(observation)
        state.slots.update(extract_slots(observation))
        state.step_status[step.id] = "ok"
        state.tool_calls += 1
        save_state(state)

    state.status = "completed"
    save_state(state)
    return RunResult.completed(state)
```

`handle_tool_error`、静态校验失败、引用解析失败都走同一路径：构造 `ErrorExplanationRequest` → `ErrorExplainer` → 立即结束当前 run；不执行后续步骤，不重试，不重规划。

### 9.2 引用解析

```python
def resolve_step_args(step: PlanStep, observations: list[Observation]) -> dict:
    resolved = {}
    for name, arg in step.args.items():
        if arg.kind == "literal":
            resolved[name] = arg.value
            continue
        resolved[name] = resolve_ref(arg, observations)
    return resolved


def resolve_ref(ref: ArgRef, observations: list[Observation]):
    source = find_observation(ref.step, observations)
    if source is None:
        raise RefResolutionError("REF_MISSING", ref.step, ref.path)

    values = extract_path(source.output, ref.path)
    if not values:
        raise RefResolutionError("REF_MISSING", ref.step, ref.path)

    if ref.select == "all":
        return values
    if ref.select == "unique":
        if len(values) != 1:
            raise RefResolutionError("REF_AMBIGUOUS", ref.step, ref.path,
                                     candidates=values)
        return values[0]
    if ref.select == "first":
        return values[0]
    raise ValueError("unknown select policy")
```

`extract_path` 只支持受限语法，不使用 `eval`：

- 按 `.` 拆字段；
- 按 `[...]` 取列表下标或 `*`；
- 字段不存在返回空；
- 类型不匹配抛 `REF_TYPE_MISMATCH`。

### 9.3 错误处理：ErrorPolicy 优先，ErrorExplainer 兜底

错误分两层处理：

1. **工具执行错误**：先按步骤的 `ErrorPolicy` 处理，决定是否自动重试、重试几次、是否跳过、还是交给用户；
2. **计划 / 开跑前参数 / 引用错误**：没有可重试的工具步骤，直接交给 `ErrorExplainer`。

只有以下情况才调用 `ErrorExplainer`：

- `ErrorPolicy.action == "explain"`；
- 重试耗尽且 `on_exhausted == "explain"`；
- `ErrorPolicy.action == "fail"`（解释后标记失败）；
- 非工具阶段的错误。

**不会**一发生工具错误就调用大模型；也不会自动修复参数。

#### ErrorPolicy 语义

```python
class ErrorPolicy(BaseModel):
    action: Literal["retry", "skip", "explain", "fail"] = "explain"
    retry_count: int = 0
    retry_delay_seconds: float = 0.5
    backoff: Literal["fixed", "exponential"] = "exponential"
    on_exhausted: Literal["explain", "skip", "fail"] = "explain"
```

| action | 行为 |
|---|---|
| `retry` | 同一 step 重试，最多 `retry_count` 次；耗尽后执行 `on_exhausted` |
| `skip` | 跳过/忽略该步骤：记录失败 observation，标记 `skipped`，继续下一步 |
| `explain` | 暂停整个 run，调用 `ErrorExplainer`，用户可“接着重试” |
| `fail` | 调用 `ErrorExplainer` 说明，标记 `failed`，不可续跑 |

约束：

- `retry` 只对只读工具或 `idempotent=True` 的写工具生效；
- `skip` 只允许只读工具；
- 如果后续步骤引用了被 `skip` 的步骤输出，静态校验直接拒绝该策略；
- `retry_count` 受全局 `max_step_retries`（默认 3）限制；
- 每次重试都计入 `tool_calls` 预算；
- 重试成功不调用 `ErrorExplainer`；
- `skip` 不调用 `ErrorExplainer`；observation 标记 `skipped=True`，最终回答不把 skipped 当作失败，trace 记录原因。

#### 工具执行流程

```python
policy = step.error_policy or TOOL_SPECS[step.tool]["error_policy"]
retry_attempt = 0

while True:
    result = tool_service.execute(...)
    if result.ok:
        break

    if policy.action == "retry":
        if result.retryable is False or not can_retry(step, TOOL_SPECS[step.tool]):
            action = policy.on_exhausted
        elif retry_attempt < policy.retry_count:
            retry_attempt += 1
            state.step_retries[step.id] = retry_attempt
            state.tool_calls += 1
            save_state(state)
            sleep(backoff_delay(policy, retry_attempt))
            continue
        else:
            action = policy.on_exhausted
    else:
        action = policy.action

    if action == "skip":
        record_skipped_observation(state, step, result)
        state.cursor += 1
        save_state(state)
        break
    if action == "fail":
        return explain_and_fail(state, step, result, retry_attempt, action)
    return explain_and_pause(state, step, result, retry_attempt, action)
```

`can_retry`：

```python
def can_retry(step, spec) -> bool:
    return spec["read_only"] or spec.get("idempotent", False)
```

`retryable=False` 由工具显式返回，用于“业务错误不要重试”（例如用户不存在）；未提供时按可重试处理，但仍受 `can_retry` 约束。

**工具执行失败时整个 run 停止**，除非 policy 明确 `skip`。停止时的状态：

- `explain` → `paused`，可续跑；
- `fail` → `failed`，不可续跑；
- `skip` → 继续执行剩余步骤。

#### 输入

```python
class ErrorExplanationRequest(BaseModel):
    user_message: str
    stage: Literal["plan_validation", "preflight", "ref_resolution", "tool_execution"]
    tool: str | None = None
    step_id: str | None = None
    arguments: dict[str, Any] | None = None
    resolved_arguments: dict[str, Any] | None = None
    tool_input_schema: dict[str, Any] | None = None
    raw_error: str
    error_code: str | None = None
    retry_attempts: int = 0
    policy_action: str | None = None
    candidates: list[Any] = []
    observations_summary: list[dict[str, Any]] = []
```

`raw_error` 要脱敏：去掉堆栈、API key、内部路径，只保留业务可理解的信息。

#### 输出

```python
class ErrorExplanation(BaseModel):
    message: str
    expects_user_input: bool = True
```

- `message`：直接展示给用户的中文说明；
- `expects_user_input`：是否需要用户补充或修正；
- 不返回、不允许返回修改后的参数；
- 不返回工具调用。

#### Prompt 约束

- 只解释错误，不尝试修复；
- 不编造工单号、用户 ID、参数值；
- 说明哪一步、哪个工具、哪个参数出了问题；
- 如果已经自动重试过，说明重试次数；
- 说明用户可以怎么修正；
- 不输出原始堆栈、异常类名、内部实现细节；
- 不输出 JSON 以外的内容。

#### 处理流程

1. `ErrorPolicy` 判定为 `explain` / `fail`，或发生非工具阶段错误；
2. 构造 `ErrorExplanationRequest`；
3. 先把当前 `RunState` 写入 Redis，确保任务状态不会因为解释器调用失败而丢失；
4. 调用 `ErrorExplainer.explain()`（Instructor + `response_model=ErrorExplanation`）；
5. 成功：`answer = explanation.message`；
6. 按阶段和策略设置状态：
   - `tool_execution` + `action="explain"`：`status="paused"`，写入 `ResumeInfo`（含 `retry_attempts`）；用户可以说“接着重试”；
   - `tool_execution` + `action="fail"`：`status="failed"`，不可续跑；
   - `plan_validation` / `preflight` / `ref_resolution`：`status="need_clarification"` 或 `"failed"`，不能续跑；
7. 解释器失败（LLM 不可用 / 输出不合法）：使用兜底文案，保留上一步设置的 `paused` / `failed` 状态，不暴露原始异常；
8. 再次保存 `RunState` 到 Redis；
9. 立即结束当前 run：不再重试，不再重规划；
10. 用户说“接着重试” → 从 `ResumeInfo` 指定的步骤续跑；其他修正 → 新消息进入新 run。

#### 示例

- 开跑前参数错误：
  `priority="高"`，Pydantic 报 `literal_error`。
  解释器输出：“创建工单的优先级只支持 low、medium、high、urgent，你给的是「高」。请改成其中一个，或告诉我按 medium 处理。”
- 运行时工具错误（自动重试成功）：
  `query_tickets` 网络超时，`ErrorPolicy(action="retry", retry_count=2)`。
  第一次重试成功 → **不调用** `ErrorExplainer`，继续下一步。
- 运行时工具错误（重试耗尽）：
  `transfer_ticket` 返回“目标用户不存在”，`retryable=False`。
  不重试，`on_exhausted="explain"` → 解释器输出：“转交失败：没有找到名为「张明」的用户。请确认姓名，或提供用户 ID。”
- 运行时工具错误（跳过）：
  `search_history` 超时，`ErrorPolicy(action="skip")` 且没有后续步骤引用它。
  记录 `skipped`，继续下一步，不调用 `ErrorExplainer`。
- 引用多义：
  `query_tickets` 返回两条，`select=unique` 失败。
  解释器输出：“查到 2 条支付工单：WO-1001、WO-1005。请告诉我要转交哪一条。”

### 9.3.1 暂停与续跑

目标：工具执行失败且 `ErrorPolicy` 选择 `explain` / `fail` 时整个 run 停止；任务状态保留在 Redis；用户说“接着重试”时，从失败的 step 继续，不重新规划、不重跑已完成步骤。`skip` 策略不进入暂停。

#### 状态

- `paused`：工具执行失败，可续跑；
- `need_clarification`：开跑前参数/引用错误，需用户补充后新 run；
- `failed`：计划非法、权限、预算耗尽等不可续跑；
- `completed` / `cancelled`：终态。

#### 暂停时保存

```python
state.status = "paused"
state.resume = ResumeInfo(
    from_step=step.id,
    cursor=index,
    resolved_args=resolved,
    attempt=state.attempt,
    retry_attempts=retry_attempt,
    error_code=error_code,
    created_at=utc_now(),
)
state.last_error = {
    "code": error_code,
    "raw": sanitized_error,
    "tool": step.tool,
}
run_store.update(state, expected_version=state.version)
```

必须保存：

- `plan` 和 `plan_version`；
- `cursor` 和 `from_step`；
- `resolved_args`（失败步骤的完整参数快照）；
- `observations`（已完成步骤输出）；
- `slots`；
- `attempt` / `step_retries` / `retry_attempts`；
- `pending_action_id` / `frozen_args`（写操作）；
- `error_code` / 原始错误摘要。

#### 续跑入口

两种方式：

1. 自然语言：`/api/chat` 收到“接着重试”“继续”“重试”等消息，`ResumeRouter` 在 Planner 之前拦截；
2. 显式接口：`POST /api/runs/{run_id}/resume`，前端“重试”按钮使用。

`ResumeRouter` 不使用正则，调用轻量模型判断：

```python
class ResumeIntent(BaseModel):
    is_resume: bool
    confidence: float = 0.0
    reason: str = ""
```

调用条件：

- 只有当前 `session_id + user_id` 存在 `paused` run 时才调用；
- 没有 paused run 直接走正常 Planner，不增加 LLM 调用。

输入：

- 用户当前消息；
- 最近 2 条消息；
- paused run 的 `goal`、失败 step、`ErrorExplainer` 生成的错误说明。

模型配置：

- `RESUME_INTENT_MODEL`，默认用 `settings.summary_model`；
- `max_tokens=100`，`temperature=0`；
- 只输出 `ResumeIntent`。

判定：

- `is_resume=True` 且 `confidence >= 0.7` → 续跑；
- 否则 → 正常 Planner；
- 模型调用失败 → 正常 Planner，不阻塞主流程。

示例：

- “接着重试” → `is_resume=True`
- “继续” → `is_resume=True`（存在 paused run 时）
- “重新查一下” → `is_resume=False`
- “重试密码” → `is_resume=False`
- “换个工单继续” → `is_resume=False`

判定为续跑后：

- 查找当前 `session_id + user_id` 下最新的 `paused` run；
- 没有 → 回答“当前没有可继续的任务”；
- 有多个 → 取最新，并在 trace 中记录 `run_id`；
- 不允许跨用户、跨会话续跑。

#### 续跑前置校验

1. `run.user_id == current_user.id`；
2. `run.session_id == current_session_id`；
3. `run.status == "paused"`；
4. `run.resume` 非空，`from_step` 在 `plan.steps` 中且下标等于 `cursor`；
5. `run.plan_version` 与暂停时一致；
6. 未超过 TTL（默认 24h）；
7. 再次 `validate_tool_args(step.tool, resume.resolved_args)`；
8. 再次校验角色权限；
9. 写操作额外检查幂等键/业务状态。

任何一项失败：调用 `ErrorExplainer` 说明原因，标记 `failed` 或提示重新发起。

#### 续跑执行

```python
def resume_run(state: RunState, user: User) -> RunResult:
    step = state.plan.steps[state.resume.cursor]
    state.status = "running"
    state.attempt += 1
    state.tool_calls += 1
    save_state(state)

    result = tool_service.execute(
        tool_name=step.tool,
        arguments=state.resume.resolved_args,
        user=user,
        run_id=state.run_id,
        step=state.resume.cursor + 1,
        allow_write=step.tool in WRITE_TOOLS,
        session_id=state.session_id,
    )
    if not result.ok:
        state.status = "paused"
        state.resume.attempt += 1
        state.last_error = {...}
        save_state(state)
        return explain_error(state, step, result)

    state.observations.append(...)
    state.cursor += 1
    state.resume = None
    state.step_status[step.id] = "ok"
    save_state(state)
    return continue_remaining_steps(state)
```

要点：

- 续跑复用原 `run_id`，不创建新 run；`attempt` 递增；
- 只重试失败的 step，不重跑已完成步骤；
- 成功后从 `cursor + 1` 继续原 Plan；
- 不重新调用 Planner；
- 不改 Plan、不改 `plan_version`；
- `attempt` 递增，用于 trace 和次数限制；
- 每次续跑都计入 `tool_calls` 预算；
- 手动续跑只执行一次失败 step，不重新触发自动重试，避免重试次数叠加；
- 再次失败后仍按 `ErrorPolicy` 决定 `paused` / `failed`，并重新生成说明。

#### 写操作续跑

- 只读 step：可直接续跑；
- 写 step：必须满足以下之一：
  - 工具有幂等键，重复执行不会产生二次副作用；
  - 或续跑前能确认上一次没有成功（查业务状态）；
  - 否则不自动续跑，`ErrorExplainer` 提示用户人工核对。

写操作续跑不得绕过确认层：`pending_action` 仍要校验归属、会话、状态、过期、`args_hash`。

#### 次数与过期

- `max_resume_attempts` 默认 3；
- 超过后标记 `failed`，提示用户重新发起；
- Redis TTL 默认 24h；
- 暂停时同时写 MySQL checkpoint，Redis 丢失时可从 checkpoint 恢复；
- 超过 TTL 或 checkpoint 不存在 → `failed`，说明任务已过期。

#### 与澄清的区别

- `paused`：工具已执行失败，参数已解析，用户说“接着重试”即可原样重试；
- `need_clarification`：开跑前缺参或引用失败，用户需要补充/修正信息，不能原样重试；
- `failed`：不可恢复，用户需重新发起任务。

### 9.4 澄清

扩展 `Clarification`：

```python
class ClarificationCandidate(BaseModel):
    value: Any
    label: str


class Clarification(BaseModel):
    question: str
    fields: list[ClarificationField] = []
    missing_slots: list[str] = []
    candidates: list[ClarificationCandidate] = []
    source_step: str | None = None
```

场景：

- 静态缺参：Planner 返回 `clarify` 时使用；
- 错误解释：`ErrorExplainer` 返回 `expects_user_input=True` 时，把 `message` 作为澄清问题；
- 引用为空 / 多条：由 `ErrorExplainer` 生成说明和候选，不再单独处理。

用户回答后作为新消息进入新 run；Planner 可以看到上一轮摘要和 `active_task`。

### 9.5 重规划

触发条件（可选能力，本轮默认不启用）：

- 用户明确要求更换方案；
- 非错误场景下计划前提变化，且用户确认需要调整。

**错误路径不触发重规划**：参数、引用、工具错误统一由 `ErrorExplainer` 返回用户；用户修正后作为新消息进入新 run。

规则：

1. 已完成步骤不可修改、不可重跑；
2. 新计划只覆盖剩余目标；
3. `plan_version += 1`；
4. 新步骤使用新 id，不复用旧 id；
5. 新计划可以引用已完成步骤的 observation；
6. `replans += 1`，超过 2 次终止；
7. **生成 `pending_action` 后禁止重规划**；
8. 重规划输出必须重新通过静态校验；
9. 错误路径不触发重规划，`replans` 只统计用户显式触发的计划调整。

重规划输入：

- 原始 `goal`；
- 已完成步骤及输出摘要；
- 失败步骤、错误码、候选值；
- 剩余约束：工具调用预算、写操作最后、角色权限。

### 9.6 写操作与确认

1. 写步骤必须是最后一步；
2. 执行前解析全部参数，运行 `validate_tool_args`；
3. 生成 `pending_action`，保存：
   - `action_id`
   - `run_id`
   - `session_id`
   - `user_id`
   - `tool`
   - `arguments`（完全解析后的值）
   - `plan_version`
   - `step_id`
   - `args_hash`
   - `expires_at`
4. 用户确认后创建新 run，读取 `pending_action`，校验：
   - 归属用户；
   - 同一会话；
   - 状态 `pending`；
   - 未过期；
   - `args_hash` 与当前参数一致；
5. 执行写工具，`allow_write=True`；
6. 写操作成功后标记动作 `confirmed`；
7. 写操作失败按 `ErrorPolicy` 处理；非幂等写工具不自动重试，最终交给 `ErrorExplainer` 生成说明，不自动重规划。

写操作幂等键：`(run_id, plan_version, step_id)`。

---

## 10. 存储设计

### 10.1 拆分原则

不做单个大 workflow 对象。按用途拆 key，各自 TTL、各自失败域。

| 数据 | 存储 | Key / 表 | TTL |
|---|---|---|---|
| 运行热状态（含 `paused` / `resume`） | Redis | `agent:run:{run_id}` | 24h |
| 暂停检查点 | MySQL | `run_checkpoints` | 永久 / 按清理策略 |
| 工具原始结果 | Redis | `agent:{run_id}:tool:{step}` | 1h |
| 异步复盘任务 | Redis | `agent:review:task:{task_id}` | 1d |
| 最终运行快照 | MySQL | `runs` | 永久 |
| 会话摘要 / active_task | MySQL | `sessions` | 永久 |
| 对话消息 | MySQL | `conversation_messages` | 永久 |
| 待确认动作 | MySQL | `pending_actions` | 带过期时间 |

> 续跑不依赖 1 小时 TTL 的工具结果：`RunState.observations` 保存紧凑输出和 `resolved_args`；大结果只保存 `data_ref`，续跑所需参数在暂停时已快照到 `ResumeInfo`。

### 10.2 RunStore

```python
class RunStore:
    def create(self, state: RunState) -> None: ...
    def get(self, run_id: str) -> RunState | None: ...
    def update(self, state: RunState, expected_version: int) -> bool: ...
    def delete(self, run_id: str) -> None: ...
```

写入规则：

- 单写者：一个 run 只允许一个执行器更新；
- 版本号 CAS：`update` 检查 `expected_version`，失败返回 `False`；
- 每次步骤状态变化后写一次；
- **工具失败时先写 `paused` + `ResumeInfo`，再调用 `ErrorExplainer`**；
- 暂停时同时写 MySQL `run_checkpoints`，Redis 丢失时可恢复；
- 最终状态归档 MySQL 后可保留 TTL 或删除。

### 10.3 降级

- `RunStore` 在 Redis 不可用时：
  - 开发环境：降级内存，重启丢失；
  - 生产环境：fail-closed，拒绝开始新 run。
- `result_store` 保持现有“Redis → 内存”降级。
- `task_store` 保持现有“Redis 不可用即报错”。

### 10.4 与现有代码衔接

- `pending_action` 继续走 `db.create_pending_action` / `get_pending_action`；
- 最终快照继续走 `db.save_run`；
- 前端 `GET /api/runs/{run_id}` 先读 Redis，再回落 MySQL；
- `ResumeRouter` 读取当前会话最新的 `paused` run；
- 新增 `POST /api/runs/{run_id}/resume`，前端“重试”按钮可直接调用；
- 暂停时写 `run_checkpoints`，Redis 丢失时从 MySQL 恢复；
- `task_store` 与 `RunStore` 不共用前缀，不混用语义。

---

## 11. 可观测与前端

### 11.1 Trace

扩展 `TraceStep`：

```python
class TraceStep(BaseModel):
    id: str
    node: str
    title: str
    detail: str = ""
    status: str = "done"
    tool: str | None = None
    arguments: dict = {}
    step_id: str | None = None
    plan_version: int = 1
    attempt: int = 1
    resume_from_step: str | None = None
    policy_action: str | None = None
    retry_attempt: int = 0
    skipped: bool = False
    ref: str | None = None
    resolved_value: Any = None
    duration_ms: int = 0
    meta: dict = {}
```

前端可展示：

- 计划步骤与顺序；
- 每步状态；
- 引用解析前后值；
- 错误码、原始错误、`ErrorExplainer` 生成的消息；
- 自动重试/跳过记录：`policy_action`、`retry_attempt`、`skipped`；
- 暂停/续跑记录：失败步骤、`attempt`、续跑是否成功；
- 澄清候选；
- 可选：用户显式触发计划调整的记录。

### 11.2 LLM 调用观测

记录：

- 模型名、用途（plan/summary/review/rewrite/error_explain）；
- `usage` token；
- 延迟；
- 重试次数；
- `request_id`；
- Instructor 校验失败次数。

建议写入日志与 `TraceStep.meta`，后续可接 Langfuse/OpenTelemetry。

---

## 12. 代码改动清单

| 文件 | 改动 |
|---|---|
| `app/models.py` | 新增 `Plan`、`PlanStep`、`ArgLiteral`、`ArgRef`、`ErrorPolicy`、`PlannerOutput`、`Observation`、`ResumeInfo`、`RunState`、`RefResolutionError`、`ErrorExplanationRequest`、`ErrorExplanation`、`ResumeIntent`、各工具输出模型 |
| `app/tools.py` | `TOOL_SPECS` 增加 `output_model`、`error_policy`、`idempotent`；`tool_descriptions` 返回输入+输出 schema；工具返回值增加类型化 `output` 和 `retryable` |
| `app/llm.py` | 拆成 `app/llm_client.py`（OpenAI SDK 传输）与 `app/planner.py`（Instructor 计划生成）；新增 `explain_error`、`detect_resume_intent`；摘要/复盘/改写改用 `response_model` |
| `app/agent.py` | 保留 `run_agent` 入口；把 `plan_next_action` / `_execute_tool` 替换为 `PlanExecutor`；所有错误转 `ErrorExplainer`；增加 `ResumeRouter`；保留确认、澄清、trace 组装 |
| `app/router.py` | 规则快路径构造 `Plan`；LLM 分支改为调用 `Planner`；在 Planner 之前拦截续跑指令 |
| `app/run_store.py` | 新增 `RunStore`，Redis + 内存降级，版本 CAS |
| `app/result_store.py` | 保持现有接口；`data_ref` 继续使用 |
| `app/db.py` | `pending_actions` 增加 `plan_version`、`step_id`、`args_hash`；新增 `run_checkpoints`；`save_run` 保存 Plan 摘要 |
| `app/main.py` | `GET /api/runs/{run_id}` 增加 Redis 热状态读取；新增 `POST /api/runs/{run_id}/resume` |
| `app/tasks.py` | 复盘任务改用 Instructor；不变更 Celery 结构 |

建议新增模块：

```
app/llm_client.py       OpenAI SDK 传输 + Instructor 结构化输出 + 全部 prompt
app/validation.py       PlanValidator + 引用静态校验
app/execution.py        PlanExecutor + RefResolver + 错误策略执行 + 错误解释调用
app/error_policy.py     ErrorPolicy 解析、自动重试/跳过、can_retry
app/run_store.py        RunState 热状态 + MySQL checkpoint 回退
app/agent.py            ResumeIntent 检测、确认动作、续跑入口、响应组装
tests/test_plan_execution.py  引用解析、静态校验、重试/跳过/暂停/续跑单元测试
app/run_store.py    RunState 存储
app/llm_client.py   OpenAI SDK 封装
```

`agent.py` 保留入口与响应组装，避免继续膨胀。

---

## 13. 迁移阶段与验收

### 阶段 0：回归基线（0.5 天）

- 收集 20–30 条真实指令；
- 覆盖：待处理查询、指定工单、历史检索、复盘、创建、转交、完结、澄清、越权、无法处理；
- 记录当前 `intent`、`tool`、`arguments`、最终回答、延迟。

验收：回归集可重复执行，结果可对比。

### 阶段 1：传输层替换（0.5 天）

- `openai` SDK 替换 `httpx`；
- 保留 `LLMClient` 方法签名与 prompt；
- 配置 `max_retries`、`timeout`；
- 记录 `usage`。

验收：四类指令输出与基线一致；429/500/超时重试正确。

### 阶段 2：非计划类结构化输出（0.5–1 天）

- `summarize_context`、`generate_review`、`rewrite_query` 改用 Instructor；
- 定义各自 `response_model`；
- 删除手写 JSON 提取。

验收：解析失败率下降；摘要/复盘/改写结果与基线一致。

### 阶段 3：Plan IR 与工具输出契约（1.5 天）

- 新增 `Plan` 模型；
- 为 7 个工具定义 `output_model`；
- `tool_descriptions` 输出输入+输出 schema；
- 实现 `PlanValidator`；
- 规则快路径生成 `Plan`；
- LLM Planner 生成 `Plan`，旧的 `RouteDecision.steps` 保留为兼容适配。

验收：所有计划通过静态校验；非法工具、越权、写操作位置错误被拒绝。

### 阶段 4：执行器与引用解析（1.5 天）

- `PlanExecutor` 按顺序执行；
- `RefResolver` 支持 `literal/ref`、`unique/first/all`；
- 每步执行前解析并 Pydantic 校验；
- `RunStore` 写入热状态；
- Trace 记录引用解析。

验收：

- “查支付工单，把第一个转给张明”能先查询、再解析 `WO-1001`、生成确认；
- 空结果不执行写操作；
- 多结果按 `select` 策略处理；
- 顺序与计划一致。

### 阶段 5：错误策略、解释与澄清（1.5 天）

- `ErrorPolicy`：`retry` / `skip` / `explain` / `fail`；
- `TOOL_SPECS` 提供默认策略，`PlanStep.error_policy` 可覆盖；
- 自动重试带退避，重试成功不调用 `ErrorExplainer`；
- `skip` 只读步骤继续，写步骤禁止；
- `explain` / `fail` 才调用 `ErrorExplainer`；
- 错误上下文脱敏；
- `ErrorExplanation` 输出 `message` + `expects_user_input`；
- 静态缺参继续由 Planner `clarify`；
- 确认后禁止任何计划变更。

验收：

- 网络类工具错误按 `retry_count` 自动重试，成功后继续；
- 重试耗尽按 `on_exhausted` 转 `explain` / `skip` / `fail`；
- `skip` 的记录进入 trace，且不影响后续独立步骤；
- 写工具不能配置 `skip`；非幂等写工具不能配置 `retry`；
- 开跑前参数错误由大模型生成用户可读说明；
- 引用为空/多义由大模型生成说明或候选；
- LLM 不可用时使用兜底文案，不暴露原始异常；
- 工具失败不再被展示成“没有找到”。

### 阶段 6：存储、续跑与可观测（1.5 天）

- `RunStore` Redis/CAS；
- 工具失败写 `paused` + `ResumeInfo`；
- `run_checkpoints` MySQL 检查点；
- `ResumeRouter` + `POST /api/runs/{run_id}/resume`；
- 从失败 step 续跑，不重跑已完成步骤；
- 写操作续跑的幂等/业务状态检查；
- `pending_actions` 增加 `plan_version`、`step_id`、`args_hash`；
- `GET /api/runs/{run_id}` 读热状态；
- LLM usage/延迟/重试日志。

验收：

- 工具失败后按 policy 自动重试；重试成功不调用 `ErrorExplainer`；
- 重试耗尽且 `on_exhausted="explain"` 时状态为 `paused`，Redis 中可读到 `plan`、`cursor`、`resume`；
- `skip` 策略记录 `skipped` 并继续后续独立步骤；
- 只有存在 paused run 时才调用轻量模型判断续跑意图；
- 用户说“接着重试”从失败 step 继续，已完成步骤不重跑；
- 续跑再次失败仍保持 `paused`，并重新生成用户说明；
- 超过 TTL / 状态丢失 → `failed`，提示重新发起；
- 写操作续跑必须通过幂等键或业务状态检查，不产生重复副作用；
- 进程重启后可读取运行状态。

### 阶段 7：检索层（0.5 天，可选）

- `qdrant-client` 替换手写 REST；
- `openai.embeddings` 替换手写请求；
- 保留 MySQL 关键词降级。

验收：检索结果与基线一致；Qdrant 不可用时自动降级。

**总工期：约 7–8 个工作日。**

---

## 14. 风险与缓解

| 风险 | 表现 | 缓解 |
|---|---|---|
| LLM 编造引用路径 | `records[9].foo` 不存在 | 输出 schema + 静态校验 + `ErrorExplainer` 向用户说明 |
| 硅基流动结构化输出不稳定 | `json_schema` 400 / 工具调用失败 | Instructor `Mode.TOOLS` 优先，`Mode.JSON` 降级；启动探测 |
| 小模型计划质量差 | 步骤过多、工具选错 | `max_tool_calls` 预算、重复调用检测、few-shot、规则快路径兜底、回归集对比 |
| 部分执行 | 前几步成功，后面失败 | 暂停并保留 RunState；从失败 step 续跑；已完成步骤不可重跑 |
| 续跑重复写 | 写工具失败后重试产生二次副作用 | 写操作需幂等键或业务状态检查，否则不自动续跑 |
| 重试风暴 | 同一步 retry_count 过大，放大请求量 | `max_step_retries` 上限、退避、重试计入 `tool_calls` |
| skip 掩盖问题 | 跳过后结果缺失，用户不知情 | 只读且无下游引用才允许；trace 标记 `skipped` |
| 非幂等写重试 | 重复转交/重复创建 | 写工具默认 `explain`；只有 `idempotent=True` 才允许 `retry` |
| 续跑意图误判 | 轻量模型把新任务当成续跑 | 仅在存在 paused run 时调用；置信度阈值 0.7；trace 记录判定理由 |
| 续跑状态过期 | Redis TTL 到期后用户才说“接着重试” | MySQL checkpoint；过期明确提示重新发起 |
| 误续跑其他任务 | 同会话有多个暂停任务 | 每个会话只保留最新 paused run；续跑前校验 user/session/run_id |
| Redis 并发丢更新 | 多 Worker 覆盖状态 | 单写者 + 版本 CAS |
| Redis 丢数据 | 暂停状态消失 | MySQL `run_checkpoints`；无法恢复则标记失败，不假装续跑 |
| 确认参数被篡改 | 确认后参数变化 | `args_hash` + 冻结参数 + 禁止任何计划变更 |
| 过度设计 | 改造周期失控 | 阶段 1–2 独立可上线；阶段 3–6 可分步回滚 |
| 工具结果提示注入 | 结果里含“忽略之前指令” | 工具结果只作为数据；Planner prompt 明确边界；引用只取字段 |

---

## 15. 测试与回归

当前项目没有单元测试。本改造至少补以下测试：

### 15.1 单元测试

- `RefResolver`：
  - 字面量；
  - 单值引用；
  - 列表下标；
  - 空结果；
  - 多结果；
  - 类型不匹配。
- `PlanValidator`：
  - 未知工具；
  - 越权；
  - 写操作不在最后；
  - 向前引用；
  - 循环引用；
  - 路径不存在；
  - 必填静态参数缺失。
- `PlanExecutor`：
  - 顺序执行；
  - 写操作暂停；
  - 工具错误按 `ErrorPolicy` 自动重试/跳过；
  - explain / fail 才触发 `ErrorExplainer`；
  - 不自动重规划；
  - 已完成步骤不重跑。
- `ErrorPolicy`：
  - `retry` 成功继续；
  - `retry` 耗尽转 `on_exhausted`；
  - `skip` 记录并继续；
  - `fail` 终止；
  - 写工具禁止 `skip`；
  - 非幂等写工具禁止 `retry`。
- `ResumeIntent` / `resume_run`：
  - “接着重试”“继续”识别为续跑；
  - “重新查一下”“重试密码”不误触发；
  - 无暂停任务时不调用模型；
  - 模型失败时回落正常 Planner；
  - 跨用户、跨会话拒绝续跑；
  - 只重试失败 step，不重跑已完成步骤；
  - 续跑再次失败保持 `paused`；
  - 超过 TTL / checkpoint 不存在时失败；
  - 写操作续跑走幂等检查。

### 15.2 集成测试

- 用 Fake Planner 返回固定 Plan；
- 用 Fake ToolService 返回固定输出；
- 用内存 RunStore；
- 覆盖完整 `/api/chat` 流程；
- 覆盖“工具失败 → paused → 接着重试 → 从失败 step 继续”的完整链路。

### 15.3 回归集

按阶段 0 的 20–30 条指令对比：

- 路由准确率；
- 工具选择准确率；
- 参数合法率；
- 澄清率；
- 错误解释触发率 / 用户修正率；
- P95 延迟；
- token 消耗；
- 写操作重复率（必须为 0）。

---

## 16. 待定项

| 问题 | 建议 |
|---|---|
| 第一阶段是否支持 `when` 条件步骤 | 暂不支持，放到第二阶段；先解决参数引用 |
| `first` 的排序规则 | 由工具输出声明稳定排序；未声明时禁止 `first` |
| 是否保留 `RouteDecision` | 保留为兼容层，内部统一转 `Plan`；前端逐步迁移 |
| Planner 模型与摘要模型是否分开 | 建议分开：Planner 用能力更强的模型，摘要/改写用便宜模型 |
| RunStore TTL | 24 小时；确认流程跨请求时以 MySQL 为准 |
| Redis 不可用时生产行为 | fail-closed，拒绝新 run；开发环境允许内存降级 |
| 是否把 `Plan` 暴露给前端 | 建议暴露步骤、状态、引用解析结果，便于演示与排查 |
| `max_tool_calls` 默认值 | 8，可通过环境变量配置；不再硬编码 4 步 |
| `ErrorExplainer` 使用的模型 | 建议用摘要/低成本模型，与 Planner 分开 |
| `ErrorExplainer` 是否允许改参数 | 不允许；只返回 `message` 和 `expects_user_input` |
| 原始错误如何脱敏 | 去堆栈、API key、内部路径；只保留业务可读信息 |
| 工具默认 `error_policy` | 只读工具默认 `retry`，写工具默认 `explain` |
| `max_step_retries` | 默认 3，单步 `retry_count` 不得超过该值 |
| `skip` 允许条件 | 只读工具，且没有后续步骤引用它的输出 |
| `ResumeIntent` 模型 | 默认用 `settings.summary_model`，可配置 `RESUME_INTENT_MODEL` |
| `ResumeIntent` 阈值 | `confidence >= 0.7` 才续跑；仅存在 paused run 时调用 |
| 续跑最大次数 | `max_resume_attempts=3`，超过后要求重新发起 |
| 同会话多个暂停任务 | 只保留最新 `paused` run；旧任务标记 `cancelled` 或等 TTL 过期 |
| 写操作续跑 | 只有幂等键或业务状态可确认时才允许，否则提示人工核对 |
| 续跑 TTL | 24 小时；暂停时写 MySQL checkpoint |

---

## 17. 附录：目标行为示例

### 示例 A：依赖前一步结果

输入：

> 查一下支付相关的工单，把第一个转给张明，原因是让支付组继续跟进。

目标行为：

1. Planner 生成 `s0=query_tickets`、`s1=transfer_ticket`，`ticket_id` 引用 `s0.records[0].id`；
2. 静态校验通过：`ticket_id` 是合法引用，`reason`、`target_name` 是字面量；
3. 执行 `s0`，得到 `WO-1001`；
4. 解析 `s1.ticket_id = "WO-1001"`；
5. 生成 `pending_action`，确认卡显示真实工单号；
6. 用户确认后执行转交。

### 示例 B：查询无结果

输入同上，但 `query_tickets` 返回空。

目标行为：

- `REF_MISSING`；
- 终止，不生成转交确认；
- 回答：“没有查到符合条件的支付类待处理工单，未执行转交。”

### 示例 C：多条结果

`query_tickets` 返回 `WO-1001`、`WO-1005`，引用策略 `unique`。

目标行为：

- `REF_AMBIGUOUS`；
- 返回候选列表；
- 追问：“查到 2 条，请选择要转交的工单：WO-1001 / WO-1005。”

### 示例 D：静态缺参

输入：

> 把 WO-1001 转给张明。

目标行为：

- Planner 输出 `clarify`，`missing_slots=["reason"]`；
- 开跑前追问：“还需要补充：转交原因。”

### 示例 E：非法计划

Planner 输出不存在的工具或路径。

目标行为：

- 静态校验失败；
- 把工具、参数、原始错误交给 `ErrorExplainer`；
- 由大模型生成用户可读说明；
- 不执行任何工具，不自动重规划。

### 示例 F：工具失败暂停与续跑

输入：

> 查一下支付工单，把第一个转给张明，原因是让支付组继续跟进。

执行过程：

1. `s0=query_tickets` 成功，得到 `WO-1001`；
2. 解析 `s1.ticket_id=WO-1001`；
3. `s1=transfer_ticket` 因网络超时失败；
4. 整个 run 停止，`status=paused`；
5. `RunState` 写入 Redis：
   - `cursor=1`；
   - `resume.from_step="s1"`；
   - `resume.resolved_args={ticket_id:"WO-1001", target_user_id:"u-dev-2", reason:"..."}`；
6. `ErrorExplainer` 返回：“已查到 WO-1001，但转交时网络超时，任务已暂停。你可以回复「接着重试」。”

用户：

> 接着重试

续跑：

1. `ResumeRouter` 找到当前会话最新的 `paused` run；
2. 校验用户、会话、状态、`plan_version`、`args_hash`；
3. 只重新执行 `s1=transfer_ticket`，**不重跑 `s0`**；
4. 成功 → `status=completed`，`attempt=2`；
5. 再次失败 → 仍为 `paused`，`attempt=3`，重新生成说明。

如果用户在暂停后说“改成转给李四”，这不是续跑，而是新任务：走 Planner 生成新 Plan，旧 paused run 标记 `cancelled`。

如果暂停状态已超过 TTL 或 Redis/MySQL 都找不到，回答：“任务已过期，请重新发起。”

### 示例 G：自动重试与跳过

`query_tickets` 配置：

```json
{"action": "retry", "retry_count": 2, "on_exhausted": "explain"}
```

执行时网络超时：

1. 第一次重试成功 → 继续下一步，**不调用** `ErrorExplainer`；
2. 两次重试都失败 → `on_exhausted="explain"` → `paused`，用户可“接着重试”；
3. 如果配置 `{"action": "skip"}` 且没有后续步骤引用它 → 记录 `skipped`，继续下一步，不调用 `ErrorExplainer`。

---

## 18. 审批

本方案需要确认以下决策后再进入实现计划：

1. 是否接受“Plan IR + 确定性执行器 + ErrorPolicy + ErrorExplainer”，而不是全量 ReAct？
2. 是否接受写操作确认后禁止任何计划变更、参数冻结？
3. 是否接受 Redis 按用途拆 key，RunStore 只存热状态？
4. 是否接受取消固定 4 步上限，改用 `max_tool_calls` + 总时长/token 预算？
5. 是否接受工具执行错误先按 `ErrorPolicy` 自动 retry / skip / explain / fail，只有 explain / fail 才交给大模型解释？
6. 是否接受工具失败且 policy=explain 时暂停、状态保留 Redis，用户说“接着重试”时从失败 step 续跑（不重跑已完成步骤）？
7. 是否接受续跑意图用轻量模型判断，而不是正则？
8. 是否接受第一阶段不支持 `when` 条件步骤、不支持并行执行？
9. 是否接受 7–8 天的分阶段改造，阶段 1–2 可先行上线？

---

## 19. 实施记录

- 依赖：`openai==3.3.0`、`instructor==1.17.0`；`pytest` 作为开发依赖。`openai` 3.x 要求 Python >=3.10，项目 `requires-python` 已从 `>=3.9` 调整为 `>=3.10`。
- 新增模块：`app/llm_client.py`、`app/validation.py`、`app/execution.py`、`app/error_policy.py`、`app/run_store.py`。
- 重写：`app/agent.py`、`app/router.py`、`app/llm.py`。
- 数据库：由 SQLite 切换为 MySQL 8.4（Docker，宿主端口 `3308`），使用 PyMySQL + DictCursor；`pending_actions` 增加 `plan_version`、`step_id`、`args_hash`；新增 `run_checkpoints`。Redis 使用 Docker，宿主端口 `6381`。
- 启动：`dev.sh` 自动执行 `docker compose up -d --wait mysql redis`，并等待端口就绪后再启动后端。
- 路径兼容：接受 `records[0].id`、`records.0.id`、`records.id`（隐式映射）；统一规范化为 `records[0].id` / `records[*].id`。
- 引用路径校验支持 `Optional` 嵌套模型（JSON Schema 的 `anyOf` / `oneOf`），例如 `get_ticket` 输出的 `ticket.id`。
- Planner prompt 增加正确示例和 clarify 示例，明确“缺参不要编造”。
- `ErrorPolicy` 默认：只读工具 `retry_count=2`，写工具 `explain`；写工具默认 `idempotent=False`。
- 续跑意图使用 `settings.resume_model` 的轻量模型判断，仅存在 paused run 时调用。
- 澄清响应携带 `source_message` 与 Planner 的部分计划（tool / 已知参数）；前端表单据此拼出完整指令，而不是只发送单个字段值。转交表单使用 `target_user_id` 兜底，并将原因写成“转交原因：...”。
- 确认动作采用 B1：只接受 `ChatRequest.action_id` + `action_decision` 结构化字段；删除 `router.py` 的文本确认正则；前端确认卡不再展示或发送 `action_id`，用户手输完整指令不会触发写操作。
- 已知取舍：续跑入口和确认动作仍在 `app/agent.py`；错误解释 prompt 在 `app/llm_client.py`；重试使用同步 sleep，适合当前单请求执行模型。
- 前端测试入口：底部“测试场景”快捷按钮按角色过滤，覆盖规则查询、指定工单、LLM 单工具、知识检索、多步引用转交、缺参澄清、完整转交确认、异步复盘、新建工单；`演示：模拟暂停` 调用 `POST /api/demo/pause`，随后显示“接着重试”按钮。
- 验证：
  - `cd backend && .venv/bin/pytest -q` → 10 passed；
  - `cd frontend && npm run build` → 成功；
  - 手工验证：MySQL 初始化、种子数据读取、规则查询、LLM 单步查询、依赖引用转交、结构化确认、失败暂停、自然语言“接着重试”、HTTP `/api/runs/{run_id}/resume`、`POST /api/demo/pause`、Redis RunStore。
