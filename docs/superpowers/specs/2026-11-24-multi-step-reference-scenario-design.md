# 多工具依赖顺序调用场景设计

日期：2026-11-24
状态：已确认

## 目标

1. 在 `TOOL_SPECS` 新增两个只读工具，让多步计划能形成真实的运行时参数依赖。
2. 在前端“测试场景”新增一条由大模型动态生成、多工具按依赖顺序执行的演示指令。
3. 增加确定性后端测试，覆盖多步 `ArgRef` 依赖的参数解析与执行顺序。

## 非目标

- 不新增写工具，不修改“写操作最多一个且必须是最后一步”的校验规则。
- 不修改执行器、校验器、Planner 协议。
- 不实现预定义 workflow 层。

## 新增工具

### `find_user`

- 作用：按姓名、部门或用户 id 查找成员。
- 参数：`keyword: str`、`role: Optional[Literal["developer","support"]]`、`limit: int = 3`。
- 输出：`users: List[UserBrief]`，`UserBrief` 含 `id/name/role/department`。
- 角色：`developer`、`support`。
- 下游可引用：`users[0].id`、`users[0].role`、`users[0].department`。

### `get_ticket_events`

- 作用：查询指定工单的处理事件与流转时间线。
- 参数：`ticket_id: str`。
- 输出：`events: List[TicketEventBrief]`，含 `event_type/operator_id/created_at/payload`。
- 角色：`developer`、`support`。
- 下游可引用：`events[0].operator_id`、`events[0].event_type` 等。

两个工具均为 `read_only=True`、`idempotent=True`、`error_policy=READ_RETRY`。

## 演示场景

前端提示词：

```text
查一下支付相关的工单，把第一条转给张明；转之前先看这个工单的详情、处理时间线和类似历史工单的处理方案，原因写支付组继续跟进
```

预期动态计划：

```text
s0 find_user(keyword=张明)
s1 query_tickets(keyword=支付)
s2 get_ticket(ticket_id <- s1.records[0].id)
s3 get_ticket_events(ticket_id <- s2.ticket.id)
s4 search_history(query <- s1.records[0].title, category <- s1.records[0].category)
s5 transfer_ticket(
     ticket_id <- s1.records[0].id,
     target_user_id <- s0.users[0].id,
     reason = 支付组继续跟进)
```

## 测试

在 `backend/tests/test_plan_execution.py` 增加一个测试：

- 用假 `tool_service.execute` 返回可预测输出。
- 构造上述 6 步计划。
- 断言执行顺序正确，且 `s5` 收到的 `ticket_id`、`target_user_id` 分别是 `s1`、`s0` 的输出值。
- 断言 `s4` 的 `query`、`category` 来自 `s1`。

## 影响文件

- `backend/app/models.py`
- `backend/app/db.py`
- `backend/app/tools.py`
- `backend/app/execution.py`（结果展示分支）
- `backend/tests/test_plan_execution.py`
- `frontend/src/App.tsx`
- `README.md`
