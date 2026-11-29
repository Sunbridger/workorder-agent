import pytest

from app.execution import (
    PlanExecutor,
    RefResolutionError,
    resolve_step_args,
)
from app.models import (
    ArgLiteral,
    ArgRef,
    ErrorPolicy,
    Observation,
    Plan,
    PlanStep,
    ResumeInfo,
    RunState,
    ToolResult,
    User,
)
from app.tools import TOOL_SPECS, tool_service
from app.validation import PlanValidationError, validate_plan


@pytest.fixture
def user() -> User:
    return User(
        id="u-dev-1",
        name="周航",
        role="developer",
        department="研发",
    )


@pytest.fixture
def no_store(monkeypatch):
    from app.execution import run_store

    monkeypatch.setattr(run_store, "create", lambda *args, **kwargs: None)
    monkeypatch.setattr(run_store, "update", lambda *args, **kwargs: True)


@pytest.fixture
def no_explainer(monkeypatch):
    from app.execution import llm_client

    monkeypatch.setattr(
        llm_client,
        "explain_error",
        lambda request: type(
            "Explanation", (), {"message": "错误说明", "expects_user_input": True}
        )(),
    )


def test_resolve_ref_unique_and_missing() -> None:
    step = PlanStep(
        id="s1",
        tool="transfer_ticket",
        args={
            "ticket_id": ArgRef(
                kind="ref", step="s0", path="records[0].id"
            ),
            "target_user_id": ArgLiteral(kind="literal", value="u-dev-2"),
            "reason": ArgLiteral(kind="literal", value="跟进"),
        },
    )
    observations = [
        Observation(
            step_id="s0",
            tool="query_tickets",
            output={"records": [{"id": "WO-1001"}]},
        )
    ]
    assert resolve_step_args(step, observations)["ticket_id"] == "WO-1001"

    with pytest.raises(RefResolutionError) as exc:
        resolve_step_args(step, [])
    assert exc.value.code == "REF_MISSING"


def test_resolve_ref_ambiguous() -> None:
    step = PlanStep(
        id="s1",
        tool="transfer_ticket",
        args={
            "ticket_id": ArgRef(
                kind="ref", step="s0", path="records.id", select="unique"
            ),
            "target_user_id": ArgLiteral(kind="literal", value="u-dev-2"),
            "reason": ArgLiteral(kind="literal", value="跟进"),
        },
    )
    observations = [
        Observation(
            step_id="s0",
            tool="query_tickets",
            output={"records": [{"id": "WO-1001"}, {"id": "WO-1002"}]},
        )
    ]
    with pytest.raises(RefResolutionError) as exc:
        resolve_step_args(step, observations)
    assert exc.value.code == "REF_AMBIGUOUS"


def test_validate_plan_accepts_dataflow_reference(user: User) -> None:
    plan = Plan(
        goal="转交第一条支付工单",
        steps=[
            PlanStep(
                id="s0",
                tool="query_tickets",
                args={"keyword": ArgLiteral(kind="literal", value="支付")},
            ),
            PlanStep(
                id="s1",
                tool="transfer_ticket",
                args={
                    "ticket_id": ArgRef(
                        kind="ref", step="s0", path="records[0].id"
                    ),
                    "target_user_id": ArgLiteral(
                        kind="literal", value="u-dev-2"
                    ),
                    "reason": ArgLiteral(kind="literal", value="跟进"),
                },
            ),
        ],
    )
    validate_plan(plan, user)


def test_validate_plan_accepts_optional_nested_reference(user: User) -> None:
    plan = Plan(
        goal="查询后转交",
        steps=[
            PlanStep(
                id="s0",
                tool="get_ticket",
                args={"ticket_id": ArgLiteral(kind="literal", value="WO-1001")},
            ),
            PlanStep(
                id="s1",
                tool="transfer_ticket",
                args={
                    "ticket_id": ArgRef(
                        kind="ref", step="s0", path="ticket.id"
                    ),
                    "target_user_id": ArgLiteral(
                        kind="literal", value="u-dev-2"
                    ),
                    "reason": ArgLiteral(kind="literal", value="跟进"),
                },
            ),
        ],
    )
    validate_plan(plan, user)


def test_validate_plan_rejects_bad_path(user: User) -> None:
    plan = Plan(
        goal="bad",
        steps=[
            PlanStep(id="s0", tool="query_tickets", args={}),
            PlanStep(
                id="s1",
                tool="transfer_ticket",
                args={
                    "ticket_id": ArgRef(
                        kind="ref", step="s0", path="records[0].missing"
                    ),
                    "target_user_id": ArgLiteral(
                        kind="literal", value="u-dev-2"
                    ),
                    "reason": ArgLiteral(kind="literal", value="跟进"),
                },
            ),
        ],
    )
    with pytest.raises(PlanValidationError):
        validate_plan(plan, user)


def test_validate_plan_rejects_skip_with_downstream_reference(
    user: User,
) -> None:
    plan = Plan(
        goal="skip referenced",
        steps=[
            PlanStep(
                id="s0",
                tool="query_tickets",
                args={"keyword": ArgLiteral(kind="literal", value="支付")},
                error_policy=ErrorPolicy(action="skip"),
            ),
            PlanStep(
                id="s1",
                tool="get_ticket",
                args={
                    "ticket_id": ArgRef(
                        kind="ref", step="s0", path="records[0].id"
                    )
                },
            ),
        ],
    )
    with pytest.raises(PlanValidationError):
        validate_plan(plan, user)


def test_executor_retries_then_completes(
    monkeypatch, no_store, user: User
) -> None:
    calls = {"count": 0}
    original = tool_service.execute

    def flaky(**kwargs):
        calls["count"] += 1
        if calls["count"] == 1:
            return ToolResult(
                ok=False,
                summary="timeout",
                error="timeout",
                retryable=True,
            )
        return original(**kwargs)

    monkeypatch.setattr(tool_service, "execute", flaky)
    plan = Plan(
        goal="query",
        steps=[
            PlanStep(
                id="s0",
                tool="query_tickets",
                args={"keyword": ArgLiteral(kind="literal", value="支付")},
                error_policy=ErrorPolicy(action="retry", retry_count=1),
            )
        ],
    )
    result = PlanExecutor().run(plan, user, "s", "r", "查支付工单")
    assert result.status == "completed"
    assert calls["count"] == 2


def test_executor_skips_read_step(
    monkeypatch, no_store, user: User
) -> None:
    original = tool_service.execute

    def failing_search(**kwargs):
        if kwargs["tool_name"] == "search_history":
            return ToolResult(
                ok=False,
                summary="history timeout",
                error="timeout",
                retryable=True,
            )
        return original(**kwargs)

    monkeypatch.setattr(tool_service, "execute", failing_search)
    plan = Plan(
        goal="skip",
        steps=[
            PlanStep(
                id="s0",
                tool="search_history",
                args={"query": ArgLiteral(kind="literal", value="支付")},
                error_policy=ErrorPolicy(action="skip"),
            ),
            PlanStep(
                id="s1",
                tool="query_tickets",
                args={"keyword": ArgLiteral(kind="literal", value="支付")},
            ),
        ],
    )
    result = PlanExecutor().run(plan, user, "s", "r", "查历史再查工单")
    assert result.status == "completed"
    assert result.observations[0].skipped is True
    assert result.observations[1].ok is True


def test_executor_pauses_after_exhausted_retry(
    monkeypatch, no_store, no_explainer, user: User
) -> None:
    monkeypatch.setattr(
        tool_service,
        "execute",
        lambda **kwargs: ToolResult(
            ok=False, summary="upstream unavailable", error="timeout"
        ),
    )
    plan = Plan(
        goal="pause",
        steps=[
            PlanStep(
                id="s0",
                tool="query_tickets",
                args={"keyword": ArgLiteral(kind="literal", value="支付")},
                error_policy=ErrorPolicy(
                    action="retry", retry_count=0, on_exhausted="explain"
                ),
            )
        ],
    )
    result = PlanExecutor().run(plan, user, "s", "r", "查支付工单")
    assert result.status == "paused"
    assert result.resume_from_step == "s0"


def test_resume_from_failed_step(
    monkeypatch, no_store, user: User
) -> None:
    monkeypatch.setattr(
        tool_service,
        "execute",
        lambda **kwargs: ToolResult(
            ok=True,
            summary="ok",
            output={"records": [], "total": 0},
        ),
    )
    plan = Plan(
        goal="resume",
        steps=[
            PlanStep(
                id="s0",
                tool="query_tickets",
                args={"keyword": ArgLiteral(kind="literal", value="支付")},
            )
        ],
    )
    state = RunState(
        run_id="r",
        session_id="s",
        user_id=user.id,
        status="paused",
        plan=plan,
        resume=ResumeInfo(
            from_step="s0",
            cursor=0,
            resolved_args={"keyword": "支付"},
            created_at="2026-11-23T00:00:00+00:00",
        ),
    )
    result = PlanExecutor().resume(state, user, "接着重试")
    assert result.status == "completed"
    assert result.attempt == 2


def test_new_tools_registered_as_read_only() -> None:
    for name in ("find_user", "get_ticket_events"):
        spec = TOOL_SPECS[name]
        assert spec["read_only"] is True
        assert spec["idempotent"] is True
        assert spec["roles"] == ["developer", "support"]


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
    assert result.output["found"] is False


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


def test_format_answer_reports_missing_ticket_events() -> None:
    from app.execution import _format_answer

    observations = [
        Observation(
            step_id="s0",
            tool="get_ticket_events",
            summary="未找到工单 WO-404",
            output={"ticket_id": "WO-404", "events": [], "found": False},
        )
    ]
    answer = _format_answer(observations)
    assert "未找到工单 WO-404" in answer


def test_real_new_tool_outputs_feed_downstream_refs(
    monkeypatch, user: User
) -> None:
    from app.execution import _extract_values

    monkeypatch.setattr(
        "app.tools.db.search_users",
        lambda keyword, role, limit: [
            {
                "id": "u-dev-2",
                "name": "张明",
                "role": "developer",
                "department": "支付组",
                "active": True,
            }
        ],
    )
    monkeypatch.setattr(
        "app.tools.db.get_ticket", lambda ticket_id: {"id": ticket_id}
    )
    monkeypatch.setattr(
        "app.tools.db.list_ticket_events",
        lambda ticket_id: [
            {
                "event_type": "created",
                "operator_id": "u-support-1",
                "created_at": "2026-11-14T09:20:00+08:00",
                "payload": {},
            }
        ],
    )

    find_result = tool_service.execute(
        tool_name="find_user",
        arguments={"keyword": "张明"},
        user=user,
        run_id="r",
        step=1,
    )
    events_result = tool_service.execute(
        tool_name="get_ticket_events",
        arguments={"ticket_id": "WO-1001"},
        user=user,
        run_id="r",
        step=2,
    )

    assert find_result.output is not None
    assert find_result.output["users"][0]["id"] == "u-dev-2"
    assert events_result.output is not None
    assert (
        _extract_values(events_result.output, "events[0].operator_id")
        == ["u-support-1"]
    )

    transfer_step = PlanStep(
        id="s1",
        tool="transfer_ticket",
        args={
            "ticket_id": ArgLiteral(kind="literal", value="WO-1001"),
            "target_user_id": ArgRef(
                kind="ref", step="s0", path="users[0].id"
            ),
            "reason": ArgLiteral(kind="literal", value="跟进"),
        },
    )
    resolved = resolve_step_args(
        transfer_step,
        [
            Observation(
                step_id="s0",
                tool="find_user",
                output=find_result.output,
            )
        ],
    )
    assert resolved["target_user_id"] == "u-dev-2"
