import json
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

from app.config import settings


class ToolResultStore:
    def __init__(self) -> None:
        self._memory: Dict[str, Dict[str, Any]] = {}
        self._redis = None
        if settings.redis_url:
            try:
                import redis

                self._redis = redis.Redis.from_url(
                    settings.redis_url, decode_responses=True
                )
                self._redis.ping()
            except Exception:
                self._redis = None

    def put(self, run_id: str, step: int, data: Any) -> str:
        ref = "agent:{}:tool:{}".format(run_id, step)
        serialized = json.dumps(data, ensure_ascii=False)
        if self._redis is not None:
            try:
                self._redis.setex(ref, timedelta(hours=1), serialized)
                return ref
            except Exception:
                self._redis = None
        self._memory[ref] = {
            "data": data,
            "expires_at": datetime.now(timezone.utc) + timedelta(hours=1),
        }
        return ref

    def get(self, ref: str) -> Optional[Any]:
        if self._redis is not None:
            try:
                value = self._redis.get(ref)
                return json.loads(value) if value else None
            except Exception:
                self._redis = None
        item = self._memory.get(ref)
        if not item:
            return None
        if item["expires_at"] < datetime.now(timezone.utc):
            self._memory.pop(ref, None)
            return None
        return item["data"]

    def get_slice(self, ref: str, fields: List[str]) -> List[Dict[str, Any]]:
        data = self.get(ref) or []
        if not isinstance(data, list):
            return []
        return [
            {field: item.get(field) for field in fields}
            for item in data
            if isinstance(item, dict)
        ]


tool_result_store = ToolResultStore()

