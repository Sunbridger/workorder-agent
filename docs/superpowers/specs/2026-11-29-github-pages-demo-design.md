# 工单 Agent 静态演示站设计

日期：2026-11-29
状态：已实施

## 目标

1. 将当前项目初始化为 git 仓库，推送到 GitHub 公有仓库 `Sunbridger/workorder-agent`。
2. 生成 GitHub Pages 静态演示站：全部数据前端 mock，但 UI、核心流程、状态机与真实产品一致。
3. Pages 从 `main` 分支 `/docs` 发布；现有 `docs/*.html` 设计文档继续可在线访问。

## 非目标

- 不部署真实后端（FastAPI / MySQL / Redis / Celery）。
- 不做真实持久化、登录鉴权、跨会话数据。
- 不在界面标注 "Mock / Demo"（按用户要求）。

## 方案

复用现有 React 前端，不重写页面：

- 新增 `frontend/src/lib/mockData.ts`：用户、工单、知识库、复盘统计等静态数据，取自 `backend/data/seed_*.json`。
- 新增 `frontend/src/lib/mockApi.ts`：内存态 mock 引擎，实现 `getUsers`、`sendChat`、`seedPausedRun`、`getTask`。
- `frontend/src/lib/api.ts` 根据 `import.meta.env.VITE_MOCK === "1"` 分流到 mock 引擎；真实模式零改动。
- 构建脚本：`npm run build:pages` → `VITE_MOCK=1 vite build --base=./ --outDir dist-pages`，产物写入 `frontend/dist-pages`，再由 `frontend/scripts/publish-pages.mjs` 复制 `index.html` 与 `assets/` 到 `docs/`（先清理旧 `docs/assets`，不触碰已有 HTML）。相对 base 让站点同时适配仓库子路径与本地文件服务。
- `docs/.nojekyll` 避免 Jekyll 处理。

## Mock 引擎覆盖的流程

| 场景 | 行为 |
| --- | --- |
| 规则：待处理 / 指定工单 | `route.source=rule`，查询工具步骤 + 工单列表答复 |
| LLM：单工具查询 | `route.source=llm`，单次 `query_tickets` |
| 知识检索 | `query_history` + citations 引用卡片 |
| 多步引用 / 多步依赖 | 2–4 个执行步骤，含 `$ref` 依赖、时间线、历史检索 |
| 缺参澄清 | `need_clarification` + `ClarificationForm` 字段 |
| 转交 / 创建 / 完结 | `need_confirmation` + `PendingActionCard`；确认→completed，取消→cancelled |
| 异步复盘 | `async_task` 卡；`getTask` 按经过时间推进 queued→querying→analyzing→succeeded，返回完整复盘报告 |
| 模拟暂停 | `seedPausedRun` 生成 paused run；发送「接着重试」→ resumed completed |

所有响应带完整 `actions`（route / plan / validate / execute / finalize），供右侧 TraceRail 展示节点、工具、参数、耗时、状态。

时间线、ID、耗时用确定性伪随机生成，保证每次演示稳定可复现。

## Git 与发布

1. 补充 `.gitignore`：`frontend/dump.rdb`、`backend/.pytest_cache/`、`frontend/dist-pages/`。
2. `git init -b main` → 首次提交（排除 node_modules / .venv / .env / 数据 db）。
3. `gh repo create Sunbridger/workorder-agent --public --source=. --remote=origin --push`。
4. `gh api` 开启 Pages：branch `main`，path `/docs`。
5. 等待 Pages 构建，验证线上地址可访问且首屏与 mock 对话正常。

## 验证

- `npm run build:pages` 成功，`docs/index.html` 引用 `/workorder-agent/assets/*`。
- 本地 `python3 -m http.server` 指向仓库根，访问 `/docs/` 与 `/docs/run-agent-flow.html`。
- 线上 `https://sunbridger.github.io/workorder-agent/` 返回 200。
- 抽样点击：单工具查询、多步依赖、澄清、转交确认、异步复盘、暂停续跑。
