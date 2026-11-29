# 工单复盘异步化（Celery + Redis）技术方案

## 1. 背景与目标

当前「复盘我最近 N 天完结的工单」由 `summarize_tickets` 工具在 `/api/chat` 请求链路内同步完成。现有统计只查 SQLite 并计数，毫秒级；真正耗时的是对完结工单生成复盘分析（LLM 调用通常 10–30 秒），同步执行会阻塞对话请求。

本方案把「工单复盘」改造成真正的异步任务：

1. Agent 只负责提交任务并立即返回 `task_id`，不等待复盘生成。
2. Celery Worker 独立完成「查询完结工单 → 统计 → LLM 生成复盘报告」。
3. Redis 维护任务状态，`GET /api/tasks/{task_id}` 提供状态查询。
4. 前端轮询任务状态并在对话内展示复盘报告。

目标对齐简历描述：Celery + Redis broker、Worker 执行长耗时任务、Redis 维护任务状态、Agent 负责任务提交与状态查询。

## 2. 非目标与反目标

非目标：

- 不做任务取消、手动重试、任务列表接口。
- 不做 Flower 监控、Celery Beat。
- 不做多 Worker 高可用、Redis 持久化配置。
- 不改动工单查询、创建、转交、完结等同步链路。
- 不做一次对话多个异步任务的并行展示，本次会话只支持一个任务卡片。

反目标（出现即视为方案失败）：

- 保留同步复盘作为默认路径，导致异步只是摆设。
- Worker 回调 `/api/chat` 或重复写 `agent_runs`，造成双写和状态不一致。
- 把 Celery `AsyncResult` 当作唯一状态源，导致拿不到阶段与时间戳。

## 3. 现状与约束

- `tools.py::_summarize_tickets` 同步查询 `db.summarize_tickets` 并做优先级/分类计数。
- `agent.py` 是显式编排循环，工具执行结果进入 `observations`，最终由 `_format_answer` 渲染。
- `result_store.py` 已支持可选 Redis，未配置时降级进程内存。
- `redis_url` 存在但本地 `.env` 未配置；`docker-compose.yml` 目前只有 Qdrant。
- 项目无测试框架，验证依赖编译、构建和实际调用。
- 本地 macOS，Celery Worker 使用 `--pool=solo` 避免 fork 问题。

## 4. 方案对比

| 方案 | 做法 | 取舍 |
| --- | --- | --- |
| **A（采用）** | Celery 只做投递；自建 Redis 状态键 `agent:review:task:{id}` 保存完整生命周期 | 状态字段自由，可展示阶段/时间戳；多写一个轻量 task store |
| B | 用 Celery Redis result backend，`GET /api/tasks` 读 `AsyncResult` | 代码少，但状态受 Celery 内部结构限制，没有阶段、提交时间 |
| C | 整个 `/api/chat` 异步化 | 破坏确认卡片、澄清、同步查询交互，风险最大 |
| D | 状态存 SQLite，Redis 仅作 broker | 状态可持久，但与「Redis 维护任务状态」的表述不符 |

采用 A。

## 5. 总体架构

```text
POST /api/chat
   │  summarize_tickets 工具
   ▼
agent ──提交──> Celery broker (Redis DB 0)
   │                 │
   │ 立即返回        ▼
   │ task_id     Celery Worker (--pool=solo)
   │                 ├─ 查询完结工单 (SQLite)
   │                 ├─ 统计
   │                 ├─ LLM 生成复盘报告
   │                 └─ 更新状态键 agent:review:task:{id}
   ▼
GET /api/tasks/{id} <── 读同一状态键
   ▲
前端 AsyncTaskCard 每 1.5s 轮询
```

## 6. 关键设计

### 6.1 任务状态机

```text
queued ──worker 取到──> running ──成功──> succeeded
   │                        │
   └──投递失败──> failed    └──异常──> failed
```

状态值固定为：`queued | running | succeeded | failed`。

阶段 `phase` 用于展示进度：

| phase | 含义 |
| --- | --- |
| `queued` | 已提交，等待 Worker |
| `querying` | 正在查询完结工单 |
| `analyzing` | 正在生成复盘报告 |
| `done` | 已结束（成功或失败） |

### 6.2 Redis 状态键

- Key：`agent:review:task:{task_id}`，TTL 24 小时。
- Value：单键 JSON，读改写合并。

```json
{
  "task_id": "task-xxxxxxxxxxxx",
  "run_id": "run-xxxxxxxxxxxx",
  "session_id": "demo-xxxx",
  "user_id": "u-dev-1",
  "assignee_id": "u-dev-1",
  "start_date": "2026-10-22",
  "end_date": "2026-11-21",
  "status": "queued",
  "phase": "queued",
  "submitted_at": "2026-11-21T12:00:00+00:00",
  "started_at": null,
  "finished_at": null,
  "result": null,
  "error": null
}
```

`result` 成功时为 `ReviewResult`（见 6.4），失败时为 `null` 且 `error` 有值。

### 6.3 Celery 配置

新增 `backend/app/celery_app.py`：

- `broker_url = settings.celery_broker_url`（缺省回退 `redis_url`，再缺省 `redis://127.0.0.1:6379/0`）。
- `task_ignore_result = True`：不使用 result backend，状态统一由 task store 维护。
- `task_publish_retry = False`、`broker_connection_timeout = 2`：Redis 不可用时快速失败。
- `include = ["app.tasks"]`。
- Worker 信号：`heartbeat_sent` 时 `SETEX agent:celery:worker:heartbeat 60 <hostname>`；`worker_shutdown` 时删除。
- `worker_prefetch_multiplier = 1`，`task_acks_late = False`（MVP 不追求至少一次）。

新增 `backend/app/tasks.py::review_tickets_task(task_id, user_id, assignee_id, start_date, end_date)`：

1. 状态更新为 `running / querying`，写入 `started_at`。
2. `db.summarize_tickets(...)` 查询；计算总数、优先级分布、分类分布、平均完结时长。
3. 状态更新为 `running / analyzing`。
4. 调 `llm_client.generate_review(...)`；LLM 关闭或失败时使用规则版报告（统计 + 风险提示），记录 `result.source = "rule"`。
5. 状态更新为 `succeeded / done`，写入 `result`、`finished_at`。
6. 任何异常：状态 `failed / done`，写入 `error` 与 `finished_at`；异常不外抛给日志噪声以外的地方。

实现说明：`--pool=solo` 不支持 Celery 软/硬超时，因此不配置 `task_soft_time_limit`；任务耗时由 LLM HTTP 超时（120 秒、最多 3 次）与前端 10 分钟轮询上限共同约束。

### 6.4 复盘结果结构

```json
{
  "summary": "最近 30 天完结 3 单，以支付与缓存为主……",
  "highlights": ["支付类问题集中在回调超时"],
  "risks": ["同类问题重复出现，建议补充预案"],
  "suggestions": ["将支付回调排查步骤沉淀为知识条目"],
  "source": "llm",
  "stats": {
    "total": 3,
    "priority": {"high": 2, "medium": 1},
    "category": {"支付": 2, "缓存": 1},
    "avg_close_hours": 26.5
  },
  "tickets": [
    {"id": "WO-1004", "title": "...", "priority": "urgent",
     "category": "发布", "updated_at": "...", "resolution": "..."}
  ]
}
```

LLM 输入只包含最多 20 条工单的 `id/title/category/priority/resolution/updated_at`，避免超长上下文。输出只接受四个字符串数组字段，非法或缺失时回退规则报告。

### 6.5 Agent 集成

- `tools.py::_summarize_tickets` 改为：
  1. 生成 `task_id = task-<uuid12>`；
  2. `task_store.create(...)` 写入 `queued`；
  3. `review_tickets_task.apply_async(args=[...], task_id=task_id)`；
  4. 返回 `ToolResult(ok=True, summary="复盘任务已提交……", meta={"async_task": true, "task_id": task_id, "status": "queued"})`。
- 投递异常或 Redis 不可用：抛 `AsyncTaskUnavailable`，`/api/chat` 捕获后返回 `503`，不做同步兜底；该次 run 不落库。
- `agent.py` 在 `_execute_tool` 中把 observation 的 `meta.task_id` 收集到 `state["async_task"]`。
- `ChatResponse` 新增 `async_task: Optional[AsyncTaskView]`，同步请求保持 `null`，兼容现有前端。
- `_format_answer` 对 `summarize_tickets` 输出：「复盘任务已提交（task-xxx），完成后会在对话中展示报告。」
- Trace 增加一步 `node="async"`，标题「提交异步复盘任务」。

### 6.6 API

`GET /api/tasks/{task_id}` → `TaskStatusResponse`：

```json
{
  "task_id": "task-xxx",
  "status": "running",
  "phase": "analyzing",
  "submitted_at": "...",
  "started_at": "...",
  "finished_at": null,
  "result": null,
  "error": null
}
```

- 任务不存在或已过期：`404 {"detail": "任务不存在或已过期"}`。
- Redis 不可用：`503 {"detail": "任务状态存储不可用"}`。

`GET /health` 增加：

```json
{
  "redis_enabled": true,
  "celery_worker_online": true
}
```

### 6.7 前端

- `lib/api.ts` 增加 `AsyncTaskView`、`ReviewResult`、`TaskStatusResponse` 类型与 `getTask(taskId)`。
- 新组件 `components/AsyncTaskCard.tsx`：
  - 收到 `ChatResponse.async_task` 后渲染，`useEffect` 每 1500ms 轮询；
  - 状态文案：排队中 / 查询完结工单 / 生成复盘报告 / 已完成 / 失败；
  - 成功后展示 summary、highlights、risks、suggestions、统计与最近工单；
  - `succeeded` / `failed` 或组件卸载时停止轮询；
  - 轮询接口 404/503 时显示错误文案，不无限重试。
- `App.tsx` 在助手消息中渲染 `AsyncTaskCard`。
- `styles.css` 复用现有配色变量，新增任务卡片样式，风格与 `PendingActionCard` 一致。

### 6.8 本地运行

- `pyproject.toml` 增加 `celery[redis]==5.4.0`。
- `docker-compose.yml` 增加 `redis:7-alpine`，端口 `6379:6379`，命名卷。
- `dev.sh`：
  - 检查 6379 端口，未监听则提示 `docker compose up -d redis` 并退出；
  - 注入默认 `REDIS_URL=redis://127.0.0.1:6379/0` 与 `CELERY_BROKER_URL`；
  - 启动 `uv run celery -A app.celery_app worker --pool=solo --concurrency=1 --loglevel=info`，与前后端一并纳入 cleanup。
- `.env.example` 增加 `CELERY_BROKER_URL`；不使用 Celery result backend（`task_ignore_result=true`），状态统一存自建 Redis 键。

## 7. 错误处理与一致性

- Redis 提交失败 → 503，明确失败，不落 run。
- Worker 执行失败 → 任务 `failed`，前端展示错误，不影响已产生的 run 记录。
- 状态更新为先读后改写单键 JSON，MVP 假设单 Worker、单任务键无并发写。
- 任务 TTL 到期后状态查询返回 404；前端轮询在此期间正常运行。
- Worker 与 API 共用同一 SQLite 文件，只读查询；不引入写锁竞争。

## 8. 验证方式

1. `docker compose up -d redis`，`./dev.sh` 同时拉起 API、Vite、Celery Worker。
2. `GET /health` 返回 `redis_enabled=true`、`celery_worker_online=true`。
3. 以周航发送「复盘我最近 30 天完结的工单」：
   - `/api/chat` 在数秒内返回 `async_task.task_id`；
   - 轮询 `/api/tasks/{id}` 依次看到 `queued → running(querying) → running(analyzing) → succeeded`；
   - 结果为包含 summary/stats/tickets 的报告；
   - Worker 日志出现任务执行记录。
4. 停止 Redis 后发起复盘：`/api/chat` 返回 503，不产生 run 记录。
5. `cd frontend && npm run build`；`cd backend && uv run python -m compileall -q app scripts`。

## 9. 遗留与待确认

- 当前种子数据中周航最近 7 天没有完结工单（最近一条为 2026-11-09）。演示指令建议改为「复盘我最近 30 天完结的工单」，并同步更新 README 与前端快捷指令；本方案不修改种子数据。
- 「直接报错」策略下，本地演示前必须保证 Redis 与 Worker 在线；`dev.sh` 已做启动检查。
- 本方案不解决多 Worker 状态竞争与任务取消，后续如需再接 Flower 或任务表。
