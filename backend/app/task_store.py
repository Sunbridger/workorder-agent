import json
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from app.config import settings


class TaskStoreUnavailable(RuntimeError):
    """Redis 不可用，异步任务无法提交或查询。"""


class AsyncTaskUnavailable(TaskStoreUnavailable):
    """异步任务提交失败，调用方应直接向用户报错。"""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class TaskStore:
    KEY_PREFIX = "agent:review:task:"
    WORKER_KEY = "agent:celery:worker:heartbeat"

    def __init__(self) -> None:
        self._client = None

    def _redis(self):
        if self._client is not None:
            return self._client
        try:
            import redis

            client = redis.Redis.from_url(
                settings.celery_broker,
                decode_responses=True,
                socket_connect_timeout=1,
                socket_timeout=2,
            )
            client.ping()
        except Exception as exc:  # noqa: BLE001 - 统一转成业务异常
            self._client = None
            raise TaskStoreUnavailable("任务状态存储不可用") from exc
        self._client = client
        return client

    def _drop(self) -> None:
        self._client = None

    def _key(self, task_id: str) -> str:
        return "{}{}".format(self.KEY_PREFIX, task_id)

    def create(self, task_id: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        client = self._redis()
        record = {
            "task_id": task_id,
            "status": "queued",
            "phase": "queued",
            "submitted_at": utc_now(),
            "started_at": None,
            "finished_at": None,
            "result": None,
            "error": None,
            **payload,
        }
        try:
            client.setex(
                self._key(task_id),
                settings.review_task_ttl_seconds,
                json.dumps(record, ensure_ascii=False),
            )
        except Exception as exc:  # noqa: BLE001
            self._drop()
            raise TaskStoreUnavailable("任务状态写入失败") from exc
        return record

    def update(self, task_id: str, **fields: Any) -> Optional[Dict[str, Any]]:
        client = self._redis()
        key = self._key(task_id)
        try:
            raw = client.get(key)
            if not raw:
                return None
            record = json.loads(raw)
            record.update(fields)
            client.setex(
                key,
                settings.review_task_ttl_seconds,
                json.dumps(record, ensure_ascii=False),
            )
            return record
        except Exception as exc:  # noqa: BLE001
            self._drop()
            raise TaskStoreUnavailable("任务状态更新失败") from exc

    def get(self, task_id: str) -> Optional[Dict[str, Any]]:
        client = self._redis()
        try:
            raw = client.get(self._key(task_id))
        except Exception as exc:  # noqa: BLE001
            self._drop()
            raise TaskStoreUnavailable("任务状态读取失败") from exc
        return json.loads(raw) if raw else None

    def ping(self) -> bool:
        try:
            self._redis().ping()
            return True
        except TaskStoreUnavailable:
            return False

    def worker_online(self) -> bool:
        try:
            return bool(self._redis().get(self.WORKER_KEY))
        except TaskStoreUnavailable:
            return False

    def mark_worker_heartbeat(self, hostname: str) -> None:
        try:
            self._redis().setex(self.WORKER_KEY, 60, hostname)
        except TaskStoreUnavailable:
            return

    def clear_worker_heartbeat(self) -> None:
        try:
            self._redis().delete(self.WORKER_KEY)
        except TaskStoreUnavailable:
            return


task_store = TaskStore()
