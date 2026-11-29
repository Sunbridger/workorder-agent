#!/usr/bin/env python
"""Planner evaluation harness (phase 1: planning only)."""

import argparse
import hashlib
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

BACKEND_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND_DIR))

from app.config import settings  # noqa: E402
from app.eval_scoring import (  # noqa: E402
    render_markdown,
    score_run,
    summarize_all,
    summarize_case,
)
from app.llm import llm_client  # noqa: E402
from app.llm_client import PLANNER_PROMPT  # noqa: E402
from app.models import User  # noqa: E402
from app.tools import tool_descriptions  # noqa: E402


DEFAULT_CASES = BACKEND_DIR / "evals" / "cases.json"
DEFAULT_USERS = BACKEND_DIR / "data" / "seed_users.json"


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="评测大模型动态计划生成")
    parser.add_argument(
        "--cases", default=str(DEFAULT_CASES), help="用例 JSON 路径"
    )
    parser.add_argument("--runs", type=int, default=5, help="每条用例运行次数")
    parser.add_argument(
        "--out", default=str(BACKEND_DIR / "evals" / "runs"), help="产物根目录"
    )
    parser.add_argument(
        "--case", action="append", default=[], help="只跑指定用例 id，可重复"
    )
    parser.add_argument("--limit", type=int, default=0, help="只跑前 N 条用例")
    return parser.parse_args()


def _read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _load_cases(path: Path) -> List[Dict[str, Any]]:
    data = _read_json(path)
    if not isinstance(data, list) or not data:
        raise SystemExit("用例文件必须是非空 JSON 数组：{}".format(path))
    return data


def _load_user_directory() -> List[Dict[str, Any]]:
    users = _read_json(DEFAULT_USERS)
    return [
        {
            "id": item.get("id"),
            "name": item.get("name"),
            "role": item.get("role"),
            "department": item.get("department"),
            "active": bool(item.get("active", 1)),
        }
        for item in users
    ]


def _hash(payload: Any) -> str:
    serialized = json.dumps(
        payload, ensure_ascii=False, sort_keys=True
    ).encode("utf-8")
    return hashlib.sha1(serialized).hexdigest()


def _catalog_payload(cases: List[Dict[str, Any]]) -> Dict[str, Any]:
    catalog: Dict[str, Any] = {}
    for case in cases:
        user = User(**case["user"])
        catalog[user.role] = tool_descriptions(user)
    return catalog


def _select_cases(
    cases: List[Dict[str, Any]], args: argparse.Namespace
) -> List[Dict[str, Any]]:
    selected = cases
    if args.case:
        wanted = set(args.case)
        selected = [case for case in selected if case.get("id") in wanted]
    if args.limit and args.limit > 0:
        selected = selected[: args.limit]
    return selected


def main() -> None:
    args = _parse_args()
    if args.runs < 1:
        raise SystemExit("--runs 必须大于 0")
    if not llm_client.enabled:
        raise SystemExit(
            "LLM 未启用：请在 backend/.env 配置 LLM_BASE_URL、LLM_API_KEY、LLM_MODEL"
        )

    cases_path = Path(args.cases)
    cases = _select_cases(_load_cases(cases_path), args)
    if not cases:
        raise SystemExit("没有可运行的用例")

    user_directory = _load_user_directory()
    catalog = _catalog_payload(cases)
    started_at = datetime.now(timezone.utc)
    timestamp = started_at.strftime("%Y%m%dT%H%M%SZ")
    run_dir = Path(args.out) / timestamp
    run_dir.mkdir(parents=True, exist_ok=False)
    raw_path = run_dir / "raw.jsonl"

    runs_by_case: Dict[str, List[Dict[str, Any]]] = {
        case["id"]: [] for case in cases
    }

    print(
        "开始评测：{} 条用例 × {} 次，输出 {}".format(
            len(cases), args.runs, run_dir
        ),
        file=sys.stderr,
    )

    with raw_path.open("w", encoding="utf-8") as raw_file:
        for case in cases:
            user = User(**case["user"])
            tools = tool_descriptions(user)
            message = case["message"]
            context = case.get("session_context") or {}

            for run_index in range(1, args.runs + 1):
                started = time.perf_counter()
                output = None
                error = None
                try:
                    output = llm_client.plan(
                        message,
                        user.model_dump(),
                        context,
                        tools,
                        user_directory,
                    )
                except Exception as exc:  # noqa: BLE001 - 评测需记录而不是中断
                    error = "{}: {}".format(type(exc).__name__, exc)
                duration_ms = int((time.perf_counter() - started) * 1000)

                scored = score_run(case, output, user)
                if error:
                    scored["failure_tags"].append("llm_error")
                record = {
                    "case_id": case["id"],
                    "run_index": run_index,
                    "duration_ms": duration_ms,
                    "planner_output": (
                        output.model_dump(mode="json") if output else None
                    ),
                    "error": error,
                    "score": scored,
                }
                raw_file.write(
                    json.dumps(record, ensure_ascii=False) + "\n"
                )
                raw_file.flush()
                runs_by_case[case["id"]].append(scored)

                print(
                    "[{}] {}/{} kind={} valid={} score={} sig={}".format(
                        case["id"],
                        run_index,
                        args.runs,
                        scored["kind"] or "-",
                        scored["valid"],
                        scored["score"],
                        scored["signature"][:80],
                    ),
                    file=sys.stderr,
                )

    case_summaries = [
        summarize_case(case, runs_by_case[case["id"]]) for case in cases
    ]
    all_runs = [
        run for runs in runs_by_case.values() for run in runs
    ]
    summary = summarize_all(case_summaries, all_runs)
    finished_at = datetime.now(timezone.utc)
    summary["duration_ms"] = int(
        (finished_at - started_at).total_seconds() * 1000
    )

    meta = {
        "model": settings.llm_model,
        "temperature": 0.0,
        "case_count": len(cases),
        "runs": args.runs,
        "case_file": str(cases_path),
        "case_hash": _hash(_read_json(cases_path)),
        "catalog_hash": _hash(catalog),
        "prompt_hash": _hash(PLANNER_PROMPT),
        "started_at": started_at.isoformat(timespec="seconds"),
        "finished_at": finished_at.isoformat(timespec="seconds"),
        "raw_file": "raw.jsonl",
    }

    (run_dir / "meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (run_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    report_path = run_dir / "summary.md"
    report_path.write_text(
        render_markdown(summary, meta), encoding="utf-8"
    )

    print("评测完成：{}".format(report_path), file=sys.stderr)


if __name__ == "__main__":
    main()
