import { ArrowRight } from "lucide-react";
import { FormEvent, useState } from "react";
import type { ChatResponse } from "../lib/api";

type ClarificationFormProps = {
  response: ChatResponse;
  disabled: boolean;
  onSubmit: (message: string) => void;
};

function fieldLabel(response: ChatResponse, key: string): string {
  return (
    response.clarification?.fields.find((field) => field.key === key)?.label ||
    key
  );
}

function composeMessage(
  response: ChatResponse,
  values: Record<string, string>
): string {
  const route = response.route;
  const tool = route.tool || route.steps[0]?.tool;
  const arguments_ = route.tool_arguments || route.steps[0]?.arguments || {};

  if (tool === "create_ticket") {
    const title = values.title || "";
    const description = values.description || "";
    if (title && description) {
      return `新建工单，标题：${title}，描述：${description}，优先级：${
        values.priority || "中"
      }`;
    }
  }

  if (tool === "transfer_ticket") {
    const ticketId = values.ticket_id || String(arguments_.ticket_id || "");
    const target =
      values.target_user_id ||
      String(arguments_.target_user_id || arguments_.target_name || "");
    const reason = values.reason || "";
    if (ticketId && target && reason) {
      return `把 ${ticketId} 转交给${target}，转交原因：${reason}`;
    }
  }

  if (tool === "close_ticket") {
    const ticketId = values.ticket_id || String(arguments_.ticket_id || "");
    const resolution = values.resolution || values.reason || "";
    if (ticketId && resolution) {
      return `完结 ${ticketId}，解决方案：${resolution}`;
    }
  }

  const details = Object.entries(values)
    .filter(([, value]) => value.trim())
    .map(([key, value]) => `${fieldLabel(response, key)}：${value}`)
    .join("，");
  const source = response.clarification?.source_message?.trim();
  if (source && details) {
    return `${source.replace(/[。！？!?]+$/, "")}，${details}`;
  }
  return details;
}

export function ClarificationForm({
  response,
  disabled,
  onSubmit
}: ClarificationFormProps) {
  const [values, setValues] = useState<Record<string, string>>({});
  const fields = response.clarification?.fields || [];

  function submit(event: FormEvent) {
    event.preventDefault();
    const message = composeMessage(response, values).trim();
    if (!message) return;
    onSubmit(message);
    setValues({});
  }

  if (!fields.length) return null;

  return (
    <form className="clarification-form" onSubmit={submit}>
      <span className="panel-label">补充信息</span>
      <div className="clarification-grid">
        {fields.map((field) => {
          const multiline = ["description", "reason", "resolution"].includes(
            field.key
          );
          return (
            <label className={multiline ? "field-wide" : ""} key={field.key}>
              <span>{field.label}</span>
              {multiline ? (
                <textarea
                  rows={2}
                  placeholder={field.placeholder}
                  value={values[field.key] || ""}
                  onChange={(event) =>
                    setValues((current) => ({
                      ...current,
                      [field.key]: event.target.value
                    }))
                  }
                  disabled={disabled}
                  required={field.required}
                />
              ) : (
                <input
                  placeholder={field.placeholder}
                  value={values[field.key] || ""}
                  onChange={(event) =>
                    setValues((current) => ({
                      ...current,
                      [field.key]: event.target.value
                    }))
                  }
                  disabled={disabled}
                  required={field.required}
                />
              )}
            </label>
          );
        })}
      </div>
      <button className="secondary-action" type="submit" disabled={disabled}>
        继续处理
        <ArrowRight size={15} />
      </button>
    </form>
  );
}

