import type { User } from "./api";

export type MockTicket = {
  id: string;
  title: string;
  description: string;
  status: "open" | "in_progress" | "pending_assignment" | "closed";
  priority: "low" | "medium" | "high" | "urgent";
  creator_id: string;
  assignee_id: string | null;
  category: string;
  resolution: string | null;
  created_at: string;
  updated_at: string;
};

export const mockUsers: User[] = [
  {
    id: "u-dev-1",
    name: "周航",
    role: "developer",
    department: "研发一组",
    active: true
  },
  {
    id: "u-dev-2",
    name: "张明",
    role: "developer",
    department: "支付组",
    active: true
  },
  {
    id: "u-dev-3",
    name: "陈晨",
    role: "developer",
    department: "平台组",
    active: true
  },
  {
    id: "u-support-1",
    name: "王磊",
    role: "support",
    department: "技术支持",
    active: true
  },
  {
    id: "u-support-2",
    name: "李娜",
    role: "support",
    department: "技术支持",
    active: true
  }
];

export const mockTickets: MockTicket[] = [
  {
    id: "WO-1001",
    title: "支付回调偶发超时",
    description:
      "生产环境支付回调在高峰期偶发 10 秒以上延迟，部分订单状态未及时同步。",
    status: "open",
    priority: "high",
    creator_id: "u-support-1",
    assignee_id: "u-dev-1",
    category: "支付",
    resolution: null,
    created_at: "2026-11-14T09:20:00+08:00",
    updated_at: "2026-11-14T09:20:00+08:00"
  },
  {
    id: "WO-1002",
    title: "后台角色权限同步延迟",
    description: "用户调整角色后约五分钟才能访问新菜单，期间提示无权限。",
    status: "open",
    priority: "medium",
    creator_id: "u-support-2",
    assignee_id: "u-dev-1",
    category: "权限",
    resolution: null,
    created_at: "2026-11-13T15:40:00+08:00",
    updated_at: "2026-11-13T15:40:00+08:00"
  },
  {
    id: "WO-1003",
    title: "订单详情页接口偶发 502",
    description: "订单详情页在切换租户时偶发网关 502，重试后恢复。",
    status: "in_progress",
    priority: "high",
    creator_id: "u-support-1",
    assignee_id: "u-dev-1",
    category: "接口异常",
    resolution: null,
    created_at: "2026-11-12T11:15:00+08:00",
    updated_at: "2026-11-15T08:30:00+08:00"
  },
  {
    id: "WO-1004",
    title: "发布后首页白屏",
    description:
      "前端发布后部分用户首页白屏，控制台提示静态资源加载失败。",
    status: "closed",
    priority: "urgent",
    creator_id: "u-support-1",
    assignee_id: "u-dev-1",
    category: "发布",
    resolution: "回滚到上一版本并清理 CDN 缓存，随后改为先预热资源再切流。",
    created_at: "2026-11-08T19:10:00+08:00",
    updated_at: "2026-11-09T01:20:00+08:00"
  },
  {
    id: "WO-1005",
    title: "支付成功但订单状态未更新",
    description: "支付渠道回调重复且顺序错乱，导致订单状态被旧回调覆盖。",
    status: "closed",
    priority: "high",
    creator_id: "u-support-1",
    assignee_id: "u-dev-1",
    category: "支付",
    resolution:
      "按支付流水号做幂等，并校验回调时间戳；增加状态机限制非法回退。",
    created_at: "2026-11-06T10:30:00+08:00",
    updated_at: "2026-11-07T16:10:00+08:00"
  },
  {
    id: "WO-1006",
    title: "支付对账任务凌晨堆积",
    description: "每日对账文件解析耗时过长，Celery 队列在凌晨出现任务堆积。",
    status: "closed",
    priority: "medium",
    creator_id: "u-support-1",
    assignee_id: "u-dev-2",
    category: "支付",
    resolution:
      "将文件按渠道拆分并行处理，限制单批大小，并增加队列积压告警。",
    created_at: "2026-11-04T08:40:00+08:00",
    updated_at: "2026-11-05T14:00:00+08:00"
  },
  {
    id: "WO-1007",
    title: "Redis 连接数突增",
    description: "服务扩容后 Redis 连接数快速上涨并触发上限。",
    status: "closed",
    priority: "high",
    creator_id: "u-dev-3",
    assignee_id: "u-dev-1",
    category: "缓存",
    resolution:
      "复用连接池并将健康检查改为探活接口，禁止每个请求新建客户端。",
    created_at: "2026-11-03T13:20:00+08:00",
    updated_at: "2026-11-03T18:30:00+08:00"
  },
  {
    id: "WO-1008",
    title: "慢 SQL 导致列表页超时",
    description: "工单列表按状态和更新时间联合筛选时走全表扫描。",
    status: "closed",
    priority: "medium",
    creator_id: "u-support-2",
    assignee_id: "u-dev-1",
    category: "数据库",
    resolution:
      "增加 status、updated_at 联合索引，并将模糊搜索拆到独立查询。",
    created_at: "2026-10-28T09:00:00+08:00",
    updated_at: "2026-10-30T11:45:00+08:00"
  },
  {
    id: "WO-1009",
    title: "OAuth 刷新令牌失败",
    description: "跨域登录后刷新令牌偶发返回 invalid_grant。",
    status: "closed",
    priority: "high",
    creator_id: "u-support-1",
    assignee_id: "u-dev-3",
    category: "权限",
    resolution:
      "修正客户端时钟偏差，并在刷新时使用一次性令牌锁避免并发消费。",
    created_at: "2026-10-25T16:30:00+08:00",
    updated_at: "2026-10-26T10:15:00+08:00"
  },
  {
    id: "WO-1010",
    title: "网关限流误伤内部服务",
    description:
      "内部批量任务与用户请求共享同一限流桶，导致正常用户请求被限流。",
    status: "closed",
    priority: "medium",
    creator_id: "u-dev-3",
    assignee_id: "u-dev-2",
    category: "接口异常",
    resolution:
      "按调用方拆分限流桶，为内部任务增加单独配额和低优先级队列。",
    created_at: "2026-10-20T14:00:00+08:00",
    updated_at: "2026-10-22T09:10:00+08:00"
  },
  {
    id: "WO-1011",
    title: "消息通知重复发送",
    description: "工单状态变更后同一用户连续收到三条相同通知。",
    status: "closed",
    priority: "low",
    creator_id: "u-support-2",
    assignee_id: "u-dev-1",
    category: "消息",
    resolution: "以事件 ID 做消费幂等，并在发送前增加短时去重键。",
    created_at: "2026-10-18T11:00:00+08:00",
    updated_at: "2026-10-18T17:30:00+08:00"
  },
  {
    id: "WO-1012",
    title: "热 Key 导致缓存击穿",
    description: "配置中心热点配置失效瞬间产生大量回源请求。",
    status: "closed",
    priority: "high",
    creator_id: "u-dev-3",
    assignee_id: "u-dev-2",
    category: "缓存",
    resolution: "增加逻辑过期与互斥重建，并对热点 Key 做本地二级缓存。",
    created_at: "2026-10-15T10:20:00+08:00",
    updated_at: "2026-10-16T08:50:00+08:00"
  },
  {
    id: "WO-1013",
    title: "大文件上传进度丢失",
    description: "分片上传过程中刷新页面后无法续传，进度归零。",
    status: "closed",
    priority: "medium",
    creator_id: "u-support-1",
    assignee_id: "u-dev-1",
    category: "前端",
    resolution: "以文件哈希保存分片状态，前端根据已上传分片重建进度。",
    created_at: "2026-10-12T09:30:00+08:00",
    updated_at: "2026-10-13T15:20:00+08:00"
  },
  {
    id: "WO-1014",
    title: "JSON 字段兼容导致解析失败",
    description: "上游新增空数组字段后，下游旧版本反序列化失败。",
    status: "closed",
    priority: "medium",
    creator_id: "u-support-2",
    assignee_id: "u-dev-3",
    category: "接口异常",
    resolution: "启用宽松反序列化，并将协议变更改为先兼容后清理。",
    created_at: "2026-10-09T13:00:00+08:00",
    updated_at: "2026-10-10T10:00:00+08:00"
  },
  {
    id: "WO-1015",
    title: "超时时间配置不一致",
    description:
      "网关超时短于服务端处理时间，客户端频繁收到超时但业务已成功。",
    status: "closed",
    priority: "medium",
    creator_id: "u-dev-3",
    assignee_id: "u-dev-1",
    category: "接口异常",
    resolution: "统一各层超时配置，并为可重试请求增加请求号查询结果。",
    created_at: "2026-10-05T10:10:00+08:00",
    updated_at: "2026-10-06T09:40:00+08:00"
  },
  {
    id: "WO-1016",
    title: "数据库死锁导致工单保存失败",
    description: "并发更新相同工单的标签和状态时偶发死锁。",
    status: "closed",
    priority: "high",
    creator_id: "u-support-1",
    assignee_id: "u-dev-2",
    category: "数据库",
    resolution: "统一更新顺序，缩短事务范围，并对死锁异常做有限重试。",
    created_at: "2026-09-28T17:00:00+08:00",
    updated_at: "2026-09-29T11:20:00+08:00"
  },
  {
    id: "WO-1017",
    title: "日志检索偶发无结果",
    description: "刚写入的日志在检索页短暂不可见。",
    status: "closed",
    priority: "low",
    creator_id: "u-dev-3",
    assignee_id: "u-dev-1",
    category: "日志",
    resolution: "检索页增加近实时索引状态提示，并缩短索引刷新间隔。",
    created_at: "2026-09-21T09:00:00+08:00",
    updated_at: "2026-09-21T16:40:00+08:00"
  },
  {
    id: "WO-1018",
    title: "测试环境配置误连生产",
    description:
      "测试任务读取了错误命名空间的配置，出现生产数据访问告警。",
    status: "closed",
    priority: "urgent",
    creator_id: "u-dev-3",
    assignee_id: "u-dev-2",
    category: "配置",
    resolution:
      "按环境隔离配置命名空间，并在启动时校验环境标识与连接地址。",
    created_at: "2026-09-12T14:20:00+08:00",
    updated_at: "2026-09-12T19:00:00+08:00"
  },
  {
    id: "WO-1019",
    title: "工单附件下载文件名乱码",
    description: "中文附件在部分浏览器下载后文件名乱码。",
    status: "closed",
    priority: "low",
    creator_id: "u-support-2",
    assignee_id: "u-dev-1",
    category: "前端",
    resolution:
      "同时设置 filename 与 filename*，按 RFC 5987 编码中文文件名。",
    created_at: "2026-09-03T10:40:00+08:00",
    updated_at: "2026-09-04T09:30:00+08:00"
  },
  {
    id: "WO-1020",
    title: "队列消费者内存持续上涨",
    description:
      "Celery Worker 长时间运行后内存持续增长，最终被 OOM 重启。",
    status: "closed",
    priority: "high",
    creator_id: "u-dev-3",
    assignee_id: "u-dev-2",
    category: "异步任务",
    resolution: "限制单任务批次大小，开启 worker 最大任务数并回收子进程。",
    created_at: "2026-11-02T08:00:00+08:00",
    updated_at: "2026-11-02T18:20:00+08:00"
  },
  {
    id: "WO-1021",
    title: "支付退款状态查询超时",
    description: "退款详情接口调用第三方时偶发超时，页面一直停留在查询中。",
    status: "pending_assignment",
    priority: "medium",
    creator_id: "u-support-1",
    assignee_id: null,
    category: "支付",
    resolution: null,
    created_at: "2026-11-15T09:10:00+08:00",
    updated_at: "2026-11-15T09:10:00+08:00"
  },
  {
    id: "WO-1022",
    title: "新员工账号无法登录",
    description: "新入职员工账号创建后提示账号不存在。",
    status: "open",
    priority: "medium",
    creator_id: "u-support-2",
    assignee_id: "u-support-1",
    category: "权限",
    resolution: null,
    created_at: "2026-11-14T16:00:00+08:00",
    updated_at: "2026-11-14T16:00:00+08:00"
  },
  {
    id: "WO-1023",
    title: "支付页面验证码不显示",
    description: "用户支付时验证码区域空白，刷新后偶发恢复。",
    status: "open",
    priority: "high",
    creator_id: "u-support-2",
    assignee_id: "u-support-1",
    category: "前端",
    resolution: null,
    created_at: "2026-11-13T10:45:00+08:00",
    updated_at: "2026-11-13T10:45:00+08:00"
  },
  {
    id: "WO-1024",
    title: "批量导入工单卡在解析中",
    description: "上传 500 条工单后任务长时间停留在解析中。",
    status: "open",
    priority: "medium",
    creator_id: "u-support-1",
    assignee_id: "u-support-1",
    category: "异步任务",
    resolution: null,
    created_at: "2026-11-11T14:30:00+08:00",
    updated_at: "2026-11-11T14:30:00+08:00"
  }
];

export type MockKnowledge = {
  ticket_id: string;
  title: string;
  score: number;
  category: string;
  snippet: string;
  resolution: string;
};

export const mockKnowledge: MockKnowledge[] = [
  {
    ticket_id: "WO-1005",
    title: "支付成功但订单状态未更新",
    score: 0.91,
    category: "支付",
    snippet: "支付渠道回调重复且顺序错乱，订单状态被旧回调覆盖。",
    resolution:
      "按支付流水号做幂等，并校验回调时间戳；增加状态机限制非法回退。"
  },
  {
    ticket_id: "WO-1001",
    title: "支付回调偶发超时",
    score: 0.87,
    category: "支付",
    snippet: "高峰期回调延迟超过 10 秒，部分订单状态未同步。",
    resolution:
      "回调处理拆分快慢两条链路，先落库再异步校验，并对渠道请求增加熔断。"
  },
  {
    ticket_id: "WO-1006",
    title: "支付对账任务凌晨堆积",
    score: 0.82,
    category: "支付",
    snippet: "对账文件解析耗时过长，Celery 队列凌晨堆积。",
    resolution:
      "按渠道拆分并行处理，限制单批大小，并增加队列积压告警。"
  },
  {
    ticket_id: "WO-1020",
    title: "队列消费者内存持续上涨",
    score: 0.78,
    category: "异步任务",
    snippet: "Worker 长时间运行后内存增长并触发 OOM。",
    resolution:
      "限制单任务批次大小，开启最大任务数并回收子进程。"
  },
  {
    ticket_id: "WO-1024",
    title: "批量导入工单卡在解析中",
    score: 0.84,
    category: "异步任务",
    snippet: "500 条工单上传后长时间停留在解析中。",
    resolution:
      "拆分解析批次，按行落库并记录游标；解析失败的行单独重试，不再阻塞整批任务。"
  },
  {
    ticket_id: "WO-1023",
    title: "支付页面验证码不显示",
    score: 0.76,
    category: "前端",
    snippet: "支付时验证码区域空白，刷新后偶发恢复。",
    resolution:
      "验证码组件改为懒加载并增加超时兜底，资源失败时展示刷新入口。"
  }
];

export const knowledgeTopics: Record<string, string[]> = {
  支付: ["WO-1005", "WO-1001", "WO-1006"],
  批量导入: ["WO-1024", "WO-1020", "WO-1014"],
  验证码: ["WO-1023", "WO-1013"],
  超时: ["WO-1001", "WO-1015", "WO-1010"],
  缓存: ["WO-1007", "WO-1012"],
  默认: ["WO-1005", "WO-1008", "WO-1011"]
};
