import {
  Activity,
  Bot,
  ChevronDown,
  CircleUserRound,
  CornerDownLeft,
  Database,
  MessageSquareText,
  RotateCcw,
  Ticket,
  TriangleAlert
} from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { AsyncTaskCard } from "./components/AsyncTaskCard";
import { ClarificationForm } from "./components/ClarificationForm";
import { Composer } from "./components/Composer";
import { PendingActionCard } from "./components/PendingActionCard";
import { TraceRail } from "./components/TraceRail";
import {
  getUsers,
  seedPausedRun,
  sendChat,
  type ChatResponse,
  type User
} from "./lib/api";

type ChatMessage = {
  id: string;
  role: "user" | "assistant";
  content: string;
  response?: ChatResponse;
  resolved?: boolean;
};

type ScenarioPrompt = {
  label: string;
  message: string;
  roles: Array<"developer" | "support">;
};

const scenarioPrompts: ScenarioPrompt[] = [
  {
    label: "规则：待处理",
    message: "查询我的待处理工单",
    roles: ["developer", "support"]
  },
  {
    label: "规则：指定工单",
    message: "查询工单 WO-1001",
    roles: ["developer", "support"]
  },
  {
    label: "LLM：单工具查询",
    message: "查一下支付相关的工单",
    roles: ["developer", "support"]
  },
  {
    label: "知识检索",
    message: "支付超时类问题以前怎么处理？",
    roles: ["developer", "support"]
  },
  {
    label: "多步引用：查询后转交",
    message:
      "查一下支付相关的工单，把第一个转给张明，原因是让支付组继续跟进",
    roles: ["developer"]
  },
  {
    label: "多步依赖：详情+时间线+历史→转交",
    message:
      "查一下支付相关的工单，把第一条转给张明；转之前先看这个工单的详情、处理时间线和类似历史工单的处理方案，原因写支付组继续跟进",
    roles: ["developer"]
  },
  {
    label: "缺参澄清：没说原因",
    message: "把 WO-1001 转给张明",
    roles: ["developer"]
  },
  {
    label: "完整转交确认",
    message: "把 WO-1001 转给张明，原因是支付组继续跟进",
    roles: ["developer"]
  },
  {
    label: "异步复盘",
    message: "复盘我最近 30 天完结的工单",
    roles: ["developer"]
  },
  {
    label: "新建工单",
    message:
      "新建工单，标题：支付页面验证码不显示，描述：用户支付时验证码区域空白，优先级：高",
    roles: ["support"]
  },
  {
    label: "知识检索（批量导入）",
    message: "批量导入工单卡在解析中，以前怎么处理？",
    roles: ["support"]
  }
];

const intentLabels: Record<string, string> = {
  knowledge_search: "知识检索",
  single_tool: "单工具调用",
  multi_step: "多步骤任务",
  clarify: "需要澄清",
  unsupported: "暂不支持"
};

function newSessionId() {
  return `demo-${crypto.randomUUID().slice(0, 8)}`;
}

function assistantMessage(response: ChatResponse): ChatMessage {
  return {
    id: response.run_id,
    role: "assistant",
    content: response.answer,
    response
  };
}

function App() {
  const [users, setUsers] = useState<User[]>([]);
  const [selectedUserId, setSelectedUserId] = useState("u-dev-1");
  const [sessionId, setSessionId] = useState(newSessionId);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [run, setRun] = useState<ChatResponse | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const scrollAnchor = useRef<HTMLDivElement>(null);

  useEffect(() => {
    getUsers()
      .then((items) => {
        setUsers(items);
        if (!items.some((item) => item.id === selectedUserId)) {
          setSelectedUserId(items[0]?.id || "u-dev-1");
        }
      })
      .catch((requestError) => {
        setError(
          requestError instanceof Error ? requestError.message : "用户加载失败"
        );
      });
  }, []);

  const selectedUser = useMemo(
    () =>
      users.find((item) => item.id === selectedUserId) || {
        id: selectedUserId,
        name: "演示用户",
        role: "developer" as const,
        department: "研发",
        active: true
      },
    [selectedUserId, users]
  );

  const prompts = scenarioPrompts.filter((prompt) =>
    prompt.roles.includes(selectedUser.role)
  );

  useEffect(() => {
    scrollAnchor.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages, busy]);

  async function sendMessage(
    rawMessage: string,
    action?: { action_id: string; action_decision: "confirm" | "cancel" }
  ) {
    const message = (rawMessage || "").trim();
    if (!message || busy) return;
    setError("");
    setBusy(true);
    setMessages((current) => [
      ...current,
      {
        id: `user-${crypto.randomUUID()}`,
        role: "user",
        content: message
      }
    ]);
    try {
      const response = await sendChat({
        message,
        session_id: sessionId,
        user_id: selectedUser.id,
        ...action
      });
      setRun(response);
      setMessages((current) => [...current, assistantMessage(response)]);
    } catch (requestError) {
      setError(
        requestError instanceof Error ? requestError.message : "请求失败，请重试"
      );
    } finally {
      setBusy(false);
    }
  }

  function handlePendingDecision(
    messageId: string,
    actionId: string,
    decision: "confirm" | "cancel",
    label: string
  ) {
    setMessages((current) =>
      current.map((message) =>
        message.id === messageId ? { ...message, resolved: true } : message
      )
    );
    void sendMessage(
      label || (decision === "confirm" ? "确认操作" : "取消操作"),
      {
        action_id: actionId,
        action_decision: decision
      }
    );
  }

  function handleClarification(messageId: string, message: string) {
    setMessages((current) =>
      current.map((item) =>
        item.id === messageId ? { ...item, resolved: true } : item
      )
    );
    void sendMessage(message);
  }

  function switchUser(userId: string) {
    setSelectedUserId(userId);
    setSessionId(newSessionId());
    setMessages([]);
    setRun(null);
    setError("");
  }

  function resetSession() {
    setSessionId(newSessionId());
    setMessages([]);
    setRun(null);
    setError("");
  }

  async function seedPause() {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      const response = await seedPausedRun({
        session_id: sessionId,
        user_id: selectedUser.id
      });
      setRun(response);
      setMessages((current) => [...current, assistantMessage(response)]);
    } catch (requestError) {
      setError(
        requestError instanceof Error ? requestError.message : "模拟暂停失败"
      );
    } finally {
      setBusy(false);
    }
  }

  const started = messages.some((message) => message.role === "user");

  return (
    <div className="app-shell">
      <aside className="utility-rail" aria-label="产品标识">
        <div className="brand-mark" title="Dispatch">
          D
        </div>
        <div className="rail-line" />
        <Activity size={18} strokeWidth={1.7} aria-hidden="true" />
        <div className="rail-vertical">workorder agent</div>
        <div className="rail-live">
          <span />
          live
        </div>
      </aside>

      <main className="workspace">
        <header className="topbar">
          <div className="brand-copy">
            <span className="brand-name">Dispatch</span>
            <span className="brand-path">/ 工单 Agent</span>
          </div>
          <div className="topbar-right">
            <span className="system-state">
              <span />
              本地编排在线
            </span>
            <label className="user-switcher">
              <CircleUserRound size={16} aria-hidden="true" />
              <span className="sr-only">切换演示用户</span>
              <select
                value={selectedUserId}
                onChange={(event) => switchUser(event.target.value)}
              >
                {users.map((user) => (
                  <option key={user.id} value={user.id}>
                    {user.name} · {user.role === "developer" ? "研发" : "技术支持"}
                  </option>
                ))}
              </select>
              <ChevronDown size={14} aria-hidden="true" />
            </label>
            <button
              className="icon-button"
              type="button"
              title="新建会话"
              aria-label="新建会话"
              onClick={resetSession}
            >
              <RotateCcw size={17} />
            </button>
          </div>
        </header>

        <div className="workspace-grid">
          <section className="chat-panel" aria-label="工单对话">
            <div className="chat-heading">
              <div>
                <span className="eyebrow">Conversation</span>
                <h1>工单会话</h1>
              </div>
              <div className="session-meta">
                <MessageSquareText size={15} />
                <span>{sessionId}</span>
              </div>
            </div>

            <div className="chat-scroll" aria-live="polite">
              {!started && (
                <section className="session-intro">
                  <div className="intro-index">01</div>
                  <div>
                    <span className="eyebrow">Current operator</span>
                    <h2>
                      {selectedUser.name}
                      <small>
                        {selectedUser.role === "developer" ? "研发" : "技术支持"} ·{" "}
                        {selectedUser.department}
                      </small>
                    </h2>
                    <p>从一个工单问题开始，或使用下方的演示指令。</p>
                  </div>
                  <div className="intro-glyph" aria-hidden="true">
                    <Ticket size={54} strokeWidth={1.1} />
                    <Database size={23} strokeWidth={1.4} />
                  </div>
                </section>
              )}

              <div className="message-list">
                {messages.map((message) => (
                  <article
                    className={`message message-${message.role}`}
                    key={message.id}
                  >
                    <div className="message-author">
                      {message.role === "user" ? (
                        <CircleUserRound size={15} />
                      ) : (
                        <Bot size={15} />
                      )}
                      <span>
                        {message.role === "user"
                          ? selectedUser.name
                          : "Agent"}
                      </span>
                      {message.response && (
                        <span className="intent-chip">
                          {intentLabels[message.response.intent] ||
                            message.response.intent}
                        </span>
                      )}
                    </div>
                    <div className="message-body">{message.content}</div>

                    {message.response?.citations &&
                      message.response.citations.length > 0 && (
                        <div className="citation-row">
                          <span>引用</span>
                          {message.response.citations.map((citation, index) => (
                            <span
                              className="citation-chip"
                              key={`${message.id}-citation-${index}`}
                            >
                              {String(citation.ticket_id || "history")}
                              <small>
                                {typeof citation.score === "number"
                                  ? citation.score.toFixed(1)
                                  : ""}
                              </small>
                            </span>
                          ))}
                        </div>
                      )}

                    {message.response?.async_task && (
                      <AsyncTaskCard task={message.response.async_task} />
                    )}

                    {message.response?.clarification &&
                      !message.resolved && (
                        <ClarificationForm
                          response={message.response}
                          disabled={busy}
                          onSubmit={(nextMessage) =>
                            handleClarification(message.id, nextMessage)
                          }
                        />
                      )}

                    {message.response?.pending_action &&
                      !message.resolved && (
                        <PendingActionCard
                          action={message.response.pending_action}
                          users={users}
                          disabled={busy}
                          onDecision={(actionId, decision, label) =>
                            handlePendingDecision(
                              message.id,
                              actionId,
                              decision,
                              label
                            )
                          }
                        />
                      )}
                  </article>
                ))}

                {busy && (
                  <article className="message message-assistant message-busy">
                    <div className="message-author">
                      <Bot size={15} />
                      <span>Agent</span>
                    </div>
                    <div className="busy-line">
                      <span />
                      <span />
                      <span />
                      正在执行工单链路
                    </div>
                  </article>
                )}
              </div>
              <div ref={scrollAnchor} />
            </div>

            {error && (
              <div className="error-banner">
                <TriangleAlert size={15} />
                {error}
              </div>
            )}

            <div className="quick-prompts" aria-label="测试场景">
              <span className="quick-label">测试场景</span>
              <button
                type="button"
                className="quick-demo"
                title="创建一个模拟暂停任务，然后点击“接着重试”测试续跑"
                disabled={busy}
                onClick={() => void seedPause()}
              >
                <TriangleAlert size={13} />
                演示：模拟暂停
              </button>
              {prompts.map((prompt) => (
                <button
                  type="button"
                  key={prompt.label}
                  title={prompt.message}
                  disabled={busy}
                  onClick={() => void sendMessage(prompt.message)}
                >
                  <CornerDownLeft size={13} />
                  {prompt.label}
                </button>
              ))}
              {run?.status === "paused" && (
                <button
                  type="button"
                  className="quick-retry"
                  title="从失败步骤继续执行"
                  disabled={busy}
                  onClick={() => void sendMessage("接着重试")}
                >
                  <RotateCcw size={13} />
                  接着重试
                </button>
              )}
            </div>
            <Composer disabled={busy} onSend={(message) => void sendMessage(message)} />
          </section>

          <TraceRail run={run} busy={busy} />
        </div>
      </main>
    </div>
  );
}

export default App;

