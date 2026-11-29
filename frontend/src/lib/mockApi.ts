import type {
  AsyncTask,
  ChatResponse,
  Clarification,
  PendingAction,
  ReviewResult,
  ReviewTicket,
  RouteDecision,
  TaskStatusResponse,
  TraceStep,
  User
} from "./api";
import {
  knowledgeTopics,
  mockKnowledge,
  mockTickets,
  mockUsers,
  type MockTicket
} from "./mockData";

type PendingKind = "transfer" | "create" | "close";

type StoredAction = {
  kind: PendingKind;
  args: Record<string, unknown>;
  sessionId: string;
  userId: string;
};

type PausedRun = {
  runId: string;
  sessionId: string;
  userId: string;
  attempt: number;
};

type MockTask = {
  id: string;
  startedAt: number;
};

const pendingStore = new Map<string, StoredAction>();
const pausedBySession = new Map<string, PausedRun>();
const taskStore = new Map<string, MockTask>();

const priorityLabels: Record<string, string> = {
  low: "低",
  medium: "中",
  high: "高",
  urgent: "紧急"
};

const statusLabels: Record<string, string> = {
  open: "待处理",
  in_progress: "处理中",
  pending_assignment: "待分配",
  closed: "已完结"
};

const userById = new Map(mockUsers.map((user) => [user.id, user]));

function randomHex(length: number) {
  return crypto.randomUUID().replace(/-/g, "").slice(0, length);
}

function delay(ms: number) {
  return new Promise<void>((resolve) => setTimeout(resolve, ms));
}

function hash(input: string) {
  let value = 2166136261;
  for (let index = 0; index < input.length; index += 1) {
    value ^= input.charCodeAt(index);
    value = Math.imul(value, 16777619);
  }
  return Math.abs(value);
}

function duration(seed: string, min: number, max: number) {
  return min + (hash(seed) % Math.max(1, max - min + 1));
}

function formatTime(value: string | null | undefined) {
  if (!value) return "—";
  return value.slice(0, 16).replace("T", " ");
}

function ticketLine(ticket: MockTicket, index?: number) {
  const prefix = index === undefined ? "-" : `${index + 1}.`;
  return `${prefix} ${ticket.id}｜${ticket.title}｜优先级 ${
    priorityLabels[ticket.priority] || ticket.priority
  }｜更新于 ${formatTime(ticket.updated_at)}`;
}

function getUser(userId: string): User {
  const user = userById.get(userId);
  if (!user) throw new Error("用户不存在");
  return user;
}

function userByName(name: string) {
  return mockUsers.find((user) => user.name === name);
}

function matchTarget(message: string) {
  return mockUsers.find((user) => message.includes(user.name)) || null;
}

function extractTicketId(message: string) {
  return message.match(/WO-\d+/i)?.[0]?.toUpperCase() || "";
}

function extractReason(message: string) {
  const match = message.match(
    /(?:转交)?原因(?:是|为)?[：:]?\s*([^。；\n]+)/
  );
  return match?.[1]?.trim() || "";
}

function extractResolution(message: string) {
  const match = message.match(/(?:解决方案|处理方案|完结原因)[：:]\s*([^。；\n]+)/);
  return match?.[1]?.trim() || "";
}

function extractCreateFields(message: string) {
  const title = message.match(/标题[：:]\s*([^，,。\n]+)/)?.[1]?.trim() || "";
  const description =
    message
      .match(/描述[：:]\s*([\s\S]+?)(?=[，,]\s*优先级|$)/)?.[1]
      ?.trim() || "";
  const priority =
    message.match(/优先级[：:]\s*(紧急|高|中|低)/)?.[1] || "中";
  const priorityKey =
    Object.entries(priorityLabels).find(([, label]) => label === priority)?.[0] ||
    "medium";
  return { title, description, priority: priorityKey };
}

function knowledgeFor(message: string) {
  const topic =
    Object.keys(knowledgeTopics).find(
      (key) => key !== "默认" && message.includes(key)
    ) || "默认";
  const ids = knowledgeTopics[topic] || knowledgeTopics.默认;
  return {
    topic,
    items: ids
      .map((id) => mockKnowledge.find((item) => item.ticket_id === id))
      .filter((item): item is (typeof mockKnowledge)[number] => Boolean(item))
  };
}

function closedTickets() {
  return mockTickets.filter((ticket) => ticket.status === "closed");
}

function buildReviewResult(): ReviewResult {
  const closed = closedTickets();
  const priority: Record<string, number> = {};
  const category: Record<string, number> = {};
  let hours = 0;
  let counted = 0;

  for (const ticket of closed) {
    priority[ticket.priority] = (priority[ticket.priority] || 0) + 1;
    category[ticket.category] = (category[ticket.category] || 0) + 1;
    const span =
      (new Date(ticket.updated_at).getTime() -
        new Date(ticket.created_at).getTime()) /
      3600000;
    if (Number.isFinite(span) && span > 0) {
      hours += span;
      counted += 1;
    }
  }

  const topCategories = Object.entries(category)
    .sort(([, left], [, right]) => right - left)
    .slice(0, 3)
    .map(([name, count]) => `${name} ${count} 条`)
    .join("、");

  const tickets: ReviewTicket[] = closed
    .slice()
    .sort(
      (left, right) =>
        new Date(right.updated_at).getTime() -
        new Date(left.updated_at).getTime()
    )
    .slice(0, 6)
    .map((ticket) => ({
      id: ticket.id,
      title: ticket.title,
      priority: ticket.priority,
      category: ticket.category,
      updated_at: ticket.updated_at,
      resolution: ticket.resolution
    }));

  return {
    summary: `最近 30 天共完结 ${closed.length} 条工单，${topCategories} 是主要来源。支付与接口异常类问题复现率最高，且多数与回调幂等、超时配置和批处理边界有关。`,
    highlights: [
      "支付类工单集中在回调幂等与状态机，WO-1005 的处理方案已被后续工单复用。",
      "接口异常类问题多数通过统一超时配置和拆分限流桶解决，平均处理时长低于整体均值。",
      "异步任务类问题（WO-1020、WO-1024）都指向批次大小与队列积压，属于同一类结构性问题。"
    ],
    risks: [
      "高优先级与紧急工单占比仍偏高，发布与配置类问题一旦发生影响面较大。",
      "批量导入与对账任务缺少统一的批次上限，凌晨高峰仍可能再次堆积。",
      "多条工单依赖人工补充原因，信息缺失会拉长首次响应时间。"
    ],
    suggestions: [
      "将支付回调的幂等键与时间戳校验沉淀为公共组件，新接入渠道直接复用。",
      "为队列任务统一配置单批大小、最大任务数与积压告警阈值。",
      "在创建工单时对支付、发布类问题强制填写复现步骤，减少后续澄清。"
    ],
    source: "llm",
    stats: {
      total: closed.length,
      priority,
      category,
      avg_close_hours: counted ? Number((hours / counted).toFixed(1)) : null
    },
    tickets
  };
}

function makeRoute(input: {
  intent: string;
  tool?: string | null;
  toolArguments?: Record<string, unknown>;
  steps?: Array<{ tool: string; arguments: Record<string, unknown> }>;
  source: string;
  reason: string;
  confidence?: number;
  missing?: string[];
}): RouteDecision {
  return {
    intent: input.intent,
    confidence: input.confidence ?? 0.92,
    missing_slots: input.missing ?? [],
    tool: input.tool ?? null,
    tool_arguments: input.toolArguments ?? {},
    steps: input.steps ?? [],
    pending_decision: null,
    pending_action_id: null,
    source: input.source,
    reason: input.reason
  };
}

type StepInput = {
  node: string;
  title: string;
  detail: string;
  status?: TraceStep["status"];
  tool?: string | null;
  arguments?: Record<string, unknown>;
  duration?: number;
  meta?: Record<string, unknown>;
};

function stepper() {
  let index = 0;
  return (input: StepInput): TraceStep => {
    index += 1;
    return {
      id: `step-${index}`,
      node: input.node,
      title: input.title,
      status: input.status ?? "done",
      detail: input.detail,
      tool: input.tool ?? null,
      arguments: input.arguments ?? {},
      duration_ms: input.duration ?? 0,
      meta: input.meta ?? {}
    };
  };
}

function makeResponse(
  user: User,
  runId: string,
  input: {
    status: ChatResponse["status"];
    answer: string;
    intent: string;
    route: RouteDecision;
    actions: TraceStep[];
    citations?: Array<Record<string, unknown>>;
    clarification?: Clarification | null;
    pendingAction?: PendingAction | null;
    asyncTask?: AsyncTask | null;
    resumeFromStep?: string | null;
    attempt?: number;
  }
): ChatResponse {
  return {
    run_id: runId,
    status: input.status,
    answer: input.answer,
    intent: input.intent,
    user,
    route: input.route,
    actions: input.actions,
    citations: input.citations ?? [],
    clarification: input.clarification ?? null,
    pending_action: input.pendingAction ?? null,
    async_task: input.asyncTask ?? null,
    plan: null,
    resume_from_step: input.resumeFromStep ?? null,
    attempt: input.attempt ?? 1
  };
}

function pendingAction(
  actionId: string,
  tool: string,
  title: string,
  args: Record<string, unknown>,
  confirmLabel: string,
  cancelLabel: string
): PendingAction {
  return {
    action_id: actionId,
    tool,
    arguments: args,
    title,
    warning: "该操作会修改工单数据，确认后立即执行。",
    expires_at: new Date(Date.now() + 10 * 60 * 1000).toISOString(),
    confirm_label: confirmLabel,
    cancel_label: cancelLabel
  };
}

/* ------------------------------------------------------------------ */
/* Scenario: rule based queries                                        */
/* ------------------------------------------------------------------ */

function pendingTicketQuery(user: User, message: string) {
  const step = stepper();
  const runId = `run-${randomHex(12)}`;
  const tickets = mockTickets.filter(
    (ticket) =>
      ticket.assignee_id === user.id &&
      (ticket.status === "open" || ticket.status === "in_progress")
  );

  const answer = tickets.length
    ? `我查到以下待处理工单：\n\n${tickets
        .slice(0, 5)
        .map((ticket) => ticketLine(ticket))
        .join("\n")}`
    : "没有找到符合条件的待处理工单。";

  const route = makeRoute({
    intent: "single_tool",
    tool: "query_tickets",
    toolArguments: { assignee_id: user.id, status: "open" },
    steps: [
      {
        tool: "query_tickets",
        arguments: { assignee_id: user.id, status: "open" }
      }
    ],
    source: "rule",
    reason: "规则：待处理工单查询",
    confidence: 1
  });

  return makeResponse(user, runId, {
    status: "completed",
    answer,
    intent: "single_tool",
    route,
    actions: [
      step({
        node: "route",
        title: "规则命中：待处理工单",
        detail: "正则匹配「待处理」→ query_tickets",
        arguments: { status: "open", assignee_id: user.id },
        duration: duration(message, 2, 6)
      }),
      step({
        node: "validate",
        title: "参数校验通过",
        detail: "assignee_id 与 status 均合法，无需模型规划",
        duration: duration(message + "v", 2, 5)
      }),
      step({
        node: "execute",
        title: "查询待处理工单",
        detail: `命中 ${tickets.length} 条工单`,
        tool: "query_tickets",
        arguments: { assignee_id: user.id, status: "open" },
        duration: duration(message + "q", 18, 46)
      }),
      step({
        node: "finalize",
        title: "生成最终响应",
        detail: "组装工单列表，响应状态：completed"
      })
    ]
  });
}

function ticketDetail(user: User, message: string) {
  const step = stepper();
  const runId = `run-${randomHex(12)}`;
  const ticketId = extractTicketId(message);
  const ticket = mockTickets.find((item) => item.id === ticketId);

  if (!ticket) {
    return makeResponse(user, runId, {
      status: "failed",
      answer: `没有找到工单 ${ticketId || "(未提供工单号)"}。`,
      intent: "single_tool",
      route: makeRoute({
        intent: "single_tool",
        tool: "get_ticket",
        toolArguments: { ticket_id: ticketId },
        steps: [{ tool: "get_ticket", arguments: { ticket_id: ticketId } }],
        source: "rule",
        reason: "规则：指定工单查询"
      }),
      actions: [
        step({
          node: "route",
          title: "规则命中：指定工单查询",
          detail: `正则提取工单号 ${ticketId}`,
          tool: "get_ticket",
          arguments: { ticket_id: ticketId }
        }),
        step({
          node: "execute",
          title: "查询工单详情",
          detail: "未命中该工单",
          status: "error",
          tool: "get_ticket",
          arguments: { ticket_id: ticketId },
          duration: duration(message, 12, 30)
        })
      ]
    });
  }

  const assignee = ticket.assignee_id
    ? userById.get(ticket.assignee_id)
    : undefined;
  const creator = userById.get(ticket.creator_id);

  const answer = [
    `工单详情：${ticket.id}｜${ticket.title}｜状态 ${
      statusLabels[ticket.status] || ticket.status
    }｜优先级 ${priorityLabels[ticket.priority] || ticket.priority}。`,
    "",
    `分类：${ticket.category}`,
    `负责人：${assignee ? `${assignee.name} · ${assignee.department}` : "待分配"}`,
    `创建人：${creator ? creator.name : ticket.creator_id}`,
    `更新时间：${formatTime(ticket.updated_at)}`,
    "",
    `描述：${ticket.description}`
  ].join("\n");

  return makeResponse(user, runId, {
    status: "completed",
    answer,
    intent: "single_tool",
    route: makeRoute({
      intent: "single_tool",
      tool: "get_ticket",
      toolArguments: { ticket_id: ticket.id },
      steps: [{ tool: "get_ticket", arguments: { ticket_id: ticket.id } }],
      source: "rule",
      reason: "规则：指定工单查询",
      confidence: 1
    }),
    actions: [
      step({
        node: "route",
        title: "规则命中：指定工单查询",
        detail: `正则提取工单号 ${ticket.id} → get_ticket`,
        tool: "get_ticket",
        arguments: { ticket_id: ticket.id },
        duration: duration(message, 2, 6)
      }),
      step({
        node: "validate",
        title: "参数校验通过",
        detail: "ticket_id 格式合法",
        duration: duration(message + "v", 2, 4)
      }),
      step({
        node: "execute",
        title: "查询工单详情",
        detail: `命中 ${ticket.id}，状态 ${statusLabels[ticket.status] || ticket.status}`,
        tool: "get_ticket",
        arguments: { ticket_id: ticket.id },
        duration: duration(message + "exec", 16, 40)
      }),
      step({
        node: "finalize",
        title: "生成最终响应",
        detail: "响应状态：completed"
      })
    ]
  });
}

function singleToolQuery(user: User, message: string) {
  const step = stepper();
  const runId = `run-${randomHex(12)}`;
  let args: Record<string, unknown> = {};
  let tickets: MockTicket[] = [];

  if (message.includes("支付")) {
    args = { category: "支付" };
    tickets = mockTickets.filter((ticket) => ticket.category === "支付");
  } else if (message.includes("批量导入")) {
    args = { keyword: "批量导入" };
    tickets = mockTickets.filter(
      (ticket) =>
        ticket.title.includes("批量导入") ||
        ticket.description.includes("批量导入")
    );
  } else if (message.includes("权限")) {
    args = { category: "权限" };
    tickets = mockTickets.filter((ticket) => ticket.category === "权限");
  } else if (message.includes("验证码")) {
    args = { keyword: "验证码" };
    tickets = mockTickets.filter(
      (ticket) =>
        ticket.title.includes("验证码") ||
        ticket.description.includes("验证码")
    );
  } else {
    args = { keyword: message.replace(/[，。,.!?！？]/g, "").slice(0, 20) };
    tickets = mockTickets.filter((ticket) =>
      ticket.title.includes(message.slice(0, 4))
    );
  }

  const answer = tickets.length
    ? `我查到以下工单：\n\n${tickets
        .slice(0, 5)
        .map((ticket) => ticketLine(ticket))
        .join("\n")}`
    : "没有找到符合条件的工单。";

  const route = makeRoute({
    intent: "single_tool",
    tool: "query_tickets",
    toolArguments: args,
    steps: [{ tool: "query_tickets", arguments: args }],
    source: "llm",
    reason: "LLM 规划：单工具查询",
    confidence: 0.88
  });

  return makeResponse(user, runId, {
    status: "completed",
    answer,
    intent: "single_tool",
    route,
    actions: [
      step({
        node: "route",
        title: "LLM 路由：单工具查询",
        detail: `模型识别查询意图，置信度 0.88`,
        duration: duration(message, 120, 260)
      }),
      step({
        node: "plan",
        title: "生成执行计划",
        detail: `1 步计划：query_tickets(${JSON.stringify(args)})`,
        tool: "query_tickets",
        arguments: args,
        duration: duration(message + "plan", 80, 180)
      }),
      step({
        node: "validate",
        title: "静态校验通过",
        detail: "工具在白名单内，参数类型合法",
        duration: duration(message + "v", 2, 6)
      }),
      step({
        node: "execute",
        title: "执行工具调用",
        detail: `命中 ${tickets.length} 条工单`,
        tool: "query_tickets",
        arguments: args,
        duration: duration(message + "exec", 24, 68)
      }),
      step({
        node: "finalize",
        title: "生成最终响应",
        detail: "响应状态：completed"
      })
    ]
  });
}

/* ------------------------------------------------------------------ */
/* Scenario: knowledge search                                          */
/* ------------------------------------------------------------------ */

function knowledgeSearch(user: User, message: string) {
  const step = stepper();
  const runId = `run-${randomHex(12)}`;
  const { topic, items } = knowledgeFor(message);
  const query = message.replace(/[？?。]/g, "").slice(0, 30);

  const answer = items.length
    ? `关于「${topic}」相关的历史处理，检索到 ${items.length} 条相近记录：\n\n${items
        .map(
          (item, index) =>
            `${index + 1}. ${item.ticket_id} · ${item.title}（相关度 ${item.score.toFixed(2)}）\n问题：${item.snippet}\n处理：${item.resolution}`
        )
        .join(
          "\n\n"
        )}\n\n建议：优先复用上述已验证方案，并在处理记录中补充本次差异点。`
    : "没有检索到相近的历史处理记录，建议扩大时间范围或换用更具体的关键词。";

  const route = makeRoute({
    intent: "knowledge_search",
    tool: "search_history",
    toolArguments: { query, limit: 5 },
    steps: [{ tool: "search_history", arguments: { query, limit: 5 } }],
    source: "llm",
    reason: "LLM 规划：知识检索",
    confidence: 0.86
  });

  return makeResponse(user, runId, {
    status: "completed",
    answer,
    intent: "knowledge_search",
    route,
    citations: items.map((item) => ({
      ticket_id: item.ticket_id,
      title: item.title,
      category: item.category,
      score: item.score
    })),
    actions: [
      step({
        node: "route",
        title: "LLM 路由：知识检索",
        detail: "识别为历史经验检索，进入 RAG 工作流",
        duration: duration(message, 140, 280)
      }),
      step({
        node: "plan",
        title: "生成检索计划",
        detail: "两路召回：向量检索 + MySQL 关键词检索",
        tool: "search_history",
        arguments: { query, limit: 5 },
        duration: duration(message + "plan", 60, 140)
      }),
      step({
        node: "execute",
        title: "检索历史工单",
        detail: `召回 ${items.length + 2} 条候选记录`,
        tool: "search_history",
        arguments: { query, limit: 5, mode: "hybrid" },
        duration: duration(message + "exec", 48, 110)
      }),
      step({
        node: "execute",
        title: "重排与质量判断",
        detail: `LLM 重排后保留 ${items.length} 条高相关记录`,
        duration: duration(message + "rerank", 90, 220)
      }),
      step({
        node: "compact",
        title: "压缩检索上下文",
        detail: "原始结果外置，仅保留摘要与引用写入状态",
        duration: duration(message + "compact", 8, 20)
      }),
      step({
        node: "finalize",
        title: "生成最终响应",
        detail: "附带回溯引用，响应状态：completed"
      })
    ]
  });
}

/* ------------------------------------------------------------------ */
/* Scenario: writes (transfer / create / close)                         */
/* ------------------------------------------------------------------ */

function requestTransfer(
  user: User,
  message: string,
  ticket: MockTicket,
  target: User,
  reason: string
) {
  if (!reason) {
    const step = stepper();
    const runId = `run-${randomHex(12)}`;
    const clarification: Clarification = {
      question: `转交 ${ticket.id} 给${target.name}前，需要补充转交原因。`,
      fields: [
        {
          key: "reason",
          label: "转交原因",
          placeholder: "例如：需要支付组继续跟进",
          required: true
        }
      ],
      missing_slots: ["reason"],
      source_step: "s1",
      source_message: message
    };
    return makeResponse(user, runId, {
      status: "need_clarification",
      answer: clarification.question,
      intent: "clarify",
      route: makeRoute({
        intent: "clarify",
        tool: "transfer_ticket",
        toolArguments: { ticket_id: ticket.id, target_name: target.name },
        steps: [
          {
            tool: "transfer_ticket",
            arguments: { ticket_id: ticket.id, target_name: target.name }
          }
        ],
        source: "llm",
        reason: "LLM 规划：缺少转交原因",
        missing: ["reason"]
      }),
      clarification,
      actions: [
        step({
          node: "route",
          title: "LLM 路由：转交工单",
          detail: `识别写操作：${ticket.id} → ${target.name}`,
          duration: duration(message, 120, 240)
        }),
        step({
          node: "plan",
          title: "生成执行计划",
          detail: "transfer_ticket 缺少必填参数 reason",
          tool: "transfer_ticket",
          arguments: { ticket_id: ticket.id, target_name: target.name },
          duration: duration(message + "plan", 70, 160)
        }),
        step({
          node: "validate",
          title: "静态校验：缺少必要参数",
          detail: "reason 为空，写操作未提交执行",
          status: "warning",
          meta: { missing_slots: ["reason"] }
        })
      ]
    });
  }

  const step = stepper();
  const runId = `run-${randomHex(12)}`;
  const actionId = `act-${randomHex(12)}`;
  const args = {
    ticket_id: ticket.id,
    target_user_id: target.id,
    reason
  };
  pendingStore.set(actionId, {
    kind: "transfer",
    args,
    sessionId: "pending-transfer",
    userId: user.id
  });
  const pending = pendingAction(
    actionId,
    "transfer_ticket",
    "确认转交工单",
    args,
    "确认转交",
    "取消转交"
  );

  return makeResponse(user, runId, {
    status: "need_confirmation",
    answer: `「确认转交工单」已准备好，请核对参数后确认执行。\n\n${ticket.id}｜${ticket.title}\n转交对象：${target.name} · ${target.department}\n转交原因：${reason}`,
    intent: "single_tool",
    route: makeRoute({
      intent: "single_tool",
      tool: "transfer_ticket",
      toolArguments: args,
      steps: [{ tool: "transfer_ticket", arguments: args }],
      source: "llm",
      reason: "LLM 规划：转交工单"
    }),
    pendingAction: pending,
    actions: [
      step({
        node: "route",
        title: "LLM 路由：转交工单",
        detail: `识别写操作：${ticket.id} → ${target.name}`,
        duration: duration(message, 120, 240)
      }),
      step({
        node: "plan",
        title: "生成执行计划",
        detail: "1 步计划：transfer_ticket（写操作）",
        tool: "transfer_ticket",
        arguments: args,
        duration: duration(message + "plan", 70, 160)
      }),
      step({
        node: "validate",
        title: "静态校验通过",
        detail: "工具权限、写操作位置、必填参数均合法",
        duration: duration(message + "v", 3, 8)
      }),
      step({
        node: "confirm",
        title: "等待用户确认",
        detail: `确认转交工单：${ticket.id} → ${target.name}`,
        status: "active",
        tool: "transfer_ticket",
        arguments: args
      })
    ]
  });
}

function multiStepTransfer(user: User, message: string) {
  const step = stepper();
  const runId = `run-${randomHex(12)}`;
  const target = matchTarget(message) || userByName("张明");
  const reason = extractReason(message);
  const fullDependency = /详情|时间线|历史/.test(message);
  const paymentTickets = mockTickets.filter(
    (ticket) => ticket.category === "支付"
  );
  const ticket = paymentTickets[0] || mockTickets[0];

  if (!target || !reason) {
    const clarification: Clarification = {
      question: target
        ? "转交前需要补充转交原因。"
        : "需要补充转交对象和转交原因。",
      fields: [
        ...(target
          ? []
          : [
              {
                key: "target_user_id",
                label: "转交对象",
                placeholder: "例如：张明",
                required: true
              }
            ]),
        {
          key: "reason",
          label: "转交原因",
          placeholder: "例如：让支付组继续跟进",
          required: true
        }
      ],
      missing_slots: target ? ["reason"] : ["target_user_id", "reason"],
      source_step: "s0",
      source_message: message
    };
    return makeResponse(user, runId, {
      status: "need_clarification",
      answer: clarification.question,
      intent: "clarify",
      route: makeRoute({
        intent: "clarify",
        tool: "transfer_ticket",
        toolArguments: { ticket_id: ticket.id, target_name: target?.name },
        source: "llm",
        reason: "LLM 规划：多步任务缺少必要参数",
        missing: clarification.missing_slots
      }),
      clarification,
      actions: [
        step({
          node: "route",
          title: "LLM 路由：多步骤任务",
          detail: "识别查询 + 写操作，但缺少写操作参数",
          duration: duration(message, 150, 280)
        }),
        step({
          node: "validate",
          title: "静态校验：缺少必要参数",
          detail: `缺少：${(clarification.missing_slots || []).join("、")}`,
          status: "warning"
        })
      ]
    });
  }

  const readSteps = [
    {
      node: "execute",
      title: "查询支付相关工单",
      detail: `命中 ${paymentTickets.length} 条工单，首条 ${ticket.id}`,
      tool: "query_tickets",
      arguments: { category: "支付" },
      duration: duration(message + "q", 26, 60)
    },
    ...(fullDependency
      ? [
          {
            node: "execute",
            title: "读取工单详情",
            detail: `${ticket.id}｜${ticket.title}`,
            tool: "get_ticket",
            arguments: { ticket_id: { $ref: "s0.list.0.id" } },
            duration: duration(message + "d", 18, 44)
          },
          {
            node: "execute",
            title: "读取处理时间线",
            detail: `${ticket.id} 共 4 条处理记录`,
            tool: "get_ticket_events",
            arguments: { ticket_id: { $ref: "s0.list.0.id" } },
            duration: duration(message + "e", 20, 48)
          },
          {
            node: "execute",
            title: "检索相似历史工单",
            detail: "召回 3 条与支付回调相关的历史记录",
            tool: "search_history",
            arguments: {
              query: `${ticket.title} 处理方案`,
              limit: 3
            },
            duration: duration(message + "h", 60, 130)
          }
        ]
      : []),
    {
      node: "execute",
      title: "解析引用参数",
      detail: "$ref s0.list.0.id → " + ticket.id,
      duration: duration(message + "ref", 3, 9)
    }
  ];

  const args = {
    ticket_id: ticket.id,
    target_user_id: target.id,
    reason
  };
  const actionId = `act-${randomHex(12)}`;
  pendingStore.set(actionId, {
    kind: "transfer",
    args,
    sessionId: "pending-transfer",
    userId: user.id
  });
  const pending = pendingAction(
    actionId,
    "transfer_ticket",
    "确认转交工单",
    args,
    "确认转交",
    "取消转交"
  );

  const planSteps = [
    { tool: "query_tickets", arguments: { category: "支付" } },
    ...(fullDependency
      ? [
          {
            tool: "get_ticket",
            arguments: { ticket_id: { $ref: "s0.list.0.id" } }
          },
          {
            tool: "get_ticket_events",
            arguments: { ticket_id: { $ref: "s0.list.0.id" } }
          },
          {
            tool: "search_history",
            arguments: {
              query: { $ref: "s0.list.0.title" },
              limit: 3
            }
          }
        ]
      : []),
    {
      tool: "transfer_ticket",
      arguments: {
        ticket_id: { $ref: "s0.list.0.id" },
        target_user_id: target.id,
        reason
      }
    }
  ];

  return makeResponse(user, runId, {
    status: "need_confirmation",
    answer: `「确认转交工单」已准备好，请核对参数后确认执行。\n\n${
      ticket.id
    }｜${ticket.title}\n转交对象：${target.name} · ${target.department}\n转交原因：${reason}${
      fullDependency
        ? "\n\n执行前已读取工单详情、处理时间线和相似历史方案，确认后将按上述上下文继续。"
        : ""
    }`,
    intent: "multi_step",
    route: makeRoute({
      intent: "multi_step",
      tool: "query_tickets",
      toolArguments: { category: "支付" },
      steps: planSteps,
      source: "llm",
      reason: "LLM 生成多步计划：查询 → 转交"
    }),
    pendingAction: pending,
    actions: [
      step({
        node: "route",
        title: "LLM 路由：多步骤任务",
        detail: `识别查询 + 写操作，生成 ${planSteps.length} 步计划`,
        duration: duration(message, 180, 320)
      }),
      step({
        node: "plan",
        title: "生成执行计划",
        detail: "query_tickets → transfer_ticket（$ref 引用首条结果）",
        tool: "query_tickets",
        arguments: { category: "支付" },
        duration: duration(message + "plan", 110, 230)
      }),
      step({
        node: "validate",
        title: "静态校验通过",
        detail: "工具权限、写操作位置、引用路径均合法",
        duration: duration(message + "v", 4, 10)
      }),
      ...readSteps.map((item) => step(item)),
      step({
        node: "confirm",
        title: "等待用户确认",
        detail: `确认转交工单：${ticket.id} → ${target.name}`,
        status: "active",
        tool: "transfer_ticket",
        arguments: args
      })
    ]
  });
}

function transfer(user: User, message: string) {
  const ticketId = extractTicketId(message);
  const target = matchTarget(message);
  const reason = extractReason(message);

  if (ticketId && target) {
    const ticket = mockTickets.find((item) => item.id === ticketId);
    if (!ticket) {
      return makeResponse(user, `run-${randomHex(12)}`, {
        status: "failed",
        answer: `没有找到工单 ${ticketId}。`,
        intent: "single_tool",
        route: makeRoute({
          intent: "single_tool",
          tool: "transfer_ticket",
          toolArguments: { ticket_id: ticketId },
          source: "llm",
          reason: "LLM 规划：转交工单"
        }),
        actions: []
      });
    }
    return requestTransfer(user, message, ticket, target, reason);
  }

  if (!ticketId && target) {
    return multiStepTransfer(user, message);
  }

  return makeResponse(user, `run-${randomHex(12)}`, {
    status: "need_clarification",
    answer: "需要补充工单号和转交对象。",
    intent: "clarify",
    route: makeRoute({
      intent: "clarify",
      tool: "transfer_ticket",
      source: "llm",
      reason: "LLM 规划：缺少必要参数",
      missing: ["ticket_id", "target_user_id"]
    }),
    clarification: {
      question: "转交工单需要先确认工单号和转交对象。",
      fields: [
        {
          key: "ticket_id",
          label: "工单号",
          placeholder: "例如 WO-1001",
          required: true
        },
        {
          key: "target_user_id",
          label: "转交对象",
          placeholder: "例如 张明",
          required: true
        },
        {
          key: "reason",
          label: "转交原因",
          placeholder: "例如 需要支付组继续跟进",
          required: true
        }
      ],
      missing_slots: ["ticket_id", "target_user_id", "reason"],
      source_message: message
    },
    actions: []
  });
}

function createTicket(user: User, message: string) {
  const step = stepper();
  const runId = `run-${randomHex(12)}`;
  const fields = extractCreateFields(message);

  if (!fields.title || !fields.description) {
    const missing = [
      ...(fields.title ? [] : ["title"]),
      ...(fields.description ? [] : ["description"])
    ];
    const clarification: Clarification = {
      question: "创建工单还需要补充标题和描述。",
      fields: [
        ...(fields.title
          ? []
          : [
              {
                key: "title",
                label: "标题",
                placeholder: "例如 支付页面验证码不显示",
                required: true
              }
            ]),
        ...(fields.description
          ? []
          : [
              {
                key: "description",
                label: "描述",
                placeholder: "描述问题现象、影响范围和复现方式",
                required: true
              }
            ]),
        {
          key: "priority",
          label: "优先级",
          placeholder: "高 / 中 / 低",
          required: false
        }
      ],
      missing_slots: missing,
      source_message: message
    };
    return makeResponse(user, runId, {
      status: "need_clarification",
      answer: clarification.question,
      intent: "clarify",
      route: makeRoute({
        intent: "clarify",
        tool: "create_ticket",
        toolArguments: {},
        source: "llm",
        reason: "LLM 规划：创建工单缺少必要参数",
        missing
      }),
      clarification,
      actions: [
        step({
          node: "route",
          title: "LLM 路由：创建工单",
          detail: "识别写操作，但标题或描述为空",
          duration: duration(message, 130, 260)
        }),
        step({
          node: "validate",
          title: "静态校验：缺少必要参数",
          detail: `缺少：${missing.join("、")}`,
          status: "warning"
        })
      ]
    });
  }

  const args = {
    title: fields.title,
    description: fields.description,
    priority: fields.priority
  };
  const actionId = `act-${randomHex(12)}`;
  pendingStore.set(actionId, {
    kind: "create",
    args,
    sessionId: "pending-create",
    userId: user.id
  });
  const pending = pendingAction(
    actionId,
    "create_ticket",
    "确认创建工单",
    args,
    "确认创建",
    "取消创建"
  );

  return makeResponse(user, runId, {
    status: "need_confirmation",
    answer: `「确认创建工单」已准备好，请核对参数后确认执行。\n\n标题：${fields.title}\n优先级：${
      priorityLabels[fields.priority] || fields.priority
    }\n描述：${fields.description}`,
    intent: "single_tool",
    route: makeRoute({
      intent: "single_tool",
      tool: "create_ticket",
      toolArguments: args,
      steps: [{ tool: "create_ticket", arguments: args }],
      source: "llm",
      reason: "LLM 规划：创建工单"
    }),
    pendingAction: pending,
    actions: [
      step({
        node: "route",
        title: "LLM 路由：创建工单",
        detail: "识别写操作，提取标题、描述和优先级",
        duration: duration(message, 140, 280)
      }),
      step({
        node: "plan",
        title: "生成执行计划",
        detail: "1 步计划：create_ticket（写操作）",
        tool: "create_ticket",
        arguments: args,
        duration: duration(message + "plan", 80, 170)
      }),
      step({
        node: "validate",
        title: "静态校验通过",
        detail: "当前角色具备创建工单权限",
        duration: duration(message + "v", 3, 8)
      }),
      step({
        node: "confirm",
        title: "等待用户确认",
        detail: `确认创建工单：${fields.title}`,
        status: "active",
        tool: "create_ticket",
        arguments: args
      })
    ]
  });
}

function closeTicket(user: User, message: string) {
  const step = stepper();
  const runId = `run-${randomHex(12)}`;
  const ticketId = extractTicketId(message);
  const ticket = mockTickets.find((item) => item.id === ticketId);
  const resolution = extractResolution(message);

  if (!ticket || !resolution) {
    const missing = [
      ...(ticket ? [] : ["ticket_id"]),
      ...(resolution ? [] : ["resolution"])
    ];
    const clarification: Clarification = {
      question: ticket
        ? "完结工单前需要补充解决方案。"
        : "需要先确认要完结的工单号和解决方案。",
      fields: [
        ...(ticket
          ? []
          : [
              {
                key: "ticket_id",
                label: "工单号",
                placeholder: "例如 WO-1001",
                required: true
              }
            ]),
        {
          key: "resolution",
          label: "解决方案",
          placeholder: "描述最终处理方式",
          required: true
        }
      ],
      missing_slots: missing,
      source_message: message
    };
    return makeResponse(user, runId, {
      status: "need_clarification",
      answer: clarification.question,
      intent: "clarify",
      route: makeRoute({
        intent: "clarify",
        tool: "close_ticket",
        toolArguments: ticket ? { ticket_id: ticket.id } : {},
        source: "llm",
        reason: "LLM 规划：完结工单缺少必要参数",
        missing
      }),
      clarification,
      actions: [
        step({
          node: "route",
          title: "LLM 路由：完结工单",
          detail: "识别写操作，但参数不完整",
          duration: duration(message, 130, 250)
        }),
        step({
          node: "validate",
          title: "静态校验：缺少必要参数",
          detail: `缺少：${missing.join("、")}`,
          status: "warning"
        })
      ]
    });
  }

  const args = { ticket_id: ticket.id, resolution };
  const actionId = `act-${randomHex(12)}`;
  pendingStore.set(actionId, {
    kind: "close",
    args,
    sessionId: "pending-close",
    userId: user.id
  });
  const pending = pendingAction(
    actionId,
    "close_ticket",
    "确认完结工单",
    args,
    "确认完结",
    "取消完结"
  );

  return makeResponse(user, runId, {
    status: "need_confirmation",
    answer: `「确认完结工单」已准备好，请核对参数后确认执行。\n\n${ticket.id}｜${ticket.title}\n解决方案：${resolution}`,
    intent: "single_tool",
    route: makeRoute({
      intent: "single_tool",
      tool: "close_ticket",
      toolArguments: args,
      steps: [{ tool: "close_ticket", arguments: args }],
      source: "llm",
      reason: "LLM 规划：完结工单"
    }),
    pendingAction: pending,
    actions: [
      step({
        node: "route",
        title: "LLM 路由：完结工单",
        detail: `识别写操作：${ticket.id}`,
        duration: duration(message, 130, 250)
      }),
      step({
        node: "plan",
        title: "生成执行计划",
        detail: "1 步计划：close_ticket（写操作）",
        tool: "close_ticket",
        arguments: args,
        duration: duration(message + "plan", 70, 160)
      }),
      step({
        node: "validate",
        title: "静态校验通过",
        detail: "工单存在且当前用户有权限完结",
        duration: duration(message + "v", 3, 8)
      }),
      step({
        node: "confirm",
        title: "等待用户确认",
        detail: `确认完结工单：${ticket.id}`,
        status: "active",
        tool: "close_ticket",
        arguments: args
      })
    ]
  });
}

/* ------------------------------------------------------------------ */
/* Scenario: async review                                              */
/* ------------------------------------------------------------------ */

function asyncReview(user: User, message: string) {
  const step = stepper();
  const runId = `run-${randomHex(12)}`;
  const taskId = `task-${randomHex(12)}`;
  taskStore.set(taskId, { id: taskId, startedAt: Date.now() });

  return makeResponse(user, runId, {
    status: "completed",
    answer: `复盘任务已提交，正在独立 Worker 中查询最近 30 天完结工单并生成分析。\n\n任务号：${taskId}\n主对话不会被阻塞，完成后结果会显示在上方卡片。`,
    intent: "single_tool",
    route: makeRoute({
      intent: "single_tool",
      tool: "review_tickets",
      toolArguments: { days: 30, user_id: user.id },
      steps: [
        { tool: "review_tickets", arguments: { days: 30, user_id: user.id } }
      ],
      source: "llm",
      reason: "LLM 规划：异步复盘"
    }),
    asyncTask: { task_id: taskId, status: "queued", phase: "queued" },
    actions: [
      step({
        node: "route",
        title: "LLM 路由：异步复盘",
        detail: "识别为复盘任务，提交 Celery Worker",
        duration: duration(message, 150, 280)
      }),
      step({
        node: "plan",
        title: "生成复盘计划",
        detail: "查询最近 30 天完结工单 → 统计 → LLM 分析",
        tool: "review_tickets",
        arguments: { days: 30, user_id: user.id },
        duration: duration(message + "plan", 90, 180)
      }),
      step({
        node: "validate",
        title: "参数校验通过",
        detail: "时间范围与用户范围合法",
        duration: duration(message + "v", 3, 7)
      }),
      step({
        node: "execute",
        title: "提交异步复盘任务",
        detail: `任务入队：${taskId}，立即返回`,
        tool: "review_tickets",
        arguments: { days: 30, user_id: user.id },
        duration: duration(message + "exec", 18, 42)
      }),
      step({
        node: "finalize",
        title: "返回任务凭证",
        detail: "主对话继续可用，前端轮询任务状态"
      })
    ]
  });
}

/* ------------------------------------------------------------------ */
/* Scenario: pause and resume                                          */
/* ------------------------------------------------------------------ */

export function mockSeedPausedRun(input: {
  session_id: string;
  user_id: string;
}): Promise<ChatResponse> {
  return delay(260).then(() => {
    const user = getUser(input.user_id);
    const step = stepper();
    const runId = `run-demo-${randomHex(12)}`;
    pausedBySession.set(input.session_id, {
      runId,
      sessionId: input.session_id,
      userId: user.id,
      attempt: 1
    });

    return makeResponse(user, runId, {
      status: "paused",
      answer:
        "已创建模拟暂停任务。点击“接着重试”测试从失败步骤继续。",
      intent: "single_tool",
      route: makeRoute({
        intent: "single_tool",
        tool: "query_tickets",
        toolArguments: { keyword: "支付" },
        steps: [{ tool: "query_tickets", arguments: { keyword: "支付" } }],
        source: "demo",
        reason: "演示暂停任务"
      }),
      resumeFromStep: "s0",
      attempt: 1,
      actions: [
        step({
          node: "route",
          title: "LLM 路由：支付工单查询",
          detail: "识别查询意图，进入工具执行",
          duration: 182
        }),
        step({
          node: "plan",
          title: "生成执行计划",
          detail: "1 步计划：query_tickets(keyword=支付)",
          tool: "query_tickets",
          arguments: { keyword: "支付" },
          duration: 126
        }),
        step({
          node: "validate",
          title: "静态校验通过",
          detail: "工具与参数合法",
          duration: 4
        }),
        step({
          node: "execute",
          title: "查询支付工单",
          detail: "工具执行失败：上游超时（DEMO_PAUSE）",
          status: "error",
          tool: "query_tickets",
          arguments: { keyword: "支付", error_policy: "explain" },
          duration: 3012
        }),
        step({
          node: "error",
          title: "错误策略：暂停",
          detail: "ErrorPolicy=explain，检查点已写入 Redis，任务暂停",
          status: "warning",
          meta: { error_code: "DEMO_PAUSE", attempt: 1 }
        })
      ]
    });
  });
}

function resume(user: User, input: { session_id: string; user_id: string }) {
  const paused =
    pausedBySession.get(input.session_id) ||
    [...pausedBySession.values()].find((item) => item.userId === user.id);

  if (!paused) {
    return makeResponse(user, `run-${randomHex(12)}`, {
      status: "failed",
      answer: "当前任务不是暂停状态，不能续跑。",
      intent: "single_tool",
      route: makeRoute({
        intent: "single_tool",
        source: "resume",
        reason: "手动续跑"
      }),
      actions: []
    });
  }

  const step = stepper();
  const attempt = paused.attempt + 1;
  pausedBySession.delete(paused.sessionId);
  const tickets = mockTickets.filter((ticket) => ticket.category === "支付");

  return makeResponse(user, paused.runId, {
    status: "completed",
    answer: `已从失败步骤 s0 继续执行，重试成功。\n\n我查到以下工单：\n\n${tickets
      .slice(0, 5)
      .map((ticket) => ticketLine(ticket))
      .join("\n")}`,
    intent: "single_tool",
    route: makeRoute({
      intent: "single_tool",
      tool: "query_tickets",
      toolArguments: { keyword: "支付" },
      steps: [{ tool: "query_tickets", arguments: { keyword: "支付" } }],
      source: "resume",
      reason: "手动续跑"
    }),
    resumeFromStep: "s0",
    attempt,
    actions: [
      step({
        node: "route",
        title: "续跑意图：接着重试",
        detail: "轻量模型判定续跑意图，从失败步骤 s0 继续",
        duration: 96
      }),
      step({
        node: "resume",
        title: "加载暂停检查点",
        detail: "Redis 热状态恢复：已解析参数、已执行步骤、上下文摘要",
        duration: 12
      }),
      step({
        node: "execute",
        title: "重新执行查询支付工单",
        detail: `重试成功，命中 ${tickets.length} 条工单`,
        tool: "query_tickets",
        arguments: { keyword: "支付" },
        duration: duration("resume", 22, 48)
      }),
      step({
        node: "finalize",
        title: "生成最终响应",
        detail: "响应状态：completed"
      })
    ]
  });
}

/* ------------------------------------------------------------------ */
/* Scenario: confirm / cancel pending action                           */
/* ------------------------------------------------------------------ */

function decideAction(
  user: User,
  input: {
    action_id: string;
    action_decision: "confirm" | "cancel";
    message: string;
  }
) {
  const stored = pendingStore.get(input.action_id);
  const step = stepper();
  const runId = `run-${randomHex(12)}`;

  if (!stored) {
    return makeResponse(user, runId, {
      status: "failed",
      answer: "确认参数不完整，请使用确认卡片重新操作。",
      intent: "single_tool",
      route: makeRoute({
        intent: "single_tool",
        source: "confirm",
        reason: "确认动作已过期或不存在"
      }),
      actions: []
    });
  }

  if (input.action_decision === "cancel") {
    pendingStore.delete(input.action_id);
    return makeResponse(user, runId, {
      status: "cancelled",
      answer: `已取消待确认动作 ${input.action_id}，未修改工单数据。`,
      intent: "single_tool",
      route: makeRoute({
        intent: "single_tool",
        source: "cancel",
        reason: "用户取消写操作"
      }),
      actions: [
        step({
          node: "route",
          title: "处理取消动作",
          detail: `pending_action_id = ${input.action_id}`,
          duration: 4
        }),
        step({
          node: "cancel",
          title: "取消写操作",
          detail: "动作标记为 cancelled，工单数据未变更",
          tool:
            stored.kind === "create"
              ? "create_ticket"
              : stored.kind === "close"
                ? "close_ticket"
                : "transfer_ticket",
          arguments: stored.args,
          duration: 6
        }),
        step({
          node: "finalize",
          title: "生成最终响应",
          detail: "响应状态：cancelled"
        })
      ]
    });
  }

  pendingStore.delete(input.action_id);
  let answer = "";
  let tool = "transfer_ticket";
  let title = "执行转交工单";

  if (stored.kind === "transfer") {
    const ticketId = String(stored.args.ticket_id || "");
    const target = userById.get(String(stored.args.target_user_id || ""));
    const ticket = mockTickets.find((item) => item.id === ticketId);
    if (ticket) {
      ticket.assignee_id = target?.id || ticket.assignee_id;
      ticket.updated_at = new Date().toISOString();
    }
    answer = `已确认转交：${ticketId} → ${
      target ? `${target.name}（${target.department}）` : String(stored.args.target_user_id)
    }。\n原因：${String(stored.args.reason || "—")}\n工单数据已更新，审计事件已记录。`;
    tool = "transfer_ticket";
    title = "执行转交工单";
  } else if (stored.kind === "create") {
    const nextId = `WO-${
      Math.max(
        ...mockTickets.map((ticket) =>
          Number(ticket.id.replace(/\D/g, ""))
        )
      ) + 1
    }`;
    mockTickets.push({
      id: nextId,
      title: String(stored.args.title || "未命名工单"),
      description: String(stored.args.description || ""),
      status: "open",
      priority: (stored.args.priority as MockTicket["priority"]) || "medium",
      creator_id: user.id,
      assignee_id: null,
      category: "待分类",
      resolution: null,
      created_at: new Date().toISOString(),
      updated_at: new Date().toISOString()
    });
    answer = `已创建工单 ${nextId}：${String(
      stored.args.title || "未命名工单"
    )}。\n优先级：${
      priorityLabels[String(stored.args.priority || "medium")] || "中"
    }\n工单已进入待分配队列，审计事件已记录。`;
    tool = "create_ticket";
    title = "执行创建工单";
  } else {
    const ticketId = String(stored.args.ticket_id || "");
    const ticket = mockTickets.find((item) => item.id === ticketId);
    if (ticket) {
      ticket.status = "closed";
      ticket.resolution = String(stored.args.resolution || "");
      ticket.updated_at = new Date().toISOString();
    }
    answer = `已完结工单 ${ticketId}。\n解决方案：${String(
      stored.args.resolution || "—"
    )}\n工单状态已更新，审计事件已记录。`;
    tool = "close_ticket";
    title = "执行完结工单";
  }

  return makeResponse(user, runId, {
    status: "completed",
    answer,
    intent: "single_tool",
    route: makeRoute({
      intent: "single_tool",
      tool,
      toolArguments: stored.args,
      steps: [{ tool, arguments: stored.args }],
      source: "confirm",
      reason: "用户确认写操作"
    }),
    actions: [
      step({
        node: "route",
        title: "处理确认动作",
        detail: `pending_action_id = ${input.action_id}`,
        duration: 3
      }),
      step({
        node: "validate",
        title: "重放校验通过",
        detail: "action_id、参数哈希、归属会话均一致",
        duration: 4
      }),
      step({
        node: "confirm",
        title,
        detail: "写操作执行成功，审计事件已写入",
        tool,
        arguments: stored.args,
        duration: duration(input.action_id, 18, 46)
      }),
      step({
        node: "finalize",
        title: "生成最终响应",
        detail: "响应状态：completed"
      })
    ]
  });
}

/* ------------------------------------------------------------------ */
/* Scenario: unsupported                                               */
/* ------------------------------------------------------------------ */

function unsupported(user: User, message: string) {
  const step = stepper();
  return makeResponse(user, `run-${randomHex(12)}`, {
    status: "failed",
    answer:
      "当前请求无法映射到已接入的工单能力。\n\n可以尝试：查询待处理工单、检索历史处理方案、转交或完结工单，也可以发起工单复盘。",
    intent: "unsupported",
    route: makeRoute({
      intent: "unsupported",
      source: "llm",
      reason: "LLM 无法映射到已接入工具"
    }),
    actions: [
      step({
        node: "route",
        title: "路由未命中",
        detail: "正则规则未命中，转由 LLM 规划",
        duration: duration(message, 60, 120)
      }),
      step({
        node: "error",
        title: "规划失败",
        detail: "模型无法将请求映射到已接入的工单工具",
        status: "warning",
        duration: duration(message + "e", 120, 260)
      })
    ]
  });
}

/* ------------------------------------------------------------------ */
/* Public mock API                                                     */
/* ------------------------------------------------------------------ */

export function mockGetUsers(): Promise<User[]> {
  return delay(120).then(() => mockUsers.map((user) => ({ ...user })));
}

export async function mockSendChat(input: {
  message: string;
  session_id: string;
  user_id: string;
  action_id?: string;
  action_decision?: "confirm" | "cancel";
}): Promise<ChatResponse> {
  await delay(360 + (hash(input.message) % 240));
  const user = getUser(input.user_id);
  const message = input.message.trim();

  if (input.action_id && input.action_decision) {
    return decideAction(user, {
      action_id: input.action_id,
      action_decision: input.action_decision,
      message
    });
  }

  if (/接着重试|继续重试|继续执行/.test(message)) {
    return resume(user, input);
  }
  if (/新建工单|创建工单|建个工单|新建一个工单/.test(message)) {
    return createTicket(user, message);
  }
  if (/复盘/.test(message)) {
    return asyncReview(user, message);
  }
  if (/转交|转给/.test(message)) {
    return transfer(user, message);
  }
  if (/完结/.test(message)) {
    return closeTicket(user, message);
  }
  if (/以前怎么处理|怎么处理|历史处理|类似问题|知识|检索/.test(message)) {
    return knowledgeSearch(user, message);
  }
  if (/待处理/.test(message)) {
    return pendingTicketQuery(user, message);
  }
  if (/WO-\d+/i.test(message)) {
    return ticketDetail(user, message);
  }
  if (/查一下|查询|查.*工单|支付相关|批量导入|验证码|权限/.test(message)) {
    return singleToolQuery(user, message);
  }
  return unsupported(user, message);
}

export function mockGetTask(taskId: string): Promise<TaskStatusResponse> {
  return delay(180).then(() => {
    const task = taskStore.get(taskId);
    if (!task) throw new Error("任务不存在或已过期");

    const elapsed = Date.now() - task.startedAt;
    const submittedAt = new Date(task.startedAt).toISOString();

    if (elapsed < 1200) {
      return {
        task_id: taskId,
        status: "queued",
        phase: "queued",
        submitted_at: submittedAt,
        started_at: null,
        finished_at: null,
        result: null,
        error: null
      };
    }
    if (elapsed < 3200) {
      return {
        task_id: taskId,
        status: "running",
        phase: "querying",
        submitted_at: submittedAt,
        started_at: new Date(task.startedAt + 1200).toISOString(),
        finished_at: null,
        result: null,
        error: null
      };
    }
    if (elapsed < 5200) {
      return {
        task_id: taskId,
        status: "running",
        phase: "analyzing",
        submitted_at: submittedAt,
        started_at: new Date(task.startedAt + 1200).toISOString(),
        finished_at: null,
        result: null,
        error: null
      };
    }
    return {
      task_id: taskId,
      status: "succeeded",
      phase: "done",
      submitted_at: submittedAt,
      started_at: new Date(task.startedAt + 1200).toISOString(),
      finished_at: new Date(task.startedAt + 5200).toISOString(),
      result: buildReviewResult(),
      error: null
    };
  });
}
