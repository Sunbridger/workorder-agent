import {
  Activity,
  CheckCircle2,
  CircleAlert,
  LoaderCircle,
  Sparkles,
  TriangleAlert
} from "lucide-react";
import { useEffect, useState } from "react";
import {
  getTask,
  type AsyncTask,
  type TaskStatusResponse
} from "../lib/api";

const terminalStatuses = new Set(["succeeded", "failed"]);

const statusLabels: Record<string, string> = {
  queued: "排队中",
  running: "执行中",
  succeeded: "已完成",
  failed: "失败"
};

const phaseLabels: Record<string, string> = {
  queued: "等待 Worker 领取",
  querying: "查询完结工单",
  analyzing: "生成复盘报告",
  done: "已结束"
};

const priorityLabels: Record<string, string> = {
  low: "低",
  medium: "中",
  high: "高",
  urgent: "紧急"
};

type AsyncTaskCardProps = {
  task: AsyncTask;
};

function listSection(
  title: string,
  items: string[],
  icon: "check" | "risk" | "suggestion"
) {
  if (!items.length) return null;
  return (
    <div className={`review-section review-section-${icon}`}>
      <span className="panel-label">{title}</span>
      <ul>
        {items.map((item, index) => (
          <li key={`${index}-${item}`}>{item}</li>
        ))}
      </ul>
    </div>
  );
}

export function AsyncTaskCard({ task }: AsyncTaskCardProps) {
  const [state, setState] = useState<TaskStatusResponse | null>(null);
  const [error, setError] = useState("");

  useEffect(() => {
    let cancelled = false;
    let timer: number | undefined;
    const deadline = Date.now() + 10 * 60 * 1000;

    async function poll() {
      if (Date.now() > deadline) {
        setError("任务长时间未完成，请检查 Celery Worker 与 LLM 服务");
        return;
      }
      try {
        const next = await getTask(task.task_id);
        if (cancelled) return;
        setState(next);
        setError("");
        if (!terminalStatuses.has(next.status)) {
          timer = window.setTimeout(poll, 1500);
        }
      } catch (requestError) {
        if (cancelled) return;
        setError(
          requestError instanceof Error
            ? requestError.message
            : "任务状态查询失败"
        );
      }
    }

    void poll();
    return () => {
      cancelled = true;
      if (timer) window.clearTimeout(timer);
    };
  }, [task.task_id]);

  const status = state?.status ?? task.status;
  const phase = state?.phase ?? task.phase;
  const result = state?.result;
  const running = status === "queued" || status === "running";
  const pillStatus =
    status === "succeeded"
      ? "completed"
      : status === "failed"
        ? "failed"
        : "running";

  const highPriority =
    (result?.stats.priority.high || 0) + (result?.stats.priority.urgent || 0);
  const topCategories = Object.entries(result?.stats.category || {})
    .sort(([, left], [, right]) => right - left)
    .slice(0, 3);

  return (
    <section className={`async-task async-task-${status}`}>
      <div className="async-heading">
        {running ? (
          <LoaderCircle className="async-spin" size={18} aria-hidden="true" />
        ) : status === "succeeded" ? (
          <CheckCircle2 size={18} aria-hidden="true" />
        ) : (
          <TriangleAlert size={18} aria-hidden="true" />
        )}
        <div>
          <span className="panel-label">Celery 异步复盘</span>
          <h3>{task.task_id}</h3>
        </div>
        <span className={`status-pill status-${pillStatus}`}>
          {statusLabels[status] || status}
        </span>
      </div>

      {running && (
        <div className="async-phase">
          <Activity size={14} aria-hidden="true" />
          {phaseLabels[phase] || phase}
          <span className="async-phase-dots" aria-hidden="true">
            <span />
            <span />
            <span />
          </span>
        </div>
      )}

      {error && <p className="inline-error">{error}</p>}
      {state?.error && <p className="inline-error">{state.error}</p>}

      {result && (
        <div className="review-report">
          <p className="review-summary">{result.summary}</p>

          <dl className="review-stats">
            <div>
              <dt>完结工单</dt>
              <dd>{result.stats.total}</dd>
            </div>
            <div>
              <dt>高优先级</dt>
              <dd>{highPriority}</dd>
            </div>
            <div>
              <dt>平均处理</dt>
              <dd>
                {result.stats.avg_close_hours === null
                  ? "—"
                  : `${result.stats.avg_close_hours}h`}
              </dd>
            </div>
            <div>
              <dt>来源</dt>
              <dd>{result.source === "llm" ? "模型分析" : "规则统计"}</dd>
            </div>
          </dl>

          {topCategories.length > 0 && (
            <div className="review-categories">
              {topCategories.map(([name, count]) => (
                <span key={name}>
                  {name}
                  <small>{count}</small>
                </span>
              ))}
            </div>
          )}

          <div className="review-sections">
            {listSection("关键发现", result.highlights, "check")}
            {listSection("风险提示", result.risks, "risk")}
            {listSection("改进建议", result.suggestions, "suggestion")}
          </div>

          {result.tickets.length > 0 && (
            <div className="review-tickets">
              <span className="panel-label">复盘工单</span>
              <ul>
                {result.tickets.map((ticket) => (
                  <li key={ticket.id}>
                    <span>{ticket.id}</span>
                    <span>{ticket.title}</span>
                    <small>
                      {priorityLabels[ticket.priority || ""] ||
                        ticket.priority ||
                        "—"}
                    </small>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
      )}

      {!running && !result && !state?.error && status === "failed" && (
        <p className="inline-error">
          <CircleAlert size={13} aria-hidden="true" /> 复盘任务执行失败，请查看
          Worker 日志。
        </p>
      )}

      {running && (
        <p className="async-footnote">
          <Sparkles size={12} aria-hidden="true" />
          任务在独立 Worker 中执行，主对话不被阻塞。
        </p>
      )}
    </section>
  );
}
