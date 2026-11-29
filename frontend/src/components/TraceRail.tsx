import {
  Braces,
  Check,
  CircleDot,
  GitBranch,
  ScanSearch,
  Sparkles,
  TicketCheck,
  TriangleAlert
} from "lucide-react";
import type { ChatResponse, TraceStep } from "../lib/api";

type TraceRailProps = {
  run: ChatResponse | null;
  busy: boolean;
};

const nodeIcons: Record<string, typeof GitBranch> = {
  route: GitBranch,
  validate: TicketCheck,
  plan: Sparkles,
  execute: Braces,
  compact: Check,
  finalize: ScanSearch,
  error: TriangleAlert,
  confirm: TicketCheck,
  cancel: Check,
  resume: GitBranch
};

const statusLabels: Record<string, string> = {
  running: "执行中",
  paused: "已暂停，可重试",
  need_clarification: "等待补充",
  need_confirmation: "等待确认",
  completed: "已完成",
  failed: "未完成",
  cancelled: "已取消"
};

const intentLabels: Record<string, string> = {
  knowledge_search: "知识检索",
  single_tool: "单工具调用",
  multi_step: "多步骤任务",
  clarify: "需要澄清",
  unsupported: "暂不支持"
};

function StepIcon({ step }: { step: TraceStep }) {
  const Icon = nodeIcons[step.node] || CircleDot;
  return <Icon size={14} strokeWidth={1.8} aria-hidden="true" />;
}

function formatArguments(args: Record<string, unknown>) {
  const entries = Object.entries(args).filter(([, value]) => value !== null);
  if (!entries.length) return null;
  return entries.map(([key, value]) => (
    <span className="argument-pair" key={key}>
      <span>{key}</span>
      <code>{String(value)}</code>
    </span>
  ));
}

export function TraceRail({ run, busy }: TraceRailProps) {
  return (
    <aside className="trace-panel" aria-label="Agent 执行轨迹">
      <div className="trace-heading">
        <div>
          <span className="eyebrow">Run ledger</span>
          <h2>执行轨迹</h2>
        </div>
        {run && (
          <span className={`status-pill status-${run.status}`}>
            {statusLabels[run.status] || run.status}
          </span>
        )}
      </div>

      {run ? (
        <>
          <dl className="run-summary">
            <div>
              <dt>Run</dt>
              <dd>{run.run_id}</dd>
            </div>
            <div>
              <dt>Intent</dt>
              <dd>{intentLabels[run.intent] || run.intent}</dd>
            </div>
            <div>
              <dt>Route source</dt>
              <dd>{run.route.source}</dd>
            </div>
            <div>
              <dt>Steps</dt>
              <dd>
                {run.actions.filter((item) => item.node === "execute").length} tool
                calls
              </dd>
            </div>
          </dl>

          <div className={`trace-list ${busy ? "is-busy" : ""}`}>
            {run.actions.map((step, index) => (
              <article
                className={`trace-step trace-${step.status}`}
                key={step.id}
                style={{ animationDelay: `${Math.min(index * 35, 210)}ms` }}
              >
                <div className="trace-marker">
                  <StepIcon step={step} />
                </div>
                <div className="trace-content">
                  <div className="trace-title-row">
                    <h3>{step.title}</h3>
                    <span className="trace-time">
                      {step.duration_ms > 0 ? `${step.duration_ms} ms` : "instant"}
                    </span>
                  </div>
                  <p>{step.detail}</p>
                  {step.tool && (
                    <div className="tool-tag">
                      <Braces size={12} />
                      {step.tool}
                    </div>
                  )}
                  {Object.keys(step.arguments).length > 0 && (
                    <details className="trace-arguments">
                      <summary>查看参数</summary>
                      <div>{formatArguments(step.arguments)}</div>
                    </details>
                  )}
                  {step.status === "error" && (
                    <div className="trace-warning">
                      <TriangleAlert size={13} />
                      工具执行失败
                    </div>
                  )}
                </div>
              </article>
            ))}
          </div>
        </>
      ) : (
        <div className="trace-empty">
          <div className="trace-empty-mark">
            <GitBranch size={24} strokeWidth={1.5} />
          </div>
          <p>提交一条工单指令后，这里会记录路由、决策、工具调用和上下文压缩。</p>
          <div className="trace-empty-flow" aria-hidden="true">
            <span>route</span>
            <i />
            <span>plan</span>
            <i />
            <span>tool</span>
          </div>
        </div>
      )}
    </aside>
  );
}

