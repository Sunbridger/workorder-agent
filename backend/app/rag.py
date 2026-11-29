import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional, TypedDict

import httpx
from langgraph.graph import END, StateGraph

from app import db
from app.config import settings
from app.llm import llm_client


STOP_TERMS = {
    "这个",
    "那个",
    "怎么",
    "如何",
    "以前",
    "历史",
    "类似",
    "问题",
    "处理",
    "方案",
    "经验",
    "一下",
    "查询",
    "我的",
    "工单",
    "需要",
    "相关",
    "可以",
    "是否",
}


@dataclass
class RetrievalResult:
    mode: str
    records: List[Dict[str, Any]]
    attempts: int = 1
    quality: str = "pass"


class RagState(TypedDict, total=False):
    query: str
    retrieval_query: str
    top_k: int
    role: Optional[str]
    category: Optional[str]
    attempt: int
    result: RetrievalResult


def _tokens(text: str) -> List[str]:
    text = text.lower()
    raw_words = re.findall(r"[a-z0-9_]{3,}|[\u4e00-\u9fff]{2,}", text)
    tokens = set()
    for word in raw_words:
        if word in STOP_TERMS:
            continue
        if re.fullmatch(r"[\u4e00-\u9fff]+", word):
            tokens.add(word)
            for index in range(len(word) - 1):
                pair = word[index : index + 2]
                if pair not in STOP_TERMS:
                    tokens.add(pair)
        else:
            tokens.add(word)
    return [token for token in tokens if token not in STOP_TERMS]


def keyword_search(
    query: str,
    top_k: int = 5,
    role: Optional[str] = None,
    category: Optional[str] = None,
) -> RetrievalResult:
    tokens = _tokens(query)
    candidates = db.list_history_tickets()
    scored: List[Dict[str, Any]] = []
    for ticket in candidates:
        if role and ticket.get("role") != role:
            continue
        if category and ticket.get("category") != category:
            continue
        title = (ticket.get("title") or "").lower()
        description = (ticket.get("description") or "").lower()
        resolution = (ticket.get("resolution") or "").lower()
        category_text = (ticket.get("category") or "").lower()
        score = 0.0
        for token in tokens:
            if token in title:
                score += 3.0
            if token in category_text:
                score += 2.5
            if token in description:
                score += 1.5
            if token in resolution:
                score += 2.0
        if score > 0:
            record = dict(ticket)
            record["score"] = round(score, 2)
            scored.append(record)
    scored.sort(key=lambda item: (item["score"], item.get("updated_at", "")), reverse=True)
    return RetrievalResult(mode="keyword", records=scored[: max(1, top_k)])


class QdrantRetriever:
    def __init__(self) -> None:
        self.base_url = settings.qdrant_url.rstrip("/")
        self.collection = settings.qdrant_collection

    def _embed(self, texts: List[str]) -> List[List[float]]:
        headers = {"Content-Type": "application/json"}
        if settings.embedding_api_key:
            headers["Authorization"] = "Bearer {}".format(settings.embedding_api_key)
        with httpx.Client(timeout=30.0) as client:
            response = client.post(
                "{}/embeddings".format(settings.embedding_base_url.rstrip("/")),
                headers=headers,
                json={"model": settings.embedding_model, "input": texts},
            )
            response.raise_for_status()
            payload = response.json()
            return [item["embedding"] for item in payload["data"]]

    def _ensure_collection(self, vector_size: int) -> None:
        url = "{}/collections/{}".format(self.base_url, self.collection)
        with httpx.Client(timeout=15.0) as client:
            response = client.get(url)
            if response.status_code == 200:
                return
            create_response = client.put(
                url,
                json={"vectors": {"size": vector_size, "distance": "Cosine"}},
            )
            create_response.raise_for_status()

    @staticmethod
    def _point_id(ticket_id: str) -> int:
        digest = hashlib.sha1(ticket_id.encode("utf-8")).hexdigest()[:15]
        return int(digest, 16)

    def ingest(self, tickets: List[Dict[str, Any]]) -> int:
        usable = [ticket for ticket in tickets if ticket.get("resolution")]
        if not usable:
            return 0
        texts = [
            "{}\n{}\n{}".format(
                ticket.get("title", ""),
                ticket.get("description", ""),
                ticket.get("resolution", ""),
            )
            for ticket in usable
        ]
        vectors = self._embed(texts)
        self._ensure_collection(len(vectors[0]))
        points = []
        for ticket, vector in zip(usable, vectors):
            points.append(
                {
                    "id": self._point_id(ticket["id"]),
                    "vector": vector,
                    "payload": {
                        "ticket_id": ticket["id"],
                        "title": ticket["title"],
                        "description": ticket["description"],
                        "resolution": ticket["resolution"],
                        "role": ticket["role"],
                        "category": ticket.get("category"),
                        "updated_at": ticket["updated_at"],
                    },
                }
            )
        with httpx.Client(timeout=30.0) as client:
            response = client.put(
                "{}/collections/{}/points?wait=true".format(
                    self.base_url, self.collection
                ),
                json={"points": points},
            )
            response.raise_for_status()
        return len(points)

    def search(
        self,
        query: str,
        top_k: int,
        role: Optional[str],
        category: Optional[str],
    ) -> RetrievalResult:
        vector = self._embed([query])[0]
        conditions = []
        if role:
            conditions.append({"key": "role", "match": {"value": role}})
        if category:
            conditions.append({"key": "category", "match": {"value": category}})
        payload: Dict[str, Any] = {
            "vector": vector,
            "limit": max(1, top_k),
            "with_payload": True,
        }
        if conditions:
            payload["filter"] = {"must": conditions}
        with httpx.Client(timeout=20.0) as client:
            response = client.post(
                "{}/collections/{}/points/search".format(
                    self.base_url, self.collection
                ),
                json=payload,
            )
            response.raise_for_status()
            hits = response.json().get("result", [])
        records = []
        for hit in hits:
            item = hit.get("payload") or {}
            item["score"] = round(float(hit.get("score", 0.0)), 3)
            records.append(item)
        return RetrievalResult(mode="qdrant", records=records)


def _retrieve_once(
    query: str,
    top_k: int,
    role: Optional[str],
    category: Optional[str],
) -> RetrievalResult:
    if settings.qdrant_enabled:
        try:
            result = QdrantRetriever().search(query, top_k, role, category)
            if result.records:
                return result
        except Exception:
            pass
    return keyword_search(query, top_k, role, category)


def _quality_ok(result: RetrievalResult) -> bool:
    if not result.records:
        return False
    top_score = float(result.records[0].get("score", 0.0))
    if result.mode == "qdrant":
        return top_score >= 0.55
    return top_score >= 3.0


def _heuristic_rewrite(query: str) -> str:
    cleaned = re.sub(
        r"查一下|帮我看|我的|类似问题|以前|历史|怎么处理|处理方案|相关|一下",
        " ",
        query,
    )
    cleaned = re.sub(r"[，。？！?!、；;]", " ", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned or query


def _rag_retrieve(state: RagState) -> Dict[str, Any]:
    attempt = int(state.get("attempt", 1))
    result = _retrieve_once(
        state.get("retrieval_query") or state["query"],
        int(state.get("top_k", 5)),
        state.get("role"),
        state.get("category"),
    )
    result.attempts = attempt
    return {"attempt": attempt, "result": result}


def _rag_rerank(state: RagState) -> Dict[str, Any]:
    result = state["result"]
    deduplicated: Dict[str, Dict[str, Any]] = {}
    for record in result.records:
        key = str(record.get("id") or record.get("ticket_id") or record.get("title"))
        deduplicated[key] = record
    records = sorted(
        deduplicated.values(),
        key=lambda item: (
            float(item.get("score", 0.0)),
            item.get("updated_at", ""),
        ),
        reverse=True,
    )
    result.records = records[: int(state.get("top_k", 5))]
    return {"result": result}


def _rag_quality_check(state: RagState) -> Dict[str, Any]:
    result = state["result"]
    result.quality = "pass" if _quality_ok(result) else "weak"
    return {"result": result}


def _rag_rewrite_query(state: RagState) -> Dict[str, Any]:
    query = state["query"]
    rewritten = llm_client.rewrite_query(query) if llm_client.enabled else None
    rewritten = rewritten or _heuristic_rewrite(query)
    if rewritten == query:
        rewritten = "{} 故障 处理方案".format(query)
    return {
        "retrieval_query": rewritten,
        "attempt": int(state.get("attempt", 1)) + 1,
    }


def _after_rag_quality(state: RagState) -> str:
    result = state["result"]
    if result.quality == "pass" or int(state.get("attempt", 1)) >= 2:
        return "end"
    return "retry"


rag_workflow = StateGraph(RagState)
rag_workflow.add_node("retrieve", _rag_retrieve)
rag_workflow.add_node("rerank", _rag_rerank)
rag_workflow.add_node("quality_check", _rag_quality_check)
rag_workflow.add_node("rewrite_query", _rag_rewrite_query)
rag_workflow.set_entry_point("retrieve")
rag_workflow.add_edge("retrieve", "rerank")
rag_workflow.add_edge("rerank", "quality_check")
rag_workflow.add_conditional_edges(
    "quality_check",
    _after_rag_quality,
    {"end": END, "retry": "rewrite_query"},
)
rag_workflow.add_edge("rewrite_query", "retrieve")
rag_graph = rag_workflow.compile()


def search_history(
    query: str,
    top_k: int = 5,
    role: Optional[str] = None,
    category: Optional[str] = None,
) -> RetrievalResult:
    state = rag_graph.invoke(
        {
            "query": query,
            "retrieval_query": query,
            "top_k": top_k,
            "role": role,
            "category": category,
            "attempt": 1,
        }
    )
    return state["result"]


def ingest_history() -> Dict[str, Any]:
    tickets = db.list_history_tickets()
    if not settings.qdrant_enabled:
        return {
            "mode": "keyword",
            "count": len(tickets),
            "message": "未配置 Qdrant 或 Embedding，当前使用 MySQL 关键词检索",
        }
    try:
        count = QdrantRetriever().ingest(tickets)
        return {
            "mode": "qdrant",
            "count": count,
            "message": "历史工单已写入 Qdrant",
        }
    except Exception as exc:
        return {
            "mode": "keyword",
            "count": len(tickets),
            "message": "Qdrant 写入失败，已保留关键词检索降级：{}".format(exc),
        }

