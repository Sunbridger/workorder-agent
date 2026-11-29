"""Resolve and validate per-step tool error policies."""

from typing import Dict, List

from app.config import settings
from app.models import ErrorPolicy, Plan, PlanStep
from app.tools import TOOL_SPECS


def policy_for(step: PlanStep) -> ErrorPolicy:
    if step.error_policy is not None:
        return step.error_policy
    return TOOL_SPECS[step.tool]["error_policy"]


def can_retry(step: PlanStep) -> bool:
    spec = TOOL_SPECS[step.tool]
    return bool(spec.get("read_only")) or bool(spec.get("idempotent"))


def retry_delay(policy: ErrorPolicy, attempt: int) -> float:
    base = max(0.0, float(policy.retry_delay_seconds))
    if policy.backoff == "fixed":
        delay = base
    else:
        delay = base * (2 ** max(0, attempt - 1))
    return min(delay, 8.0)


def referenced_steps(plan: Plan) -> Dict[str, List[str]]:
    """Return {source_step_id: [steps that reference it]}."""
    sources: Dict[str, List[str]] = {}
    for step in plan.steps:
        for arg in step.args.values():
            if getattr(arg, "kind", None) == "ref":
                sources.setdefault(arg.step, []).append(step.id)
    return sources


def validate_policies(plan: Plan) -> None:
    references = referenced_steps(plan)
    for step in plan.steps:
        spec = TOOL_SPECS[step.tool]
        policy = policy_for(step)
        if policy.retry_count < 0:
            raise ValueError("retry_count 不能为负数")
        if policy.retry_count > settings.max_step_retries:
            raise ValueError(
                "步骤 {} 的 retry_count 超过上限 {}".format(
                    step.id, settings.max_step_retries
                )
            )
        if policy.action == "skip" or policy.on_exhausted == "skip":
            if not spec.get("read_only"):
                raise ValueError("写操作步骤 {} 不允许 skip".format(step.id))
            if references.get(step.id):
                raise ValueError(
                    "步骤 {} 的输出被后续步骤引用，不能 skip".format(step.id)
                )
        if policy.action == "retry" and not can_retry(step):
            raise ValueError(
                "步骤 {} 的工具不可重试（只读或幂等才允许 retry）".format(step.id)
            )
