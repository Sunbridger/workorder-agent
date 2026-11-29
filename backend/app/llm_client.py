"""OpenAI-compatible transport and structured LLM calls.

The project talks to SiliconFlow through its OpenAI-compatible endpoint.
OpenAI SDK owns transport concerns; Instructor owns schema validation and
retry on malformed structured output.
"""

import json
import logging
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, Field

from app.config import settings
from app.models import (
    ErrorExplanation,
    ErrorExplanationRequest,
    PlannerOutput,
    ResumeIntent,
)

try:  # pragma: no cover - import availability is environment dependent
    from openai import OpenAI
except Exception:  # noqa: BLE001
    OpenAI = None  # type: ignore[assignment]

try:  # pragma: no cover
    import instructor
except Exception:  # noqa: BLE001
    instructor = None  # type: ignore[assignment]


logger = logging.getLogger(__name__)


class SummaryOutput(BaseModel):
    summary: str = ""


class ReviewOutput(BaseModel):
    summary: str = ""
    highlights: List[str] = Field(default_factory=list)
    risks: List[str] = Field(default_factory=list)
    suggestions: List[str] = Field(default_factory=list)


class RewriteOutput(BaseModel):
    query: str = ""


class LLMClient:
    def __init__(self) -> None:
        self.enabled = bool(
            settings.llm_enabled
            and OpenAI is not None
            and instructor is not None
        )
        self._client = None
        if not self.enabled:
            return
        try:
            raw_client = OpenAI(
                base_url=settings.llm_base_url,
                api_key=settings.llm_api_key,
                timeout=60.0,
                max_retries=3,
            )
            mode = getattr(instructor.Mode, "TOOLS", None)
            if mode is not None:
                self._client = instructor.from_openai(raw_client, mode=mode)
            else:
                self._client = instructor.from_openai(raw_client)
        except Exception:  # noqa: BLE001
            logger.exception("Failed to initialize LLM client")
            self.enabled = False
            self._client = None

    def _create(
        self,
        response_model: Any,
        system_prompt: str,
        payload: Dict[str, Any],
        model: Optional[str] = None,
        max_tokens: int = 1200,
        timeout: float = 60.0,
        max_retries: int = 2,
        temperature: Optional[float] = None,
    ) -> Optional[Any]:
        if not self.enabled or self._client is None:
            return None
        try:
            kwargs: Dict[str, Any] = {
                "model": model or settings.llm_model,
                "response_model": response_model,
                "max_retries": max_retries,
                "max_tokens": max_tokens,
                "timeout": timeout,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {
                        "role": "user",
                        "content": json.dumps(payload, ensure_ascii=False),
                    },
                ],
            }
            if temperature is not None:
                kwargs["temperature"] = temperature
            return self._client.chat.completions.create(**kwargs)
        except Exception:  # noqa: BLE001
            logger.exception("Structured LLM call failed: %s", response_model)
            return None

    def plan(
        self,
        message: str,
        user: Dict[str, Any],
        session_context: Dict[str, Any],
        available_tools: List[Dict[str, Any]],
        user_directory: List[Dict[str, Any]],
    ) -> Optional[PlannerOutput]:
        return self._create(
            # 这个参数是一个 Pydantic 模型类，表示 LLM 返回的计划输出的结构。
            PlannerOutput,
            # 这个参数是一个字符串，表示系统提示，告诉 LLM 它的角色和任务。
            PLANNER_PROMPT,
            # 这个参数是一个字典，包含了用户消息、用户信息、会话上下文、可用工具和用户目录等信息，作为 LLM 的输入。
            {
                "message": message,
                "user": user,
                "previous_context": session_context,
                "available_tools": available_tools,
                "user_directory": user_directory,
            },
            # 这个参数表示 LLM 返回的计划输出的最大长度，单位是 token。
            max_tokens=2200,
            timeout=90.0,
            temperature=0.0,
        )

    def summarize_context(
        self,
        existing_summary: str,
        messages: List[Dict[str, Any]],
        active_task: Dict[str, Any],
    ) -> Optional[str]:
        result = self._create(
            SummaryOutput,
            SUMMARY_PROMPT,
            {
                "existing_summary": existing_summary,
                "new_messages": messages,
                "active_task": active_task,
            },
            model=settings.summary_model,
            max_tokens=500,
        )
        if not result or not result.summary:
            return None
        return str(result.summary).strip()[: settings.summary_target_chars]

    def generate_review(
        self,
        tickets: List[Dict[str, Any]],
        stats: Dict[str, Any],
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        result = self._create(
            ReviewOutput,
            REVIEW_PROMPT,
            {
                "start_date": start_date,
                "end_date": end_date,
                "stats": stats,
                "tickets": tickets,
            },
            max_tokens=1200,
            timeout=120.0,
        )
        if not result or not result.summary.strip():
            return None
        return {
            "summary": result.summary.strip()[:800],
            "highlights": [item for item in result.highlights if item][:4],
            "risks": [item for item in result.risks if item][:3],
            "suggestions": [item for item in result.suggestions if item][:4],
        }

    def rewrite_query(self, query: str) -> Optional[str]:
        result = self._create(
            RewriteOutput,
            REWRITE_PROMPT,
            {"query": query},
            max_tokens=300,
        )
        if not result or not result.query.strip():
            return None
        return result.query.strip()

    def explain_error(
        self, request: ErrorExplanationRequest
    ) -> Optional[ErrorExplanation]:
        return self._create(
            ErrorExplanation,
            ERROR_EXPLAINER_PROMPT,
            request.model_dump(mode="json"),
            model=settings.summary_model,
            max_tokens=500,
            timeout=45.0,
            temperature=0.0,
        )

    def detect_resume_intent(
        self,
        message: str,
        recent_messages: List[Dict[str, Any]],
        paused_run: Dict[str, Any],
    ) -> Optional[ResumeIntent]:
        return self._create(
            ResumeIntent,
            RESUME_INTENT_PROMPT,
            {
                "message": message,
                "recent_messages": recent_messages,
                "paused_run": paused_run,
            },
            model=settings.resume_model,
            max_tokens=120,
            timeout=20.0,
            max_retries=1,
            temperature=0.0,
        )


PLANNER_PROMPT = """
你是工单系统的计划器。只输出计划，不执行工具，不要解释。
你可以生成任意数量的步骤，但必须遵守：
- 只能使用 available_tools 中的工具；
- 每个步骤有唯一 id；
- args 的 key 必须严格来自该工具 input_schema 的 properties，不要添加 schema 之外的参数；
- 不要输出 error_policy，错误策略由系统按工具配置；
- 静态参数用 {"kind":"literal","value":...}；
- 依赖前一步结果的参数用 {"kind":"ref","step":"步骤id","path":"输出字段路径","select":"unique|first|all"}；
- select 只能出现在 ArgRef 内部，不能作为工具参数；
- path 必须来自来源工具的 output_schema，例如 records[0].id；
- 不支持 records.0.id 这类路径写法，请使用 records[0].id；
- 不允许引用写操作步骤的输出；
- 写操作最多一个，必须是最后一步；
- 用户没有提供的必填参数，不要编造 literal，也不要用 ref 代替；输出 kind="clarify"，在 missing_slots 中列出字段；
- reason、title、description、resolution 这类自由文本参数必须来自用户原话或用户明确同意；
- 无法生成合法计划时输出 kind="clarify" 或 kind="unsupported"；
- clarify 时给出 question 和 missing_slots。
输出 PlannerOutput：kind、plan、question、missing_slots、reason。

正确示例（查询支付工单后把第一条转给张明）：
{
  "kind": "plan",
  "plan": {
    "goal": "把第一条支付工单转给张明",
    "steps": [
      {
        "id": "s0",
        "tool": "query_tickets",
        "args": {
          "keyword": {"kind": "literal", "value": "支付"}
        }
      },
      {
        "id": "s1",
        "tool": "transfer_ticket",
        "args": {
          "ticket_id": {"kind": "ref", "step": "s0", "path": "records[0].id", "select": "unique"},
          "target_user_id": {"kind": "literal", "value": "u-dev-2"},
          "reason": {"kind": "literal", "value": "让支付组继续跟进"}
        }
      }
    ]
  },
  "reason": "先查询支付工单，再转交第一条"
}

缺少必填参数时的正确示例（用户没有说转交原因）：
{
  "kind": "clarify",
  "plan": {
    "goal": "把 WO-1001 转给张明",
    "steps": [
      {
        "id": "s0",
        "tool": "transfer_ticket",
        "args": {
          "ticket_id": {"kind": "literal", "value": "WO-1001"},
          "target_user_id": {"kind": "literal", "value": "u-dev-2"}
        }
      }
    ]
  },
  "question": "还需要补充：转交原因。",
  "missing_slots": ["reason"],
  "reason": "transfer_ticket 缺少用户提供的 reason，不能编造"
}
""".strip()


SUMMARY_PROMPT = """
你是工单 Agent 的对话上下文压缩器。只输出 JSON，字段为 summary。
把已有摘要和新增历史合并成一段简洁中文摘要，最多 800 个汉字。
必须保留：用户当前目标、已确认的工单号/分类/用户/时间范围、已执行的查询或写操作、
待确认动作、尚未解决的问题。不要保留寒暄、重复措辞和完整回答原文。
""".strip()


REVIEW_PROMPT = """
你是研发工单复盘分析师。只输出 JSON。
根据完结工单和统计数据生成复盘报告，字段：
- summary：一段中文总结，说明时间范围、完结数量、主要问题分布和处理效率。
- highlights：字符串数组，2 到 4 条关键发现。
- risks：字符串数组，1 到 3 条风险或重复问题提示。
- suggestions：字符串数组，2 到 4 条可执行的改进建议。
不要编造统计中不存在的数据，不要输出工单原文以外的用户隐私信息。
""".strip()


REWRITE_PROMPT = """
你是历史工单检索 Query 改写器。只输出 JSON，字段为 query。
保留业务实体和故障现象，去掉客套、角色和“怎么处理”等泛化表达。
""".strip()


ERROR_EXPLAINER_PROMPT = """
你是工单 Agent 的错误解释器。你的唯一任务是根据工具、参数和错误，
向用户说明发生了什么、哪里不对、可以怎么修正。

约束：
- 只解释错误，不尝试修复；
- 不编造工单号、用户 ID、参数值；
- 如果已经自动重试过，说明重试次数；
- 不输出堆栈、异常类名、内部实现细节；
- 只输出 ErrorExplanation：message 和 expects_user_input；
- 不返回修改后的参数，不返回工具调用。
""".strip()


RESUME_INTENT_PROMPT = """
判断用户当前消息是否要求继续/重试上一次暂停的任务。
只输出 ResumeIntent：is_resume、confidence、reason。

规则：
- “接着重试”“继续重试”“从错误处继续”通常是续跑；
- “继续”只有在上下文存在暂停任务时才可能是续跑；
- “重新查一下”“换个工单继续”“重试密码”不是续跑；
- 不确定时 is_resume=false。
""".strip()


llm_client = LLMClient()
