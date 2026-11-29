import { Check, ShieldAlert, X } from "lucide-react";
import { type PendingAction, type User } from "../lib/api";

type PendingActionCardProps = {
  action: PendingAction;
  users: User[];
  disabled: boolean;
  onDecision: (
    actionId: string,
    decision: "confirm" | "cancel",
    label: string
  ) => void;
};

const argumentLabels: Record<string, string> = {
  ticket_id: "工单号",
  title: "标题",
  description: "描述",
  priority: "优先级",
  target_user_id: "转交对象",
  reason: "原因",
  resolution: "解决方案",
  category: "分类"
};

export function PendingActionCard({
  action,
  users,
  disabled,
  onDecision
}: PendingActionCardProps) {
  const confirmLabel = action.confirm_label || "确认操作";
  const cancelLabel = action.cancel_label || "取消操作";

  function displayValue(key: string, value: unknown) {
    if (key === "target_user_id") {
      const target = users.find((user) => user.id === String(value));
      return target ? `${target.name} · ${target.department}` : String(value);
    }
    if (key === "priority") {
      const labels: Record<string, string> = {
        low: "低",
        medium: "中",
        high: "高",
        urgent: "紧急"
      };
      return labels[String(value)] || String(value);
    }
    return String(value);
  }

  return (
    <section className="pending-action">
      <div className="pending-heading">
        <ShieldAlert size={18} />
        <div>
          <span className="panel-label">需要确认</span>
          <h3>{action.title}</h3>
        </div>
      </div>
      <dl className="pending-arguments">
        {Object.entries(action.arguments)
          .filter(([, value]) => value !== null && value !== "")
          .map(([key, value]) => (
            <div key={key}>
              <dt>{argumentLabels[key] || key}</dt>
              <dd>{displayValue(key, value)}</dd>
            </div>
          ))}
      </dl>
      <p className="pending-warning">{action.warning}</p>
      <div className="pending-actions">
        <button
          className="ghost-action"
          type="button"
          disabled={disabled}
          onClick={() =>
            onDecision(action.action_id, "cancel", cancelLabel)
          }
        >
          <X size={15} />
          {cancelLabel}
        </button>
        <button
          className="primary-action"
          type="button"
          disabled={disabled}
          onClick={() =>
            onDecision(action.action_id, "confirm", confirmLabel)
          }
        >
          <Check size={15} />
          {confirmLabel}
        </button>
      </div>
    </section>
  );
}

