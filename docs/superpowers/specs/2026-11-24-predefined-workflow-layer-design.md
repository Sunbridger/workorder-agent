# 预定义 Workflow 匹配层设计

日期：2026-11-24
状态：待确认

## 背景

当前 `build_plan` 只有两条路径：3 条正则固定计划，以及 `llm_client.plan()` 动态生成计划。项目里没有 workflow 注册表、没有意图分类层，`dynamic_workflow.py` 的预定义 workflow 也未接入后端。

## 目标

在 `router.py:111` 处，正则之后、动态规划之前，增加一层轻量 LLM 意图判断：

1. 判断用户意图是否匹配预定义 workflow
2. 命中则直接使用该 workflow 的固定步骤
3. 命中但必填参数缺失，返回澄清，不让模型编造
4. 未命中、判断失败或结果非法，降级到 `llm_client.plan()` 动态生成
5. 两种来源最终都产出 `PlannerOutput.plan`，交给同一个 `plan_executor` 执行

## 非目标

- 不改执行器、不改 `Plan` / `PlanStep` 结构
- 不迁移 `dynamic_workflow.py`
- 不新增业务工具
- 不改前端

## 核心约定

**`Plan` 就是 workflow。** 单工具计划是只有一步的 workflow，多步计划是多步 workflow。预定义 workflow 只是“预先写好的 `Plan` 构造函数 + 匹配描述”，不引入第二套执行格式。

## 决策链

```
正则规则命中            -> 固定 Plan（source=rule）
正则未命中
  -> LLM 选择器不可用   -> 动态 Plan
  -> 选择器无匹配       -> 动态 Plan
  -> 选择器结果非法     -> 动态 Plan
  -> 命中但缺必填槽位   -> clarify
  -> 命中且槽位完整     -> 注册表构造固定 Plan
动态 Plan 返回 None     -> unsupported
```

优先级说明：命中预定义 workflow 但缺参数时**不回退**动态规划，避免模型绕过预定义步骤编造计划；只返回澄清。

## 新增模块 `app/workflows.py`

```python
@dataclass(frozen=True)
class WorkflowSlot:
    name: str                 # 槽位名，尽量对齐工具参数或 CLARIFICATION_FIELDS
    description: str          # 给选择器看的说明
    required: bool = True
    question: str = ""        # 缺参时展示的问题
    clarification_key: str = ""  # 对应 CLARIFICATION_FIELDS 的 key，可为空

@dataclass(frozen=True)
class WorkflowSpec:
    id: str
    name: str
    description: str          # 什么时候该用这条 workflow
    roles: tuple[str, ...]
    slots: tuple[WorkflowSlot, ...]
    build: Callable[[dict, User], Plan]   # 槽位 -> 固定步骤
```

提供：

- `PREDEFINED_WORKFLOWS: list[WorkflowSpec]`
- `workflows_for(user) -> list[WorkflowSpec]`：按角色过滤
- `get_workflow(workflow_id) -> WorkflowSpec | None`
- `validate_slots(spec, slots) -> tuple[dict, list[str]]`：归一化并找出缺失必填项

约定：

- `build` 只使用 `TOOL_SPECS` 中存在的工具
- 遵守执行器约束：总步数不超过 `max_tool_calls`、写操作最多一步且必须是最后一步、参数引用使用 `ArgRef`
- 槽位归一化（如用户名转 user_id、相对时间转 ISO）放在 `build` 或 `validate_slots`，不交给模型

## 选择器 `llm_client.select_workflow()`

新增结构化输出模型：

```python
class WorkflowSelection(BaseModel):
    workflow_id: Optional[str] = None
    slots: Dict[str, str] = Field(default_factory=dict)
    missing_slots: List[str] = Field(default_factory=list)
    confidence: float = 0.0
    reason: str = ""
```

输入：

- 用户消息
- 当前用户
- 可用 workflow 目录（id、name、description、slots 说明）
- `user_directory`（用于把“张明”解析成 id）
- `session_context` 中只取 `summary` 和最近 4 条消息，控制体积
- 当前时间

提示词要求：

- 只能从给定 workflow_id 中选；没有明确匹配返回 `workflow_id=null`
- 不编造参数；缺的必填项写进 `missing_slots`
- 输出置信度
- 只做选择，不生成计划步骤

调用参数：`max_tokens=300`、`timeout=15s`、`temperature=0`，模型取 `workflow_intent_model`，未配置回退 `summary_model`。

## `build_plan` 改动

正则之后：

1. `catalog = workflows_for(user)`，为空则直接动态规划
2. `selection = llm_client.select_workflow(...)`
3. `selection is None`、`workflow_id` 为空、低于置信度阈值（默认 0.6）、workflow 不存在或角色无权 → 动态规划
4. `validate_slots` 找出缺失必填项 → `PlannerOutput(kind="clarify", question=..., missing_slots=...)`
5. 槽位完整 → `spec.build(slots, user)` → `PlannerOutput(kind="plan", plan=plan, reason="命中预定义 workflow：<name>")`
6. `build` 抛异常 → 记录日志，降级动态规划

`plan_executor`、`agent.py`、前端均无需改动。

## 澄清展示

- 缺失槽位名尽量复用 `CLARIFICATION_FIELDS`（`ticket_id`、`target_user_id`、`reason`、`resolution` 等），前端自动出表单
- workflow 自定义槽位（如 `keyword`）没有表单字段时，用 `WorkflowSlot.question` 拼问题文字，`missing_slots` 仍保留原名

## 配置

在 `config.py` 增加：

- `workflow_intent_model: str = ""`（回退 `summary_model`）
- `workflow_intent_confidence: float = 0.6`

其余参数先用常量，避免配置膨胀。

## 可观测

- `PlannerOutput.reason` 写明命中来源，现有 trace 的 route 步骤会展示
- 选择器结果、降级原因写 `logger.info/warning`
- 不新增 `workflow_id` 字段，避免影响现有 PlannerOutput 的模型输出协议

## 测试

新增 `tests/test_workflow_routing.py`，mock `llm_client`：

1. 命中且槽位完整 → 返回固定 Plan，动态规划未被调用
2. 命中但缺必填槽位 → clarify，动态规划未被调用
3. 选择器无匹配 → 动态规划
4. 选择器返回未知 workflow_id / 角色无权 / 低置信度 → 动态规划
5. 选择器抛异常或返回 None → 动态规划
6. 动态规划也返回 None → unsupported
7. 注册表中每条 workflow 的工具都存在、写操作在最后一步
8. 用户名转 id、相对时间转 ISO 的归一化

## 待确认：首批预定义 workflow

建议先落两条后端原生、且与现有正则不重叠的：

1. **查询后转交**：`query_tickets` → `transfer_ticket`；槽位 `keyword`、`target_user_id`、`reason`
2. **复盘汇总**：`summarize_tickets` 单步；覆盖正则没覆盖的自然语言说法；槽位 `days`

也可只接一条示例，先把框架跑通。

## 风险

- 非正则请求多一次 LLM 调用：用小模型、300 tokens、15s 超时控制
- 选择器误判：置信度阈值 + 槽位完整性 + `build` 校验三层兜底，失败即降级
- 目录漂移：用测试保证 workflow 引用的工具与执行器约束始终有效
- 自定义槽位没有前端表单：先以纯文本澄清兜底，后续再补字段
