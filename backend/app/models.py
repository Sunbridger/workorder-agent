from typing import Any, Dict, List, Literal, Optional, Union

from pydantic import BaseModel, Field
from typing_extensions import Annotated


TaskType = Literal[
    "knowledge_search",
    "single_tool",
    "multi_step",
    "clarify",
    "unsupported",
]


class PlannedToolCall(BaseModel):
    tool: str
    arguments: Dict[str, Any] = Field(default_factory=dict)


class RouteDecision(BaseModel):
    intent: TaskType
    confidence: float = 0.5
    tool: Optional[str] = None
    tool_arguments: Dict[str, Any] = Field(default_factory=dict)
    steps: List[PlannedToolCall] = Field(default_factory=list)
    missing_slots: List[str] = Field(default_factory=list)
    source: str = "llm"
    reason: str = ""
    pending_decision: Optional[Literal["confirm", "cancel"]] = None
    pending_action_id: Optional[str] = None


Intent = TaskType


class ErrorPolicy(BaseModel):
    action: Literal["retry", "skip", "explain", "fail"] = "explain"
    retry_count: int = 0
    retry_delay_seconds: float = 0.5
    backoff: Literal["fixed", "exponential"] = "exponential"
    on_exhausted: Literal["explain", "skip", "fail"] = "explain"


class ArgLiteral(BaseModel):
    kind: Literal["literal"] = Field(description="固定为 literal")
    value: Any = Field(default=None, description="用户或系统提供的静态值")


class ArgRef(BaseModel):
    kind: Literal["ref"] = Field(description="固定为 ref")
    step: str = Field(description="来源步骤 id，例如 s0")
    path: str = Field(
        description="来源输出字段路径，例如 records[0].id；不要写 records.0.id"
    )
    select: Literal["unique", "first", "all"] = Field(
        default="unique",
        description="unique 要求恰好一条；first 取第一条；all 返回列表",
    )


Arg = Annotated[Union[ArgLiteral, ArgRef], Field(discriminator="kind")]


class PlanStep(BaseModel):
    id: str
    tool: str
    args: Dict[str, Arg] = Field(default_factory=dict)
    description: str = ""
    error_policy: Optional[ErrorPolicy] = None


class Plan(BaseModel):
    goal: str
    steps: List[PlanStep] = Field(default_factory=list)


class PlannerOutput(BaseModel):
    kind: Literal["plan", "clarify", "unsupported"] = "plan"
    plan: Optional[Plan] = None
    question: Optional[str] = None
    missing_slots: List[str] = Field(default_factory=list)
    reason: str = ""


class TicketBrief(BaseModel):
    id: str
    title: str
    status: str = ""
    priority: Optional[str] = None
    category: Optional[str] = None
    assignee_id: Optional[str] = None
    updated_at: str = ""


class QueryTicketsOutput(BaseModel):
    records: List[TicketBrief] = Field(default_factory=list)
    total: int = 0


class GetTicketOutput(BaseModel):
    ticket: Optional[TicketBrief] = None


class HistoryTicket(BaseModel):
    ticket_id: str
    title: str = ""
    category: Optional[str] = None
    resolution: Optional[str] = None
    score: float = 0.0


class SearchHistoryOutput(BaseModel):
    records: List[HistoryTicket] = Field(default_factory=list)
    mode: str = "keyword"


class UserBrief(BaseModel):
    id: str
    name: str = ""
    role: Optional[str] = None
    department: Optional[str] = None


class FindUserOutput(BaseModel):
    users: List[UserBrief] = Field(default_factory=list)
    total: int = 0


class TicketEventBrief(BaseModel):
    event_type: str = ""
    operator_id: str = ""
    created_at: str = ""
    payload: Dict[str, Any] = Field(default_factory=dict)


class GetTicketEventsOutput(BaseModel):
    ticket_id: str = ""
    events: List[TicketEventBrief] = Field(default_factory=list)
    total: int = 0
    found: bool = True


class SummarizeTicketsOutput(BaseModel):
    task_id: str
    status: str = "queued"
    phase: str = "queued"


class WriteTicketOutput(BaseModel):
    ok: bool = True
    message: str = ""
    ticket_id: Optional[str] = None


class Observation(BaseModel):
    step_id: str
    tool: str
    summary: str = ""
    output: Dict[str, Any] = Field(default_factory=dict)
    data_ref: Optional[str] = None
    citations: List[Dict[str, Any]] = Field(default_factory=list)
    ok: bool = True
    skipped: bool = False
    retry_attempt: int = 0
    error: Optional[str] = None


class ResumeInfo(BaseModel):
    from_step: str
    cursor: int
    resolved_args: Dict[str, Any] = Field(default_factory=dict)
    attempt: int = 1
    retry_attempts: int = 0
    error_code: Optional[str] = None
    created_at: str = ""


class RunState(BaseModel):
    schema_version: int = 1
    version: int = 0

    run_id: str
    session_id: str
    user_id: str
    status: Literal[
        "running",
        "paused",
        "need_confirmation",
        "need_clarification",
        "completed",
        "failed",
        "cancelled",
    ] = "running"

    plan: Plan
    plan_version: int = 1
    cursor: int = 0
    step_status: Dict[str, str] = Field(default_factory=dict)

    slots: Dict[str, Any] = Field(default_factory=dict)
    observations: List[Observation] = Field(default_factory=list)
    resolution_log: List[Dict[str, Any]] = Field(default_factory=list)

    tool_calls: int = 0
    replans: int = 0
    attempt: int = 1
    step_retries: Dict[str, int] = Field(default_factory=dict)
    resume: Optional[ResumeInfo] = None
    last_error: Optional[Dict[str, Any]] = None

    pending_action_id: Optional[str] = None
    frozen_args: Optional[Dict[str, Any]] = None


class ErrorExplanationRequest(BaseModel):
    user_message: str
    stage: Literal[
        "plan_validation",
        "preflight",
        "ref_resolution",
        "tool_execution",
    ]
    tool: Optional[str] = None
    step_id: Optional[str] = None
    arguments: Optional[Dict[str, Any]] = None
    resolved_arguments: Optional[Dict[str, Any]] = None
    tool_input_schema: Optional[Dict[str, Any]] = None
    raw_error: str
    error_code: Optional[str] = None
    retry_attempts: int = 0
    policy_action: Optional[str] = None
    candidates: List[Any] = Field(default_factory=list)
    observations_summary: List[Dict[str, Any]] = Field(default_factory=list)


class ErrorExplanation(BaseModel):
    message: str
    expects_user_input: bool = True


class ResumeIntent(BaseModel):
    is_resume: bool = False
    confidence: float = 0.0
    reason: str = ""


class User(BaseModel):
    id: str
    name: str
    role: Literal["developer", "support"]
    department: str
    active: bool = True


class NextAction(BaseModel):
    kind: Literal["call_tool", "ask_clarify", "request_confirmation", "final"]
    tool: Optional[str] = None
    arguments: Dict[str, Any] = Field(default_factory=dict)
    question: Optional[str] = None
    reason: str = ""


class ToolResult(BaseModel):
    ok: bool
    summary: str
    data_ref: Optional[str] = None
    records: List[Dict[str, Any]] = Field(default_factory=list)
    citations: List[Dict[str, Any]] = Field(default_factory=list)
    meta: Dict[str, Any] = Field(default_factory=dict)
    error: Optional[str] = None
    retryable: bool = True
    output: Optional[Dict[str, Any]] = None


class TraceStep(BaseModel):
    id: str
    node: str
    title: str
    status: Literal["done", "active", "warning", "error"] = "done"
    detail: str = ""
    tool: Optional[str] = None
    arguments: Dict[str, Any] = Field(default_factory=dict)
    step_id: Optional[str] = None
    plan_version: int = 1
    attempt: int = 1
    resume_from_step: Optional[str] = None
    policy_action: Optional[str] = None
    retry_attempt: int = 0
    skipped: bool = False
    ref: Optional[str] = None
    resolved_value: Any = None
    duration_ms: int = 0
    meta: Dict[str, Any] = Field(default_factory=dict)


class ClarificationField(BaseModel):
    key: str
    label: str
    placeholder: str = ""
    required: bool = True


class ClarificationCandidate(BaseModel):
    value: Any
    label: str = ""


class Clarification(BaseModel):
    question: str
    fields: List[ClarificationField] = Field(default_factory=list)
    missing_slots: List[str] = Field(default_factory=list)
    candidates: List[ClarificationCandidate] = Field(default_factory=list)
    source_step: Optional[str] = None
    source_message: Optional[str] = None


class PendingActionView(BaseModel):
    action_id: str
    tool: str
    arguments: Dict[str, Any]
    title: str
    warning: str
    expires_at: str
    confirm_label: str = "确认操作"
    cancel_label: str = "取消操作"


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    session_id: str = "demo-session"
    user_id: str = "u-dev-1"
    action_id: Optional[str] = None
    action_decision: Optional[Literal["confirm", "cancel"]] = None


class ResumeRequest(BaseModel):
    session_id: str = "demo-session"
    user_id: str = "u-dev-1"


class AsyncTaskView(BaseModel):
    task_id: str
    status: Literal["queued", "running", "succeeded", "failed"] = "queued"
    phase: Literal["queued", "querying", "analyzing", "done"] = "queued"


class ReviewStats(BaseModel):
    total: int = 0
    priority: Dict[str, int] = Field(default_factory=dict)
    category: Dict[str, int] = Field(default_factory=dict)
    avg_close_hours: Optional[float] = None


class ReviewTicket(BaseModel):
    id: str
    title: str = ""
    priority: Optional[str] = None
    category: Optional[str] = None
    updated_at: Optional[str] = None
    resolution: Optional[str] = None


class ReviewResult(BaseModel):
    summary: str
    highlights: List[str] = Field(default_factory=list)
    risks: List[str] = Field(default_factory=list)
    suggestions: List[str] = Field(default_factory=list)
    source: Literal["llm", "rule"] = "rule"
    stats: ReviewStats = Field(default_factory=ReviewStats)
    tickets: List[ReviewTicket] = Field(default_factory=list)


class TaskStatusResponse(AsyncTaskView):
    submitted_at: Optional[str] = None
    started_at: Optional[str] = None
    finished_at: Optional[str] = None
    result: Optional[ReviewResult] = None
    error: Optional[str] = None


class ChatResponse(BaseModel):
    run_id: str
    status: Literal[
        "running",
        "paused",
        "need_clarification",
        "need_confirmation",
        "completed",
        "failed",
        "cancelled",
    ]
    answer: str
    intent: Intent
    user: User
    route: RouteDecision
    actions: List[TraceStep] = Field(default_factory=list)
    citations: List[Dict[str, Any]] = Field(default_factory=list)
    clarification: Optional[Clarification] = None
    pending_action: Optional[PendingActionView] = None
    async_task: Optional[AsyncTaskView] = None
    plan: Optional[Plan] = None
    resume_from_step: Optional[str] = None
    attempt: int = 1


class RunDetail(BaseModel):
    run_id: str
    session_id: str
    user_id: str
    message: str
    response: ChatResponse
    created_at: str


class IngestResponse(BaseModel):
    ok: bool
    mode: str
    count: int
    message: str


class QueryTicketsArgs(BaseModel):
    assignee_id: Optional[str] = None
    status: Optional[str] = None
    keyword: Optional[str] = None
    time_range_days: Optional[int] = None
    limit: int = 10


class GetTicketArgs(BaseModel):
    ticket_id: str


class SearchHistoryArgs(BaseModel):
    query: str
    top_k: int = 5
    role: Optional[str] = None
    category: Optional[str] = None


class SummarizeTicketsArgs(BaseModel):
    assignee_id: Optional[str] = None
    start_date: Optional[str] = None
    end_date: Optional[str] = None


class CreateTicketArgs(BaseModel):
    title: str
    description: str
    priority: Literal["low", "medium", "high", "urgent"] = "medium"
    assignee_id: Optional[str] = None
    category: Optional[str] = None


class TransferTicketArgs(BaseModel):
    ticket_id: str
    target_user_id: str
    reason: str


class CloseTicketArgs(BaseModel):
    ticket_id: str
    resolution: str


class FindUserArgs(BaseModel):
    keyword: str
    role: Optional[Literal["developer", "support"]] = None
    limit: int = 3


class GetTicketEventsArgs(BaseModel):
    ticket_id: str

