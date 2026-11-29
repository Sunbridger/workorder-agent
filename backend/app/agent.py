import logging
import time
import uuid
from typing import Any, Dict, List, Optional

from app import db
from app.config import settings
from app.execution import ExecutionResult, args_hash, plan_executor
from app.llm import llm_client
from app.models import (
    ArgLiteral,
    AsyncTaskView,
    ChatRequest,
    ChatResponse,
    Clarification,
    ClarificationField,
    ErrorExplanationRequest,
    Intent,
    PendingActionView,
    Plan,
    PlannerOutput,
    PlannedToolCall,
    PlanStep,
    ResumeInfo,
    RouteDecision,
    RunState,
    TraceStep,
    User,
)
from app.router import build_plan
from app.run_store import run_store
from app.tools import TOOL_SPECS, validate_tool_args, tool_service


logger = logging.getLogger(__name__)


CLARIFICATION_FIELDS: Dict[str, ClarificationField] = {
    "ticket_id": ClarificationField(
        key="ticket_id", label="工单号", placeholder="例如 WO-1001"
    ),
    "target_user_id": ClarificationField(
        key="target_user_id", label="转交对象", placeholder="例如 张明"
    ),
    "reason": ClarificationField(
        key="reason", label="转交原因", placeholder="说明为什么需要转交"
    ),
    "resolution": ClarificationField(
        key="resolution", label="解决方案", placeholder="记录问题原因和处理方式"
    ),
    "title": ClarificationField(
        key="title", label="工单标题", placeholder="一句话概括问题"
    ),
    "description": ClarificationField(
        key="description", label="问题描述", placeholder="补充影响范围、复现现象"
    ),
}


def build_model_context(session_id: str, current_message: str) -> Dict[str, Any]:
    session = db.get_session(session_id)
    context = session["context"] if session else {}
    running_summary = str(context.get("running_summary") or "")
    summary_until_id = int(context.get("summary_until_message_id") or 0)
    active_task = context.get("active_task") or {}
    messages = db.list_conversation_messages(session_id, summary_until_id)

    budget = max(1000, settings.model_context_max_chars)
    used_chars = len(running_summary) + len(current_message)
    recent_messages: List[Dict[str, Any]] = []
    for message in reversed(messages):
        content = str(message.get("content") or "")
        cost = len(content) + 32
        if recent_messages and used_chars + cost > budget:
            break
        recent_messages.insert(
            0,
            {
                "id": message["id"],
                "role": message["role"],
                "content": content,
            },
        )
        used_chars += cost

    return {
        "summary": running_summary,
        "active_task": active_task,
        "recent_messages": recent_messages,
        "current_message": current_message,
        "context_meta": {
            "stored_messages": len(messages),
            "included_messages": len(recent_messages),
            "omitted_messages": max(0, len(messages) - len(recent_messages)),
            "context_chars": used_chars,
            "context_budget": budget,
            "summary_chars": len(running_summary),
        },
    }


def _fallback_summary(
    existing_summary: str,
    messages: List[Dict[str, Any]],
    active_task: Dict[str, Any],
) -> str:
    parts = [existing_summary] if existing_summary else []
    for message in messages[-8:]:
        content = str(message.get("content") or "").replace("\n", " ")
        parts.append("{}: {}".format(message.get("role"), content[:240]))
    if active_task:
        parts.append("active_task: {}".format(active_task))
    return "；".join(part for part in parts if part)[
        : settings.summary_target_chars
    ]


def _active_task(route: RouteDecision, message: str) -> Dict[str, Any]:
    arguments = route.tool_arguments or {}
    first_step = route.steps[0] if route.steps else None
    if first_step and not arguments:
        arguments = first_step.arguments
    return {
        "intent": route.intent,
        "tool": route.tool or (first_step.tool if first_step else None),
        "query": arguments.get("query") or message,
        "category": arguments.get("category"),
        "ticket_id": arguments.get("ticket_id"),
        "steps": [
            {"tool": step.tool, "arguments": step.arguments}
            for step in route.steps
        ],
    }


def persist_and_compact(
    session_id: str,
    run_id: str,
    user_id: str,
    user_message: str,
    assistant_message: str,
    route: RouteDecision,
    status: str,
) -> Dict[str, Any]:
    """保存本轮问答，并在未摘要内容超过阈值时滚动压缩会话历史。

    调用时机：一次 /api/chat 请求已经生成最终回答之后。
    主要职责：
    1. 把本轮 user / assistant 两条消息写入 conversation_messages；
    2. 更新 agent_sessions.context_json 中的 active_task、last_run_id、status；
    3. 未摘要消息超过阈值时，把旧消息压缩成 running_summary，
       并用 summary_until_message_id 标记已经摘要到哪条消息。

    注意：
    - 这里只维护会话记忆，不参与计划生成；
    - 消息写入与 session 更新不在同一个事务里；
    - 摘要模型调用是同步的，调用方会等待；
    - 摘要失败时用 _fallback_summary 兜底，但仍会推进水位线。
    """
    # 1. 先把本轮问答成对写入消息表。
    # append_conversation_turn 内部在同一个事务里插入 user 和 assistant 两条，
    # 避免出现“只有用户问题、没有回答”的半轮记录。
    db.append_conversation_turn(
        session_id=session_id,
        run_id=run_id,
        user_id=user_id,
        user_message=user_message,
        assistant_message=assistant_message,
    )

    # 2. 读取会话级记忆。
    # context 对应 agent_sessions.context_json，包含 running_summary、
    # summary_until_message_id、active_task 等字段；会话不存在时用空字典，
    # 后续统一通过 upsert_session 创建或更新。
    session = db.get_session(session_id)
    context = dict(session["context"]) if session else {}

    # 3. 更新最近一次任务的“结构化事实”。
    # active_task 独立于 running_summary，保存的是意图、工具、工单号、步骤参数等；
    # 即使对应的原始对话之后被摘要掉，这些字段仍会单独传给 Planner。
    # unsupported 表示本轮没有识别出工单任务，此时保留上一轮的 active_task，
    # 不清空，避免上下文突然丢失任务信息。
    if route.intent != "unsupported":
        context["active_task"] = _active_task(route, user_message)

    # 4. 水位线：小于等于该 id 的消息已经进入历史摘要，
    # 大于该 id 的消息仍然保留原文，等待下一轮判断。
    summary_until_id = int(context.get("summary_until_message_id") or 0)
    # 只取水位线之后的未摘要消息（包含刚写入的本轮问答）。
    unsummarized = db.list_conversation_messages(session_id, summary_until_id)
    # 用字符数粗略估算上下文压力；实际 token 数会因中英文和工具输出而不同。
    unsummarized_chars = sum(
        len(str(item.get("content") or "")) for item in unsummarized
    )
    # 最近 N 条消息始终保留原文，不参与摘要，保证模型还能看到最近的对话细节。
    keep_raw = max(0, settings.summary_recent_raw_messages)
    # 诊断字段：本轮是否触发了压缩、压缩后的摘要长度。
    compressed = False
    summary_chars = len(str(context.get("running_summary") or ""))

    # 5. 触发条件：
    # - 未摘要内容超过字符阈值，避免上下文无限增长；
    # - 未摘要消息数大于要保留的原文条数，否则没有可摘要的内容。
    if (
        unsummarized_chars > settings.summary_trigger_chars
        and len(unsummarized) > keep_raw
    ):
        # 保留最后 keep_raw 条原文，前面的全部交给摘要模型。
        # 注意：这里按“消息条数”保留，不是按“问答轮次”保留；
        # 正常成功路径下最后两条通常刚好是一轮 user + assistant。
        to_summarize = unsummarized[:-keep_raw] if keep_raw else unsummarized
        if to_summarize:
            # 把已有摘要作为起点，生成新的滚动摘要，避免每次从零开始。
            existing_summary = str(context.get("running_summary") or "")
            # 同步调用摘要模型；模型不可用或失败时返回 None。
            summary = llm_client.summarize_context(
                existing_summary,
                to_summarize,
                context.get("active_task") or {},
            )
            # 模型摘要失败时退化为本地拼接摘要，保证上下文不为空。
            # 注意：兜底摘要质量较低，但下面仍会推进水位线。
            context["running_summary"] = summary or _fallback_summary(
                existing_summary,
                to_summarize,
                context.get("active_task") or {},
            )
            # 水位线推进到最后一条被摘要消息的 id。
            # 下一轮查询未摘要消息时，会从这条消息之后开始，避免重复摘要。
            context["summary_until_message_id"] = to_summarize[-1]["id"]
            summary_chars = len(context["running_summary"])
            compressed = True

    # 6. 无论本轮是否触发压缩，都要更新会话的最近运行状态。
    # 它表达的是：这个会话最近一次落库的响应，属于哪个 run。
    # 注意是“最近一次持久化”，不是“最近一次成功”或“最近一次用户请求”。
    context["last_run_id"] = run_id
    context["status"] = status
    db.upsert_session(session_id, user_id, run_id, context)

    # 7. 返回诊断信息，便于日志和指标使用。
    # 目前调用方 _persist_response 没有使用返回值。
    return {
        "conversation_messages": len(unsummarized),
        "unsummarized_chars": unsummarized_chars,
        "compressed": compressed,
        "summary_chars": summary_chars,
        "summary_until_message_id": int(
            context.get("summary_until_message_id") or 0
        ),
    }


def _route_from_plan(
    plan: Plan, source: str = "llm", reason: str = ""
) -> RouteDecision:
    steps = [
        PlannedToolCall(
            tool=step.tool,
            arguments={
                name: (
                    getattr(arg, "value", None)
                    if getattr(arg, "kind", None) == "literal"
                    else {
                        "$ref": "{}.{}".format(
                            getattr(arg, "step", ""), getattr(arg, "path", "")
                        )
                    }
                )
                for name, arg in step.args.items()
            },
        )
        for step in plan.steps
    ]
    intent: Intent = "multi_step" if len(steps) > 1 else "single_tool"
    first = steps[0] if steps else None
    return RouteDecision(
        intent=intent,
        confidence=1.0,
        tool=first.tool if first else None,
        tool_arguments=first.arguments if first else {},
        steps=steps,
        source=source,
        reason=reason,
    )


def _clarification_for(
    planned: PlannerOutput, source_message: str = ""
) -> Clarification:
    fields = [
        CLARIFICATION_FIELDS[key]
        for key in planned.missing_slots
        if key in CLARIFICATION_FIELDS
    ]
    if planned.question:
        question = planned.question
    elif fields:
        question = "还需要补充：{}。".format(
            "、".join(field.label for field in fields)
        )
    else:
        question = "请补充具体工单号、问题现象和期望执行的工单操作。"
    return Clarification(
        question=question,
        fields=fields,
        missing_slots=planned.missing_slots,
        source_message=source_message or None,
    )


def _resume_intent_matches(message: str, context: Dict[str, Any]) -> Optional[RunState]:
    paused = run_store.find_latest_paused(
        context["session_id"], context["user_id"]
    )
    if paused is None:
        return None
    intent = llm_client.detect_resume_intent(
        message,
        context["recent_messages"],
        {
            "run_id": paused.run_id,
            "goal": paused.plan.goal,
            "from_step": paused.resume.from_step if paused.resume else None,
            "error": paused.last_error,
        },
    )
    if not intent or not intent.is_resume or intent.confidence < 0.7:
        return None
    return paused


def _explain_tool_error(
    stage: str,
    tool_name: str,
    arguments: Dict[str, Any],
    raw_error: str,
    error_code: Optional[str] = None,
    policy_action: Optional[str] = None,
) -> str:
    if not llm_client.enabled:
        return "操作执行失败，请检查参数后重试。"
    request = ErrorExplanationRequest(
        user_message="确认执行工单操作",
        stage=stage,  # type: ignore[arg-type]
        tool=tool_name,
        arguments=arguments,
        resolved_arguments=arguments,
        raw_error=raw_error,
        error_code=error_code,
        policy_action=policy_action,
    )
    explanation = llm_client.explain_error(request)
    if explanation and explanation.message:
        return explanation.message
    return "操作执行失败，请检查参数后重试。"


def _handle_action_control(
    action_id: str,
    decision: str,
    request: ChatRequest,
    user: User,
) -> ChatResponse:
    run_id = "run-{}".format(uuid.uuid4().hex[:12])
    trace: List[TraceStep] = []
    route = RouteDecision(
        intent="single_tool",
        confidence=1.0,
        source="ui",
        reason="结构化确认指令",
        pending_decision=decision,  # type: ignore[arg-type]
        pending_action_id=action_id,
    )
    stored = db.get_pending_action(action_id)
    error = None
    if not stored:
        error = "没有找到对应的待确认动作。"
    elif stored["user_id"] != user.id:
        error = "不能确认其他用户的待确认动作。"
    elif stored["session_id"] != request.session_id:
        error = "确认指令必须与生成动作时使用同一个会话。"
    elif stored["status"] != "pending":
        error = "该动作已经处理，不能重复执行。"
    elif stored["expired"]:
        db.finish_pending_action(action_id, "expired")
        error = "该待确认动作已过期。"
    elif stored.get("args_hash") and stored["args_hash"] != args_hash(
        stored["arguments"]
    ):
        error = "待确认动作的参数已变化，已拒绝执行。"

    if decision == "cancel":
        if not error:
            db.finish_pending_action(action_id, "cancelled")
            original = run_store.get(stored["run_id"])
            if original:
                original.status = "cancelled"
                original.pending_action_id = None
                run_store.update(
                    original, original.version, checkpoint=True
                )
        answer = error or "已取消待确认动作 {}，未修改工单数据。".format(action_id)
        status = "failed" if error else "completed"
        trace.append(
            TraceStep(
                id="step-1",
                node="cancel",
                title="取消待确认动作",
                status="error" if error else "done",
                detail=answer,
                meta={"action_id": action_id},
            )
        )
        response = ChatResponse(
            run_id=run_id,
            status=status,
            answer=answer,
            intent="single_tool",
            user=user,
            route=route,
            actions=trace,
        )
        _persist_response(request, user, response, route)
        return response

    if error:
        trace.append(
            TraceStep(
                id="step-1",
                node="validate",
                title="校验确认指令",
                status="error",
                detail=error,
                meta={"action_id": action_id},
            )
        )
        response = ChatResponse(
            run_id=run_id,
            status="failed",
            answer=error,
            intent="single_tool",
            user=user,
            route=route,
            actions=trace,
        )
        _persist_response(request, user, response, route)
        return response

    try:
        validate_tool_args(stored["tool_name"], stored["arguments"])
    except Exception as exc:  # noqa: BLE001
        answer = _explain_tool_error(
            stage="preflight",
            tool_name=stored["tool_name"],
            arguments=stored["arguments"],
            raw_error=str(exc),
            error_code="PREFLIGHT_INVALID",
        )
        response = ChatResponse(
            run_id=run_id,
            status="failed",
            answer=answer,
            intent="single_tool",
            user=user,
            route=route,
            actions=[
                TraceStep(
                    id="step-1",
                    node="validate",
                    title="校验确认指令",
                    status="error",
                    detail=answer,
                    meta={"action_id": action_id},
                )
            ],
        )
        _persist_response(request, user, response, route)
        return response

    result = tool_service.execute(
        tool_name=stored["tool_name"],
        arguments=stored["arguments"],
        user=user,
        run_id=run_id,
        step=1,
        allow_write=True,
        session_id=request.session_id,
    )
    if result.ok:
        db.finish_pending_action(action_id, "confirmed")
    original = run_store.get(stored["run_id"])
    if original:
        original.status = "completed" if result.ok else "failed"
        original.pending_action_id = None
        original.last_error = (
            None
            if result.ok
            else {"code": result.error, "raw": result.summary, "tool": stored["tool_name"]}
        )
        run_store.update(original, original.version, checkpoint=True)
    status = "completed" if result.ok else "failed"
    if result.ok:
        answer = result.summary
    else:
        answer = _explain_tool_error(
            stage="tool_execution",
            tool_name=stored["tool_name"],
            arguments=stored["arguments"],
            raw_error=result.summary or result.error or "工具执行失败",
            error_code=result.error,
            policy_action="confirm",
        )
    trace.append(
        TraceStep(
            id="step-1",
            node="execute",
            title="调用工具 {}".format(stored["tool_name"]),
            status="done" if result.ok else "error",
            detail=answer,
            tool=stored["tool_name"],
            arguments=stored["arguments"],
        )
    )
    route.tool = stored["tool_name"]
    route.tool_arguments = stored["arguments"]
    route.steps = [
        PlannedToolCall(
            tool=stored["tool_name"], arguments=stored["arguments"]
        )
    ]
    response = ChatResponse(
        run_id=run_id,
        status=status,
        answer=answer,
        intent="single_tool",
        user=user,
        route=route,
        actions=trace,
    )
    _persist_response(request, user, response, route)
    return response


def _persist_response(
    request: ChatRequest,
    user: User,
    response: ChatResponse,
    route: RouteDecision,
) -> None:
    persist_and_compact(
        session_id=request.session_id,
        run_id=response.run_id,
        user_id=user.id,
        user_message=request.message,
        assistant_message=response.answer,
        route=route,
        status=response.status,
    )
    db.save_run(
        response.run_id,
        request.session_id,
        user.id,
        request.message,
        response.model_dump(mode="json"),
    )


def _response_from_execution(
    run_id: str,
    user: User,
    plan: Plan,
    result: ExecutionResult,
    source: str,
    reason: str,
) -> ChatResponse:
    route = _route_from_plan(plan, source=source, reason=reason)
    return ChatResponse(
        run_id=run_id,
        status=result.status,  # type: ignore[arg-type]
        answer=result.answer,
        intent=route.intent,
        user=user,
        route=route,
        actions=result.trace,
        citations=result.citations,
        clarification=result.clarification,
        pending_action=result.pending_action,
        async_task=result.async_task,
        plan=plan,
        resume_from_step=result.resume_from_step,
        attempt=result.attempt,
    )


def run_agent(request: ChatRequest) -> ChatResponse:
    user_data = db.get_user(request.user_id)
    if not user_data:
        raise ValueError("用户不存在")
    user = User(**user_data)

    """
    如果用户提供了结构化确认指令，则直接处理该指令，而不进行意图识别和计划构建。
    读 pending_actions → 校验归属 / 会话 / 状态 / 过期 / 哈希
    执行写工具 → 更新 pending_actions / RunState
    _persist_response → return ChatResponse
    这条路径不会进入 Planner
    """
    if request.action_id and request.action_decision:
        logger.info(
            "structured action decision action_id=%s decision=%s",
            request.action_id,
            request.action_decision,
        )
        return _handle_action_control(
            request.action_id,
            request.action_decision,
            request,
            user,
        )


    """
    如果用户提供了部分结构化参数（action_id 或 action_decision），
    但没有同时提供两者，则认为参数不完整，直接返回失败响应。
    这条路径不会进入 Planner
    """
    if request.action_id or request.action_decision:
        logger.warning(
            "incomplete structured action request action_id=%s decision=%s",
            request.action_id,
            request.action_decision,
        )
        route = RouteDecision(
            intent="unsupported",
            confidence=0.0,
            source="ui",
            reason="确认参数不完整",
        )
        response = ChatResponse(
            run_id="run-{}".format(uuid.uuid4().hex[:12]),
            status="failed",
            answer="确认参数不完整，请使用确认卡片重新操作。",
            intent="unsupported",
            user=user,
            route=route,
        )
        _persist_response(request, user, response, route)
        return response

    context = build_model_context(request.session_id, request.message)



    """
    如果用户的消息被识别为续跑意图，则直接调用 plan_executor.resume() 继续执行暂停的任务。
    读 run_store → 校验归属 / 会话 / 状态
    执行 plan_executor.resume() → 更新 run_store
    _persist_response → return ChatResponse
    这条路径不会进入 Planner
    """
    paused = _resume_intent_matches(
        request.message,
        {
            "session_id": request.session_id,
            "user_id": request.user_id,
            "recent_messages": context["recent_messages"],
        },
    )
    if paused is not None:
        if paused.user_id != user.id or paused.session_id != request.session_id:
            response = ChatResponse(
                run_id=paused.run_id,
                status="failed",
                answer="不能继续其他用户或其他会话的任务。",
                intent="multi_step",
                user=user,
                route=_route_from_plan(paused.plan, source="resume"),
                plan=paused.plan,
            )
            _persist_response(request, user, response, response.route)
            return response
        result = plan_executor.resume(paused, user, request.message)
        response = _response_from_execution(
            paused.run_id,
            user,
            paused.plan,
            result,
            source="resume",
            reason="从失败步骤继续执行",
        )
        _persist_response(request, user, response, response.route)
        return response



    """
    如果用户的消息没有被识别为续跑意图，则调用 Planner 进行意图识别和计划构建。
    读 db → 构建 PlannerInput → 调用 Planner → 返回 PlannerOutput
    """
    planned = build_plan(request.message, user, context)
    run_id = "run-{}".format(uuid.uuid4().hex[:12])


    """
    先构建一个初始的 RouteDecision 和 TraceStep，用于记录意图识别的结果。
    如果 Planner 输出的 kind 是 clarify，则构建一个 Clarification 对象，并返回一个 ChatResponse，状态为 need_clarification。
    如果 Planner 输出的 kind 是 plan 且 plan 不为 None，则调用 plan_executor.run() 执行计划，并返回一个 ChatResponse，状态为 completed 或
    如果 Planner 输出的 kind 不是 plan 或 plan 为 None，则返回一个 ChatResponse，状态为 failed，表示无法映射到已接入的工单能力。
    """
    route = RouteDecision(
        intent="unsupported",
        confidence=0.0,
        source="llm",
        reason=planned.reason or "",
    )

    trace = [
        TraceStep(
            id="step-1",
            node="route",
            title="识别业务意图",
            detail=planned.reason or planned.kind,
            meta={
                "kind": planned.kind,
                "source": "rule" if "规则" in (planned.reason or "") else "llm",
                **context["context_meta"],
            },
        )
    ]

    """
    如果是澄清意图，则构建一个 Clarification 对象，并返回一个 ChatResponse，
    状态为 need_clarification。
    """
    if planned.kind == "clarify":
        clarification = _clarification_for(planned, request.message)
        if planned.plan is not None:
            route = _route_from_plan(
                planned.plan,
                source="llm",
                reason=planned.reason or "需要补充信息",
            )
            route.intent = "clarify"
            route.missing_slots = planned.missing_slots
        else:
            route = RouteDecision(
                intent="clarify",
                confidence=1.0,
                missing_slots=planned.missing_slots,
                source="llm",
                reason=planned.reason or "需要补充信息",
            )
        response = ChatResponse(
            run_id=run_id,
            status="need_clarification",
            answer=clarification.question,
            intent="clarify",
            user=user,
            route=route,
            actions=trace,
            clarification=clarification,
        )
        _persist_response(request, user, response, route)
        return response

    """
    如果是计划意图，则调用 plan_executor.run() 执行计划，并返回一个 ChatResponse，
    状态为 completed 或 failed。
    """
    if planned.kind != "plan" or planned.plan is None:
        answer = "当前请求无法映射到已接入的工单能力。"
        response = ChatResponse(
            run_id=run_id,
            status="failed",
            answer=answer,
            intent="unsupported",
            user=user,
            route=route,
            actions=trace,
        )
        _persist_response(request, user, response, route)
        return response


    plan = planned.plan

    """
    确定执行来源 如果是规则触发的意图，则来源为 rule，否则为 llm
    reason 字段可能包含“规则”字样，表示是规则触发的意图，否则为 llm 触发的意图
    """
    source = "rule" if "规则" in (planned.reason or "") else "llm"

    """
    如果当前会话中存在之前的暂停任务，则将其状态更新为 cancelled，表示不再继续执行。
    这样可以避免多个暂停任务同时存在，导致用户混淆。
    """
    previous_paused = run_store.find_latest_paused(
        request.session_id, user.id
    )
    if previous_paused is not None:
        previous_paused.status = "cancelled"
        run_store.update(
            previous_paused, previous_paused.version, checkpoint=True
        )

    """
    执行计划，返回执行结果。
    """
    result = plan_executor.run(
        plan=plan,
        user=user,
        session_id=request.session_id,
        run_id=run_id,
        message=request.message,
        trace=trace,
    )
    response = _response_from_execution(
        run_id, user, plan, result, source=source, reason=planned.reason or ""
    )
    _persist_response(request, user, response, response.route)
    return response


def resume_agent_run(
    run_id: str,
    user_id: str,
    session_id: str,
    message: str = "接着重试",
) -> ChatResponse:
    user_data = db.get_user(user_id)
    if not user_data:
        raise ValueError("用户不存在")
    user = User(**user_data)
    state = run_store.get(run_id)
    if not state:
        raise ValueError("任务不存在或已过期")
    if state.user_id != user_id or state.session_id != session_id:
        raise ValueError("不能继续其他用户或其他会话的任务")
    if state.status != "paused":
        return ChatResponse(
            run_id=run_id,
            status="failed",
            answer="当前任务不是暂停状态，不能续跑。",
            intent="multi_step",
            user=user,
            route=_route_from_plan(state.plan, source="resume"),
            plan=state.plan,
        )
    result = plan_executor.resume(state, user, message)
    response = _response_from_execution(
        run_id,
        user,
        state.plan,
        result,
        source="resume",
        reason="手动续跑",
    )
    request = ChatRequest(
        message=message,
        session_id=session_id,
        user_id=user_id,
    )
    _persist_response(request, user, response, response.route)
    return response


def seed_paused_run(session_id: str, user_id: str) -> ChatResponse:
    """Demo helper: create a paused run so the retry UI can be exercised."""
    user_data = db.get_user(user_id)
    if not user_data:
        raise ValueError("用户不存在")
    user = User(**user_data)
    run_id = "run-demo-{}".format(uuid.uuid4().hex[:12])
    plan = Plan(
        goal="演示暂停任务：查询支付工单",
        steps=[
            PlanStep(
                id="s0",
                tool="query_tickets",
                args={"keyword": ArgLiteral(kind="literal", value="支付")},
            )
        ],
    )
    state = RunState(
        run_id=run_id,
        session_id=session_id,
        user_id=user.id,
        status="paused",
        plan=plan,
        resume=ResumeInfo(
            from_step="s0",
            cursor=0,
            resolved_args={"keyword": "支付"},
            attempt=1,
            error_code="DEMO_PAUSE",
            created_at=db.utc_now(),
        ),
        last_error={"code": "DEMO_PAUSE", "raw": "演示暂停", "tool": "query_tickets"},
    )
    run_store.create(state)
    route = _route_from_plan(plan, source="demo", reason="演示暂停任务")
    response = ChatResponse(
        run_id=run_id,
        status="paused",
        answer="已创建模拟暂停任务。点击“接着重试”测试从失败步骤继续。",
        intent=route.intent,
        user=user,
        route=route,
        plan=plan,
        resume_from_step="s0",
        attempt=1,
    )
    db.save_run(
        run_id,
        session_id,
        user.id,
        "演示：模拟暂停",
        response.model_dump(mode="json"),
    )
    return response
