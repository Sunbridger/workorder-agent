import logging
from collections import Counter
from datetime import datetime
from typing import Any, Dict, List, Optional

from app import db
from app.celery_app import celery_app
from app.llm import llm_client
from app.task_store import TaskStoreUnavailable, task_store, utc_now


logger = logging.getLogger(__name__)

REVIEW_TICKET_LIMIT = 20


def _parse_datetime(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def _build_stats(tickets: List[Dict[str, Any]]) -> Dict[str, Any]:
    priority_counter = Counter(ticket.get("priority") for ticket in tickets)
    category_counter = Counter(ticket.get("category") for ticket in tickets)
    durations = []
    for ticket in tickets:
        created = _parse_datetime(ticket.get("created_at"))
        updated = _parse_datetime(ticket.get("updated_at"))
        if created and updated and updated >= created:
            durations.append((updated - created).total_seconds() / 3600)
    avg_close_hours = (
        round(sum(durations) / len(durations), 1) if durations else None
    )
    return {
        "total": len(tickets),
        "priority": {
            key: count for key, count in priority_counter.items() if key
        },
        "category": {
            key or "未分类": count for key, count in category_counter.items()
        },
        "avg_close_hours": avg_close_hours,
    }


def _review_ticket_view(ticket: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": ticket.get("id"),
        "title": ticket.get("title"),
        "priority": ticket.get("priority"),
        "category": ticket.get("category"),
        "updated_at": ticket.get("updated_at"),
        "resolution": ticket.get("resolution"),
    }


def _rule_report(
    tickets: List[Dict[str, Any]],
    stats: Dict[str, Any],
    start_date: Optional[str],
    end_date: Optional[str],
) -> Dict[str, Any]:
    total = stats["total"]
    category = stats.get("category") or {}
    priority = stats.get("priority") or {}
    top_categories = sorted(category.items(), key=lambda item: item[1], reverse=True)
    high_priority = int(priority.get("high", 0)) + int(priority.get("urgent", 0))

    if total:
        top_text = "、".join(
            "{} {} 条".format(name, count) for name, count in top_categories[:3]
        )
        summary = "指定时间范围内共完结 {} 条工单".format(total)
        if top_text:
            summary += "，主要分类为{}".format(top_text)
        if stats.get("avg_close_hours") is not None:
            summary += "，平均处理时长约 {} 小时".format(
                stats["avg_close_hours"]
            )
        summary += "。"
        highlights = [
            "{} 类问题 {} 条".format(name, count)
            for name, count in top_categories[:3]
        ]
        risks = (
            ["高优先级工单 {} 条，建议优先复盘处理过程".format(high_priority)]
            if high_priority
            else ["暂无高优先级完结工单"]
        )
        suggestions = [
            "将高频分类的排查步骤沉淀为知识条目",
            "检查同类问题是否仍集中在相同模块",
        ]
    else:
        summary = "指定时间范围内没有已完结工单，暂无可复盘的记录。"
        highlights = []
        risks = ["无完结工单，可能是时间范围过窄或数据尚未同步"]
        suggestions = ["扩大时间范围后再次发起复盘"]

    return {
        "summary": summary,
        "highlights": highlights,
        "risks": risks,
        "suggestions": suggestions,
        "source": "rule",
        "stats": stats,
        "tickets": [_review_ticket_view(ticket) for ticket in tickets[:10]],
    }


def collect_review_tickets(
    user_id: str,
    assignee_id: Optional[str],
    start_date: Optional[str],
    end_date: Optional[str],
) -> List[Dict[str, Any]]:
    return db.summarize_tickets(
        assignee_id=assignee_id or user_id,
        start_date=start_date,
        end_date=end_date,
    )


def compose_review_report(
    tickets: List[Dict[str, Any]],
    stats: Dict[str, Any],
    start_date: Optional[str],
    end_date: Optional[str],
) -> Dict[str, Any]:
    llm_report = llm_client.generate_review(
        [_review_ticket_view(ticket) for ticket in tickets[:REVIEW_TICKET_LIMIT]],
        stats,
        start_date=start_date,
        end_date=end_date,
    )
    if not llm_report:
        return _rule_report(tickets, stats, start_date, end_date)
    return {
        "summary": llm_report["summary"],
        "highlights": llm_report.get("highlights", []),
        "risks": llm_report.get("risks", []),
        "suggestions": llm_report.get("suggestions", []),
        "source": "llm",
        "stats": stats,
        "tickets": [_review_ticket_view(ticket) for ticket in tickets[:10]],
    }


@celery_app.task(bind=True, name="app.tasks.review_tickets")
def review_tickets_task(
    self,
    task_id: str,
    user_id: str,
    assignee_id: Optional[str] = None,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
) -> None:
    try:
        task_store.update(
            task_id,
            status="running",
            phase="querying",
            started_at=utc_now(),
        )
        tickets = collect_review_tickets(
            user_id=user_id,
            assignee_id=assignee_id,
            start_date=start_date,
            end_date=end_date,
        )
        stats = _build_stats(tickets)
        # 查询与统计很快，进入 LLM 前切换阶段，让前端能看到真实进度。
        task_store.update(task_id, phase="analyzing")
        report = compose_review_report(
            tickets=tickets,
            stats=stats,
            start_date=start_date,
            end_date=end_date,
        )
        task_store.update(
            task_id,
            status="succeeded",
            phase="done",
            result=report,
            finished_at=utc_now(),
        )
        logger.info("review task %s succeeded", task_id)
    except TaskStoreUnavailable:
        logger.exception("review task %s lost task store", task_id)
    except Exception as exc:  # noqa: BLE001 - Worker 吞掉异常并写失败状态
        logger.exception("review task %s failed", task_id)
        try:
            task_store.update(
                task_id,
                status="failed",
                phase="done",
                error=str(exc)[:500] or exc.__class__.__name__,
                finished_at=utc_now(),
            )
        except TaskStoreUnavailable:
            logger.exception("review task %s could not record failure", task_id)
