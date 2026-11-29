from contextlib import asynccontextmanager
from typing import Any, Dict, List

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware

from app import db
from app.config import settings
from app.agent import resume_agent_run, run_agent, seed_paused_run
from app.models import (
    ChatRequest,
    ChatResponse,
    IngestResponse,
    ResumeRequest,
    RunDetail,
    TaskStatusResponse,
    User,
)
from app.rag import ingest_history
from app.task_store import (
    AsyncTaskUnavailable,
    TaskStoreUnavailable,
    task_store,
)


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.init_db()
    yield


app = FastAPI(
    title=settings.app_name,
    version="0.1.0",
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/health")
def health() -> Dict[str, Any]:
    return {
        "ok": True,
        "llm_enabled": settings.llm_enabled,
        "qdrant_enabled": settings.qdrant_enabled,
        "redis_enabled": task_store.ping(),
        "celery_worker_online": task_store.worker_online(),
        "database": settings.mysql_dsn,
    }


@app.get("/api/users", response_model=List[User])
def users() -> List[User]:
    return [User(**item) for item in db.list_users()]


@app.post("/api/chat", response_model=ChatResponse)
def chat(request: ChatRequest) -> ChatResponse:
    try:
        return run_agent(request)
    except AsyncTaskUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/runs/{run_id}/resume", response_model=ChatResponse)
def resume_run(run_id: str, request: ResumeRequest) -> ChatResponse:
    try:
        return resume_agent_run(
            run_id=run_id,
            user_id=request.user_id,
            session_id=request.session_id,
        )
    except AsyncTaskUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/demo/pause", response_model=ChatResponse)
def demo_pause(request: ResumeRequest) -> ChatResponse:
    try:
        return seed_paused_run(
            session_id=request.session_id,
            user_id=request.user_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/api/tasks/{task_id}", response_model=TaskStatusResponse)
def task_status(task_id: str) -> TaskStatusResponse:
    try:
        stored = task_store.get(task_id)
    except TaskStoreUnavailable as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if not stored:
        raise HTTPException(status_code=404, detail="任务不存在或已过期")
    return TaskStatusResponse(**stored)


@app.get("/api/runs/{run_id}", response_model=RunDetail)
def run_detail(run_id: str) -> RunDetail:
    stored = db.get_run(run_id)
    if not stored:
        raise HTTPException(status_code=404, detail="运行记录不存在")
    return RunDetail(
        run_id=stored["run_id"],
        session_id=stored["session_id"],
        user_id=stored["user_id"],
        message=stored["message"],
        response=ChatResponse(**stored["response"]),
        created_at=stored["created_at"],
    )


@app.post("/api/ingest", response_model=IngestResponse)
def ingest() -> IngestResponse:
    result = ingest_history()
    return IngestResponse(**result)


@app.get("/")
def root() -> Dict[str, str]:
    return {
        "name": settings.app_name,
        "docs": "/docs",
        "health": "/health",
    }

