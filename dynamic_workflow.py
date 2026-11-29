#!/usr/bin/env python3
"""动态 workflow demo：真实大模型根据工具描述生成 workflow JSON，再用同一个执行器执行。

运行：python dynamic_workflow.py
"""

import json
import os
import re
import sys
import urllib.request
from collections import Counter
from datetime import datetime
from pathlib import Path

# session_id 和 trace_id 直接写死，改这里即可模拟不同会话/不同执行
SESSION_ID = "sess-demo-001"
TRACE_ID = "trace-demo-001"
FAIL_AT_STEP = "step2"  # 执行完该步骤后模拟中断；设为 None 关闭
STATE_DIR = Path(__file__).parent / "mockDATA"
DB_FILE = STATE_DIR / "mocksql.json"  # 用 JSON 模拟 sessions 和 runs 两张表

TICKETS = [
    {"id": "WO-1001", "title": "支付验证码不显示", "category": "支付", "priority": "high"},
    {"id": "WO-1002", "title": "支付回调超时", "category": "支付", "priority": "urgent"},
    {"id": "WO-1003", "title": "报表权限不足", "category": "权限", "priority": "medium"},
]


# 3 个 mock 工具：逻辑真实，输出用 print 展示
def query_tickets(time_range):
    print(f"  query_tickets({time_range}) -> {len(TICKETS)} 条工单")
    return TICKETS


def analyze_tickets(tickets):
    result = {"total": len(tickets), "category": dict(Counter(t["category"] for t in tickets))}
    print(f"  analyze_tickets -> {result}")
    return result


def generate_report(analysis):
    report = "共 {} 条工单，分类：{}".format(analysis["total"], analysis["category"])
    print(f"  generate_report -> {report}")
    return {"report": report}


TOOLS = {
    "query_tickets": {
        "description": "按时间范围查询已完结工单",
        "parameters": {"time_range": "字符串，例如“最近一个月”"},
        "fn": query_tickets,
    },
    "analyze_tickets": {
        "description": "统计工单总数和分类分布",
        "parameters": {"tickets": "工单列表，通常引用上一步结果"},
        "fn": analyze_tickets,
    },
    "generate_report": {
        "description": "根据分析结果生成复盘报告",
        "parameters": {"analysis": "分析结果，通常引用上一步结果"},
        "fn": generate_report,
    },
}


def tool_descriptions():
    return [
        {"name": name, "description": spec["description"], "parameters": spec["parameters"]}
        for name, spec in TOOLS.items()
    ]


# 预定义 workflow，与模型生成的格式完全一致
PREDEFINED_WORKFLOW = {
    "workflow_id": "ticket_retrospective",
    "steps": [
        {"step_id": "step1", "tool": "query_tickets", "params": {"time_range": "最近一个月"}},
        {"step_id": "step2", "tool": "analyze_tickets", "params": {"tickets": "$step1.result"}},
        {"step_id": "step3", "tool": "generate_report", "params": {"analysis": "$step2.result"}},
    ],
}

# 匹配参数中的步骤结果引用，例如 "$step1.result"
STEP_RESULT_REF = re.compile(r"^\$(\w+)\.result$")


def load_db():
    """读取 mocksql.json，结构模拟 sessions 和 runs 两张表。"""
    if DB_FILE.exists():
        return json.loads(DB_FILE.read_text(encoding="utf-8"))
    return {"sessions": {}, "runs": {}}


def save_db(db):
    """原子写入 mocksql.json，避免进程中断时写坏 JSON。"""
    STATE_DIR.mkdir(exist_ok=True)
    temp_path = DB_FILE.with_suffix(".tmp")
    temp_path.write_text(json.dumps(db, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(temp_path, DB_FILE)


def now():
    return datetime.now().isoformat(timespec="seconds")


def execute_workflow(workflow, title, trace_id):
    """按顺序执行 workflow，并把进度写进 mocksql.json 的 runs 表。"""
    db = load_db()
    run = db["runs"].get(trace_id)

    if run and run["status"] == "completed":
        print(f"\n== {title}: {trace_id} 已完成，跳过 ==")
        return run["results"]

    if run:
        # 恢复：沿用 runs 表里保存的 workflow 和 results，从断点继续
        workflow = run["workflow"]
        results = run["results"]
        start_index = run["next_step_index"]
        print(f"\n== {title}: {trace_id} 从第 {start_index + 1} 步恢复 ==")
    else:
        # 首次执行：先 insert runs，再更新 sessions.active_trace_id（同一次落盘完成）
        results = {}
        start_index = 0
        run = {
            "trace_id": trace_id,
            "session_id": SESSION_ID,
            "workflow": workflow,
            "next_step_index": 0,
            "results": results,
            "status": "running",
            "updated_at": now(),
        }
        db["runs"][trace_id] = run
        db["sessions"].setdefault(SESSION_ID, {})["active_trace_id"] = trace_id
        save_db(db)
        print(f"\n== {title}: {trace_id} 首次执行 ==")

    for index in range(start_index, len(workflow["steps"])):
        step = workflow["steps"][index]
        step_id = step["step_id"]       # 步骤唯一标识，例如 "step1"
        tool_name = step["tool"]        # 要调用的工具名
        raw_params = step["params"]     # 原始参数，可能包含 $stepN.result 引用

        # 工具名必须在注册表中，防止模型编造不存在的工具
        if tool_name not in TOOLS:
            raise ValueError(f"未知工具：{tool_name}")

        # 解析参数：把 "$stepN.result" 替换成前面步骤的真实输出
        params = {}
        for param_name, param_value in raw_params.items():
            match = STEP_RESULT_REF.fullmatch(param_value) if isinstance(param_value, str) else None
            if not match:
                params[param_name] = param_value              # 普通参数，原样使用
            elif match.group(1) in results:
                params[param_name] = results[match.group(1)]  # 引用前序步骤的输出
            else:
                raise ValueError(f"引用不存在或尚未执行的步骤：{param_value}")

        # 打印这一步实际要执行什么，方便观察 workflow 的执行过程
        print(f"[{index + 1}] {step_id} -> {tool_name} {json.dumps(params, ensure_ascii=False)[:100]}")

        # 执行工具并保存输出，供后续步骤引用
        results[step_id] = TOOLS[tool_name]["fn"](**params)

        # 每一步结束后更新 runs 里的断点并落盘；中断后可从下一步继续
        # 注意：若进程在某一步“执行中”崩溃，该步不会落盘，恢复时会重跑。
        # mock 工具没有副作用；真实写操作需要幂等键，避免重复写入。
        run["next_step_index"] = index + 1
        run["results"] = results
        run["updated_at"] = now()
        save_db(db)

        if step_id == FAIL_AT_STEP:
            raise RuntimeError(f"模拟中断：{step_id} 执行后进程崩溃")

    # 执行完成：更新 runs，并清掉 session 指针，避免下次普通 query 被误判为“继续”
    run["status"] = "completed"
    run["updated_at"] = now()
    if db["sessions"].get(SESSION_ID, {}).get("active_trace_id") == trace_id:
        db["sessions"][SESSION_ID]["active_trace_id"] = None
    save_db(db)
    print(f"== {title} 执行完成 ==")
    return results


def run_workflow(workflow, title, trace_id):
    """执行并捕获模拟中断，保证 demo 能继续跑下一个 workflow。"""
    try:
        # 执行器只认 workflow 和 trace_id，不关心到底是新建任务还是恢复任务
        execute_workflow(workflow, title, trace_id)
    except RuntimeError as exc:
        print(f"!! {exc}，状态已保存到 mockDATA/mocksql.json 的 runs 表")


SYSTEM_PROMPT = """
你是 workflow 规划器。根据目标和可用工具输出 workflow JSON，只输出 JSON。
格式：
{"workflow_id": "英文标识", "steps": [{"step_id": "step1", "tool": "工具名", "params": {"参数名": "参数值"}}]}
规则：
- 只能使用 available_tools 中的工具。
- step_id 依次为 step1、step2、step3。
- 引用上一步结果时写 "$step1.result"，只能引用更早的步骤。
- 2 到 4 步，最后一步产出最终结果。
""".strip()


def load_llm_config():
    env_file = Path(__file__).parent / "backend" / ".env"
    values = {}
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, value = line.split("=", 1)
                values[key.strip()] = value.strip().strip('"')
    config = [os.getenv(key) or values.get(key, "") for key in ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL")]
    if not all(config):
        sys.exit("缺少 LLM 配置：请在 backend/.env 设置 LLM_BASE_URL、LLM_API_KEY、LLM_MODEL")
    return config


def generate_workflow(goal):
    base_url, api_key, model = load_llm_config()
    payload = {
        "model": model,
        "temperature": 0.1,
        "max_tokens": 1000,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps({"goal": goal, "available_tools": tool_descriptions()}, ensure_ascii=False)},
        ],
    }
    request = urllib.request.Request(
        base_url.rstrip("/") + "/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            content = json.loads(response.read().decode("utf-8"))["choices"][0]["message"]["content"]
    except Exception as exc:
        sys.exit(f"LLM 调用失败：{exc}")

    try:
        return json.loads(content)
    except json.JSONDecodeError:
        sys.exit("模型返回的不是合法 JSON：\n" + content)


def main():
    session = load_db()["sessions"].get(SESSION_ID, {})
    print(f"当前会话 {SESSION_ID} 的 active_trace_id: {session.get('active_trace_id')}")
    print("模型看到的工具描述：")
    print(json.dumps(tool_descriptions(), ensure_ascii=False, indent=2))

    # 模拟入口层：有未完成任务就复用 active_trace_id，否则用写死的 TRACE_ID 新建
    # 此处的 or 应该要大模型来判断吧 到底是不是要继续上次的 workflow，还是新建一个 workflow
    trace_id = session.get("active_trace_id") or TRACE_ID
    run_workflow(PREDEFINED_WORKFLOW, "预定义 workflow", trace_id)

    # goal = "复盘最近一个月的工单，统计分类，生成报告"
    # dynamic_trace_id = f"{TRACE_ID}-dynamic"
    # saved_run = load_db()["runs"].get(dynamic_trace_id)
    # if saved_run:
    #     # 恢复时直接复用已保存的 workflow，不再调用大模型，避免生成结果对不上
    #     dynamic_workflow = saved_run["workflow"]
    #     print("\n检测到已有 traceId，复用 mocksql.json 中保存的 workflow，不再调用模型")
    # else:
    #     dynamic_workflow = generate_workflow(goal)
    #     print("\n模型生成的 workflow：")
    #     print(json.dumps(dynamic_workflow, ensure_ascii=False, indent=2))

    # run_workflow(dynamic_workflow, "动态 workflow", dynamic_trace_id)


if __name__ == "__main__":
    main()
