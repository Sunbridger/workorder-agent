"""Deterministic plan executor with dataflow references and error policies."""

import hashlib
import json
import logging
import re
import time
import uuid
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ValidationError

from app import db
from app.config import settings
from app.error_policy import can_retry, policy_for, retry_delay
from app.llm import llm_client
from app.models import (
    AsyncTaskView,
    ArgRef,
    Clarification,
    ErrorExplanationRequest,
    Observation,
    PendingActionView,
    Plan,
    PlanStep,
    ResumeInfo,
    RunState,
    ToolResult,
    TraceStep,
    User,
)
from app.run_store import run_store
from app.tools import TOOL_SPECS, tool_service, validate_tool_args
from app.validation import PlanValidationError, normalize_ref_path, validate_plan


logger = logging.getLogger(__name__)

_TOKEN_RE = re.compile(r"\.?([A-Za-z_][A-Za-z0-9_]*)(?:\[(\d+|\*)\])?")


def args_hash(arguments: Dict[str, Any]) -> str:
    payload = json.dumps(arguments, ensure_ascii=False, sort_keys=True)
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()


class RefResolutionError(Exception):
    def __init__(
        self,
        code: str,
        step_id: str,
        path: str,
        candidates: Optional[List[Any]] = None,
    ) -> None:
        self.code = code
        self.step_id = step_id
        self.path = path
        self.candidates = candidates or []
        super().__init__("{}: {}.{}".format(code, step_id, path))


class ExecutionResult(BaseModel):
    status: str
    answer: str
    observations: List[Observation] = []
    trace: List[TraceStep] = []
    citations: List[Dict[str, Any]] = []
    pending_action: Optional[PendingActionView] = None
    clarification: Optional[Clarification] = None
    async_task: Optional[AsyncTaskView] = None
    plan: Optional[Plan] = None
    resume_from_step: Optional[str] = None
    attempt: int = 1


def _extract_values(data: Any, path: str, step_id: str = "") -> List[Any]:
    path = normalize_ref_path(path, step_id)
    tokens = []
    position = 0
    for match in _TOKEN_RE.finditer(path):
        if match.start() != position:
            raise RefResolutionError("REF_TYPE_MISMATCH", "", path)
        position = match.end()
        tokens.append((match.group(1), match.group(2)))
    if position != len(path):
        raise RefResolutionError("REF_TYPE_MISMATCH", "", path)

    nodes = [data]
    for name, index in tokens:
        next_nodes: List[Any] = []
        for node in nodes:
            candidates = node if isinstance(node, list) else [node]
            for item in candidates:
                if not isinstance(item, dict) or name not in item:
                    continue
                value = item[name]
                if index is None:
                    next_nodes.append(value)
                elif isinstance(value, list):
                    if index == "*":
                        next_nodes.extend(value)
                    else:
                        position_index = int(index)
                        if position_index < len(value):
                            next_nodes.append(value[position_index])
        nodes = next_nodes
    return [item for item in nodes if item is not None]


def resolve_step_args(
    step: PlanStep, observations: List[Observation]
) -> Dict[str, Any]:
    by_id = {item.step_id: item for item in observations}
    resolved: Dict[str, Any] = {}
    for name, arg in step.args.items():
        if getattr(arg, "kind", None) != "ref":
            resolved[name] = getattr(arg, "value", None)
            continue
        ref: ArgRef = arg  # type: ignore[assignment]
        source = by_id.get(ref.step)
        if source is None:
            raise RefResolutionError("REF_MISSING", ref.step, ref.path)
        values = _extract_values(source.output, ref.path, ref.step)
        if not values:
            raise RefResolutionError("REF_MISSING", ref.step, ref.path)
        if ref.select == "all":
            resolved[name] = values
        elif ref.select == "unique":
            if len(values) != 1:
                raise RefResolutionError(
                    "REF_AMBIGUOUS",
                    ref.step,
                    ref.path,
                    [str(item) for item in values[:5]],
                )
            resolved[name] = values[0]
        else:
            resolved[name] = values[0]
    return resolved


def _async_task_from(observations: List[Observation]) -> Optional[AsyncTaskView]:
    for observation in reversed(observations):
        output = observation.output or {}
        task_id = output.get("task_id")
        if task_id:
            return AsyncTaskView(
                task_id=str(task_id),
                status=output.get("status", "queued"),
                phase=output.get("phase", "queued"),
            )
    return None


def _format_answer(observations: List[Observation]) -> str:
    sections: List[str] = []
    for observation in observations:
        if observation.skipped:
            continue
        if not observation.ok:
            continue
        output = observation.output or {}
        tool = observation.tool
        records = output.get("records") or []
        if tool == "query_tickets":
            if not records:
                sections.append("没有找到符合条件的待处理工单。")
                continue
            lines = ["我查到以下待处理工单："]
            for ticket in records[:5]:
                lines.append(
                    "- {}｜{}｜优先级 {}｜更新于 {}".format(
                        ticket.get("id"),
                        ticket.get("title"),
                        ticket.get("priority") or "未标注",
                        (ticket.get("updated_at") or "")[:16].replace("T", " "),
                    )
                )
            sections.append("\n".join(lines))
        elif tool == "get_ticket":
            ticket = output.get("ticket")
            if ticket:
                sections.append(
                    "工单详情：{}｜{}｜状态 {}｜优先级 {}。".format(
                        ticket.get("id"),
                        ticket.get("title"),
                        ticket.get("status"),
                        ticket.get("priority"),
                    )
                )
            else:
                sections.append("没有找到该工单。")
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
            elif output.get("found", True):
                sections.append("该工单暂时没有处理记录。")
            else:
                sections.append(observation.summary or "未找到该工单。")
        elif tool == "search_history":
            records = output.get("records") or []
            if not records:
                sections.append(
                    "没有检索到足够相似的历史处理记录，建议补充问题现象后创建新工单。"
                )
                continue
            lines = ["可按以下历史处理经验排查："]
            for index, item in enumerate(records[:3], start=1):
                lines.append(
                    "{}. {}：{}（来源 {}）".format(
                        index,
                        item.get("title"),
                        item.get("resolution"),
                        item.get("ticket_id"),
                    )
                )
            sections.append("\n".join(lines))
        elif tool == "summarize_tickets":
            sections.append(observation.summary or "已完成工单复盘。")
        elif observation.summary:
            sections.append(observation.summary)
    if not sections:
        sections.append("已完成工具调用，但没有可展示的结果。")
    return "\n\n".join(sections)


class PlanExecutor:
    def run(
        self,
        plan: Plan,
        user: User,
        session_id: str,
        run_id: str,
        message: str,
        trace: Optional[List[TraceStep]] = None,
    ) -> ExecutionResult:
        trace = list(trace or [])
        state = RunState(
            run_id=run_id,
            session_id=session_id,
            user_id=user.id,
            status="running",
            plan=plan,
        )
        try:
            validate_plan(plan, user)
        except PlanValidationError as exc:
            state.status = "failed"
            run_store.create(state)
            answer = self._explain(
                stage="plan_validation",
                user_message=message,
                raw_error=str(exc),
                error_code="PLAN_INVALID",
            )
            trace.append(
                TraceStep(
                    id="step-{}".format(len(trace) + 1),
                    node="validate",
                    title="计划校验失败",
                    status="error",
                    detail=answer,
                )
            )
            return ExecutionResult(
                status="failed",
                answer=answer,
                trace=trace,
                plan=plan,
            )

        run_store.create(state)
        return self._continue(
            state=state,
            user=user,
            message=message,
            trace=trace,
            start_index=0,
        )

    def resume(
        self,
        state: RunState,
        user: User,
        message: str,
    ) -> ExecutionResult:
        trace: List[TraceStep] = []
        if not state.resume or state.status != "paused":
            return ExecutionResult(
                status="failed",
                answer="当前没有可继续的任务。",
                plan=state.plan,
            )
        if state.attempt >= settings.max_resume_attempts:
            state.status = "failed"
            run_store.update(state, state.version, checkpoint=True)
            return ExecutionResult(
                status="failed",
                answer="重试次数已用完，请重新发起任务。",
                plan=state.plan,
                attempt=state.attempt,
            )

        index = state.resume.cursor
        if index < 0 or index >= len(state.plan.steps):
            state.status = "failed"
            run_store.update(state, state.version, checkpoint=True)
            return ExecutionResult(
                status="failed",
                answer="任务状态已损坏，请重新发起任务。",
                plan=state.plan,
            )
        step = state.plan.steps[index]
        if step.id != state.resume.from_step:
            state.status = "failed"
            run_store.update(state, state.version, checkpoint=True)
            return ExecutionResult(
                status="failed",
                answer="任务状态与失败步骤不一致，请重新发起任务。",
                plan=state.plan,
            )
        if not TOOL_SPECS[step.tool].get("read_only"):
            return ExecutionResult(
                status="paused",
                answer="写操作失败后请重新发起并确认，不能直接续跑。",
                plan=state.plan,
                resume_from_step=step.id,
                attempt=state.attempt,
            )

        try:
            validate_plan(state.plan, user)
        except PlanValidationError as exc:
            answer = self._explain(
                stage="plan_validation",
                user_message=message,
                raw_error=str(exc),
                error_code="PLAN_INVALID",
            )
            state.status = "failed"
            run_store.update(state, state.version, checkpoint=True)
            return ExecutionResult(
                status="failed",
                answer=answer,
                plan=state.plan,
                attempt=state.attempt,
            )

        if state.tool_calls >= settings.max_tool_calls:
            state.status = "failed"
            run_store.update(state, state.version, checkpoint=True)
            return ExecutionResult(
                status="failed",
                answer="工具调用次数已达上限，请重新发起任务。",
                plan=state.plan,
                attempt=state.attempt,
            )

        state.status = "running"
        state.attempt += 1
        run_store.update(state, state.version, checkpoint=True)

        resolved = dict(state.resume.resolved_args)
        try:
            validate_tool_args(step.tool, resolved)
        except Exception as exc:  # noqa: BLE001
            answer = self._explain(
                stage="preflight",
                user_message=message,
                step=step,
                resolved=resolved,
                raw_error=str(exc),
                error_code="PREFLIGHT_INVALID",
            )
            state.status = "need_clarification"
            run_store.update(state, state.version, checkpoint=True)
            return ExecutionResult(
                status="need_clarification",
                answer=answer,
                clarification=Clarification(question=answer),
                plan=state.plan,
                attempt=state.attempt,
            )

        state.tool_calls += 1
        result = self._execute_tool(
            step=step,
            arguments=resolved,
            user=user,
            run_id=state.run_id,
            step_index=index,
            session_id=state.session_id,
            allow_write=False,
        )
        if not result.ok:
            answer = self._explain(
                stage="tool_execution",
                user_message=message,
                step=step,
                resolved=resolved,
                result=result,
                raw_error=result.summary or result.error or "工具执行失败",
                error_code=result.error,
                retry_attempts=state.resume.retry_attempts,
                policy_action=policy_for(step).action,
            )
            state.status = "paused"
            state.resume.attempt = state.attempt
            state.last_error = {
                "code": result.error,
                "raw": result.summary,
                "tool": step.tool,
            }
            run_store.update(state, state.version, checkpoint=True)
            trace.append(
                TraceStep(
                    id="step-1",
                    node="error",
                    title="续跑工具 {} 失败".format(step.tool),
                    status="error",
                    detail=answer,
                    tool=step.tool,
                    arguments=resolved,
                    step_id=step.id,
                    resume_from_step=step.id,
                    attempt=state.attempt,
                )
            )
            return ExecutionResult(
                status="paused",
                answer=answer,
                trace=trace,
                plan=state.plan,
                resume_from_step=step.id,
                attempt=state.attempt,
            )

        state.observations.append(
            self._observation(step, result, retry_attempt=0)
        )
        state.cursor = index + 1
        state.resume = None
        state.last_error = None
        state.step_status[step.id] = "ok"
        run_store.update(state, state.version, checkpoint=True)
        trace.append(
            TraceStep(
                id="step-1",
                node="resume",
                title="从失败步骤继续 {}".format(step.tool),
                status="done",
                detail=result.summary,
                tool=step.tool,
                arguments=resolved,
                step_id=step.id,
                resume_from_step=step.id,
                attempt=state.attempt,
            )
        )
        return self._continue(
            state=state,
            user=user,
            message=message,
            trace=trace,
            start_index=index + 1,
        )

    def _continue(
        self,
        state: RunState,
        user: User,
        message: str,
        trace: List[TraceStep],
        start_index: int,
    ) -> ExecutionResult:
        for index in range(start_index, len(state.plan.steps)):
            step = state.plan.steps[index]
            state.cursor = index
            state.step_status[step.id] = "running"
            run_store.update(state, state.version, checkpoint=True)

            try:
                resolved = resolve_step_args(step, state.observations)
            except RefResolutionError as exc:
                answer = self._explain(
                    stage="ref_resolution",
                    user_message=message,
                    step=step,
                    raw_error=str(exc),
                    error_code=exc.code,
                    candidates=exc.candidates,
                    observations=state.observations,
                )
                state.status = "need_clarification"
                state.last_error = {"code": exc.code, "raw": str(exc)}
                run_store.update(state, state.version, checkpoint=True)
                trace.append(
                    TraceStep(
                        id="step-{}".format(len(trace) + 1),
                        node="error",
                        title="引用解析失败",
                        status="error",
                        detail=answer,
                        step_id=step.id,
                    )
                )
                return ExecutionResult(
                    status="need_clarification",
                    answer=answer,
                    observations=state.observations,
                    trace=trace,
                    clarification=Clarification(question=answer),
                    plan=state.plan,
                    attempt=state.attempt,
                )

            try:
                validate_tool_args(step.tool, resolved)
            except ValidationError as exc:
                answer = self._explain(
                    stage="preflight",
                    user_message=message,
                    step=step,
                    resolved=resolved,
                    raw_error=str(exc),
                    error_code="PREFLIGHT_INVALID",
                )
                state.status = "need_clarification"
                state.last_error = {"code": "PREFLIGHT_INVALID", "raw": str(exc)}
                run_store.update(state, state.version, checkpoint=True)
                trace.append(
                    TraceStep(
                        id="step-{}".format(len(trace) + 1),
                        node="error",
                        title="参数校验失败",
                        status="error",
                        detail=answer,
                        step_id=step.id,
                    )
                )
                return ExecutionResult(
                    status="need_clarification",
                    answer=answer,
                    observations=state.observations,
                    trace=trace,
                    clarification=Clarification(question=answer),
                    plan=state.plan,
                    attempt=state.attempt,
                )

            if not TOOL_SPECS[step.tool].get("read_only"):
                return self._request_confirmation(
                    state=state,
                    step=step,
                    resolved=resolved,
                    trace=trace,
                )

            result, retry_attempt, action = self._execute_with_policy(
                state=state,
                step=step,
                resolved=resolved,
                user=user,
            )
            if result.ok:
                state.observations.append(
                    self._observation(step, result, retry_attempt)
                )
                state.step_status[step.id] = "ok"
                run_store.update(state, state.version, checkpoint=True)
                trace.append(
                    TraceStep(
                        id="step-{}".format(len(trace) + 1),
                        node="execute",
                        title="调用工具 {}".format(step.tool),
                        status="done",
                        detail=result.summary,
                        tool=step.tool,
                        arguments=resolved,
                        step_id=step.id,
                        policy_action=action,
                        retry_attempt=retry_attempt,
                        attempt=state.attempt,
                    )
                )
                continue

            if action == "skip":
                state.observations.append(
                    Observation(
                        step_id=step.id,
                        tool=step.tool,
                        summary=result.summary,
                        ok=False,
                        skipped=True,
                        retry_attempt=retry_attempt,
                        error=result.error,
                    )
                )
                state.step_status[step.id] = "skipped"
                run_store.update(state, state.version, checkpoint=True)
                trace.append(
                    TraceStep(
                        id="step-{}".format(len(trace) + 1),
                        node="execute",
                        title="跳过工具 {}".format(step.tool),
                        status="warning",
                        detail=result.summary,
                        tool=step.tool,
                        step_id=step.id,
                        policy_action=action,
                        retry_attempt=retry_attempt,
                        skipped=True,
                        attempt=state.attempt,
                    )
                )
                continue

            answer = self._explain(
                stage="tool_execution",
                user_message=message,
                step=step,
                resolved=resolved,
                result=result,
                raw_error=result.summary or result.error or "工具执行失败",
                error_code=result.error,
                retry_attempts=retry_attempt,
                policy_action=action,
                observations=state.observations,
            )
            state.status = "failed" if action == "fail" else "paused"
            state.last_error = {
                "code": result.error,
                "raw": result.summary,
                "tool": step.tool,
            }
            if state.status == "paused":
                state.resume = ResumeInfo(
                    from_step=step.id,
                    cursor=index,
                    resolved_args=resolved,
                    attempt=state.attempt,
                    retry_attempts=retry_attempt,
                    error_code=result.error,
                    created_at=db.utc_now(),
                )
            trace.append(
                TraceStep(
                    id="step-{}".format(len(trace) + 1),
                    node="error",
                    title="工具执行失败",
                    status="error",
                    detail=answer,
                    tool=step.tool,
                    arguments=resolved,
                    step_id=step.id,
                    policy_action=action,
                    retry_attempt=retry_attempt,
                    attempt=state.attempt,
                )
            )
            run_store.update(state, state.version, checkpoint=True)
            return ExecutionResult(
                status=state.status,
                answer=answer,
                observations=state.observations,
                trace=trace,
                plan=state.plan,
                resume_from_step=step.id if state.status == "paused" else None,
                attempt=state.attempt,
            )

        state.status = "completed"
        run_store.update(state, state.version, checkpoint=True)
        trace.append(
            TraceStep(
                id="step-{}".format(len(trace) + 1),
                node="finalize",
                title="生成最终响应",
                status="done",
                detail="响应状态：completed",
            )
        )
        return ExecutionResult(
            status="completed",
            answer=_format_answer(state.observations),
            observations=state.observations,
            trace=trace,
            citations=[
                citation
                for observation in state.observations
                for citation in observation.citations
            ],
            async_task=_async_task_from(state.observations),
            plan=state.plan,
            attempt=state.attempt,
        )

    def _execute_with_policy(
        self,
        state: RunState,
        step: PlanStep,
        resolved: Dict[str, Any],
        user: User,
    ) -> Any:
        policy = policy_for(step)
        retry_attempt = 0
        while True:
            if state.tool_calls >= settings.max_tool_calls:
                return (
                    ToolResult(
                        ok=False,
                        summary="工具调用次数已达上限",
                        error="BUDGET_EXCEEDED",
                        retryable=False,
                    ),
                    retry_attempt,
                    "fail",
                )
            state.tool_calls += 1
            run_store.update(state, state.version)
            result = self._execute_tool(
                step=step,
                arguments=resolved,
                user=user,
                run_id=state.run_id,
                step_index=state.cursor,
                session_id=state.session_id,
                allow_write=False,
            )
            if result.ok:
                return result, retry_attempt, policy.action

            if (
                policy.action == "retry"
                and result.retryable
                and can_retry(step)
                and retry_attempt < policy.retry_count
                and retry_attempt < settings.max_step_retries
            ):
                retry_attempt += 1
                state.step_retries[step.id] = retry_attempt
                run_store.update(state, state.version)
                time.sleep(retry_delay(policy, retry_attempt))
                continue

            action = (
                policy.on_exhausted
                if policy.action == "retry"
                else policy.action
            )
            return result, retry_attempt, action

    def _execute_tool(
        self,
        step: PlanStep,
        arguments: Dict[str, Any],
        user: User,
        run_id: str,
        step_index: int,
        session_id: str,
        allow_write: bool,
    ) -> ToolResult:
        try:
            return tool_service.execute(
                tool_name=step.tool,
                arguments=arguments,
                user=user,
                run_id=run_id,
                step=step_index + 1,
                allow_write=allow_write,
                session_id=session_id,
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("Tool execution crashed: %s", step.tool)
            return ToolResult(
                ok=False,
                summary="工具执行失败：{}".format(exc),
                error="tool_crashed",
                retryable=False,
            )

    @staticmethod
    def _observation(
        step: PlanStep, result: ToolResult, retry_attempt: int
    ) -> Observation:
        return Observation(
            step_id=step.id,
            tool=step.tool,
            summary=result.summary,
            output=result.output or {"records": result.records},
            data_ref=result.data_ref,
            citations=result.citations,
            ok=result.ok,
            retry_attempt=retry_attempt,
            error=result.error,
        )

    def _request_confirmation(
        self,
        state: RunState,
        step: PlanStep,
        resolved: Dict[str, Any],
        trace: List[TraceStep],
    ) -> ExecutionResult:
        action_id = "act-{}".format(uuid.uuid4().hex[:12])
        stored = db.create_pending_action(
            action_id=action_id,
            session_id=state.session_id,
            run_id=state.run_id,
            user_id=state.user_id,
            tool_name=step.tool,
            arguments=resolved,
            plan_version=state.plan_version,
            step_id=step.id,
            args_hash=args_hash(resolved),
        )
        pending = _pending_view(action_id, step.tool, resolved, stored["expires_at"])
        state.status = "need_confirmation"
        state.pending_action_id = action_id
        state.frozen_args = resolved
        state.step_status[step.id] = "need_confirmation"
        run_store.update(state, state.version, checkpoint=True)
        trace.append(
            TraceStep(
                id="step-{}".format(len(trace) + 1),
                node="confirm",
                title="等待用户确认",
                status="active",
                detail=pending.title,
                tool=step.tool,
                arguments=resolved,
                step_id=step.id,
                attempt=state.attempt,
            )
        )
        return ExecutionResult(
            status="need_confirmation",
            answer="{}已准备好，请核对参数后确认执行。".format(pending.title),
            observations=state.observations,
            trace=trace,
            pending_action=pending,
            plan=state.plan,
            attempt=state.attempt,
        )

    def _explain(
        self,
        stage: str,
        user_message: str,
        raw_error: str,
        error_code: Optional[str] = None,
        step: Optional[PlanStep] = None,
        resolved: Optional[Dict[str, Any]] = None,
        result: Optional[ToolResult] = None,
        retry_attempts: int = 0,
        policy_action: Optional[str] = None,
        candidates: Optional[List[Any]] = None,
        observations: Optional[List[Observation]] = None,
    ) -> str:
        spec = TOOL_SPECS.get(step.tool) if step else None
        request = ErrorExplanationRequest(
            user_message=user_message,
            stage=stage,  # type: ignore[arg-type]
            tool=step.tool if step else None,
            step_id=step.id if step else None,
            arguments=(
                {name: getattr(arg, "value", None) for name, arg in step.args.items()}
                if step
                else None
            ),
            resolved_arguments=resolved,
            tool_input_schema=(
                spec["input_model"].model_json_schema() if spec else None
            ),
            raw_error=raw_error,
            error_code=error_code,
            retry_attempts=retry_attempts,
            policy_action=policy_action,
            candidates=candidates or [],
            observations_summary=[
                {"tool": item.tool, "summary": item.summary, "ok": item.ok}
                for item in (observations or [])
            ],
        )
        explanation = llm_client.explain_error(request) if llm_client.enabled else None
        if explanation and explanation.message:
            return explanation.message
        if result and result.summary:
            return result.summary
        return "当前请求无法执行，请检查参数后重试。"


def _pending_view(
    action_id: str,
    tool_name: str,
    arguments: Dict[str, Any],
    expires_at: str,
) -> PendingActionView:
    titles = {
        "create_ticket": "确认创建工单",
        "transfer_ticket": "确认转交工单",
        "close_ticket": "确认完结工单",
    }
    title = titles.get(tool_name, "确认操作")
    return PendingActionView(
        action_id=action_id,
        tool=tool_name,
        arguments=arguments,
        title=title,
        warning="该操作会修改工单数据，确认后立即执行。",
        expires_at=expires_at,
        confirm_label=title,
        cancel_label=title.replace("确认", "取消", 1),
    )


plan_executor = PlanExecutor()
