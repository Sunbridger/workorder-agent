# Workflow 持久化与断点恢复技术方案

## 1. 背景与目标

Agent 的一次请求可能包含多个串行工具步骤，例如：

```text
query_tickets -> analyze_tickets -> generate_report
```

真实场景下，这个过程可能持续几十秒甚至更久，期间可能出现：

- 服务重启、进程崩溃；
- 上游工具超时或失败；
- 用户关闭页面后再次回来；
- 网络重试导致同一个任务被重复触发。

如果每次都从头执行，前面的工具调用会被浪费，写操作还可能重复执行。

本方案只解决两件事：

1. **持久化**：任务执行到哪里、每一步结果是什么，必须可靠保存。
2. **断点恢复**：同一个任务再次执行时，从上次中断的步骤继续，而不是重头开始。

非目标：

- 不追求 exactly-once，整体采用 at-least-once + 幂等；
- 不做跨多个业务系统的分布式事务；
- 不解决 workflow 如何规划，只消费已经生成的 workflow。

---

## 2. 核心概念

| 概念 | 含义 |
| --- | --- |
| `session_id` | 一段对话/会话，跨多轮用户消息 |
| `trace_id` | 一次任务执行实例，断点恢复的唯一标识 |
| `run` | 一次 workflow 执行的完整状态 |
| `step` | workflow 中的一个工具调用 |
| `checkpoint` | 某一步完成后的状态快照：结果 + 下一步下标 |
| `active_trace_id` | 会话当前未完成任务的指针 |

关系：

```text
session（一段对话）
  └── run（一次执行，trace_id）
        └── step（一次工具调用）
```

一条用户消息可能产生新 run，也可能复用已有 run。判断逻辑属于入口意图层，本方案只约定：

- 恢复时必须有 `trace_id`；
- `trace_id` 对应的 run 必须存在、属于当前会话、状态不是 `completed`；
- 恢复时复用 run 中保存的 workflow，不重新规划。

---

## 3. 存储分层

```text
┌──────────────────────────────────────────────┐
│ Redis：热状态                                 │
│  - session.active_trace_id                   │
│  - 进行中 run 的元数据、workflow、步骤结果     │
│  - 执行锁                                     │
│  - 未完成/待落库索引                           │
│  - TTL：默认 7 天                              │
└──────────────────┬───────────────────────────┘
                   │ 任务 completed 后批量落库
                   ▼
┌──────────────────────────────────────────────┐
│ MySQL：事实与历史                              │
│  - agent_sessions                            │
│  - workflow_runs                             │
│  - workflow_run_steps                        │
│  - 用于审计、查询、长期保存                    │
└──────────────────────────────────────────────┘
```

设计原则：

- 进行中的任务频繁更新，放 Redis，降低 MySQL 写压力。
- 完成后的任务必须落到 MySQL，**MySQL 提交成功后才对用户返回完成**。
- Redis 只作为热状态，不作为唯一事实来源。
- 大结果不要直接塞 Redis 或主表大字段，使用 `result_ref` 指向对象存储或单独结果表。

---

## 4. 数据模型

### 4.1 MySQL

```sql
CREATE TABLE agent_sessions (
  session_id       VARCHAR(64) PRIMARY KEY,
  active_trace_id  VARCHAR(64) NULL,
  pending_task     JSON NULL,
  updated_at       DATETIME NOT NULL
);

CREATE TABLE workflow_runs (
  trace_id         VARCHAR(64) PRIMARY KEY,
  session_id       VARCHAR(64) NOT NULL,
  goal             TEXT NOT NULL,
  workflow_json    JSON NOT NULL,
  status           ENUM('running','completed','failed','abandoned') NOT NULL,
  next_step_index  INT NOT NULL DEFAULT 0,
  error_message    TEXT NULL,
  created_at       DATETIME NOT NULL,
  updated_at       DATETIME NOT NULL,
  completed_at     DATETIME NULL,
  INDEX idx_session_status_updated (session_id, status, updated_at),
  INDEX idx_status_updated (status, updated_at)
);

CREATE TABLE workflow_run_steps (
  trace_id         VARCHAR(64) NOT NULL,
  step_id          VARCHAR(64) NOT NULL,
  step_index       INT NOT NULL,
  tool_name        VARCHAR(64) NOT NULL,
  status           ENUM('running','succeeded','failed') NOT NULL,
  params_json      JSON NULL,
  result_json      JSON NULL,
  result_ref       VARCHAR(255) NULL,
  error_message    TEXT NULL,
  started_at       DATETIME NULL,
  finished_at      DATETIME NULL,
  updated_at       DATETIME NOT NULL,
  PRIMARY KEY (trace_id, step_id),
  UNIQUE KEY uk_trace_index (trace_id, step_index)
);
```

关键点：

- `trace_id` 是 run 的唯一键，天然幂等。
- `(trace_id, step_id)` 是步骤结果的唯一键，重复落库使用 upsert。
- `idx_session_status_updated` 支持“查询某会话未完成任务”。
- `idx_status_updated` 支持后台扫描超时任务。
- `workflow_json` 保存完整计划，恢复时复用，避免重新调用大模型。
- 大结果放 `result_ref`，不在主表堆 JSON。

### 4.2 Redis

```text
# 会话
session:{sess}:active          String   active_trace_id
session:{sess}:runs            ZSet     trace_id -> updated_at

# 单次执行
run:{sess}:{trace}:meta        Hash     session_id, status, next_step_index,
                                         workflow_id, updated_at, version
run:{sess}:{trace}:workflow    String   workflow JSON
run:{sess}:{trace}:results     Hash     step_id -> result JSON

# 全局索引
runs:unfinished                ZSet     trace_id -> updated_at
runs:flush_pending             Set      trace_id

# 执行锁
lock:{trace}                   String   owner_token，NX PX 30000
```

TTL：

- `run:*` 和 `session:*` 默认 7 天；
- `runs:unfinished` 中的记录在完成后移除；
- 超时未完成的任务由归档任务处理。

Cluster 注意事项：

- 同一次 Lua 操作涉及的 key 尽量使用相同 hash tag，例如 `{sess}`；
- 如果 session 和全局索引跨 slot，接受最终一致，由补偿任务修复；
- 单机 Redis 或哨兵模式没有这个问题。

---

## 5. 状态机

```text
             create
               │
               ▼
           ┌─────────┐
           │ running │◄──────────┐
           └────┬────┘           │
                │                │ 恢复
      ┌─────────┼─────────┐      │
      │         │         │      │
      ▼         ▼         ▼      │
 completed    failed   abandoned │
      │         │         │      │
      └─────────┴─────────┴──────┘
         终态不再恢复，除非显式重试
```

- `running`：正在执行，可恢复。
- `failed`：执行失败，可显式重试。
- `completed`：全部步骤成功，不能再 continue。
- `abandoned`：超时或用户放弃，归档后不再恢复。

---

## 6. 新建任务

### 6.1 伪代码

```python
def create_run(trace_id, session_id, goal, workflow):
    now = utc_now()

    # Redis 原子创建：
    #   run meta + workflow + 空 results + session 指针 + session runs 索引
    redis_lua(
        script=CREATE_RUN_LUA,
        keys=[
            f"session:{session_id}:active",
            f"session:{session_id}:runs",
            f"run:{session_id}:{trace_id}:meta",
            f"run:{session_id}:{trace_id}:workflow",
            f"run:{session_id}:{trace_id}:results",
        ],
        argv=[
            trace_id,
            goal,
            json.dumps(workflow, ensure_ascii=False),
            now,
        ],
    )

    # 全局未完成索引单独更新，失败可由恢复任务修复
    redis.zadd("runs:unfinished", {trace_id: now})
```

Lua 示意：

```lua
-- KEYS: active, session_runs, run_meta, run_workflow, run_results
-- ARGV: trace_id, goal, workflow_json, now
HSET KEYS[3]
  trace_id ARGV[1]
  session_id ARGV[2]
  status 'running'
  next_step_index 0
  updated_at ARGV[4]
SET KEYS[4] ARGV[3]
DEL KEYS[5]
SET KEYS[1] ARGV[1]
ZADD KEYS[2] ARGV[4] ARGV[1]
```

### 6.2 MySQL 侧的创建时机

两种模式二选一：

**模式 A：write-behind（本方案默认）**

- 创建 run 时只写 Redis；
- 完整落库发生在 completed 之后；
- 适合执行频繁、允许进行中任务在极端情况下重跑的团队。

**模式 B：MySQL-first（更稳）**

- 创建 run 时立即在 MySQL 插入一条 `running` 记录；
- Redis 只做缓存和锁；
- 每步更新时同步或异步更新 MySQL；
- 适合审计、对账要求高的场景。

如果选择模式 A，必须配合第 9 节的待落库补偿和超时归档。

---

## 7. 执行与 checkpoint

### 7.1 每步写入什么

每完成一个 step，更新三样东西：

1. `next_step_index = index + 1`；
2. `results[step_id] = result`；
3. `updated_at` 和版本号。

Redis Lua：

```lua
-- KEYS: run_meta, run_results
-- ARGV: next_index, now, step_id, result_json, version
HSET KEYS[1]
  next_step_index ARGV[1]
  updated_at ARGV[2]
  version ARGV[5]
HSET KEYS[2] ARGV[3] ARGV[4]
```

### 7.2 执行器伪代码

```python
def execute_run(trace_id, workflow):
    acquired = acquire_lock(trace_id, ttl_ms=30_000)
    if not acquired:
        raise RunBusy(trace_id)

    try:
        run = load_run(trace_id)

        if run.status == "completed":
            return load_results(trace_id)

        results = load_results(trace_id)
        start_index = run.next_step_index
        steps = workflow["steps"]

        for index in range(start_index, len(steps)):
            step = steps[index]
            step_id = step["step_id"]

            # 1. 标记 step 开始（用于排查“执行中”崩溃）
            mark_step_running(trace_id, step_id, index, step)

            # 2. 解析 $stepN.result 引用
            params = resolve_refs(step["params"], results)

            # 3. 调用工具，传幂等键
            try:
                result = call_tool(
                    tool=step["tool"],
                    params=params,
                    idempotency_key=f"{trace_id}:{step_id}",
                )
            except ToolError as exc:
                mark_step_failed(trace_id, step_id, str(exc))
                mark_run_failed(trace_id, str(exc))
                raise

            # 4. 工具成功后才推进断点
            results[step_id] = result
            checkpoint(trace_id, index + 1, step_id, result)

        # 5. 全部完成：先落库，再告知成功
        mark_completed(trace_id, results)
        flush_to_mysql(trace_id)
        return results

    finally:
        release_lock(trace_id)
```

### 7.3 断点推进顺序

必须保证：

```text
调用工具成功
  → 写 step 结果
  → 更新 next_step_index
  → 返回成功
```

不能先推进断点再执行工具，否则工具失败时会跳过该步骤。

如果进程在“工具成功、checkpoint 未完成”之间崩溃，恢复时会重跑该步骤。这是本方案明确接受的 at-least-once 语义，靠工具幂等兜底。

---

## 8. 恢复流程

### 8.1 入口判断

```python
def handle_message(session_id, message):
    session = load_session(session_id)
    active = session.active_trace_id

    run = load_run(active) if active else None

    # 没有未完成任务：一定是新任务
    if not run or run.status == "completed":
        relation = "new"
    else:
        relation = classify_relation(
            message=message,
            active_run=run,
            recent_messages=load_recent_messages(session_id),
        )

    if relation == "continue":
        # 校验归属和状态
        validate_resumable(run, session_id)
        return execute_run(run.trace_id, run.workflow)

    # 新任务
    task_type = classify_task(message)
    if task_type in ("clarify", "unsupported"):
        return handle_no_run(task_type, session, message)

    workflow = plan_workflow(message, task_type)
    trace_id = new_trace_id()
    create_run(trace_id, session_id, message, workflow)
    return execute_run(trace_id, workflow)
```

### 8.2 校验规则

`validate_resumable` 至少检查：

```python
def validate_resumable(run, session_id):
    if run is None:
        raise NotResumable("任务不存在")
    if run.session_id != session_id:
        raise NotResumable("任务不属于当前会话")
    if run.status == "completed":
        raise NotResumable("任务已完成，不能继续")
    if run.status == "abandoned":
        raise NotResumable("任务已放弃")
```

### 8.3 恢复读取顺序

```text
1. 先读 Redis run:*；
2. Redis 未命中且 run 可能已完成 → 回源 MySQL；
3. MySQL 命中 completed → 直接返回结果，不再执行；
4. 两边都没有 → 按任务不存在处理。
```

恢复时使用 run 中保存的 `workflow_json`，不重新调用规划模型。

---

## 9. 完成落库（write-behind）

### 9.1 落库流程

```python
def flush_to_mysql(trace_id):
    redis.sadd("runs:flush_pending", trace_id)

    run = load_run(trace_id)
    steps = load_all_steps(trace_id)

    try:
        mysql.begin()
        upsert_run(run)
        for step in steps:
            upsert_run_step(step)
        mysql.commit()
    except Exception:
        mysql.rollback()
        # 保持 Redis 数据和待落库标记，由后台任务重试
        raise FlushFailed(trace_id)

    # MySQL 成功后才清理 Redis
    redis.srem("runs:flush_pending", trace_id)
    redis.zrem("runs:unfinished", trace_id)
    delete_run_keys(trace_id)
    clear_session_pointer_if_match(trace_id)
```

关键顺序：

```text
MySQL 提交成功
  → 才删除 Redis
  → 才对用户返回完成
```

绝不能先删 Redis 再落库。

### 9.2 幂等 upsert

```sql
INSERT INTO workflow_runs (...)
VALUES (...)
ON DUPLICATE KEY UPDATE
  status = VALUES(status),
  next_step_index = VALUES(next_step_index),
  updated_at = VALUES(updated_at);

INSERT INTO workflow_run_steps (...)
VALUES (...)
ON DUPLICATE KEY UPDATE
  status = VALUES(status),
  result_json = VALUES(result_json),
  updated_at = VALUES(updated_at);
```

重复 flush 不会产生重复数据。

### 9.3 待落库补偿任务

后台定时任务：

```python
def flush_worker():
    while True:
        trace_id = redis.spop("runs:flush_pending")
        if trace_id is None:
            sleep(1)
            continue
        try:
            flush_to_mysql(trace_id)
        except FlushFailed:
            redis.sadd("runs:flush_pending", trace_id)  # 放回，等待重试
            sleep(backoff())
```

实践建议：

- 使用可靠队列或 outbox 表，避免 `SPOP` 后进程崩溃导致标记丢失；
- 或者用 `SMEMBERS` + 分布式锁处理；
- 落库失败要有告警和重试上限，进入死信队列。

---

## 10. 失败场景与恢复行为

| 故障点 | 已落盘状态 | 恢复行为 | 影响 |
| --- | --- | --- | --- |
| 工具执行中崩溃 | 该 step 未 checkpoint | 重跑当前 step | 依赖工具幂等 |
| 工具成功后、checkpoint 前崩溃 | 该 step 未 checkpoint | 重跑当前 step | 同上 |
| checkpoint 后、下一步前崩溃 | `next_step_index` 已推进 | 从下一步继续 | 无 |
| MySQL flush 前崩溃 | Redis 完整、待落库标记在 | 补偿任务重试 | 无，只要 Redis 不丢 |
| MySQL flush 中崩溃 | 事务回滚或部分提交 | 幂等 upsert 重试 | 无重复数据 |
| 完成落库后、清 Redis 前崩溃 | MySQL 已完整 | 重试清理即可 | 无 |
| Redis 丢失 | 进行中 run 丢失 | 用户重试，从 MySQL 恢复已完成任务 | 进行中任务需重跑 |
| MySQL 不可用 | Redis 正常 | 暂停完成确认，持续重试落库 | 用户暂时不能看到完成 |
| 同一 trace 两个 worker | 锁竞争 | 后者获取锁失败 | 需执行锁 + fencing |
| 用户重复提交同一请求 | 可能生成两个 trace | 入口用 query_id 幂等 | 需要请求级幂等键 |

---

## 11. 一致性与幂等

### 11.1 at-least-once

本方案不承诺每个工具只执行一次，而是承诺：

- 已 checkpoint 的步骤不会重复执行；
- 未 checkpoint 的步骤可能重跑；
- 重跑不会造成副作用，前提是工具支持幂等。

### 11.2 工具幂等键

所有写工具必须接收幂等键：

```text
idempotency_key = trace_id + ":" + step_id
```

工具内部使用唯一索引或去重表：

```sql
INSERT INTO ticket_events (idempotency_key, ...)
VALUES (?, ...)
ON DUPLICATE KEY UPDATE id = id;
```

读工具天然幂等，可以不处理。

### 11.3 执行锁

```text
SET lock:{trace_id} {owner_token} NX PX 30000
```

要求：

- 执行期间定期续期；
- 释放时用 Lua 比较 token 后删除，避免误删别人的锁；
- 锁过期后旧 worker 不能继续写入，使用 fencing token 或版本号校验。

---

## 12. 超时、归档与清理

### 12.1 未完成任务

后台任务定期扫描：

```text
ZRANGEBYSCORE runs:unfinished -inf {now - 24h}
```

对超时任务：

1. 标记 `abandoned`；
2. 批量落 MySQL；
3. 清理 Redis key；
4. 清空 session 指针（如果指向该 trace）。

### 12.2 TTL

- `run:*`：7 天；
- `session:*`：30 天或按产品要求；
- `runs:unfinished`：不设 TTL，由完成/归档显式移除。

TTL 只是兜底，不能替代归档任务。

---

## 13. 可观测性

建议指标：

| 指标 | 作用 |
| --- | --- |
| `run_resume_total` | 恢复次数 |
| `run_step_duration_seconds` | 每步耗时 |
| `checkpoint_lag_seconds` | 上次 checkpoint 距今时间 |
| `flush_failure_total` | 落库失败次数 |
| `flush_pending_size` | 待落库任务积压 |
| `lock_contention_total` | 执行锁竞争 |
| `run_abandoned_total` | 超时归档数量 |

日志必须带：

```text
trace_id, session_id, step_id, tool_name, attempt, status
```

方便按一次执行串联全链路。

---

## 14. 与当前 demo 的映射

当前 `dynamic_workflow.py` 使用 `mockDATA/mocksql.json` 模拟：

```json
{
  "sessions": {
    "sess-demo-001": {"active_trace_id": "trace-demo-001"}
  },
  "runs": {
    "trace-demo-001": {
      "trace_id": "trace-demo-001",
      "session_id": "sess-demo-001",
      "workflow": {},
      "next_step_index": 2,
      "results": {},
      "status": "running",
      "updated_at": "..."
    }
  }
}
```

生产映射：

| demo | 生产 |
| --- | --- |
| `sessions` | `agent_sessions` + Redis `session:*` |
| `runs` | `workflow_runs` + Redis `run:*` |
| `runs.results` | `workflow_run_steps` + Redis `run:*:results` |
| JSON 文件原子替换 | Redis Lua / MySQL 事务 |
| `FAIL_AT_STEP` | 进程崩溃、工具异常、超时 |
| `TRACE_ID` 常量 | 入口层生成或从 session 读取 |

demo 中的每步更新、断点恢复、完成后清指针，与生产方案的结构一致。

---

## 15. 取舍与演进

### 15.1 write-behind vs MySQL-first

| | write-behind | MySQL-first |
| --- | --- | --- |
| 写性能 | 高，每步只写 Redis | 中，每步写 MySQL |
| 实现复杂度 | 需要补偿、归档、幂等 | 简单，事务保证 |
| 数据可靠性 | 依赖 Redis 持久化和补偿 | 强 |
| 适合场景 | 高频执行、可容忍进行中任务重跑 | 审计、对账要求高 |

建议：

- 演示和中小规模：MySQL-first，简单可靠；
- 高频、低延迟场景：write-behind + 补偿；
- 无论哪种，完成落库成功前不能对用户宣告成功。

### 15.2 可替换的成熟方案

如果不想自研完整状态机，可以评估：

- Temporal：内置工作流持久化、重试、恢复；
- LangGraph checkpointer：适合 LangGraph 编排的 state 持久化；
- 消息队列 + 幂等消费者：把每步作为事件处理。

自研方案的优点是可控、便于理解；成熟方案的优点是可靠性、重试和可观测性更完整。

---

## 16. 面试简述版

> 每次任务执行生成 traceId，每完成一步就把结果和下一步下标 checkpoint 到 Redis；进行中的任务放 Redis 保证读写快，完成后再批量、幂等地落 MySQL，MySQL 提交成功后才对用户返回完成。恢复时入口层判断是继续还是新任务，继续就复用原 traceId 和 workflow，从断点接着执行，已完成步骤不重跑。整体是 at-least-once，执行中崩溃会重跑当前步，所以真实写工具必须带 traceId + stepId 的幂等键。Redis 的未完成任务有 TTL 和超时归档，落库失败有补偿任务，同一个 trace 用执行锁防止并发推进。
