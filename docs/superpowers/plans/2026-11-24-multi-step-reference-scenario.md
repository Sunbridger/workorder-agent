# 多工具依赖顺序调用场景 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 新增 `find_user`、`get_ticket_events` 两个只读工具，并提供一条由大模型动态生成、多工具按依赖顺序执行的演示场景与确定性测试。

**Architecture:** 工具仍走 `TOOL_SPECS` + `TicketToolService.execute` 注册与分发；计划执行器与校验器不改，依赖全部通过现有 `ArgRef` 表达。前端只增加一条快捷提示词。

**Tech Stack:** Python 3 / Pydantic / pytest；React + TypeScript。

**Spec:** `docs/superpowers/specs/2026-11-24-multi-step-reference-scenario-design.md`

## Global Constraints

- 新工具必须 `read_only=True`、`idempotent=True`、`error_policy=READ_RETRY`。
- 新工具角色均为 `["developer", "support"]`。
- 不新增写工具；写操作最多一个且必须是最后一步。
- 仓库不是 git repository，跳过所有 commit 步骤。
- 后端测试命令：`cd backend && uv run pytest`。

## Review Focus

- `find_user` 返回空列表时，下游 `users[0].id` 引用应变成 `need_clarification`，不能崩溃。
- `get_ticket_events` 查询不存在的工单应返回 `ok=True` 和空事件列表，而不是工具错误。
- 新输出字段路径必须能通过校验器的类型检查（`users[0].id` → `target_user_id: str`）。
- 执行顺序必须严格按步骤 id 串行，后一步拿到的是前一步真实输出。

---

### Task 1: 注册并实现两个只读工具 + 依赖链测试

**Files:**
- Modify: `backend/app/models.py`（在 `SearchHistoryOutput` 之后增加输出模型，在 `CloseTicketArgs` 之后增加参数模型）
- Modify: `backend/app/db.py`（在 `find_user_by_name` 之后增加 `search_users`，在 `add_ticket_event` 之后增加 `list_ticket_events`）
- Modify: `backend/app/tools.py:42-106`（`TOOL_SPECS`）、`backend/app/tools.py:207-221`（分发）、`backend/app/tools.py` 末尾（执行方法）
- Test: `backend/tests/test_plan_execution.py`

**Interfaces:**
- Consumes: 现有 `ToolResult`、`db`、`tool_result_store`。
- Produces:
  - `FindUserArgs(keyword: str, role: Optional[Literal["developer","support"]] = None, limit: int = 3)`
  - `UserBrief(id: str, name: str, role: Optional[str], department: Optional[str])`
  - `FindUserOutput(users: List[UserBrief], total: int)`
  - `GetTicketEventsArgs(ticket_id: str)`
  - `TicketEventBrief(event_type: str, operator_id: str, created_at: str, payload: Dict[str, Any])`
  - `GetTicketEventsOutput(ticket_id: str, events: List[TicketEventBrief], total: int)`
  - `db.search_users(keyword: str, role: Optional[str] = None, limit: int = 3) -> List[Dict[str, Any]]`
  - `db.list_ticket_events(ticket_id: str) -> List[Dict[str, Any]]`（每项含 `event_type`、`operator_id`、`created_at`、`payload`）

- [ ] **Step 1: 写失败测试**

在 `backend/tests/test_plan_execution.py` 增加导入与三个测试：

```python
from app.tools import TOOL_SPECS, tool_service


def test_new_tools_registered_as_read_only() -> None:
    for name in ("find_user", "get_ticket_events"):
        spec = TOOL_SPECS[name]
        assert spec["read_only"] is True
        assert spec["idempotent"] is True
        assert spec["roles"] == ["developer", "support"]


def test_executor_runs_multi_tool_dependency_chain(
    monkeypatch, no_store, user: User
) -> None:
    outputs = {
        "find_user": {"users": [{"id": "u-dev-2", "name": "张明"}], "total": 1},
        "query_tickets": {
            "records": [
                {"id": "WO-1001", "title": "支付回调超时", "category": "支付"}
            ],
            "total": 1,
        },
        "get_ticket": {
            "ticket": {
                "id": "WO-1001",
                "title": "支付回调超时",
                "category": "支付",
            }
        },
        "get_ticket_events": {
            "ticket_id": "WO-1001",
            "events": [{"event_type": "created", "operator_id": "u-support-1"}],
            "total": 1,
        },
        "search_history": {
            "records": [{"ticket_id": "WO-1005", "title": "支付成功未更新"}]
        },
    }
    calls = []

    def fake_execute(**kwargs):
        calls.append((kwargs["tool_name"], dict(kwargs["arguments"])))
        return ToolResult(
            ok=True,
            summary="ok",
            output=outputs[kwargs["tool_name"]],
        )

    monkeypatch.setattr(tool_service, "execute", fake_execute)
    monkeypatch.setattr(
        "app.execution.db.create_pending_action",
        lambda **kwargs: {"expires_at": "2026-11-24T00:00:00+00:00"},
    )

    plan = Plan(
        goal="多工具依赖",
        steps=[
            PlanStep(
                id="s0",
                tool="find_user",
                args={"keyword": ArgLiteral(kind="literal", value="张明")},
            ),
            PlanStep(
                id="s1",
                tool="query_tickets",
                args={"keyword": ArgLiteral(kind="literal", value="支付")},
            ),
            PlanStep(
                id="s2",
                tool="get_ticket",
                args={
                    "ticket_id": ArgRef(
                        kind="ref", step="s1", path="records[0].id"
                    )
                },
            ),
            PlanStep(
                id="s3",
                tool="get_ticket_events",
                args={
                    "ticket_id": ArgRef(kind="ref", step="s2", path="ticket.id")
                },
            ),
            PlanStep(
                id="s4",
                tool="search_history",
                args={
                    "query": ArgRef(
                        kind="ref", step="s1", path="records[0].title"
                    ),
                    "category": ArgRef(
                        kind="ref", step="s1", path="records[0].category"
                    ),
                },
            ),
            PlanStep(
                id="s5",
                tool="transfer_ticket",
                args={
                    "ticket_id": ArgRef(
                        kind="ref", step="s1", path="records[0].id"
                    ),
                    "target_user_id": ArgRef(
                        kind="ref", step="s0", path="users[0].id"
                    ),
                    "reason": ArgLiteral(
                        kind="literal", value="支付组继续跟进"
                    ),
                },
            ),
        ],
    )

    result = PlanExecutor().run(plan, user, "s", "r", "多工具依赖")

    assert result.status == "need_confirmation"
    assert [name for name, _ in calls] == [
        "find_user",
        "query_tickets",
        "get_ticket",
        "get_ticket_events",
        "search_history",
    ]
    arguments = dict(calls)
    assert arguments["get_ticket"]["ticket_id"] == "WO-1001"
    assert arguments["get_ticket_events"]["ticket_id"] == "WO-1001"
    assert arguments["search_history"] == {
        "query": "支付回调超时",
        "category": "支付",
    }
    assert result.pending_action is not None
    assert result.pending_action.arguments == {
        "ticket_id": "WO-1001",
        "target_user_id": "u-dev-2",
        "reason": "支付组继续跟进",
    }


def test_get_ticket_events_returns_empty_for_missing_ticket(
    monkeypatch, user: User
) -> None:
    monkeypatch.setattr("app.tools.db.get_ticket", lambda ticket_id: None)
    result = tool_service.execute(
        tool_name="get_ticket_events",
        arguments={"ticket_id": "WO-404"},
        user=user,
        run_id="r",
        step=1,
    )
    assert result.ok is True
    assert result.output is not None
    assert result.output["events"] == []


def test_executor_clarifies_when_find_user_has_no_match(
    monkeypatch, no_store, no_explainer, user: User
) -> None:
    monkeypatch.setattr(
        tool_service,
        "execute",
        lambda **kwargs: ToolResult(
            ok=True,
            summary="没有找到匹配的成员",
            output={"users": [], "total": 0},
        ),
    )
    plan = Plan(
        goal="找不到成员时澄清",
        steps=[
            PlanStep(
                id="s0",
                tool="find_user",
                args={"keyword": ArgLiteral(kind="literal", value="不存在")},
            ),
            PlanStep(
                id="s1",
                tool="transfer_ticket",
                args={
                    "ticket_id": ArgLiteral(kind="literal", value="WO-1001"),
                    "target_user_id": ArgRef(
                        kind="ref", step="s0", path="users[0].id"
                    ),
                    "reason": ArgLiteral(kind="literal", value="跟进"),
                },
            ),
        ],
    )
    result = PlanExecutor().run(plan, user, "s", "r", "找不到成员时澄清")
    assert result.status == "need_clarification"
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd backend && uv run pytest tests/test_plan_execution.py -k "new_tools or dependency_chain or missing_ticket or find_user_has_no_match" -v`
Expected: FAIL，`KeyError: 'find_user'` 或计划校验报未知工具。

- [ ] **Step 3: 增加模型**

在 `backend/app/models.py` 的 `SearchHistoryOutput` 之后加入：

```python
class UserBrief(BaseModel):
    id: str
    name: str = ""
    role: Optional[str] = None
    department: Optional[str] = None


class FindUserOutput(BaseModel):
    users: List[UserBrief] = Field(default_factory=list)
    total: int = 0


class TicketEventBrief(BaseModel):
    event_type: str = ""
    operator_id: str = ""
    created_at: str = ""
    payload: Dict[str, Any] = Field(default_factory=dict)


class GetTicketEventsOutput(BaseModel):
    ticket_id: str = ""
    events: List[TicketEventBrief] = Field(default_factory=list)
    total: int = 0
```

在文件末尾加入：

```python
class FindUserArgs(BaseModel):
    keyword: str
    role: Optional[Literal["developer", "support"]] = None
    limit: int = 3


class GetTicketEventsArgs(BaseModel):
    ticket_id: str
```

- [ ] **Step 4: 增加数据库函数**

在 `backend/app/db.py` 的 `find_user_by_name` 之后加入 `search_users`：`active = 1`，`keyword` 用 `%keyword%` 同时匹配 `name`、`department`，并允许精确匹配 `id`；`role` 非空时追加 `` `role` = ? ``；`limit` 限制在 1–20；按 `name` 排序。返回 `list[dict]` 并把 `active` 转 bool。

在 `add_ticket_event` 之后加入 `list_ticket_events`：按 `ticket_id` 查询、`created_at ASC` 排序，把 `payload_json` 解析成 `payload` 字段（解析失败用 `{}`）。

- [ ] **Step 5: 注册工具与执行方法**

在 `backend/app/tools.py` 的 `TOOL_SPECS` 中加入两个条目：

```python
    "find_user": {
        "description": "按姓名、部门或用户 id 查找研发/支持成员，返回用户 id 供转交等步骤引用",
        "input_model": FindUserArgs,
        "output_model": FindUserOutput,
        "read_only": True,
        "idempotent": True,
        "error_policy": READ_RETRY,
        "roles": ["developer", "support"],
    },
    "get_ticket_events": {
        "description": "查询指定工单的处理事件与流转时间线",
        "input_model": GetTicketEventsArgs,
        "output_model": GetTicketEventsOutput,
        "read_only": True,
        "idempotent": True,
        "error_policy": READ_RETRY,
        "roles": ["developer", "support"],
    },
```

在 `TicketToolService.execute` 的分发链中加入：

```python
            if tool_name == "find_user":
                return self._find_user(validated, run_id, step)  # type: ignore[arg-type]
            if tool_name == "get_ticket_events":
                return self._get_ticket_events(validated, run_id, step)  # type: ignore[arg-type]
```

在 `TicketToolService` 中实现：

- `_find_user(self, args: FindUserArgs, run_id: str, step: int) -> ToolResult`
  - 调用 `db.search_users(args.keyword, args.role, args.limit)`。
  - `tool_result_store.put(run_id, step, users)` 作为 `data_ref`。
  - 空结果返回 `ok=True`、`summary="没有找到匹配的成员"`、`FindUserOutput(users=[], total=0)`。
  - 非空返回 `UserBrief` 列表，`summary` 形如 `找到 1 位成员：张明`，`records` 为 brief 字典列表。
- `_get_ticket_events(self, args: GetTicketEventsArgs, run_id: str, step: int) -> ToolResult`
  - `db.get_ticket(args.ticket_id)` 不存在时返回 `ok=True`、空事件列表、`summary="未找到工单 <id>"`。
  - 存在时调用 `db.list_ticket_events`，构造 `TicketEventBrief` 列表，`summary="工单 <id> 共 N 条处理记录"`，`data_ref` 存原始事件列表。

同时补全 `from app.models import (...)` 与 `from app.db` 的新符号导入（`db` 是模块导入，无需改）。

- [ ] **Step 6: 运行测试确认通过**

Run: `cd backend && uv run pytest tests/test_plan_execution.py -k "new_tools or dependency_chain or missing_ticket or find_user_has_no_match" -v`
Expected: 4 passed。

- [ ] **Step 7: 运行后端全量测试**

Run: `cd backend && uv run pytest`
Expected: 全部通过。

---

### Task 2: 新工具结果进入最终回答

**Files:**
- Modify: `backend/app/execution.py:155-217`（`_format_answer`）
- Test: `backend/tests/test_plan_execution.py`

**Interfaces:**
- Consumes: `Observation.output` 中 `find_user` 的 `users`、`get_ticket_events` 的 `ticket_id`/`events`。
- Produces: 无新接口，仅扩展回答文本。

- [ ] **Step 1: 写失败测试**

在 `backend/tests/test_plan_execution.py` 增加：

```python
def test_format_answer_shows_find_user_and_events() -> None:
    from app.execution import _format_answer

    observations = [
        Observation(
            step_id="s0",
            tool="find_user",
            output={
                "users": [
                    {"name": "张明", "role": "developer", "department": "支付组"}
                ]
            },
        ),
        Observation(
            step_id="s1",
            tool="get_ticket_events",
            output={
                "ticket_id": "WO-1001",
                "events": [
                    {
                        "event_type": "created",
                        "created_at": "2026-11-14T09:20:00+08:00",
                    }
                ],
            },
        ),
    ]
    answer = _format_answer(observations)
    assert "张明" in answer
    assert "WO-1001" in answer
```

- [ ] **Step 2: 运行测试确认失败**

Run: `cd backend && uv run pytest tests/test_plan_execution.py::test_format_answer_shows_find_user_and_events -v`
Expected: FAIL，回答只含泛化摘要，不含“张明”。

- [ ] **Step 3: 实现展示分支**

在 `_format_answer` 的 `search_history` 分支之前加入：

```python
        elif tool == "find_user":
            users = output.get("users") or []
            if not users:
                sections.append("没有找到匹配的成员。")
            else:
                sections.append(
                    "匹配到成员：{}".format(
                        "、".join(
                            "{}（{}｜{}）".format(
                                item.get("name"),
                                item.get("department"),
                                item.get("role"),
                            )
                            for item in users[:3]
                        )
                    )
                )
        elif tool == "get_ticket_events":
            events = output.get("events") or []
            if events:
                latest = events[-1]
                sections.append(
                    "工单 {} 共有 {} 条处理记录，最近一条：{}（{}）。".format(
                        output.get("ticket_id"),
                        len(events),
                        latest.get("event_type"),
                        latest.get("created_at"),
                    )
                )
            else:
                sections.append("该工单暂时没有处理记录。")
```

- [ ] **Step 4: 运行测试确认通过**

Run: `cd backend && uv run pytest tests/test_plan_execution.py -v`
Expected: 全部通过。

---

### Task 3: 前端测试场景与文档

**Files:**
- Modify: `frontend/src/App.tsx:62-67`（在“多步引用：查询后转交”之后插入）
- Modify: `README.md:67-73`（演示指令列表）

**Interfaces:**
- Consumes: 现有 `ScenarioPrompt` 类型与 `scenarioPrompts` 数组。
- Produces: 一条仅研发可见的快捷提示词。

- [ ] **Step 1: 增加前端提示词**

在 `scenarioPrompts` 的“多步引用：查询后转交”条目之后插入：

```tsx
  {
    label: "多步依赖：详情+时间线+历史→转交",
    message:
      "查一下支付相关的工单，把第一条转给张明；转之前先看这个工单的详情、处理时间线和类似历史工单的处理方案，原因写支付组继续跟进",
    roles: ["developer"]
  },
```

- [ ] **Step 2: 更新 README 演示指令**

把 `README.md` 中的演示指令列表更新为包含新场景：

```text
规则：待处理 / 规则：指定工单 / LLM：单工具查询 / 知识检索
多步引用：查询后转交 / 多步依赖：详情+时间线+历史→转交
缺参澄清：没说原因 / 完整转交确认 / 异步复盘
新建工单（技术支持）
```

- [ ] **Step 3: 构建前端验证类型**

Run: `cd frontend && npm run build`
Expected: `tsc -b` 与 `vite build` 成功，无类型错误。

- [ ] **Step 4: 运行后端全量测试**

Run: `cd backend && uv run pytest`
Expected: 全部通过。
