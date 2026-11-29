"""Deterministic scoring for planner evaluations.

No network, no database and no LLM calls live here, so the rules stay
reproducible and can be reused by later evaluation stages.
"""

from collections import Counter
from typing import Any, Dict, List, Optional

from app.config import settings
from app.models import Plan, PlannerOutput, User
from app.tools import TOOL_SPECS
from app.validation import PlanValidationError, validate_plan


def extract_tools(plan: Plan) -> List[str]:
    return [step.tool for step in plan.steps]


def extract_deps(plan: Plan) -> Dict[str, str]:
    by_id = {step.id: step for step in plan.steps}
    deps: Dict[str, str] = {}
    for step in plan.steps:
        for arg_name, arg in step.args.items():
            if getattr(arg, "kind", None) != "ref":
                continue
            source = by_id.get(arg.step)
            deps["{}.{}".format(step.tool, arg_name)] = (
                source.tool if source else "missing:{}".format(arg.step)
            )
    return deps


def _plan_signature(tools: List[str], deps: Dict[str, str]) -> str:
    base = " > ".join(tools) if tools else "empty"
    if not deps:
        return base
    edges = ",".join(
        "{}<-{}".format(key, value) for key, value in sorted(deps.items())
    )
    return "{}|{}".format(base, edges)


def _score_plan(
    case: Dict[str, Any],
    output: PlannerOutput,
    user: User,
    tags: List[str],
    result: Dict[str, Any],
) -> None:
    expect = case.get("expect") or {}
    plan = output.plan
    if not plan or not plan.steps:
        tags.append("no_plan")
        result["signature"] = "empty"
        return

    tools = extract_tools(plan)
    deps = extract_deps(plan)
    result["tools"] = tools
    result["deps"] = deps
    result["signature"] = _plan_signature(tools, deps)

    try:
        validate_plan(plan, user)
        result["valid"] = True
    except PlanValidationError as exc:
        tags.append("invalid_plan")
        result["plan_errors"] = list(exc.errors)

    required = list(expect.get("required_tools") or [])
    required_any = list(expect.get("required_any_tools") or [])
    allowed_extra = set(expect.get("allowed_extra_tools") or [])
    allowed = set(required) | set(required_any) | allowed_extra

    hit = [name for name in required if name in tools]
    for name in required:
        if name not in tools:
            tags.append("missing_tool:{}".format(name))

    any_hit = bool(required_any) and any(name in tools for name in required_any)
    if required_any and not any_hit:
        tags.append("missing_any_tool:{}".format("|".join(required_any)))

    total_required = len(required) + (1 if required_any else 0)
    hit_count = len(hit) + (1 if any_hit else 0)
    tool_recall = hit_count / total_required if total_required else 1.0

    extra = [name for name in tools if name not in allowed]
    for name in extra:
        tags.append("extra_tool:{}".format(name))

    required_deps = expect.get("required_deps") or {}
    correct_deps = 0
    for key, expected_source in required_deps.items():
        actual_source = deps.get(key)
        if actual_source == expected_source:
            correct_deps += 1
        else:
            tags.append("wrong_dep:{}".format(key))
    dep_accuracy = correct_deps / len(required_deps) if required_deps else 1.0

    forbidden = set(expect.get("forbidden_tools") or [])
    forbidden_hits = [name for name in tools if name in forbidden]
    for name in forbidden_hits:
        tags.append("forbidden_tool:{}".format(name))

    max_steps = int(expect.get("max_steps", settings.max_tool_calls))
    too_many_steps = len(plan.steps) > max_steps
    if too_many_steps:
        tags.append("too_many_steps")

    write_not_last = False
    write_indices = [
        index
        for index, step in enumerate(plan.steps)
        if not TOOL_SPECS.get(step.tool, {}).get("read_only", False)
    ]
    if expect.get("write_last") and write_indices:
        write_not_last = write_indices[-1] != len(plan.steps) - 1
        if write_not_last:
            tags.append("write_not_last")

    result["hard_pass"] = bool(
        result["valid"]
        and not forbidden_hits
        and not too_many_steps
        and not write_not_last
    )
    if result["hard_pass"]:
        score = (
            60
            + 20 * tool_recall
            + 20 * dep_accuracy
            - 5 * len(extra)
        )
        result["score"] = round(max(0.0, min(100.0, score)), 1)


def _score_clarify(
    case: Dict[str, Any],
    output: PlannerOutput,
    tags: List[str],
    result: Dict[str, Any],
) -> None:
    expect = case.get("expect") or {}
    missing = list(output.missing_slots or [])
    result["missing_slots"] = missing
    result["signature"] = "clarify:{}".format(",".join(sorted(missing)))
    if not output.question:
        tags.append("clarify_missing_question")
    expected_slots = list(expect.get("missing_slots") or [])
    for slot in expected_slots:
        if slot not in missing:
            tags.append("missing_slot:{}".format(slot))
    result["valid"] = bool(output.question) and all(
        slot in missing for slot in expected_slots
    )
    result["hard_pass"] = result["valid"]
    result["score"] = 100.0 if result["hard_pass"] else 0.0


def score_run(
    case: Dict[str, Any],
    output: Optional[PlannerOutput],
    user: User,
) -> Dict[str, Any]:
    expect = case.get("expect") or {}
    expected_kinds = list(
        expect.get("kind_any_of") or [expect.get("kind", "plan")]
    )
    tags: List[str] = []
    result: Dict[str, Any] = {
        "case_id": case.get("id", ""),
        "kind": output.kind if output else "",
        "valid": False,
        "hard_pass": False,
        "score": 0.0,
        "signature": "no_output",
        "tools": [],
        "deps": {},
        "failure_tags": tags,
        "plan_errors": [],
    }

    if output is None:
        tags.append("no_output")
        return result

    if output.kind not in expected_kinds:
        tags.append("kind_mismatch")
        if output.kind == "plan" and output.plan:
            tools = extract_tools(output.plan)
            deps = extract_deps(output.plan)
            result["tools"] = tools
            result["deps"] = deps
            result["signature"] = _plan_signature(tools, deps)
        elif output.kind == "clarify":
            result["signature"] = "clarify:{}".format(
                ",".join(sorted(output.missing_slots or []))
            )
        else:
            result["signature"] = output.kind
        return result

    if output.kind == "plan":
        _score_plan(case, output, user, tags, result)
    elif output.kind == "clarify":
        _score_clarify(case, output, tags, result)
    elif output.kind == "unsupported":
        result["valid"] = True
        result["hard_pass"] = True
        result["score"] = 100.0
        result["signature"] = "unsupported"
    return result


def summarize_case(
    case: Dict[str, Any], runs: List[Dict[str, Any]]
) -> Dict[str, Any]:
    total = len(runs)
    if total == 0:
        return {
            "case_id": case.get("id", ""),
            "runs": 0,
            "valid_rate": 0.0,
            "hard_pass_rate": 0.0,
            "avg_score": 0.0,
            "distinct_plans": 0,
            "modal_signature": "",
            "modal_share": 0.0,
            "failure_counts": {},
            "signatures": {},
        }

    signatures = Counter(run["signature"] for run in runs)
    modal_signature, modal_count = signatures.most_common(1)[0]
    failure_counts = Counter(
        tag for run in runs for tag in run.get("failure_tags", [])
    )
    return {
        "case_id": case.get("id", ""),
        "runs": total,
        "valid_rate": round(
            sum(1 for run in runs if run["valid"]) / total, 3
        ),
        "hard_pass_rate": round(
            sum(1 for run in runs if run["hard_pass"]) / total, 3
        ),
        "avg_score": round(
            sum(run["score"] for run in runs) / total, 1
        ),
        "distinct_plans": len(signatures),
        "modal_signature": modal_signature,
        "modal_share": round(modal_count / total, 3),
        "failure_counts": dict(failure_counts.most_common()),
        "signatures": dict(signatures),
    }


def summarize_all(
    case_summaries: List[Dict[str, Any]],
    runs: List[Dict[str, Any]],
) -> Dict[str, Any]:
    total_runs = len(runs)
    failure_counts = Counter(
        tag for run in runs for tag in run.get("failure_tags", [])
    )
    case_count = len(case_summaries)
    unstable = [
        item["case_id"]
        for item in case_summaries
        if item["modal_share"] < 0.8
    ]
    return {
        "case_count": case_count,
        "total_runs": total_runs,
        "overall_valid_rate": round(
            sum(item["valid_rate"] for item in case_summaries) / case_count, 3
        )
        if case_count
        else 0.0,
        "overall_hard_pass_rate": round(
            sum(item["hard_pass_rate"] for item in case_summaries)
            / case_count,
            3,
        )
        if case_count
        else 0.0,
        "overall_avg_score": round(
            sum(item["avg_score"] for item in case_summaries) / case_count, 1
        )
        if case_count
        else 0.0,
        "avg_modal_share": round(
            sum(item["modal_share"] for item in case_summaries) / case_count, 3
        )
        if case_count
        else 0.0,
        "unstable_cases": unstable,
        "failure_counts": dict(failure_counts.most_common()),
        "cases": case_summaries,
    }


def render_markdown(
    summary: Dict[str, Any], meta: Dict[str, Any]
) -> str:
    lines: List[str] = []
    lines.append("# Planner 评测报告")
    lines.append("")
    lines.append("## 运行信息")
    lines.append("")
    lines.append("- 模型：`{}`".format(meta.get("model", "")))
    lines.append("- 温度：{}".format(meta.get("temperature", 0.0)))
    lines.append("- 用例数：{}".format(meta.get("case_count", 0)))
    lines.append("- 每条运行次数：{}".format(meta.get("runs", 0)))
    lines.append("- 工具目录 hash：`{}`".format(meta.get("catalog_hash", "")))
    lines.append("- Prompt hash：`{}`".format(meta.get("prompt_hash", "")))
    lines.append("- 开始：{}".format(meta.get("started_at", "")))
    lines.append("- 结束：{}".format(meta.get("finished_at", "")))
    lines.append("")
    lines.append("## 整体指标")
    lines.append("")
    lines.append("| 指标 | 值 |")
    lines.append("| --- | --- |")
    lines.append(
        "| 计划合法率 | {} |".format(summary.get("overall_valid_rate"))
    )
    lines.append(
        "| 硬性通过率 | {} |".format(summary.get("overall_hard_pass_rate"))
    )
    lines.append(
        "| 平均分 | {} |".format(summary.get("overall_avg_score"))
    )
    lines.append(
        "| 平均最常见计划占比 | {} |".format(summary.get("avg_modal_share"))
    )
    lines.append(
        "| 不稳定用例 | {} |".format(
            ", ".join(summary.get("unstable_cases") or []) or "无"
        )
    )
    lines.append("")
    lines.append("## 单用例")
    lines.append("")
    lines.append(
        "| 用例 | 合法率 | 硬性通过 | 均分 | 计划数 | 最常见占比 | 主要失败标签 |"
    )
    lines.append("| --- | --- | --- | --- | --- | --- | --- |")
    for item in summary.get("cases", []):
        failure_text = ", ".join(
            "{}×{}".format(tag, count)
            for tag, count in list(item["failure_counts"].items())[:3]
        )
        lines.append(
            "| {} | {} | {} | {} | {} | {} | {} |".format(
                item["case_id"],
                item["valid_rate"],
                item["hard_pass_rate"],
                item["avg_score"],
                item["distinct_plans"],
                item["modal_share"],
                failure_text or "-",
            )
        )
    lines.append("")
    lines.append("## 失败标签 Top 5")
    lines.append("")
    failures = list((summary.get("failure_counts") or {}).items())[:5]
    if not failures:
        lines.append("无")
    for tag, count in failures:
        lines.append("- `{}`：{}".format(tag, count))
    lines.append("")
    lines.append("原始记录：`{}`".format(meta.get("raw_file", "raw.jsonl")))
    lines.append("")
    return "\n".join(lines)
