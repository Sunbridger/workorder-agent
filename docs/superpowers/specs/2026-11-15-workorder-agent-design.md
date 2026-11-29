# 工单 Agent 最小可验证技术方案

## 1. 方案定位

面向面试演示，优先验证以下闭环：

1. 用户用自然语言描述诉求。
2. 系统完成意图识别、参数提取和工具选择。
3. Agent 执行单工具或多步骤工具调用。
4. 历史工单 RAG 返回有依据的处理建议。
5. 写操作先展示确认信息，用户确认后落库。
6. 前端展示完整 Agent 轨迹，方便面试时解释系统如何决策。

本方案不追求生产完备，不把完整微服务链路作为启动前提。

### 目标

- 一天到两天内搭出可运行、可演示的 MVP。
- 覆盖研发和技术支持两类角色的典型流程。
- 支持确定性的单步请求，以及最多 4 步的受限动态工具编排。
- 支持无 LLM Key、无钉钉、无 Celery 时的本地降级演示。
- 能解释“为什么不是纯 Prompt Agent”，体现工程约束和安全边界。

### 非目标

- 不做完整权限中心、SSO 和钉钉审批流。
- 不做多 Agent 协作、自主长期记忆和开放式无限循环。
- 不追求生产级召回率、分布式追踪和流量治理。
- 不要求完整 Celery + MQ 集群。
- 不写单元测试，只保留一组演示用冒烟用例。

### 反目标

- 所有请求都交给 LLM 自由决定，导致结果不可复现。
- 为了“架构完整”引入大量必须同时启动的基础设施。
- 允许模型直接执行转交、完结等写操作。
- 把原始大结果集反复塞进上下文，造成成本和延迟失控。

## 2. 方案选择

### 方案 A：规则优先 + 受限动态规划（采用）

高频确定性请求走规则匹配；复杂请求由 LLM 输出结构化“下一步动作”，只允许调用白名单工具，最多执行 4 步。

优点：

- 保留 LLM 动态决策，面试时有可讲的 Agent 能力。
- 通过工具白名单、参数校验、步数上限和确认机制控制风险。
- 常见问题稳定，不依赖模型每次都判断正确。
- 实现量可控，适合单人或短周期验证。

代价：

- 不是完全自主 Agent，复杂跨域任务能力有限。
- 新增工具时需要维护工具注册表和参数 Schema。

### 方案 B：全自主 ReAct / Multi-Agent

由模型自行规划、循环调用工具，必要时拆分子 Agent。

不采用原因：

- 演示结果受模型波动影响大。
- 容易产生循环、错误工具调用和难解释的轨迹。
- 开发和调试成本明显高于 MVP 目标。

### 方案 C：纯规则工作流 + RAG

所有意图和流程写死在代码或 LangGraph 固定边中。

不采用原因：

- 稳定性最好，但无法体现“LLM 动态决策组织工具调用”。
- 新增表达方式和业务流程时需要持续加规则。

结论：采用方案 A。将“动态”限定为“可验证的下一动作决策”，不追求无限自主。

## 3. 总体架构

```text
React 演示页
    |
    v
FastAPI /api/chat
    |
    v
Python TicketAgent
  route -> validate -> plan -> execute_tool -> compact -> plan
                                               |
                                               +-> finalize -> compact -> end
    |                     |                   |
    v                     v                   v
SQLite 工单库          Qdrant 知识库        Redis/内存上下文
    |                     |
    +------ Tool Registry +------ LLM Provider
                                  |
                           SiliconFlow
                           OpenAI-compatible
```

### MVP 基础设施

| 组件 | 演示版 | 生产替换点 |
| --- | --- | --- |
| Web/API | FastAPI | 保持 |
| Agent 编排 | 自定义 Python 循环 | 保持 |
| LLM | 硅基流动 OpenAI-compatible API | 公司网关或多模型路由 |
| 工单数据 | SQLite + 种子数据 | 工单业务系统 API / MySQL |
| 用户目录 | SQLite `users` 表 + 种子数据 | 公司用户中心 |
| Embedding | OpenAI-compatible Embedding，支持关键词降级 | 公司 Embedding 服务 |
| 知识库 | 本地 Qdrant 容器 | 集群化 Qdrant |
| 原始工具结果 | Redis，可降级为进程内 TTL Store | Redis 集群 |
| 异步任务 | FastAPI BackgroundTasks，可替换 Celery | Celery + Redis/MQ |
| 钉钉 | Adapter + Mock | 钉钉 OpenAPI |
| 前端 | React 单页 | 保持或接入内部门户 |

本地演示只强依赖 FastAPI、SQLite 和 Node；Qdrant、Redis、LLM、Embedding 均可降级。

## 4. 任务分类与路由

### 五类任务

- `knowledge_search`：只检索历史工单和处理经验。
- `single_tool`：明确只需要一个工具。
- `multi_step`：需要按顺序执行 2 到 4 个工具。
- `clarify`：参数不足，必须先追问。
- `unsupported`：无法映射到当前工单能力。

### 路由顺序

1. 两条高频确定性规则：
   - 完整匹配“查询我的待处理工单”等固定表达。
   - 完整匹配“查工单 WO-xxxx”等固定表达。
2. 结构化确认协议指令：`确认执行操作 act-xxx`、`取消操作 act-xxx`。
3. 其余请求全部交给 LLM 做五类任务分类，并生成工具或步骤计划。
4. 工程层只做工具白名单、角色权限、Pydantic 参数校验和写操作确认。

不在路由层重复实现“转交、复盘、历史、支付”等关键词分支。

### 路由输出

```python
class PlannedToolCall(BaseModel):
    tool: str
    arguments: dict[str, object]


class RouteDecision(BaseModel):
    intent: Literal[
        "knowledge_search",
        "single_tool",
        "multi_step",
        "clarify",
        "unsupported",
    ]
    confidence: float
    tool: str | None = None
    tool_arguments: dict[str, object] = {}
    steps: list[PlannedToolCall] = []
    missing_slots: list[str] = []
    source: str
    reason: str
```

## 5. 受限动态工具编排

工单操作不使用 LangGraph，采用显式 Python 循环和普通状态对象。

### Agent 状态

```python
class AgentState(TypedDict):
    run_id: str
    user_id: str
    user_role: Literal["developer", "support"]
    message: str
    route: dict
    history: list[dict]
    observations: list[dict]
    next_action: dict | None
    pending_action: dict | None
    final_answer: str | None
    citations: list[dict]
    step_count: int
    status: Literal[
        "running",
        "need_clarification",
        "need_confirmation",
        "completed",
        "failed",
    ]
```

### 编排步骤

| 步骤 | 职责 |
| --- | --- |
| `route` | 规则优先，必要时 LLM 分类 |
| `validate` | 校验角色、意图、必需参数和安全约束 |
| `plan` | 根据当前状态选择一个下一动作 |
| `execute_tool` | 校验 Schema 后执行白名单工具 |
| `compact` | 只保留摘要、关键字段和引用，不保留全量原始数据 |
| `finalize` | 基于观察结果生成答案，附引用或待确认信息 |

### 动态决策协议

LLM 分类完成后直接输出单工具或最多 4 步的受限计划：

```python
class PlannedToolCall(BaseModel):
    tool: str
    arguments: dict[str, object]
```

控制规则：

- `tool` 只能来自当前角色可用的工具注册表。
- `arguments` 必须通过对应 Pydantic 输入模型校验。
- 单次请求最多执行 4 个工具步骤。
- 转交、完结、创建等写操作只能进入 `request_confirmation`，不能直接执行。
- 多步骤计划中的写操作必须位于最后一步。
- 达到步数上限后必须总结当前结果，不允许继续规划。

### MVP 动态决策范围

- 确定性待处理工单/指定工单查询走正则规则。
- 其他业务表达全部由 LLM 做五类任务分类并生成工具计划。
- 写工具只允许生成待确认动作，不参与自动连续执行。
- 分类器只使用真实模型，不维护离线 Mock 分类分支。

### 推荐演示路径

```text
用户：查一下我待处理的支付工单，类似问题以前怎么处理？

route(multi_step)
  -> steps = [query_tickets, search_history]
  -> query_tickets(assignee=current_user, status=open, keyword=支付)
  -> compact        # 只注入工单号和标题摘要
  -> search_history(query=支付工单处理经验, top_k=5)
  -> compact        # 保留案例摘要、来源工单号和解决方式
  -> finalize       # 返回工单清单 + 历史处理建议
```

这条路径同时展示 LLM 任务分类、工具调用、多步骤编排、RAG 和上下文压缩。

## 6. 工具设计

所有工具实现统一接口：

```python
class ToolResult(BaseModel):
    ok: bool
    summary: str
    data_ref: str | None = None
    citations: list[dict] = []
    error: str | None = None
```

### MVP 工具清单

| 工具 | 类型 | 关键参数 | 说明 |
| --- | --- | --- | --- |
| `query_tickets` | 读 | `assignee_id`, `status`, `keyword`, `time_range` | 查询个人或条件工单 |
| `get_ticket` | 读 | `ticket_id` | 查询详情 |
| `search_history` | 读 | `query`, `top_k`, `role`, `category` | RAG 检索历史案例 |
| `summarize_tickets` | 读 | `assignee_id`, `start_date`, `end_date` | 工单复盘 |
| `create_ticket` | 写 | `title`, `description`, `priority`, `assignee_id?` | 创建新工单，处理人可选 |
| `transfer_ticket` | 写 | `ticket_id`, `target_user_id`, `reason` | 转交工单 |
| `close_ticket` | 写 | `ticket_id`, `resolution` | 完结工单 |

写工具分为两步：

1. 生成 `pending_action`，返回参数摘要和风险提示。
2. 用户通过结构化卡片发送 Agent 指令，重新进入 `/api/chat` 后才真正执行。

### 工具注册表

工具注册表至少包含：

- 工具名称和描述。
- 输入模型。
- 读写类型。
- 允许角色。
- 是否必须确认。
- 结果摘要函数。

LLM 只能看到当前角色可用工具的描述与 JSON Schema，减少误选。

## 7. RAG 最小工作流

RAG 是项目中唯一使用 LangGraph 的部分。工单编排层只把 RAG 当作一个工具服务调用。

### 入库

演示版通过脚本导入种子工单或 mock API 数据；生产版由 Celery Beat 每日拉取新增和更新工单。

处理步骤：

1. 清洗文本、去除模板噪声。
2. 将“标题 + 问题描述 + 解决方案 + 分类”拼接为检索文本。
3. 一条历史工单对应一个文档，不再做细粒度切块。
4. 写入 Qdrant，payload 保存 `ticket_id`、`role`、`category`、`status`、`created_at`。
5. 使用工单 ID 做 upsert，避免重复数据。

### 查询

```text
query
  -> query_rewrite
  -> dense_retrieve(top_k=8)
  -> deduplicate
  -> lightweight_rerank
  -> quality_check
       -> pass: answer
       -> fail and retry < 2: rewrite and retrieve again
       -> fail at limit: 返回“未找到足够依据”并建议创建工单
```

MVP 降级策略：

- Rerank 可以先用 LLM 打分，失败时按向量分数排序。
- 多路召回只保留“原始 Query + LLM 改写 Query”两路 dense 检索。
- 质量判定看 Top1 分数、结果数量和关键实体覆盖率。
- 最终回答必须带来源工单号；没有合格来源时明确说明依据不足。
- Embedding 使用独立配置，不与聊天模型 Key 绑定。
- 无 Embedding 配置时，跳过 Qdrant，改用 SQLite 关键词检索或进程内 BM25，确保离线可演示。

## 8. 上下文管理

工具原始结果写入 `ToolResultStore`：

- Redis Key：`agent:{run_id}:tool:{step}`，TTL 1 小时。
- Demo 降级：进程内 TTL 字典。
- LangGraph 状态只保存：
  - 结果摘要
  - 记录条数
  - 前 3 到 5 条关键字段
  - `data_ref`
  - 引用信息

需要更多字段时，由当前步骤按需调用 `get_tool_result_slice(data_ref, fields)`，不把全量 JSON 注入 Prompt。

对话上下文采用“完整存储 + 压缩视图”：

- 完整用户消息和 Agent 回复写入 `conversation_messages`。
- 每次模型调用只传 `running_summary + active_task + 预算内 recent_messages + current_message`。
- 未压缩消息超过阈值时，在现有 `node_compact` 中调用真实 LLM 更新滚动摘要。
- 默认保留最近 2 条原文；更早消息进入摘要。
- 摘要异常时使用最近消息和确定性摘要降级，不丢完整数据库记录。

## 9. 数据与 API

### SQLite 表

`users` 最小字段：

- `id`
- `name`
- `role`：`developer` / `support`
- `department`
- `active`

服务端根据 `user_id` 查询角色和姓名，不接受前端直接声明角色。演示数据至少准备 2 名研发、1 名技术支持和 1 个可转交人。

`tickets` 最小字段：

- `id`
- `title`
- `description`
- `status`
- `priority`
- `creator_id`
- `assignee_id`
- `role`
- `category`
- `resolution`
- `created_at`
- `updated_at`

`ticket_events` 最小字段：

- `id`
- `ticket_id`
- `event_type`
- `operator_id`
- `payload_json`
- `created_at`

`agent_sessions` 最小字段：

- `session_id`
- `user_id`
- `last_run_id`
- `context_json`：滚动摘要、摘要游标和 `active_task`
- `updated_at`

`agent_runs` 最小字段：

- `run_id`
- `session_id`
- `user_id`
- `message`
- `response_json`
- `created_at`

`conversation_messages` 最小字段：

- `id`
- `session_id`
- `run_id`
- `user_id`
- `role`
- `content`
- `created_at`

`pending_actions` 最小字段：

- `action_id`
- `session_id`
- `run_id`
- `tool_name`
- `arguments_json`
- `status`：`pending` / `confirmed` / `cancelled`
- `created_at`

种子数据建议准备 20 到 30 条历史工单，覆盖支付、权限、接口异常和发布失败等场景。

### API

| 接口 | 用途 |
| --- | --- |
| `POST /api/chat` | 发起对话 |
| `GET /api/runs/{run_id}` | 获取 Agent 轨迹和状态 |
| `POST /api/ingest` | 重建或增量导入知识库 |
| `GET /health` | 健康检查 |

`POST /api/chat` 参数：

```json
{
  "session_id": "demo-1",
  "user_id": "u-dev-1",
  "message": "查一下我待处理的支付工单"
}
```

响应至少包含：

```json
{
  "run_id": "run-xxx",
  "status": "completed",
  "answer": "...",
  "intent": "multi_step",
  "actions": [],
  "citations": [],
  "pending_action": null
}
```

## 10. 前端演示页

单页两栏布局：

- 左侧对话区：消息列表、快捷问题、缺失参数表单、写操作确认卡。
- 右侧运行轨迹：路由结果、每步工具名、参数、耗时、结果摘要、引用和状态。

快捷问题直接覆盖演示脚本：

- “查询我的待处理工单”
- “支付超时类问题以前怎么处理”
- “复盘我最近 7 天完结的工单”
- “把 WO-1001 转交给张三”

前端重点是让面试官看到“系统不是只返回一段文本”，而是有可解释的执行链路。无需做复杂视觉设计。

## 11. LLM Provider

统一使用 OpenAI-compatible 接口，便于替换公司模型网关。

环境变量：

```text
LLM_BASE_URL=
LLM_API_KEY=
LLM_MODEL=
MODEL_CONTEXT_MAX_CHARS=6000
SUMMARY_TRIGGER_CHARS=3500
SUMMARY_TARGET_CHARS=800
SUMMARY_RECENT_RAW_MESSAGES=2
EMBEDDING_BASE_URL=
EMBEDDING_API_KEY=
EMBEDDING_MODEL=
QDRANT_URL=http://localhost:6333
REDIS_URL=
```

演示使用硅基流动 OpenAI-compatible 接口：

- 分类模型：`Qwen/Qwen3.5-9B`
- 摘要模型：`Qwen/Qwen2.5-7B-Instruct`
Mock 分类器已移除；未配置真实模型时，非规则请求返回 `unsupported`。

Embedding 缺省时使用关键词检索，不要求本地向量维度与 Qdrant 保持一致。

## 12. 会话与待确认动作

MVP 支持完整消息持久化和滚动摘要，用于多轮指代、参数补充及确认动作：

实现方式：

- 每次 `/api/chat` 生成独立 `run_id`。
- `session_id` 关联最近一次路由和压缩后的上下文。
- `conversation_messages` 保存完整用户和 Agent 消息。
- `agent_sessions.context_json` 保存 `running_summary`、`active_task` 和摘要游标。
- 待确认动作写入 SQLite，不依赖进程内状态，服务重启后仍可确认。
- 确认卡片生成 `确认执行操作 act-xxx` 或 `取消操作 act-xxx` 指令，作为普通用户消息重新进入 `/api/chat`。
- 路由层识别结构化控制指令后，Agent 校验动作归属、会话和状态，确认时直接调用原写工具。
- 原始 run 保留待确认快照，确认或取消产生新的 run；pending action 只在 Agent 执行节点更新一次状态。
- 不提供独立确认/取消接口，也不回写历史 run，避免双写。
- 暂不引入 LangGraph checkpointer，避免额外持久化复杂度。
- 超过 30 分钟未处理的待确认动作自动失效。

技术支持创建工单时，`assignee_id` 可选。未指定处理人时，工单状态为 `pending_assignment`，进入待分派队列。

## 13. 异步与外部系统降级

### 工单复盘

MVP 可先用 `BackgroundTasks`：

- 创建任务后立即返回 `job_id`。
- 前端轮询 `GET /api/jobs/{job_id}`。
- 复盘逻辑封装成独立函数。

生产版保持同一接口，将执行器替换为 Celery Task。

### 钉钉

定义 `DingTalkClient` 接口并提供 `MockDingTalkClient`。

- MVP 不阻塞主流程。
- 面试时说明可替换为真实 OpenAPI。
- 不在演示版处理复杂鉴权、回调验签和审批状态同步。

## 14. 代码目录建议

```text
backend/
  app/
    main.py
    api/
    graph/
      state.py
      nodes.py
      prompts.py
    tools/
      registry.py
      ticket_tools.py
      rag_tools.py
    rag/
      ingest.py
      retriever.py
    providers/
      llm.py
      embedding.py
      dingtalk.py
    store/
      sqlite.py
      result_store.py
    models/
      user.py
      ticket.py
      agent.py
  data/
    seed_tickets.json
  scripts/
    ingest_demo.py
frontend/
  src/
    App.tsx
    api.ts
    components/
docker-compose.yml
.env.example
```

## 15. 实施顺序

### 阶段 1：稳定主链路

- 建 FastAPI、SQLite、种子数据和工具注册表。
- 完成规则路由、Pydantic 校验和单工具查询。
- 在响应中返回 `run_id` 和执行轨迹。

### 阶段 2：Agent 动态编排

- 接入 LangGraph。
- 实现 `plan_next -> execute_tool -> compact` 循环。
- 实现最多 4 步、工具白名单、参数校验和失败重试上限。
- 先保证一条多步骤路径可稳定运行。

### 阶段 3：RAG

- 导入种子工单到 Qdrant。
- 实现 Query 改写、双路召回、轻量 Rerank 和质量检查。
- 把引用信息接入最终回答和执行轨迹。
- 没启动 Qdrant 或没有 Embedding 配置时，使用 SQLite 关键词检索作为演示降级。

### 阶段 4：写操作与前端

- 实现创建、转交、完结的确认流程。
- 完成对话区和轨迹区。
- 增加缺失参数表单和操作确认卡。

### 阶段 5：演示打磨

- 固定演示账号和种子数据。
- 校验硅基流动模型配置和上下文压缩阈值。
- 校验失败、无权限、无检索结果和步数超限的提示文案。

## 16. 验收标准

不写单元测试，按以下演示用例验收：

1. “查一下我待处理工单”命中规则，不调用 LLM 也能返回结果。
2. “查支付工单并找回历史处理方案”执行两个以上工具步骤，并展示轨迹。
3. 知识检索回答带历史工单引用；无依据时明确拒绝编造。
4. “把 WO-1001 转给张三”先追问或展示确认卡，不直接执行。
5. 技术支持无历史方案时，引导填写新工单表单并创建。
6. 关闭 LLM API 后，非规则请求明确返回暂不支持，不进入 Mock 分类。
7. Qdrant 不可用时，系统能自动切换本地检索或明确提示降级。
8. 用户角色由服务端根据 `user_id` 读取，前端不能伪造研发权限执行流转。
9. 待确认动作在服务重启后仍能完成确认或取消。

## 17. 面试讲解重点

建议按以下顺序讲，不展开基础设施细节：

1. **业务闭环**：检索历史经验、查工单、推荐方案、流转、复盘。
2. **路由分层**：规则处理高频确定性请求，LLM 处理复杂表达。
3. **受限 Agent**：LLM 决定下一步，工程层控制工具边界、参数、步数和确认。
4. **RAG 可信性**：改写、召回、重排、质量判定、引用和最多两次回退。
5. **上下文控制**：原始结果外置，只注入摘要，控制 Token。
6. **上下文压缩**：完整消息落库，模型只接收摘要和预算内最近消息。

## 18. 已知限制

- 跨多个业务系统的复杂长链路任务不做自动规划。
- MVP 的 Rerank 以轻量方案为主，不保证生产召回质量。
- 权限模型只做角色级和用户级基础校验。
- 钉钉、Celery、MQ 仅保留适配器或替换说明。
- 摘要策略按字符预算触发，不针对具体模型 Token 精确计数。
- 写操作的真实业务一致性和幂等策略需要在接入生产系统后补齐。

