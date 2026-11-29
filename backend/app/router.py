import re
from datetime import datetime, timedelta
from typing import Any, Dict, Optional

from app import db
from app.llm import llm_client
from app.models import (
    ArgLiteral,
    PlannerOutput,
    Plan,
    PlanStep,
    User,
)
from app.tools import tool_descriptions


PENDING_TICKETS_PATTERN = re.compile(
    r"^(?:请)?(?:(?:查询|查看|查一下|查)(?:我的)?待处理工单|我的待处理工单)[。？！?!]?$"
)
QUERY_TICKET_PATTERN = re.compile(
    r"^(?:请)?(?:查询|查看|查一下|查)工单\s*(WO-\d{3,})[。？！?!]?$",
    re.IGNORECASE,
)
REVIEW_PATTERN = re.compile(
    r"^(?:请)?复盘(?:一下)?(?:我)?(?:最近)?\s*(\d+)?\s*天?(?:内)?(?:已经)?(?:完结|完成|关闭)的?工单[。？！?!]?$"
)


def _literal(value: Any) -> ArgLiteral:
    return ArgLiteral(kind="literal", value=value)


def _rule_plan(message: str, user: User) -> Optional[PlannerOutput]:
    if PENDING_TICKETS_PATTERN.fullmatch(message):
        return PlannerOutput(
            kind="plan",
            plan=Plan(
                goal="查询我的待处理工单",
                steps=[
                    PlanStep(
                        id="s0",
                        tool="query_tickets",
                        args={
                            "assignee_id": _literal(user.id),
                            "status": _literal("open"),
                            "limit": _literal(10),
                        },
                    )
                ],
            ),
            reason="命中待处理工单查询规则",
        )

    ticket_match = QUERY_TICKET_PATTERN.fullmatch(message)
    if ticket_match:
        return PlannerOutput(
            kind="plan",
            plan=Plan(
                goal="查询指定工单",
                steps=[
                    PlanStep(
                        id="s0",
                        tool="get_ticket",
                        args={"ticket_id": _literal(ticket_match.group(1).upper())},
                    )
                ],
            ),
            reason="命中指定工单查询规则",
        )

    review_match = REVIEW_PATTERN.fullmatch(message)
    if review_match:
        days = int(review_match.group(1) or 30)
        now = datetime.now().astimezone()
        start = (now - timedelta(days=days)).isoformat(timespec="seconds")
        return PlannerOutput(
            kind="plan",
            plan=Plan(
                goal="复盘最近完结工单",
                steps=[
                    PlanStep(
                        id="s0",
                        tool="summarize_tickets",
                        args={
                            "assignee_id": _literal(user.id),
                            "start_date": _literal(start),
                            "end_date": _literal(
                                now.isoformat(timespec="seconds")
                            ),
                        },
                    )
                ],
            ),
            reason="命中工单复盘规则",
        )
    return None


def build_plan(
    message: str,
    user: User,
    session_context: Optional[Dict[str, Any]] = None,
) -> PlannerOutput:
    normalized = message.strip()

    # 使用正则规则匹配用户的消息，如果匹配到特定的意图，则直接返回对应的计划。
    rule_plan = _rule_plan(normalized, user)
    if rule_plan:
        return rule_plan

    # todo 后续可以在此次加一层 如果规则匹配不到，则调用 llm_client 的 plan 方法进行意图识别，判定用户意图是否可以走预定义的 workflow 如果可以，则返回对应的计划，否则尝试让llm动态生成计划 如果 llm_client 返回的计划是 None，则返回一个 kind 为 unsupported 的 PlannerOutput，表示大模型不可用或返回了无效计划。

    planned = llm_client.plan(
        normalized,
        user.model_dump(),
        session_context or {},
        # 工具描述的注入会根据用户的权限进行过滤，确保用户只能看到自己有权限使用的工具。
        tool_descriptions(user),
        db.list_users(),
    )


    print("=== build_plan: planned ===", planned.model_dump(mode="json") if planned else None)


    if planned:
        return planned

    return PlannerOutput(
        kind="unsupported",
        reason="大模型不可用或返回了无效计划",
    )
