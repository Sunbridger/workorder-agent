from celery import Celery
from celery.signals import heartbeat_sent, worker_shutdown

from app.config import settings
from app.task_store import task_store


celery_app = Celery(
    "workorder_agent",
    broker=settings.celery_broker,
    include=["app.tasks"],
)

celery_app.conf.update(
    task_ignore_result=True,
    task_publish_retry=False,
    broker_connection_timeout=2,
    broker_connection_retry_on_startup=True,
    worker_prefetch_multiplier=1,
    task_acks_late=False,
    # solo 池不支持 Celery 软/硬超时；任务耗时由 LLM HTTP 超时和前端轮询上限约束。
    enable_utc=True,
)


@heartbeat_sent.connect
def _record_worker_heartbeat(sender=None, **_: object) -> None:
    task_store.mark_worker_heartbeat(getattr(sender, "hostname", "celery-worker"))


@worker_shutdown.connect
def _clear_worker_heartbeat(**_: object) -> None:
    task_store.clear_worker_heartbeat()
