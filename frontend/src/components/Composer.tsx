import { SendHorizontal } from "lucide-react";
import { FormEvent, useState } from "react";

type ComposerProps = {
  disabled: boolean;
  onSend: (message: string) => void;
};

export function Composer({ disabled, onSend }: ComposerProps) {
  const [value, setValue] = useState("");

  function submit(event: FormEvent) {
    event.preventDefault();
    const message = value.trim();
    if (!message || disabled) return;
    onSend(message);
    setValue("");
  }

  return (
    <form className="composer" onSubmit={submit}>
      <label className="sr-only" htmlFor="chat-input">
        输入工单诉求
      </label>
      <textarea
        id="chat-input"
        value={value}
        onChange={(event) => setValue(event.target.value)}
        onKeyDown={(event) => {
          if (event.key === "Enter" && !event.shiftKey) {
            event.preventDefault();
            submit(event);
          }
        }}
        placeholder="描述工单问题，或输入要执行的工单操作"
        rows={3}
        disabled={disabled}
      />
      <div className="composer-footer">
        <span>Enter 发送 · Shift + Enter 换行</span>
        <button
          className="send-button"
          type="submit"
          disabled={disabled || !value.trim()}
          aria-label="发送消息"
          title="发送消息"
        >
          <SendHorizontal size={18} />
        </button>
      </div>
    </form>
  );
}

