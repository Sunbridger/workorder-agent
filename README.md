# 工单 Agent MVP

基于 FastAPI、LangGraph、MySQL、Redis 和 React 的最小可演示版本。待处理工单查询走规则，其余业务分类使用真实大模型；Qdrant 和 Redis 仍可降级。

**在线演示**：<https://sunbridger.github.io/workorder-agent/>

演示站复用同一套前端与样式，数据全部由 `frontend/src/lib/mockApi.ts` 在浏览器内存中模拟，覆盖规则查询、多步引用、澄清、确认/取消、异步复盘与暂停续跑。不依赖后端。

本地预览演示模式：

```bash
cd frontend
npm run dev:mock
```

重新构建并发布到 `docs/`：

```bash
cd frontend
npm run build:pages
```

## 启动

MySQL 与 Redis 都通过 Docker 启动：

```bash
docker compose up -d mysql redis
```

默认映射到宿主机 `3308`（MySQL）和 `6381`（Redis），避免和本机已有实例冲突。`dev.sh` 也会自动尝试启动这两个容器并等待端口就绪。

项目根目录执行：

```bash
cd /Users/sunbridger/Desktop/mycode/workorder-agent-project
./dev.sh
```

前后端与 Celery Worker 会同时在前台启动，日志直接输出在当前终端。按 `Ctrl+C` 会同时关闭三者。

默认地址：

- 前端：`http://127.0.0.1:5173/`
- API 文档：`http://127.0.0.1:8002/docs`

也可以通过环境变量修改端口：

```bash
BACKEND_PORT=8010 FRONTEND_PORT=5180 ./dev.sh
```

### 分别启动后端

```bash
cd backend
uv sync
uv run uvicorn app.main:app --host 127.0.0.1 --port 8002
```

API 文档：`http://127.0.0.1:8002/docs`

### 分别启动前端

```bash
cd frontend
npm install
npm run dev
```

页面：`http://127.0.0.1:5173/`

## 演示账号

| 用户 | 角色 | 用途 |
| --- | --- | --- |
| 周航 | 研发 | 查询、检索、复盘、转交、完结 |
| 张明 | 研发 | 转交目标 |
| 王磊 | 技术支持 | 查询、检索、创建工单 |

页面右上角可以切换账号。

## 演示指令

页面底部有“测试场景”快捷按钮，按当前账号角色过滤，覆盖：

```text
规则：待处理 / 规则：指定工单 / LLM：单工具查询 / 知识检索
多步引用：查询后转交 / 多步依赖：详情+时间线+历史→转交
缺参澄清：没说原因 / 完整转交确认 / 异步复盘
新建工单（技术支持）
```

“演示：模拟暂停”会创建一个 `paused` 任务，随后快捷区出现“接着重试”按钮，用于验证从失败步骤继续执行。研发账号也可以手动输入：

```text
查一下我待处理的支付工单，类似问题以前怎么处理？
复盘我最近 30 天完结的工单
把 WO-1001 转交给张明，原因是需要支付组继续跟进
```

## 当前能力

- 待处理工单查询、指定工单查询走正则规则，其余请求由 LLM 生成可校验的 `Plan`。
- 计划支持静态参数和 `$ref` 引用，例如把查询结果第一条的工单号填入转交步骤。
- 工具执行错误按 `ErrorPolicy` 自动重试、跳过、暂停或失败；需要用户介入时由大模型生成错误说明。
- 工具失败且策略为 `explain` 时任务暂停，状态保存在 Redis；用户说“接着重试”时从失败步骤继续。
- 步数不设固定上限，由 `MAX_TOOL_CALLS`、时长和 token 预算约束。
- LangGraph 只用于 RAG 的检索、重排、质量判断和失败重试。
- 工单查询、详情、处理时间线、历史检索、成员查找、复盘、创建、转交、完结工具。
- 写操作生成待确认动作，确认后才落库。
- 确认或取消动作由结构化表单生成 Agent 指令，并重新走 `/api/chat`。
- 原始 run 保留待确认快照，确认执行产生新的 Agent run。
- 历史工单 Query 改写、两路检索、轻量重排、质量判定和最多一次重试。
- 原始工具结果外置，LangGraph 状态只保留压缩摘要。
- 工单复盘通过 Celery + Redis 异步执行：Agent 提交任务后立即返回，Worker 完成查询、统计与 LLM 复盘分析，Redis 维护任务状态。
- 前端轮询任务状态并展示复盘报告，主对话不被长耗时任务阻塞。
- 前端展示路由、决策、工具参数、检索引用和执行结果。
- 完整对话消息持久化到 MySQL，模型只接收摘要和预算内的最近消息。
- 未压缩历史超过阈值时，在 `node_compact` 中调用真实模型生成滚动摘要。
- 没有 Embedding/Qdrant 时自动使用 MySQL 关键词检索。

## 后端代码结构

```text
app/agent.py          对话入口、确认动作、续跑意图、响应组装和上下文压缩
app/execution.py      Plan 执行器、引用解析、错误策略执行、错误解释
app/validation.py     Plan 静态校验与引用路径校验
app/error_policy.py   工具错误策略解析与校验
app/llm_client.py     OpenAI SDK 传输 + Instructor 结构化输出
app/run_store.py      Redis 运行热状态 + MySQL 检查点
app/rag.py            RAG 检索能力及 LangGraph 工作流
app/router.py         正则规则和 LLM 计划生成
app/tools.py          工单工具注册、输出契约与执行
app/db.py             MySQL 持久化
```

## 大模型配置

复制 `backend/.env.example` 为 `backend/.env`。

### 真实 LLM

```text
LLM_BASE_URL=https://api.siliconflow.cn/v1
LLM_API_KEY=...
LLM_MODEL=Qwen/Qwen3.5-9B
LLM_SUMMARY_MODEL=Qwen/Qwen2.5-7B-Instruct

MODEL_CONTEXT_MAX_CHARS=6000
SUMMARY_TRIGGER_CHARS=3500
SUMMARY_TARGET_CHARS=800
SUMMARY_RECENT_RAW_MESSAGES=2

MAX_TOOL_CALLS=8
MAX_STEP_RETRIES=3
MAX_RESUME_ATTEMPTS=3
RUN_STATE_TTL_SECONDS=86400
RESUME_INTENT_MODEL=
```

规则未命中的请求会由 LLM 生成 `Plan`，支持静态参数和 `$ref` 引用。非法工具、越权工具、写操作位置和引用路径会被静态校验层拦截。

未配置模型时，规则命中的请求仍可执行；非规则请求会返回暂不支持。

### MySQL + Redis

```text
MYSQL_HOST=127.0.0.1
MYSQL_PORT=3308
MYSQL_DATABASE=workorder
MYSQL_USER=workorder
MYSQL_PASSWORD=workorder

REDIS_URL=redis://127.0.0.1:6381/0
CELERY_BROKER_URL=
```

MySQL 存工单、用户、审计事件、会话、对话消息、运行快照、待确认动作和暂停检查点；Redis 存运行热状态、工具结果和异步任务状态。

旧 SQLite 数据可以一次性迁移：

```bash
cd backend
uv run python scripts/migrate_sqlite_to_mysql.py
```

迁移脚本会按表覆盖写入 MySQL，包含用户、工单、事件、会话、运行、待确认动作、对话消息和暂停检查点。

### Qdrant + Embedding

```text
EMBEDDING_BASE_URL=https://your-embedding-endpoint/v1
EMBEDDING_API_KEY=...
EMBEDDING_MODEL=BAAI/bge-m3
QDRANT_URL=http://127.0.0.1:6335
```

```bash
docker compose up -d qdrant
cd backend
uv run python scripts/ingest_demo.py
```

Embedding 或 Qdrant 失败时自动回退到 MySQL 关键词检索。

## API

| 接口 | 用途 |
| --- | --- |
| `POST /api/chat` | 发起 Agent 对话 |
| `POST /api/runs/{run_id}/resume` | 从暂停的失败步骤继续 |
| `POST /api/demo/pause` | 演示用：创建一个模拟暂停任务 |
| `GET /api/runs/{run_id}` | 查询运行快照 |
| `GET /api/tasks/{task_id}` | 查询异步复盘任务状态与结果 |
| `POST /api/ingest` | 重建历史工单索引 |
| `GET /api/users` | 演示用户列表 |
| `GET /health` | 健康状态 |

工具失败且策略为 `explain` 时，任务状态为 `paused`。用户可以直接发送“接着重试”，由轻量模型判断续跑意图后从失败步骤继续；也可以调用 `POST /api/runs/{run_id}/resume`。

待确认卡片点击后通过结构化字段提交确认，不再把动作 ID 拼进聊天文本：

```json
{
  "message": "确认转交工单",
  "action_id": "act-xxxxxxxxxxxx",
  "action_decision": "confirm"
}
```

用户在输入框手输“确认执行操作 act-...”不会再触发写操作，确认入口只来自确认卡片。

## 验证

```bash
cd frontend
npm run build

cd ../backend
uv run python -m compileall -q app scripts
uv run pytest
```

### 规划评测

用固定用例和多次重复调用量化大模型动态计划的质量与稳定性：

```bash
cd backend
uv run python scripts/eval_planner.py --runs 5
```

产物在 `backend/evals/runs/<timestamp>/`：

- `raw.jsonl`：每次调用的完整计划
- `summary.json`：机器可读指标
- `summary.md`：合法率、工具准确率、依赖准确率、不稳定用例和失败标签

先用 `--limit 3` 或 `--case dev_transfer_chain` 控制调用量。

## 设计文档

完整设计见 [技术方案](docs/superpowers/specs/2026-11-15-workorder-agent-design.md)。

当前实现的流程架构与时序图见 [架构与时序图](docs/workorder-agent-architecture-sequence.html)。

确认执行时数据库如何更新见 [确认执行数据库流程](docs/pending-action-confirmation-db-flow.html)。

`run_agent` 的完整分支流程见 [run_agent 流程图](docs/run-agent-flow.html)。

