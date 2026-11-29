import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple, Type

from pydantic import BaseModel

from app import db
from app.task_store import (
    AsyncTaskUnavailable,
    TaskStoreUnavailable,
    task_store,
    utc_now,
)
from app.models import (
    CloseTicketArgs,
    CreateTicketArgs,
    ErrorPolicy,
    FindUserArgs,
    FindUserOutput,
    GetTicketArgs,
    GetTicketEventsArgs,
    GetTicketEventsOutput,
    GetTicketOutput,
    HistoryTicket,
    QueryTicketsArgs,
    QueryTicketsOutput,
    SearchHistoryArgs,
    SearchHistoryOutput,
    SummarizeTicketsArgs,
    SummarizeTicketsOutput,
    TicketBrief,
    TicketEventBrief,
    ToolResult,
    TransferTicketArgs,
    User,
    UserBrief,
    WriteTicketOutput,
)
from app.rag import search_history, RetrievalResult
from app.result_store import tool_result_store


READ_RETRY = ErrorPolicy(action="retry", retry_count=2, on_exhausted="explain")
READ_RETRY_LIGHT = ErrorPolicy(action="retry", retry_count=1, on_exhausted="explain")
WRITE_EXPLAIN = ErrorPolicy(action="explain", retry_count=0, on_exhausted="explain")

# 每个工具的规格定义，包括描述、输入输出模型、是否只读、是否幂等、错误处理策略和允许的角色。
TOOL_SPECS: Dict[str, Dict[str, Any]] = {
    "query_tickets": {
        "description": "按处理人、状态、关键词和时间范围查询工单",
        "input_model": QueryTicketsArgs,
        "output_model": QueryTicketsOutput,
        "read_only": True,
        "idempotent": True,
        "error_policy": READ_RETRY,
        "roles": ["developer", "support"],
    },
    "get_ticket": {
        "description": "根据工单号查询单条工单详情",
        "input_model": GetTicketArgs,
        "output_model": GetTicketOutput,
        "read_only": True,
        "idempotent": True,
        "error_policy": READ_RETRY,
        "roles": ["developer", "support"],
    },
    "search_history": {
        "description": "检索历史工单、处理方案和复盘经验",
        "input_model": SearchHistoryArgs,
        "output_model": SearchHistoryOutput,
        "read_only": True,
        "idempotent": True,
        "error_policy": READ_RETRY_LIGHT,
        "roles": ["developer", "support"],
    },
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
    "summarize_tickets": {
        "description": "汇总指定时间范围内已完结的个人工单",
        "input_model": SummarizeTicketsArgs,
        "output_model": SummarizeTicketsOutput,
        "read_only": True,
        "idempotent": False,
        "error_policy": READ_RETRY_LIGHT,
        "roles": ["developer"],
    },
    "create_ticket": {
        "description": "创建新工单；必须经过用户确认",
        "input_model": CreateTicketArgs,
        "output_model": WriteTicketOutput,
        "read_only": False,
        "idempotent": False,
        "error_policy": WRITE_EXPLAIN,
        "roles": ["support"],
    },
    "transfer_ticket": {
        "description": "将工单转交给其他研发；必须经过用户确认",
        "input_model": TransferTicketArgs,
        "output_model": WriteTicketOutput,
        "read_only": False,
        "idempotent": False,
        "error_policy": WRITE_EXPLAIN,
        "roles": ["developer"],
    },
    "close_ticket": {
        "description": "完结工单并记录解决方案；必须经过用户确认",
        "input_model": CloseTicketArgs,
        "output_model": WriteTicketOutput,
        "read_only": False,
        "idempotent": False,
        "error_policy": WRITE_EXPLAIN,
        "roles": ["developer"],
    },
}


def allowed_tools(user: User) -> List[str]:
    return [
        name
        for name, spec in TOOL_SPECS.items()
        if user.role in spec["roles"]
    ]


def tool_descriptions(user: User) -> List[Dict[str, Any]]:
    descriptions = []
    for name in allowed_tools(user):
        spec = TOOL_SPECS[name]
        input_model: Type[BaseModel] = spec["input_model"]
        output_model: Type[BaseModel] = spec["output_model"]
        descriptions.append(
            {
                "name": name,
                "description": spec["description"],
                "read_only": spec["read_only"],
                "idempotent": spec.get("idempotent", False),
                "input_schema": input_model.model_json_schema(),
                "output_schema": output_model.model_json_schema(),
            }
        )
    return descriptions


def validate_tool_args(tool_name: str, arguments: Dict[str, Any]) -> BaseModel:
    if tool_name not in TOOL_SPECS:
        raise ValueError("未知工具：{}".format(tool_name))
    model = TOOL_SPECS[tool_name]["input_model"]
    return model.model_validate(arguments)


def _normalize_date_bound(value: Optional[str], end: bool) -> Optional[str]:
    """把日期补成时间边界，避免 'YYYY-MM-DD' 与带时区时间戳比较时漏数据。"""
    if not value or "T" in value:
        return value
    return value + ("T23:59:59" if end else "T00:00:00")


def _compact_ticket(ticket: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": ticket.get("id"),
        "title": ticket.get("title"),
        "status": ticket.get("status"),
        "priority": ticket.get("priority"),
        "assignee_id": ticket.get("assignee_id"),
        "category": ticket.get("category"),
        "updated_at": ticket.get("updated_at"),
    }


def _history_citation(ticket: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "ticket_id": ticket.get("id") or ticket.get("ticket_id"),
        "title": ticket.get("title"),
        "category": ticket.get("category"),
        "score": ticket.get("score", 0),
        "updated_at": ticket.get("updated_at"),
    }


class TicketToolService:
    def execute(
        self,
        tool_name: str,
        arguments: Dict[str, Any],
        user: User,
        run_id: str,
        step: int,
        allow_write: bool = False,
        session_id: str = "",
    ) -> ToolResult:
        if tool_name not in TOOL_SPECS:
            return ToolResult(ok=False, summary="未知工具", error=tool_name)
        spec = TOOL_SPECS[tool_name]
        if user.role not in spec["roles"]:
            return ToolResult(
                ok=False,
                summary="当前角色无权调用该工具",
                error="permission_denied",
            )
        if not spec["read_only"] and not allow_write:
            return ToolResult(
                ok=False,
                summary="写工具必须经过用户确认",
                error="confirmation_required",
            )
        try:
            validated = validate_tool_args(tool_name, arguments)
        except Exception as exc:
            return ToolResult(
                ok=False,
                summary="工具参数校验失败",
                error=str(exc),
            )

        try:
            if tool_name == "query_tickets":
                return self._query_tickets(validated, run_id, step)  # type: ignore[arg-type]
            if tool_name == "get_ticket":
                return self._get_ticket(validated, run_id, step)  # type: ignore[arg-type]
            if tool_name == "search_history":
                return self._search_history(validated, run_id, step)  # type: ignore[arg-type]
            if tool_name == "find_user":
                return self._find_user(validated, run_id, step)  # type: ignore[arg-type]
            if tool_name == "get_ticket_events":
                return self._get_ticket_events(validated, run_id, step)  # type: ignore[arg-type]
            if tool_name == "summarize_tickets":
                return self._summarize_tickets(validated, user, session_id, run_id, step)  # type: ignore[arg-type]
            if tool_name == "create_ticket":
                return self._create_ticket(validated, user, run_id, step)  # type: ignore[arg-type]
            if tool_name == "transfer_ticket":
                return self._transfer_ticket(validated, user)  # type: ignore[arg-type]
            if tool_name == "close_ticket":
                return self._close_ticket(validated, user)  # type: ignore[arg-type]
        except AsyncTaskUnavailable:
            raise
        except Exception as exc:
            return ToolResult(ok=False, summary="工具执行失败", error=str(exc))
        return ToolResult(ok=False, summary="工具未实现", error=tool_name)

    def _query_tickets(
        self, args: QueryTicketsArgs, run_id: str, step: int
    ) -> ToolResult:
        tickets = db.query_tickets(
            assignee_id=args.assignee_id,
            status=args.status,
            keyword=args.keyword,
            time_range_days=args.time_range_days,
            limit=args.limit,
        )
        data_ref = tool_result_store.put(run_id, step, tickets)
        if not tickets:
            return ToolResult(
                ok=True,
                summary="没有找到符合条件的待处理工单",
                data_ref=data_ref,
                records=[],
                output=QueryTicketsOutput(records=[], total=0).model_dump(),
            )
        records = [_compact_ticket(ticket) for ticket in tickets[: args.limit]]
        output = QueryTicketsOutput(
            records=[TicketBrief(**record) for record in records],
            total=len(tickets),
        )
        return ToolResult(
            ok=True,
            summary="找到 {} 条工单，优先展示最近更新的 {} 条".format(
                len(tickets), len(records)
            ),
            data_ref=data_ref,
            records=records,
            output=output.model_dump(),
            meta={"total": len(tickets), "filters": args.model_dump()},
        )

    def _get_ticket(
        self, args: GetTicketArgs, run_id: str, step: int
    ) -> ToolResult:
        ticket = db.get_ticket(args.ticket_id)
        if not ticket:
            return ToolResult(
                ok=True,
                summary="未找到工单 {}".format(args.ticket_id),
                records=[],
                output=GetTicketOutput(ticket=None).model_dump(),
            )
        data_ref = tool_result_store.put(run_id, step, [ticket])
        compact = _compact_ticket(ticket)
        return ToolResult(
            ok=True,
            summary="已读取工单 {} 的详情".format(args.ticket_id),
            data_ref=data_ref,
            records=[compact],
            output=GetTicketOutput(ticket=TicketBrief(**compact)).model_dump(),
            meta={"total": 1},
        )

    def _search_history(
        self, args: SearchHistoryArgs, run_id: str, step: int
    ) -> ToolResult:
        retrieval: RetrievalResult = search_history(
            query=args.query,
            top_k=args.top_k,
            role=args.role,
            category=args.category,
        )
        data_ref = tool_result_store.put(run_id, step, retrieval.records)
        citations = [
            _history_citation(ticket) for ticket in retrieval.records[: args.top_k]
        ]
        if not retrieval.records:
            return ToolResult(
                ok=True,
                summary="没有检索到足够相似的历史处理记录",
                data_ref=data_ref,
                records=[],
                citations=[],
                output=SearchHistoryOutput(
                    records=[], mode=retrieval.mode
                ).model_dump(),
                meta={"mode": retrieval.mode, "total": 0},
            )
        if retrieval.quality == "weak":
            return ToolResult(
                ok=True,
                summary="检索结果质量不足，未将低置信记录作为最终依据",
                data_ref=data_ref,
                records=[],
                citations=[],
                output=SearchHistoryOutput(
                    records=[], mode=retrieval.mode
                ).model_dump(),
                meta={
                    "mode": retrieval.mode,
                    "total": 0,
                    "attempts": retrieval.attempts,
                    "quality": retrieval.quality,
                },
            )
        records = [
            {
                "id": ticket.get("id") or ticket.get("ticket_id"),
                "title": ticket.get("title"),
                "category": ticket.get("category"),
                "resolution": ticket.get("resolution"),
                "score": ticket.get("score"),
            }
            for ticket in retrieval.records
        ]
        output_records = [
            HistoryTicket(
                ticket_id=str(item.get("id") or item.get("ticket_id") or ""),
                title=str(item.get("title") or ""),
                category=item.get("category"),
                resolution=item.get("resolution"),
                score=float(item.get("score") or 0.0),
            )
            for item in records
        ]
        return ToolResult(
            ok=True,
            summary="检索到 {} 条历史处理记录，检索方式：{}".format(
                len(records), "Qdrant" if retrieval.mode == "qdrant" else "关键词"
            ),
            data_ref=data_ref,
            records=records,
            citations=citations,
            output=SearchHistoryOutput(
                records=output_records, mode=retrieval.mode
            ).model_dump(),
            meta={
                "mode": retrieval.mode,
                "total": len(records),
                "attempts": retrieval.attempts,
                "quality": retrieval.quality,
            },
        )

    def _find_user(
        self, args: FindUserArgs, run_id: str, step: int
    ) -> ToolResult:
        users = db.search_users(args.keyword, args.role, args.limit)
        data_ref = tool_result_store.put(run_id, step, users)
        if not users:
            return ToolResult(
                ok=True,
                summary="没有找到匹配的成员",
                data_ref=data_ref,
                records=[],
                output=FindUserOutput(users=[], total=0).model_dump(),
                meta={"total": 0, "keyword": args.keyword},
            )
        briefs = [
            UserBrief(
                id=str(user.get("id") or ""),
                name=str(user.get("name") or ""),
                role=user.get("role"),
                department=user.get("department"),
            )
            for user in users[: args.limit]
        ]
        return ToolResult(
            ok=True,
            summary="找到 {} 位成员：{}".format(
                len(briefs), "、".join(brief.name for brief in briefs)
            ),
            data_ref=data_ref,
            records=[brief.model_dump() for brief in briefs],
            output=FindUserOutput(users=briefs, total=len(users)).model_dump(),
            meta={"total": len(users), "keyword": args.keyword},
        )

    def _get_ticket_events(
        self, args: GetTicketEventsArgs, run_id: str, step: int
    ) -> ToolResult:
        ticket = db.get_ticket(args.ticket_id)
        if not ticket:
            return ToolResult(
                ok=True,
                summary="未找到工单 {}".format(args.ticket_id),
                records=[],
                output=GetTicketEventsOutput(
                    ticket_id=args.ticket_id, events=[], total=0, found=False
                ).model_dump(),
            )
        events = db.list_ticket_events(args.ticket_id)
        data_ref = tool_result_store.put(run_id, step, events)
        briefs = [
            TicketEventBrief(
                event_type=str(event.get("event_type") or ""),
                operator_id=str(event.get("operator_id") or ""),
                created_at=str(event.get("created_at") or ""),
                payload=event.get("payload") or {},
            )
            for event in events
        ]
        return ToolResult(
            ok=True,
            summary="工单 {} 共 {} 条处理记录".format(
                args.ticket_id, len(briefs)
            ),
            data_ref=data_ref,
            records=[brief.model_dump() for brief in briefs],
            output=GetTicketEventsOutput(
                ticket_id=args.ticket_id, events=briefs, total=len(briefs)
            ).model_dump(),
            meta={"total": len(briefs)},
        )

    def _summarize_tickets(
        self,
        args: SummarizeTicketsArgs,
        user: User,
        session_id: str,
        run_id: str,
        step: int,
    ) -> ToolResult:
        from app.tasks import review_tickets_task

        task_id = "task-{}".format(uuid.uuid4().hex[:12])
        assignee_id = args.assignee_id or user.id
        start_date = _normalize_date_bound(args.start_date, end=False)
        end_date = _normalize_date_bound(args.end_date, end=True)
        try:
            task_store.create(
                task_id,
                {
                    "run_id": run_id,
                    "session_id": session_id,
                    "user_id": user.id,
                    "assignee_id": assignee_id,
                    "start_date": start_date,
                    "end_date": end_date,
                },
            )
            review_tickets_task.apply_async(
                args=[
                    task_id,
                    user.id,
                    assignee_id,
                    start_date,
                    end_date,
                ],
                task_id=task_id,
            )
        except TaskStoreUnavailable as exc:
            raise AsyncTaskUnavailable(
                "异步复盘服务不可用，请确认 Redis 与 Celery Worker 已启动"
            ) from exc
        except Exception as exc:  # noqa: BLE001 - 投递失败即明确报错
            try:
                task_store.update(
                    task_id,
                    status="failed",
                    phase="done",
                    error=str(exc)[:500],
                    finished_at=utc_now(),
                )
            except TaskStoreUnavailable:
                pass
            raise AsyncTaskUnavailable("异步复盘任务提交失败") from exc

        return ToolResult(
            ok=True,
            summary="复盘任务已提交（{}），完成后会在对话中展示报告。".format(
                task_id
            ),
            output=SummarizeTicketsOutput(
                task_id=task_id, status="queued", phase="queued"
            ).model_dump(),
            meta={
                "async_task": True,
                "task_id": task_id,
                "status": "queued",
                "phase": "queued",
            },
        )

    def _create_ticket(
        self, args: CreateTicketArgs, user: User, run_id: str, step: int
    ) -> ToolResult:
        if args.assignee_id:
            assignee = db.get_user(args.assignee_id)
            if not assignee:
                return ToolResult(
                    ok=False,
                    summary="指定的处理人不存在",
                    error="assignee_not_found",
                    retryable=False,
                )
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        ticket_id = db.next_ticket_id()
        values = {
            "id": ticket_id,
            "title": args.title,
            "description": args.description,
            "status": "open" if args.assignee_id else "pending_assignment",
            "priority": args.priority,
            "creator_id": user.id,
            "assignee_id": args.assignee_id,
            "role": "developer",
            "category": args.category or "未分类",
            "resolution": None,
            "created_at": now,
            "updated_at": now,
        }
        ticket = db.insert_ticket(values)
        db.add_ticket_event(
            ticket_id,
            "created",
            user.id,
            {"assignee_id": args.assignee_id, "priority": args.priority},
        )
        data_ref = tool_result_store.put(run_id, step, [ticket])
        summary = "已创建工单 {}，当前状态：{}".format(
            ticket_id,
            "待分派" if not args.assignee_id else "处理中",
        )
        return ToolResult(
            ok=True,
            summary=summary,
            data_ref=data_ref,
            records=[_compact_ticket(ticket)],
            output=WriteTicketOutput(
                ok=True, message=summary, ticket_id=ticket_id
            ).model_dump(),
            meta={"total": 1},
        )

    def _transfer_ticket(
        self, args: TransferTicketArgs, user: User
    ) -> ToolResult:
        ticket = db.get_ticket(args.ticket_id)
        if not ticket:
            return ToolResult(
                ok=False,
                summary="工单 {} 不存在".format(args.ticket_id),
                error="ticket_not_found",
                retryable=False,
            )
        target = db.get_user(args.target_user_id)
        if not target:
            return ToolResult(
                ok=False,
                summary="目标处理人不存在",
                error="target_not_found",
                retryable=False,
            )
        updated = db.update_ticket_fields(
            args.ticket_id,
            {
                "assignee_id": args.target_user_id,
                "status": "open",
                "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            },
        )
        db.add_ticket_event(
            args.ticket_id,
            "transferred",
            user.id,
            {
                "from_user_id": ticket.get("assignee_id"),
                "to_user_id": args.target_user_id,
                "reason": args.reason,
            },
        )
        summary = "工单 {} 已转交给 {}，原因：{}".format(
            args.ticket_id, target["name"], args.reason
        )
        return ToolResult(
            ok=True,
            summary=summary,
            records=[_compact_ticket(updated)],
            output=WriteTicketOutput(
                ok=True, message=summary, ticket_id=args.ticket_id
            ).model_dump(),
            meta={"total": 1},
        )

    def _close_ticket(self, args: CloseTicketArgs, user: User) -> ToolResult:
        ticket = db.get_ticket(args.ticket_id)
        if not ticket:
            return ToolResult(
                ok=False,
                summary="工单 {} 不存在".format(args.ticket_id),
                error="ticket_not_found",
                retryable=False,
            )
        updated = db.update_ticket_fields(
            args.ticket_id,
            {
                "status": "closed",
                "resolution": args.resolution,
                "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            },
        )
        db.add_ticket_event(
            args.ticket_id,
            "closed",
            user.id,
            {"resolution": args.resolution},
        )
        summary = "工单 {} 已完结，解决方案已记录".format(args.ticket_id)
        return ToolResult(
            ok=True,
            summary=summary,
            records=[_compact_ticket(updated)],
            output=WriteTicketOutput(
                ok=True, message=summary, ticket_id=args.ticket_id
            ).model_dump(),
            meta={"total": 1},
        )


tool_service = TicketToolService()

