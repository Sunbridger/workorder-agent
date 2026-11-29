"""Hot run-state storage.

Redis holds in-flight orchestration state. MySQL checkpoints make paused runs
survivable across Redis loss / process restarts.
"""

import logging
import time
from typing import Dict, Optional

from app import db
from app.config import settings
from app.models import RunState


logger = logging.getLogger(__name__)


class RunStore:
    KEY_PREFIX = "agent:run:"

    def __init__(self) -> None:
        self._redis = None
        self._memory: Dict[str, Dict[str, Any]] = {}
        redis_url = settings.redis_url or settings.celery_broker
        if redis_url:
            try:
                import redis

                client = redis.Redis.from_url(
                    redis_url,
                    decode_responses=True,
                    socket_connect_timeout=1,
                    socket_timeout=2,
                )
                client.ping()
                self._redis = client
            except Exception:  # noqa: BLE001
                logger.warning("RunStore Redis unavailable; using memory fallback")
                self._redis = None

    def _key(self, run_id: str) -> str:
        return "{}{}".format(self.KEY_PREFIX, run_id)

    def create(self, state: RunState) -> None:
        state.version = 1
        self._write(state)
        self._checkpoint(state)

    def get(self, run_id: str) -> Optional[RunState]:
        state = self._read(run_id)
        if state is not None:
            return state
        checkpoint = db.get_run_checkpoint(run_id)
        if checkpoint:
            return RunState.model_validate(checkpoint["state"])
        return None

    def update(
        self,
        state: RunState,
        expected_version: int,
        checkpoint: bool = False,
    ) -> bool:
        current = self._read(state.run_id)
        if current is not None and current.version != expected_version:
            return False
        state.version = expected_version + 1
        self._write(state)
        if checkpoint:
            self._checkpoint(state)
        return True

    def delete(self, run_id: str) -> None:
        if self._redis is not None:
            try:
                self._redis.delete(self._key(run_id))
                return
            except Exception:  # noqa: BLE001
                self._redis = None
        self._memory.pop(run_id, None)

    def find_latest_paused(
        self, session_id: str, user_id: str
    ) -> Optional[RunState]:
        checkpoint = db.find_latest_paused_run(session_id, user_id)
        if not checkpoint:
            return None
        state = self.get(checkpoint["run_id"])
        if state is not None:
            return state if state.status == "paused" else None
        fallback = RunState.model_validate(checkpoint["state"])
        return fallback if fallback.status == "paused" else None

    def _write(self, state: RunState) -> None:
        payload = state.model_dump_json()
        if self._redis is not None:
            try:
                self._redis.setex(
                    self._key(state.run_id),
                    settings.run_state_ttl_seconds,
                    payload,
                )
                return
            except Exception:  # noqa: BLE001
                logger.warning("RunStore Redis write failed; using memory fallback")
                self._redis = None
        self._memory[state.run_id] = {
            "payload": payload,
            "expires_at": time.time() + settings.run_state_ttl_seconds,
        }

    def _read(self, run_id: str) -> Optional[RunState]:
        payload: Optional[str] = None
        if self._redis is not None:
            try:
                payload = self._redis.get(self._key(run_id))
            except Exception:  # noqa: BLE001
                logger.warning("RunStore Redis read failed; using memory fallback")
                self._redis = None
        if payload is None:
            item = self._memory.get(run_id)
            if item and item["expires_at"] > time.time():
                payload = item["payload"]
        if not payload:
            return None
        try:
            return RunState.model_validate_json(payload)
        except Exception:  # noqa: BLE001
            logger.exception("Invalid RunState payload for %s", run_id)
            return None

    @staticmethod
    def _checkpoint(state: RunState) -> None:
        db.save_run_checkpoint(state.model_dump(mode="json"))


run_store = RunStore()
