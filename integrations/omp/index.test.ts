import { afterEach, beforeEach, describe, expect, it, mock, spyOn } from "bun:test";
import type { ExtensionAPI, ExtensionContext } from "@oh-my-pi/pi-coding-agent/extensibility/extensions";
import register, { type Envelope } from "./index.ts";
import type { AttentionAlert } from "./wire.ts";
import { hasHtmlForm } from "./sanitize.ts";

type Event = Record<string, unknown>;
type Handler = (event: Event, context: ExtensionContext) => unknown;
const envKeys = ["OMP_SESSION_WEBHOOK_URL", "ONEBOT_WEBHOOK_URL", "OMP_SESSION_WEBHOOK_TOKEN", "ONEBOT_WEBHOOK_TOKEN", "OMP_SESSION_WEBHOOK_TIMEOUT_MS", "ONEBOT_WEBHOOK_TIMEOUT_MS", "OMP_SESSION_WEBHOOK_INSTANCE", "OMP_SESSION_WEBHOOK_ACTION_CONTENT", "OMP_SESSION_WEBHOOK_ATTENTION"];
envKeys.push("OMP_SESSION_WEBHOOK_DAILY", "OMP_SESSION_WEBHOOK_DAILY_TIMEZONE");
const saved = new Map<string, string | undefined>();
const SENTINEL = "PRIVATE_SENTINEL";
let now: number;
let timerId: number;
let timers: Map<number, { at: number; fn: () => void }>;
type TestEnvelope = Omit<Envelope, "event"> & { event: Envelope["event"] | AttentionAlert["event"]; attention?: AttentionAlert["attention"] };
let requests: { url: string; init: RequestInit; body: TestEnvelope }[];
let clients: { emit: (name: string, event?: Event, context?: ExtensionContext) => unknown }[];
let sequence = 0;
const claims = new WeakMap<ExtensionContext, { id: string; agentId: string; ownerId: string }[]>();

function context(id = `session-${++sequence}`): ExtensionContext {
  const jobs: { id: string; agentId: string; ownerId: string }[] = [];
  // 仅模拟观察器使用的公开表面，其余 ExtensionContext 能力不执行。
  const ctx = {
    hasUI: true, mode: "tui", cwd: `/private/${SENTINEL}/project`,
    agent: { kind: "main", id: `raw-agent-${SENTINEL}`, name: "main", depth: 0 },
    model: { provider: "test", id: "model" },
    sessionManager: { getSessionId: () => id, getSessionName: () => "测试会话", getCwd: () => `/private/${SENTINEL}/project` },
    getAsyncJobSnapshot: () => ({ running: jobs, recent: [] }),
  } as unknown as ExtensionContext;
  claims.set(ctx, jobs);
  return ctx;
}
function client(ctx = context()) {
  const handlers = new Map<string, Handler>();
  const logs: unknown[][] = [];
  let thinking = "high";
  type Tool = {
    name: string;
    execute: (id: string, input: Event, signal: undefined, update: undefined, ctx: ExtensionContext) => Promise<{ content: { text: string }[] }>;
  };
  const tools = new Map<string, Tool>();
  const api = {
    on: (name: string, handler: Handler) => handlers.set(name, handler),
    registerTool: (tool: Tool) => tools.set(tool.name, tool),
    logger: { warn: (...values: unknown[]) => logs.push(values) }, getThinkingLevel: () => thinking,
  } as unknown as ExtensionAPI;
  register(api);
  const value = {
    ctx, logs, tools, setThinking: (level: string) => { thinking = level; },
    async attention(input: Event) {
      const result = await tools.get("request_attention")!.execute("test", input, undefined, undefined, ctx);
      return result.content[0].text;
    },
    emit(name: string, event: Event = {}, target = ctx) {
      const handler = handlers.get(name);
      if (!handler) throw new Error(`Unobserved test event ${name}`);
      return handler({ type: name, ...event }, target);
    },
  };
  clients.push(value);
  return value;
}
function child(parent: ExtensionContext, id: string, name = "显式任务名") {
  const ctx = context();
  ctx.hasUI = false;
  ctx.agent = { kind: "sub", id, name: "task", parentId: parent.agent.id, depth: parent.agent.depth + 1 };
  ctx.sessionManager.getSessionName = () => name;
  claims.get(parent)!.push({ id: `job-${id}`, agentId: id, ownerId: parent.agent.id });
  return client(ctx);
}
function rootPayload() {
  const body = requests.findLast(row => row.body.session.scope === "root" && row.body.event === "omp.run_finished")?.body;
  if (!body?.subagentTimeline || !body.userWaitTimeline) throw new Error("Missing root timeline");
  return { ...body, subagentTimeline: body.subagentTimeline, userWaitTimeline: body.userWaitTimeline };
}
function end(stopReason = "stop", extra: Event = {}) {
  return { messages: [{ role: "assistant", stopReason, content: SENTINEL, errorMessage: SENTINEL }], ...extra };
}
async function microtasks() { for (let i = 0; i < 30; i++) await Promise.resolve(); }
async function advance(ms = 0) {
  const until = now + ms;
  await microtasks();
  for (let guard = 0; guard < 10000; guard++) {
    const next = [...timers.entries()].filter(([, t]) => t.at <= until).sort((a, b) => a[1].at - b[1].at)[0];
    if (!next) break;
    timers.delete(next[0]); now = next[1].at; next[1].fn(); await microtasks();
  }
  now = until;
  await microtasks();
}
function ok(message = "ok", data: Event = {}) {
  return Response.json({ code: 0, message, data: { delivered: true, retryable: false, ...data } });
}
function categories(logs: unknown[][]) {
  return logs.map(row => {
    const data = row[1];
    if (!data || typeof data !== "object" || !("category" in data)) throw new Error("Invalid diagnostic");
    return data.category;
  });
}

beforeEach(() => {
  for (const key of envKeys) { saved.set(key, process.env[key]); delete process.env[key]; }
  process.env.OMP_SESSION_WEBHOOK_URL = "https://fixture.invalid/webhook/local";
  process.env.OMP_SESSION_WEBHOOK_TOKEN = `token-${SENTINEL}`;
  now = Date.parse("2026-10-23T00:00:00Z"); timerId = 0; timers = new Map(); requests = []; clients = [];
  spyOn(Date, "now").mockImplementation(() => now);
  spyOn(performance, "now").mockImplementation(() => now);
  spyOn(globalThis, "setTimeout").mockImplementation(((fn: () => void, ms = 0) => { const id = ++timerId; timers.set(id, { at: now + Number(ms), fn }); return id; }) as typeof setTimeout);
  spyOn(globalThis, "clearTimeout").mockImplementation(((id: number) => { timers.delete(Number(id)); }) as typeof clearTimeout);
  spyOn(globalThis, "fetch").mockImplementation((async (url, init) => { requests.push({ url: String(url), init: init!, body: JSON.parse(String(init!.body)) }); return ok(); }) as typeof fetch);
});
afterEach(async () => {
  for (const c of clients) c.emit("session_shutdown");
  await advance(40000);
  mock.restore();
  for (const [key, value] of saved) { if (value === undefined) delete process.env[key]; else process.env[key] = value; }
  saved.clear();
});

describe("主动提醒 request_attention", () => {
  const input = { key: SENTINEL, summary: "下一阶段", decisions: ["使用哪个方案？"], urgency: "normal", blocksProgress: false };
  it("只有开启且 Endpoint 有效才改变工具列表", () => {
    expect(client().tools.size).toBe(0);
    process.env.OMP_SESSION_WEBHOOK_ATTENTION = "0";
    expect(client().tools.size).toBe(0);
    process.env.OMP_SESSION_WEBHOOK_ATTENTION = "1";
    expect(client().tools.has("request_attention")).toBe(true);
    delete process.env.OMP_SESSION_WEBHOOK_TOKEN;
    expect(client().tools.size).toBe(0);
    process.env.OMP_SESSION_WEBHOOK_TOKEN = "test";
    process.env.OMP_SESSION_WEBHOOK_URL = "file:///local";
    expect(client().tools.size).toBe(0);
  });
  it("根会话在后台任务结束前入队，子代理不发；没有 ask 等待区间，收束仍汇总子代理", async () => {
    process.env.OMP_SESSION_WEBHOOK_ATTENTION = "1";
    const root = client(); root.ctx.hasUI = false; root.emit("agent_start");
    const sub = child(root.ctx, "test-child"); sub.emit("agent_start");
    expect(await sub.attention(input)).toBe("unsupported");
    root.ctx.sessionManager.getSessionName = () => "并行测试";
    expect(await root.attention({ ...input, summary: "下一阶段  https://example.invalid", decisions: ["\u001b[31m使用 哪个方案？\n /private/file"] })).toBe("queued");
    expect(requests).toEqual([]);
    await advance(200);
    expect(requests).toHaveLength(1);
    const alert = requests[0];
    expect(alert.body).toMatchObject({
      event: "omp.attention_required", version: 2, status: "action_required",
      session: { scope: "root", name: "并行测试", cwdName: "project" },
      attention: { summary: "下一阶段 …", decisions: ["使用 哪个方案？ …"], urgency: "normal", blocksProgress: false, decisionCount: 1 },
    });
    expect(Object.keys(alert.body).sort()).toEqual(["attention", "cycle", "emittedAt", "event", "id", "session", "status", "version"]);
    expect(alert.body.cycle).not.toHaveProperty("endedAt");
    expect(new Headers(alert.init.headers).get("X-OMP-Event")).toBe("omp.attention_required");
    expect(JSON.stringify([alert.body, root.logs])).not.toContain(SENTINEL);
    root.emit("agent_end", end("stop", { willContinue: true, awaitingAsyncWork: true }));
    sub.emit("agent_end", end()); await advance(100);
    expect(requests).toHaveLength(1);
    root.emit("agent_start"); root.emit("agent_end", end()); await advance();
    const final = rootPayload();
    expect(final.cycle.ref).toBe(alert.body.cycle.ref);
    expect(final.subagentTimeline.items).toHaveLength(1);
    expect(final.userWaitTimeline.intervals.map(item => item.kind)).toEqual(["background_wait"]);
    expect(requests).toHaveLength(2);
  });
  it("strict 不外发 key 和内容，但仍按内容更新；去重跨运行，按会话滑动限流", async () => {
    process.env.OMP_SESSION_WEBHOOK_ATTENTION = "1";
    process.env.OMP_SESSION_WEBHOOK_ACTION_CONTENT = "strict";
    const c = client(); c.emit("agent_start");
    expect(await c.attention(input)).toBe("queued");
    c.emit("agent_end", end()); c.emit("agent_start");
    expect(await c.attention(input)).toBe("deduplicated");
    await advance(1);
    const changed = { ...input };
    for (const update of [{ summary: "更新" }, { decisions: ["再确认？"] }, { urgency: "urgent" }, { blocksProgress: true }]) {
      Object.assign(changed, update);
      expect(await c.attention(changed)).toBe("queued");
    }
    expect(await c.attention(changed)).toBe("deduplicated");
    const other = client(); other.emit("agent_start");
    expect(await other.attention(input)).toBe("queued");
    await advance(59998);
    expect(await c.attention(input)).toBe("rate_limited");
    await advance(1);
    expect(await c.attention(input)).toBe("queued");
    expect(await c.attention({ ...input, key: "other" })).toBe("rate_limited");
    await advance();
    const alerts = requests.filter(r => r.body.event === "omp.attention_required");
    expect(alerts).toHaveLength(7);
    expect(new Set(alerts.map(r => r.body.id)).size).toBe(7);
    for (const { body } of alerts) {
      expect(Object.keys(body.attention!).sort()).toEqual(["blocksProgress", "decisionCount", "urgency"]);
      expect(JSON.stringify(body)).not.toContain(SENTINEL);
    }
    c.emit("session_shutdown");
    const restored = client(c.ctx); restored.emit("agent_start");
    expect(await restored.attention(input)).toBe("queued");
  });
  it("长运行跨过 24 小时边界时保留会话去重和最近一分钟限额", async () => {
    process.env.OMP_SESSION_WEBHOOK_ATTENTION = "1";
    const c = client(); c.emit("agent_start");
    await advance(86390000);
    for (let i = 0; i < 5; i++) expect(await c.attention({ ...input, key: `k${i}` })).toBe("queued");
    await advance(10001);
    c.emit("agent_end", end());
    c.emit("agent_start");
    expect(await c.attention({ ...input, key: "k0" })).toBe("deduplicated");
    expect(await c.attention(input)).toBe("rate_limited");
    await advance(49999);
    expect(await c.attention(input)).toBe("queued");
    await advance();
    expect(requests.filter(row => row.body.attention)).toHaveLength(6);
    expect(rootPayload().cycle.reasons).toContain("expired");
  });
  it("摘要与事项中带引号的绝对路径整体清洗，保留正文和相对路径", async () => {
    process.env.OMP_SESSION_WEBHOOK_ATTENTION = "1";
    const c = client(); c.emit("agent_start");
    expect(await c.attention({
      ...input, summary: "是否删除 `/Users/private user/private.env`？",
      decisions: [
        '是否移除 "C:\\private dir\\secret.txt"？', "是否清理 '~/private/file'？",
        "核对“/secret dir/a”与「\\\\host\\secret」后，保留 `core/omp.py`？",
      ],
    })).toBe("queued");
    await advance();
    expect(requests[0].body.attention).toMatchObject({
      summary: "是否删除 …？",
      decisions: ["是否移除 …？", "是否清理 …？", "核对…与…后，保留 `core/omp.py`？"],
    });
  });
  it("队列拒绝不消耗限额或污染去重，网络失败不撤销或冒充已送达", async () => {
    process.env.OMP_SESSION_WEBHOOK_ATTENTION = "1";
    const c = client();
    for (let i = 0; i < 64; i++) { c.emit("agent_start"); c.emit("agent_end", end()); }
    c.emit("agent_start");
    expect(await c.attention(input)).toBe("unavailable");
    await advance();
    const sent: string[] = [];
    spyOn(globalThis, "fetch").mockImplementation((async (_url, init) => {
      sent.push(JSON.parse(String(init!.body)).id);
      throw new Error(SENTINEL);
    }) as typeof fetch);
    expect(await c.attention(input)).toBe("queued");
    c.emit("session_shutdown");
    await advance(2000);
    expect(sent).toHaveLength(6);
    expect(new Set(sent).size).toBe(2);
    expect(JSON.stringify(c.logs)).not.toContain(SENTINEL);
  });
  it("拒绝无效或超长输入；清洗掉整项时保留正确计数，不发送残缺列表", async () => {
    process.env.OMP_SESSION_WEBHOOK_ATTENTION = "1";
    const c = client(); c.emit("agent_start");
    for (const invalid of [{ key: "k".repeat(65) }, { key: "" }, { summary: "s".repeat(201) }, { decisions: [] },
      { decisions: Array(9).fill("d") }, { decisions: ["d".repeat(201)] }, { blocksProgress: 1 }, { urgency: "high" }, { style: "red" }]) {
      expect(await c.attention({ ...input, ...invalid })).toBe("unavailable");
    }
    expect(await c.attention({ ...input, decisions: ["有效", "https://example.invalid"] })).toBe("queued");
    await advance();
    expect(requests).toHaveLength(1);
    expect(requests[0].body.attention).toEqual({ decisionCount: 2, urgency: "normal", blocksProgress: false });
  });
});

describe("OMP V2 运行闭环", () => {
  it.each([["stop", "completed"], ["error", "failed"], ["aborted", "aborted"], ["length", "unknown"], ["toolUse", "unknown"]])("结构化最终结果 %s → %s", async (reason, status) => {
    const c = client();
    expect(c.emit("agent_start", { prompt: SENTINEL })).toBeUndefined();
    await advance(20000);
    c.emit("session_stop", { last_assistant_message: end(reason).messages[0], session_id: SENTINEL, turn_id: SENTINEL });
    await advance(); expect(requests).toEqual([]);
    expect(c.emit("agent_end", end(reason))).toBeUndefined();
    expect(requests).toEqual([]);
    await advance(150);
    expect(requests[0].body.status).toBe(status);
    expect(requests[0].body.cycle.durationMs).toBe(20000);
    expect(requests[0].body.event).toBe("omp.run_finished");
    expect(requests[0].body.version).toBe(2);
    expect(JSON.stringify(requests[0].body)).not.toContain(SENTINEL);
    expect(requests[0].body.session.cwdName).toBe("project");
    expect(requests[0].body.session.ref).toMatch(/^[a-f0-9]{32}$/);
    c.emit("agent_end", end(reason)); c.emit("session_stop", { last_assistant_message: end(reason).messages[0] });
    await advance(); expect(requests).toHaveLength(1);
  });
  it.each([false, true])("重试及后台续跑不提前结束：awaiting=%s", async (background) => {
    const c = client(); c.emit("agent_start"); await advance(1000);
    c.emit("agent_end", end("error", { willContinue: true, awaitingAsyncWork: background }));
    await advance(1000); expect(requests).toEqual([]);
    c.emit("agent_start"); await advance(1000); c.emit("agent_end", end()); await advance();
    expect(requests[0].body.status).toBe("completed"); expect(requests[0].body.cycle.durationMs).toBe(3000);
  });
  it.each([true, false])("重试结束与最终结束交错：恢复=%s", async (success) => {
    const c = client(); c.emit("agent_start"); c.emit("auto_retry_start", { errorMessage: SENTINEL });
    c.emit("agent_end", end()); await advance(); expect(requests).toEqual([]);
    c.emit("auto_retry_end", { success, finalError: SENTINEL }); await advance();
    expect(requests[0].body.status).toBe(success ? "completed" : "failed");
  });
  it("工具错误不升级为任务失败；中止优先于重试失败", async () => {
    const c = client(); c.emit("agent_start"); c.emit("tool_result", { toolName: "bash", isError: true, content: SENTINEL });
    c.emit("agent_end", end()); await advance(); expect(requests[0].body.status).toBe("completed");
    c.emit("agent_start"); c.emit("auto_retry_end", { success: false }); c.emit("agent_end", end("aborted")); await advance(150);
    expect(requests[1].body.status).toBe("aborted"); expect(requests[1].body.cycle.ref).not.toBe(requests[0].body.cycle.ref);
  });
  it("恢复没有开始记录时不拿旧消息证明成功或伪造耗时", async () => {
    const c = client(); c.emit("agent_end", end()); await advance();
    expect(requests[0].body.status).toBe("unknown"); expect(requests[0].body.cycle.reasons).toContain("missing_start");
    expect(requests[0].body.cycle).not.toHaveProperty("durationMs");
  });
  it("会话切换取消旧提醒并单独结束旧观察周期", async () => {
    const c = client(); c.emit("agent_start"); c.emit("tool_call", { toolName: "ask", toolCallId: "old" });
    const next = context(); c.emit("session_switch", {}, next); c.emit("agent_start", {}, next); c.emit("agent_end", end(), next); await advance(1000);
    expect(requests.map(r => r.body.status)).toEqual(["unknown", "completed"]);
    expect(requests[0].body.cycle.reasons).toContain("session_changed");
    expect(requests[0].body.session.ref).not.toBe(requests[1].body.session.ref);
  });
  it("模型或实际 thinking 变化不假装全程单一值", async () => {
    const c = client(); c.emit("agent_start"); c.setThinking("low"); c.emit("agent_end", end()); await advance();
    expect(requests[0].body.cycle.metadataChanged).toBe(true);
    expect(requests[0].body.cycle).not.toHaveProperty("model"); expect(requests[0].body.cycle).not.toHaveProperty("thinking");
  });
  it("清理控制字符、拒绝路径名称；不从 prompt 取名", async () => {
    const ctx = context(); ctx.sessionManager.getSessionName = () => `/private/${SENTINEL}`;
    const c = client(ctx); c.emit("agent_start", { prompt: SENTINEL }); c.emit("agent_end", end()); await advance();
    expect(requests[0].body.session).not.toHaveProperty("name"); expect(JSON.stringify(requests[0].body)).not.toContain(SENTINEL);
  });
  it("会话名中的相对路径保留，绝对路径与 URL 替换为占位", async () => {
    const ctx = context(); ctx.sessionManager.getSessionName = () => `NODE: 测试 Phowx/script 的 /private/${SENTINEL}/x 与 https://e.invalid/${SENTINEL}`;
    const c = client(ctx); c.emit("agent_start"); c.emit("agent_end", end()); await advance();
    expect(requests[0].body.session.name).toBe("NODE: 测试 Phowx/script 的 … 与 …");
    expect(JSON.stringify(requests[0].body)).not.toContain(SENTINEL);
  });
});

describe("交互请求观察", () => {
  const cases = [
    ["tool_approval_requested", "tool_approval_resolved", "approval", "toolCallId"],
    ["plan_review_requested", "plan_review_resolved", "plan_review", "reviewId"],
    ["tool_call", "tool_result", "ask", "toolCallId"],
  ];
  it.each(cases)("%s 快速解决、取消、重复和无 UI 不过期提醒", async (open, close, kind, idKey) => {
    const c = client(); c.emit("agent_start");
    const reminders = () => requests.filter(r => r.body.event === "omp.action_required");
    const e = { [idKey]: `raw-${SENTINEL}`, sessionId: c.ctx.sessionManager.getSessionId(), toolName: "ask", input: SENTINEL, planContent: SENTINEL };
    // 计划评审取消会结束本轮（见下方计划专项），此处用保持选择检验通用的重复与快速解决语义。
    c.emit(open, e); c.emit(close, { ...e, approved: false, choice: kind === "plan_review" ? "keep" : undefined }); c.emit(open, e); await advance(1000); expect(reminders()).toEqual([]);
    c.ctx.hasUI = false; c.emit(open, { ...e, [idKey]: "no-ui" }); await advance(1000); expect(reminders()).toEqual([]);
    c.ctx.hasUI = true; c.emit(open, { ...e, [idKey]: "visible" }); c.emit(open, { ...e, [idKey]: "visible" }); await advance(150);
    expect(reminders()[0].body.interaction.kind).toBe(kind); expect(reminders()).toHaveLength(1);
    expect(JSON.stringify(reminders()[0].body)).not.toContain(SENTINEL);
  });
  it("待处理提醒按 OpenCode 问题卡携带题干、标题、选项描述与推荐；审批带工具名、计划带标题，不带答案与正文", async () => {
    const c = client(); c.emit("agent_start");
    c.emit("tool_call", { toolName: "ask", toolCallId: "q", input: { questions: [
      { id: "a", header: "取得方式", question: "这次用哪种方式取得 Cookie？", recommended: 0,
        options: [{ label: "手动复制", description: `读取剪贴板，不读 /private/${SENTINEL}` }, { label: "临时 MITM 捕获" }] },
      { id: "b", question: "完成后清理？", options: [{ label: "是" }] },
    ] } });
    const sid = c.ctx.sessionManager.getSessionId();
    c.emit("tool_approval_requested", { sessionId: sid, toolCallId: "t", toolName: "bash", reason: SENTINEL });
    c.emit("plan_review_requested", { sessionId: sid, reviewId: "p", title: "迁移计划", planContent: SENTINEL, planFilePath: `/private/${SENTINEL}` });
    await advance(150);
    const byKind = Object.fromEntries(requests.map(row => [row.body.interaction.kind, row.body.interaction]));
    expect(byKind.ask).toMatchObject({ questionCount: 2, questions: [
      { text: "这次用哪种方式取得 Cookie？", header: "取得方式", options: [
        { label: "手动复制", description: "读取剪贴板，不读 …", recommended: true }, { label: "临时 MITM 捕获" }] },
      { text: "完成后清理？", options: [{ label: "是" }] },
    ] });
    expect(byKind.approval).toMatchObject({ title: "bash" });
    expect(byKind.plan_review).toMatchObject({ title: "迁移计划" });
    expect(JSON.stringify(requests.map(row => row.body))).not.toContain(SENTINEL);
  });
  it("旧 questions[] 的 multi: true 发送多选标记；缺失、false 或非布尔值不发送", async () => {
    const c = client(); c.emit("agent_start");
    c.emit("tool_call", { toolName: "ask", toolCallId: "q-multi", input: { questions: [
      { id: "q1", header: "检查项", question: "提交前跑哪些检查？", multi: true, recommended: 1, options: [{ label: "Ruff" }, { label: "Bun" }] },
      { id: "q2", question: "发布渠道？", multi: false, options: [{ label: "测试" }, { label: "正式" }] },
      { id: "q3", question: "需要回执？", multi: "true", options: [{ label: "是" }] },
    ] } });
    await advance(150);
    expect(requests[0].body.interaction).toMatchObject({
      questionCount: 3,
      questions: [
        { text: "提交前跑哪些检查？", header: "检查项", multi: true, options: [{ label: "Ruff" }, { label: "Bun", recommended: true }] },
        { text: "发布渠道？", options: [{ label: "测试" }, { label: "正式" }] },
        { text: "需要回执？", options: [{ label: "是" }] },
      ],
    });
    expect(requests[0].body.interaction?.questions?.[1]).not.toHaveProperty("multi");
    expect(requests[0].body.interaction?.questions?.[2]).not.toHaveProperty("multi");
  });
  it.skipIf(!hasHtmlForm)("OMP HTML 表单（需宿主表单解析模块）：提取题干、选项、推荐与多选，过滤隐藏／未命名／说明／超限／敏感路径", async () => {
    const c = client(); c.emit("agent_start");
    const tenOptions = Array.from({ length: 10 }, (_, idx) => `<option value="${SENTINEL}-${idx}"${idx === 2 ? " selected" : ""}>区域 ${idx + 1}</option>`).join("");
    const html = `<form>
      <p>背景说明：${SENTINEL} 不应作为单独段落发送</p>
      <table><tr><th>列</th><td>${SENTINEL}</td></tr></table>
      <img src="https://example.invalid/${SENTINEL}.png" alt="${SENTINEL}">
      <input type="hidden" name="csrf" value="${SENTINEL}">
      <input type="text" value="${SENTINEL}" placeholder="${SENTINEL}">
      <fieldset>
        <legend>会话存储方案</legend>
        <label><input type="radio" name="store" value="${SENTINEL}-sqlite" checked> SQLite：本地文件 /private/${SENTINEL}/db.sqlite</label>
        <label><input type="radio" name="store" value="${SENTINEL}-redis"> Redis：见 https://redis.invalid/${SENTINEL}</label>
        <label><input type="radio" name="store" value="${SENTINEL}-dup"> Redis：见 https://other.invalid/${SENTINEL}</label>
        <label><input type="radio" name="store" value="${SENTINEL}-only-url"> https://only.invalid/${SENTINEL}</label>
      </fieldset>
      <fieldset>
        <legend>这次要运行哪些门禁？</legend>
        <label><input type="checkbox" name="gates" value="${SENTINEL}-ruff" checked> Ruff 检查</label>
        <label><input type="checkbox" name="gates" value="${SENTINEL}-pytest" checked> Pytest 回归</label>
        <label><input type="checkbox" name="gates" value="${SENTINEL}-bun"> Bun 测试</label>
      </fieldset>
      <label>部署区域
        <select name="region">
          <option value="${SENTINEL}-placeholder" disabled>请选择</option>
          ${tenOptions}
        </select>
      </label>
      <label>备注说明 <textarea name="notes" placeholder="${SENTINEL}-ph">${SENTINEL}-default</textarea></label>
      <label>额外输入五 <input type="text" name="extra5" value="${SENTINEL}-5" placeholder="${SENTINEL}-p5"></label>
      <label><input type="checkbox" name="lone"> 完成后清理临时目录</label>
    </form>`;
    c.emit("tool_call", { toolName: "ask", toolCallId: "q-html", input: { html } });
    await advance(150);
    const interaction = requests[0].body.interaction!;
    expect(interaction.questionCount).toBe(6);
    expect(interaction.questions).toEqual([
      {
        text: "会话存储方案",
        options: [
          { label: "SQLite：本地文件 …", recommended: true },
          { label: "Redis：见 …" },
        ],
      },
      {
        text: "这次要运行哪些门禁？",
        multi: true,
        options: [
          { label: "Ruff 检查" },
          { label: "Pytest 回归" },
          { label: "Bun 测试" },
        ],
      },
      {
        text: "部署区域",
        options: Array.from({ length: 8 }, (_, idx) => ({
          label: `区域 ${idx + 1}`,
          ...(idx === 2 ? { recommended: true as const } : {}),
        })),
      },
      { text: "备注说明" },
    ]);
    expect(JSON.stringify(requests[0].body)).not.toContain(SENTINEL);
    expect(JSON.stringify(requests[0].body)).not.toContain("Other");
  });
  it.skipIf(!hasHtmlForm)("OMP HTML 表单（需宿主表单解析模块）：单个 checkbox、单选 select 与文本题不标 multi；checkbox 组（含单个预选）与 select multiple 标 multi；无可用题目时省略 questions", async () => {
    const c = client(); c.emit("agent_start");
    c.emit("tool_call", {
      toolName: "ask",
      toolCallId: "q-modes",
      input: {
        html: `<form>
          <label><input type="checkbox" name="confirm" value="yes"> 确认继续</label>
          <label>目标平台 <select name="targets" multiple><option value="qq" selected>QQ</option><option value="tg">Telegram</option></select></label>
          <label>超时秒数 <input type="number" name="timeout" value="30"></label>
        </form>`,
      },
    });
    c.emit("tool_call", {
      toolName: "ask",
      toolCallId: "q-empty",
      input: { html: `<form><p>只有说明段落</p><input type="hidden" name="h" value="${SENTINEL}"></form>` },
    });
    await advance(150);
    expect(requests[0].body.interaction?.questions).toEqual([
      { text: "确认继续", options: [{ label: "确认继续" }] },
      { text: "目标平台", multi: true, options: [{ label: "QQ", recommended: true }, { label: "Telegram" }] },
      { text: "超时秒数" },
    ]);
    expect(Object.keys(requests[1].body.interaction!).sort()).toEqual(["kind", "ref"]);
    expect(JSON.stringify(requests.map(r => r.body))).not.toContain(SENTINEL);
  });
  it("eval 参数不是 ask 观察来源，只有实际间接工具事件才触发", async () => {
    const c = client(); c.emit("agent_start"); c.emit("tool_call", { toolName: "eval", toolCallId: "eval", input: { code: "tool.ask(PRIVATE_SENTINEL)" } }); await advance(1000); expect(requests).toEqual([]);
    c.emit("tool_call", { toolName: "ask", toolCallId: "eval:ask", input: SENTINEL }); await advance(150);
    expect(requests[0].body.interaction.kind).toBe("ask");
    c.emit("tool_result", { toolName: "ask", toolCallId: "eval:ask", content: SENTINEL });
  });
  it("解决先于 requested 时保留 tombstone，不补发提醒", async () => {
    const c = client(); c.emit("agent_start"); const e = { toolName: "ask", toolCallId: "late" };
    c.emit("tool_result", e); c.emit("tool_call", e); await advance(1000); expect(requests).toEqual([]);
    c.emit("agent_end", end()); await advance(); expect(requests[0].body.cycle.reasons).toContain("unpaired_interaction");
  });
  it("交互有界；超限不把原始 ID 记日志", async () => {
    const c = client(); c.emit("agent_start");
    for (let i = 0; i < 140; i++) { const e = { toolName: "ask", toolCallId: `${SENTINEL}-${i}` }; c.emit("tool_call", e); c.emit("tool_result", e); }
    c.emit("agent_end", end()); await advance(); expect(requests[0].body.cycle.reasons).toContain("capacity"); expect(JSON.stringify(c.logs)).not.toContain(SENTINEL);
  });
});

describe("安全投递", () => {
  it.each([401, 403, 429, 500, 503])("HTTP %i 分类与稳定重试 ID", async (status) => {
    const c = client(); spyOn(globalThis, "fetch").mockImplementation((async (url, init) => { requests.push({ url: String(url), init: init!, body: JSON.parse(String(init!.body)) }); return new Response(SENTINEL, { status }); }) as typeof fetch);
    c.emit("agent_start"); c.emit("agent_end", end()); await advance(1500);
    expect(requests.length).toBe(status >= 429 ? 3 : 1); expect(new Set(requests.map(r => r.body.id)).size).toBe(1);
    expect(categories(c.logs)).toContain(status >= 429 ? "transient_error" : "permanent_error"); expect(JSON.stringify(c.logs)).not.toContain(SENTINEL);
  });
  it.each([
    ["skipped", { delivered: false, skipped: true }, "policy_skipped"],
    ["skipped", { delivered: false, skip_reason: "idempotency_replay" }, "replayed"],
    ["partial_failure", { delivered: true, retryable: true }, "partial_failure"],
    ["partial_delivery", { delivered: true }, "partial_delivery"],
    ["ok", { delivered: false }, "unknown"],
  ])("业务 %s 不当作完整送达或绕过幂等", async (message, data, category) => {
    const c = client(); spyOn(globalThis, "fetch").mockResolvedValue(ok(message as string, data as Event));
    c.emit("agent_start"); c.emit("agent_end", end()); await advance(2000);
    expect(categories(c.logs)).toEqual([category]);
  });
  it("同步 fetch 异常不阻断观察；异步重试日志不含 URL 或异常原文", async () => {
    const c = client(); spyOn(globalThis, "fetch").mockImplementation(() => { throw new Error(SENTINEL); });
    expect(c.emit("agent_start")).toBeUndefined(); expect(c.emit("agent_end", end())).toBeUndefined(); await advance(1500);
    expect(categories(c.logs)).toEqual(["transport_unknown", "transport_unknown", "transport_unknown"]); expect(JSON.stringify(c.logs)).not.toContain(SENTINEL);
  });
  it.each(["url", "token"])("缺少 %s 停止发送并安全诊断", async (field) => {
    delete process.env[field === "url" ? "OMP_SESSION_WEBHOOK_URL" : "OMP_SESSION_WEBHOOK_TOKEN"];
    const c = client(); c.emit("agent_start"); c.emit("agent_end", end()); await advance(); expect(requests).toEqual([]); expect(categories(c.logs)).toContain("configuration_missing");
  });
  it.each(["https://user:secret@example.invalid", "file:///tmp/test", "https://example.invalid/?token=secret"])("拒绝不安全 URL %s", async (url) => {
    process.env.OMP_SESSION_WEBHOOK_URL = url; const c = client(); c.emit("agent_start"); c.emit("agent_end", end()); await advance();
    expect(requests).toEqual([]); expect(categories(c.logs)).toContain("configuration_invalid"); expect(JSON.stringify(c.logs)).not.toContain(url);
  });
  it("超限响应和非 JSON 不算送达", async () => {
    const c = client(); spyOn(globalThis, "fetch").mockResolvedValue(new Response(SENTINEL.repeat(1000)));
    c.emit("agent_start"); c.emit("agent_end", end()); await advance(); expect(categories(c.logs)).toEqual(["unknown"]);
  });
});

describe("发送资源与观察故障", () => {
  it("队列与并发有界，已入队的交互在发送前解决则撤销", async () => {
    const gate = Promise.withResolvers<void>();
    let inFlight = 0;
    let peak = 0;
    spyOn(globalThis, "fetch").mockImplementation((async (url, init) => {
      inFlight++; peak = Math.max(peak, inFlight);
      requests.push({ url: String(url), init: init!, body: JSON.parse(String(init!.body)) });
      await gate.promise; inFlight--; return ok();
    }) as typeof fetch);
    const c = client();
    for (let i = 0; i < 2; i++) { c.emit("agent_start"); c.emit("agent_end", end()); }
    await advance();
    c.emit("agent_start"); c.emit("tool_call", { toolName: "ask", toolCallId: "queued" }); await advance(150);
    c.emit("tool_result", { toolName: "ask", toolCallId: "queued" });
    gate.resolve(); await advance();
    expect(peak).toBe(2); expect(requests).toHaveLength(2);
    c.emit("agent_end", end()); await advance();
  });
  it("过载明确丢弃，不创建无界重试计时器", async () => {
    const gate = Promise.withResolvers<void>();
    spyOn(globalThis, "fetch").mockImplementation((async (url, init) => {
      requests.push({ url: String(url), init: init!, body: JSON.parse(String(init!.body)) });
      await gate.promise; return ok();
    }) as typeof fetch);
    const c = client();
    for (let i = 0; i < 80; i++) { c.emit("agent_start"); c.emit("agent_end", end()); }
    await advance();
    expect(requests).toHaveLength(2);
    expect(categories(c.logs).filter(v => v === "queue_capacity")).toHaveLength(16);
    gate.resolve(); await advance();
    expect(requests).toHaveLength(64);
  });
  it("公开 getter 抛错不阻断 OMP，也不输出异常正文", () => {
    const c = client();
    c.ctx.sessionManager.getSessionName = () => { throw new Error(SENTINEL); };
    expect(c.emit("agent_start")).toBeUndefined();
    expect(categories(c.logs)).toContain("observation_failed");
    expect(JSON.stringify(c.logs)).not.toContain(SENTINEL);
  });
  it("有限重试中的交互一旦解决不再发送", async () => {
    const c = client();
    spyOn(globalThis, "fetch").mockImplementation((async (url, init) => {
      requests.push({ url: String(url), init: init!, body: JSON.parse(String(init!.body)) });
      return new Response(null, { status: 503 });
    }) as typeof fetch);
    c.emit("agent_start"); c.emit("tool_call", { toolName: "ask", toolCallId: "cancel-retry" }); await advance(150);
    c.emit("tool_result", { toolName: "ask", toolCallId: "cancel-retry" }); await advance(2000);
    expect(requests).toHaveLength(1);
  });
});

describe("共享 run 的多代理观察时间线", () => {
  it("批量并发与嵌套按真实事件汇总；子代理无需 session_stop，也不逐项刷完成通知", async () => {
    const root = client(); root.emit("agent_start");
    await advance(100);
    const a = child(root.ctx, "A"); a.emit("agent_start");
    await advance(100);
    const b = child(root.ctx, "B"); b.emit("agent_start");
    await advance(100);
    const nested = child(a.ctx, "Nested"); nested.emit("agent_start");
    await advance(400); nested.emit("agent_end", end()); nested.emit("session_shutdown");
    await advance(100); a.emit("agent_end", end());
    await advance(100); b.emit("agent_end", end());
    await advance(100);
    expect(requests).toHaveLength(0);
    root.emit("agent_end", end()); await advance();
    const p = rootPayload(), items = p.subagentTimeline.items;
    expect(p.cycle.durationMs).toBe(1000);
    expect(items.map(i => [i.startOffsetMs, i.endOffsetMs, i.depth])).toEqual([[100, 800, 1], [200, 900, 1], [300, 700, 2]]);
    expect(items[2].parentRef).toBe(items[0].cycleRef);
    expect(items.every(i => i.status === "completed" && i.timingQuality === "observed")).toBe(true);
    expect(p.subagentTimeline.partial).toBe(false);
    expect(JSON.stringify(p)).not.toContain(SENTINEL);
  });
  it("workpool 同一 worker 多次运行保留不同 cycle，不把身份当执行记录", async () => {
    const root = client(); root.emit("agent_start");
    const worker = child(root.ctx, "ReusedWorker"); worker.emit("agent_start"); await advance(10); worker.emit("agent_end", end());
    worker.emit("agent_start"); await advance(20); worker.emit("agent_end", end());
    root.emit("agent_end", end()); await advance();
    const items = rootPayload().subagentTimeline.items;
    expect(items.map(i => i.durationMs)).toEqual([10, 20]);
    expect(new Set(items.map(i => i.cycleRef)).size).toBe(2);
    expect(items.map(i => i.attempt)).toEqual([1, 1]);
  });
  it("子代理成功 yield 后的 toolUse／aborted 结尾按完成汇总；yield 失败仍按原状态单独提醒", async () => {
    const root = client(); root.emit("agent_start");
    const evalChild = child(root.ctx, "E1", "E1"); evalChild.emit("agent_start");
    evalChild.emit("tool_result", { toolName: "yield", toolCallId: "y1", isError: false }); evalChild.emit("agent_end", end("toolUse"));
    const worker = child(root.ctx, "W1", "W1"); worker.emit("agent_start");
    worker.emit("tool_result", { toolName: "yield", toolCallId: "y2", isError: false }); worker.emit("agent_end", end("aborted"));
    const failed = child(root.ctx, "E2", "E2"); failed.emit("agent_start");
    failed.emit("tool_result", { toolName: "yield", toolCallId: "y3", isError: true }); failed.emit("agent_end", end("toolUse"));
    await advance();
    expect(requests.map(r => [r.body.session.name, r.body.status])).toEqual([["E2", "unknown"]]);
    root.emit("agent_end", end()); await advance();
    expect(rootPayload().subagentTimeline.items.map(i => [i.name, i.status])).toEqual([["E1", "completed"], ["W1", "completed"], ["E2", "unknown"]]);
  });
  it("后台等待与 agent 观察区间分离，续跑不扩大子代理覆盖", async () => {
    const root = client(); root.emit("agent_start");
    const sub = child(root.ctx, "Background"); sub.emit("agent_start");
    await advance(100); sub.emit("agent_end", end("stop", { willContinue: true, awaitingAsyncWork: true }));
    await advance(500); sub.emit("agent_start");
    await advance(100); sub.emit("agent_end", end());
    root.emit("agent_end", end()); await advance();
    const p = rootPayload(), items = p.subagentTimeline.items;
    expect(items.map(i => [i.startOffsetMs, i.endOffsetMs, i.status, i.attempt])).toEqual([[0, 100, "continued", 1], [600, 700, "completed", 2]]);
    expect(items[0].cycleRef).toBe(items[1].cycleRef);
    expect(items[0].ref).not.toBe(items[1].ref);
    expect(p.userWaitTimeline.intervals[0]).toMatchObject({ kind: "background_wait", intervalState: "complete", startOffsetMs: 100, endOffsetMs: 600, durationMs: 500 });
  });
  it("相同 Main 身份的两个根实例按快照证据隔离", async () => {
    const left = client(), right = client();
    left.ctx.sessionManager.getSessionName = () => "Left"; right.ctx.sessionManager.getSessionName = () => "Right";
    left.emit("agent_start"); right.emit("agent_start");
    const a = child(left.ctx, "LeftChild"), b = child(right.ctx, "RightChild");
    a.emit("agent_start"); b.emit("agent_start"); await advance(5);
    a.emit("agent_end", end()); b.emit("agent_end", end());
    left.emit("agent_end", end()); right.emit("agent_end", end()); await advance();
    const roots = requests.filter(r => r.body.session.scope === "root").map(r => r.body);
    expect(roots).toHaveLength(2);
    expect(roots.map(p => p.subagentTimeline?.items.length)).toEqual([1, 1]);
    expect(roots[0].subagentTimeline?.items[0].parentRef).toBe(roots[0].cycle.ref);
    expect(roots[1].subagentTimeline?.items[0].parentRef).toBe(roots[1].cycle.ref);
    expect(roots[0].session.ref).not.toBe(roots[1].session.ref);
  });
  it("后到的父方证据能关联已结束记录，不能从任务参数猜关联", async () => {
    const root = client(); root.emit("agent_start");
    const sub = child(root.ctx, "LateEvidence");
    const evidence = claims.get(root.ctx)!.pop()!;
    sub.emit("agent_start"); await advance(20); sub.emit("agent_end", end());
    claims.get(root.ctx)!.push(evidence);
    root.emit("agent_end", end()); await advance();
    expect(rootPayload().subagentTimeline.items[0].durationMs).toBe(20);
    expect(rootPayload().subagentTimeline.partialReasons).not.toContain("missing_parent");
  });
  it("缺开始、未结束和异常独立提醒保留不完整边界", async () => {
    const root = client(); root.emit("agent_start");
    const missing = child(root.ctx, "MissingStart"); missing.emit("agent_end", end("error"));
    const running = child(root.ctx, "StillRunning"); running.emit("agent_start");
    await advance(30); root.emit("agent_end", end()); await advance();
    const p = rootPayload();
    expect(p.subagentTimeline.partialReasons).toEqual(expect.arrayContaining(["missing_start", "missing_end"]));
    expect(p.subagentTimeline.items.every(i => i.durationMs === undefined)).toBe(true);
    expect(requests.some(r => r.body.session.scope === "subagent" && r.body.status === "failed")).toBe(true);
  });
  it("缺少已加载 child 只报告 loading_gap，不从 snapshot 制造生命周期", async () => {
    const root = client(); root.emit("agent_start");
    claims.get(root.ctx)!.push({ id: "unobserved", agentId: "unloaded", ownerId: root.ctx.agent.id });
    root.emit("agent_end", end()); await advance();
    expect(rootPayload().subagentTimeline.items).toEqual([]);
    expect(rootPayload().subagentTimeline.partialReasons).toContain("loading_gap");
  });
  it("深度超过八层标记省略，不伪装成浅层任务", async () => {
    const root = client(); root.emit("agent_start");
    let parent = root;
    const descendants = [];
    for (let i = 0; i < 10; i++) { parent = child(parent.ctx, `Deep-${i}`); parent.emit("agent_start"); descendants.push(parent); }
    await advance(10);
    for (const sub of descendants.toReversed()) sub.emit("agent_end", end());
    root.emit("agent_end", end()); await advance();
    const t = rootPayload().subagentTimeline;
    expect(t.observedItemCount).toBe(10);
    expect(t.displayedItemCount).toBe(8);
    expect(t.partialReasons).toContain("depth_limit");
    expect(t.items.every(i => i.depth <= 8)).toBe(true);
  });
  it("高扇出与 Unicode 长名受条数和字节双重上限约束", async () => {
    const root = client(); root.emit("agent_start");
    for (let i = 0; i < 80; i++) {
      const sub = child(root.ctx, `Fanout-${i}`, "长".repeat(96));
      sub.emit("agent_start"); await advance(1); sub.emit("agent_end", end()); sub.emit("session_shutdown");
    }
    root.emit("agent_end", end()); await advance();
    const t = rootPayload().subagentTimeline;
    expect(t.observedItemCount).toBe(80);
    expect(t.items.length).toBeLessThanOrEqual(64);
    expect(Buffer.byteLength(JSON.stringify(t))).toBeLessThanOrEqual(24 * 1024);
    expect(t.truncated).toBe(true);
    expect(t.partial).toBe(true);
  });
  it("父身份歧义不会因其中一个根先收束而被错误消解", async () => {
    const left = client(), right = client();
    left.emit("agent_start"); right.emit("agent_start");
    const sub = child(left.ctx, "Collision");
    claims.get(right.ctx)!.push({ id: "another-job", agentId: "Collision", ownerId: right.ctx.agent.id });
    sub.emit("agent_start"); await advance(5); sub.emit("agent_end", end());
    left.emit("agent_end", end()); right.emit("agent_end", end()); await advance();
    const roots = requests.filter(row => row.body.session.scope === "root");
    expect(roots.map(row => row.body.subagentTimeline?.items)).toEqual([[], []]);
    expect(roots.every(row => row.body.subagentTimeline?.partialReasons.includes("loading_gap"))).toBe(true);
  });
  it("过期只终结一次，迟到终结不复活旧 run，新开始得到新 cycle", async () => {
    const root = client(); root.emit("agent_start");
    await advance(86400001); root.emit("agent_end", end()); await advance();
    const old = rootPayload();
    expect(requests).toHaveLength(1);
    expect(old.status).toBe("unknown");
    expect(old.cycle.reasons).toContain("expired");
    root.emit("agent_start"); await advance(10); root.emit("agent_end", end()); await advance();
    expect(rootPayload().cycle.ref).not.toBe(old.cycle.ref);
    expect(rootPayload().cycle.durationMs).toBe(10);
  });
  it("墙钟跳变不改变 monotonic 运行时长", async () => {
    const root = client(); root.emit("agent_start");
    await advance(500);
    spyOn(Date, "now").mockImplementation(() => now + 3600000);
    root.emit("agent_end", end()); await advance();
    expect(rootPayload().cycle.durationMs).toBe(500);
    expect(rootPayload().cycle.reasons).toContain("clock_changed");
  });
});

describe("交互观察区间", () => {
  it("审批／计划／ask 区间保留独立语义，重复解决不扩大时长", async () => {
    const root = client(); root.emit("agent_start");
    const sessionId = root.ctx.sessionManager.getSessionId();
    await advance(10);
    root.emit("tool_approval_requested", { sessionId, toolCallId: "approval" });
    root.emit("plan_review_requested", { sessionId, reviewId: "plan" });
    root.emit("tool_call", { toolName: "ask", toolCallId: "ask", input: SENTINEL });
    await advance(20);
    root.emit("tool_approval_resolved", { sessionId, toolCallId: "approval", approved: false });
    root.emit("plan_review_resolved", { sessionId, reviewId: "plan", choice: "keep" });
    root.emit("tool_result", { toolName: "ask", toolCallId: "ask", content: SENTINEL });
    await advance(10);
    root.emit("tool_result", { toolName: "ask", toolCallId: "ask" });
    root.emit("agent_end", end()); await advance();
    const t = rootPayload().userWaitTimeline;
    expect(t.partial).toBe(false);
    expect(t.intervals.map(i => [i.kind, i.result, i.durationMs])).toEqual([["approval", "cancelled", 20], ["plan_review", "resolved", 20], ["ask", "resolved", 20]]);
    expect(requests).toHaveLength(1);
    expect(JSON.stringify(t)).not.toContain(SENTINEL);
  });
  it("计划提交先报 aborted 时不发中止：评审沿用原周期，批准后转新会话静默收束，取消则按中止报告", async () => {
    for (const choice of ["execute", undefined]) {
      requests = [];
      const root = client(); root.emit("agent_start");
      const sessionId = root.ctx.sessionManager.getSessionId();
      await advance(3000); root.emit("agent_end", end("aborted"));
      root.emit("plan_review_requested", { sessionId, reviewId: "plan", title: "计划" });
      await advance(150);
      expect(requests.map(r => [r.body.event, r.body.status])).toEqual([["omp.action_required", "action_required"]]);
      expect(requests[0].body.cycle.partial).toBe(false);
      await advance(5000); root.emit("plan_review_resolved", { sessionId, reviewId: "plan", choice });
      if (choice) {
        const next = context(); root.emit("session_switch", { reason: "new" }, next);
        root.emit("agent_start", {}, next); await advance(20000); root.emit("agent_end", end(), next); await advance();
        expect(requests.map(r => [r.body.event, r.body.status])).toEqual([["omp.action_required", "action_required"], ["omp.run_finished", "completed"]]);
        expect(requests[1].body.session.ref).not.toBe(requests[0].body.session.ref);
      } else {
        await advance();
        expect(requests.map(r => [r.body.event, r.body.status])).toEqual([["omp.action_required", "action_required"], ["omp.run_finished", "aborted"]]);
        expect(requests[1].body.userWaitTimeline.intervals.map((i: { kind: string; result: string }) => [i.kind, i.result])).toEqual([["plan_review", "cancelled"]]);
      }
      root.emit("session_shutdown"); await advance(40000);
    }
  });
  it("交互中止在暂缓窗口后照常报告；窗口内退出仍按中止，不改成未知", async () => {
    const a = client(); a.emit("agent_start"); a.emit("agent_end", end("aborted"));
    await advance(149); expect(requests).toEqual([]);
    await advance(1); expect(requests.map(r => r.body.status)).toEqual(["aborted"]);
    const b = client(); b.emit("agent_start"); b.emit("agent_end", end("aborted")); b.emit("session_shutdown"); await advance();
    expect(requests.map(r => r.body.status)).toEqual(["aborted", "aborted"]);
    expect(requests[1].body.cycle.reasons).not.toContain("shutdown");
  });
  it("孤立解决与收束时未解决只显示边界，不补造开始／结束", async () => {
    const root = client(); root.emit("agent_start");
    root.emit("tool_result", { toolName: "ask", toolCallId: "orphan" });
    root.emit("tool_call", { toolName: "ask", toolCallId: "open" });
    await advance(10); root.emit("agent_end", end()); await advance();
    const t = rootPayload().userWaitTimeline;
    expect(t.partialReasons).toEqual(["missing_start", "missing_end"]);
    expect(t.intervals.map(i => i.intervalState)).toEqual(["left_censored", "right_censored"]);
    expect(t.intervals.every(i => i.durationMs === undefined)).toBe(true);
  });
});

it("eval 子代理只按实例事件采集，不解析 eval 参数来伪造运行", async () => {
  const root = client(); root.emit("agent_start");
  root.emit("tool_call", { toolName: "eval", toolCallId: "eval", input: { code: SENTINEL } });
  const sub = child(root.ctx, "EvalChild");
  sub.emit("agent_start"); await advance(25); sub.emit("agent_end", end());
  root.emit("tool_result", { toolName: "eval", toolCallId: "eval", content: SENTINEL });
  root.emit("agent_end", end()); await advance();
  expect(rootPayload().subagentTimeline.items.map(item => item.durationMs)).toEqual([25]);
  expect(rootPayload().userWaitTimeline.intervals).toEqual([]);
  expect(JSON.stringify(rootPayload())).not.toContain(SENTINEL);
});

it("恢复时只有快照不补造历史，缺开始的根不能报告精确时长", async () => {
  const root = client();
  claims.get(root.ctx)!.push({ id: "old-job", agentId: "old-worker", ownerId: root.ctx.agent.id });
  root.emit("agent_end", end()); await advance();
  const payload = rootPayload();
  expect(payload.status).toBe("unknown");
  expect(payload.cycle.durationMs).toBeUndefined();
  expect(payload.subagentTimeline.partialReasons).toEqual(["missing_start", "loading_gap"]);
  expect(payload.subagentTimeline.items).toEqual([]);
});

it("模型／thinking 运行中切换后恢复原值也不能冒充全周期单一值", async () => {
  const root = client(); root.emit("agent_start");
  root.setThinking("low"); root.emit("turn_start");
  root.setThinking("high"); root.emit("before_provider_request", { payload: { prompt: SENTINEL } });
  root.emit("agent_end", end()); await advance();
  expect(rootPayload().cycle.metadataChanged).toBe(true);
  expect(rootPayload().cycle.model).toBeUndefined();
  expect(rootPayload().cycle.thinking).toBeUndefined();
  expect(JSON.stringify(rootPayload())).not.toContain(SENTINEL);
});

it.each([`/private/${SENTINEL}/model`, `C:\\private\\${SENTINEL}\\model`, `~/${SENTINEL}/model`, `\\server\\${SENTINEL}\\model`])("模型路径不能借 provider 前缀进入出站：%s", async (id) => {
  const root = client();
  const model = root.ctx.model;
  if (!model) throw new Error("Missing model fixture");
  model.id = id;
  root.emit("agent_start"); root.emit("agent_end", end()); await advance();
  expect(rootPayload().cycle.model).toBeUndefined();
  expect(rootPayload().cycle.reasons).toContain("incomplete_metadata");
  expect(JSON.stringify(requests.map(row => row.body)) + JSON.stringify(root.logs)).not.toContain(SENTINEL);
});

it("子代理会话没有标题时，用 OMP 任务名作为观察段名称", async () => {
  const root = client(); root.emit("agent_start");
  const worker = child(root.ctx, "ReleaseManagementSmoke");
  worker.ctx.sessionManager.getSessionName = () => undefined as unknown as string;
  worker.emit("agent_start"); worker.emit("agent_end", end());
  root.emit("agent_end", end()); await advance();
  expect(rootPayload().subagentTimeline.items[0].name).toBe("ReleaseManagementSmoke");
});

describe("错误类型、所属主会话与会话创建时间", () => {
  function failure(errorStatus?: number, stopReason = "error") {
    return { messages: [{ role: "assistant", stopReason, content: SENTINEL, errorMessage: `${SENTINEL} 401 rate limit 5xx`, ...(errorStatus === undefined ? {} : { errorStatus }) }] };
  }
  it.each([[401, "auth"], [403, "auth"], [429, "rate_limit"], [503, "server"], [400, "request"]])("最终 assistant errorStatus %d → %s，不读取错误原文", async (code, category) => {
    const c = client(); c.emit("agent_start"); c.emit("agent_end", failure(code)); await advance();
    expect(requests[0].body.status).toBe("failed");
    expect(requests[0].body.error).toEqual({ category });
    expect(JSON.stringify(requests[0].body)).not.toContain(SENTINEL);
  });
  it("没有结构化依据时不附错误类型：错误原文里的状态码不被解析", async () => {
    const c = client(); c.emit("agent_start"); c.emit("agent_end", failure()); await advance();
    expect(requests[0].body.status).toBe("failed"); expect(requests[0].body).not.toHaveProperty("error");
  });
  it("重试耗尽：有状态码时标注重试后仍失败，没有时归为重试耗尽", async () => {
    const c = client(); c.emit("agent_start"); c.emit("auto_retry_start"); c.emit("agent_end", failure(503)); await advance();
    c.emit("auto_retry_end", { success: false, finalError: SENTINEL }); await advance();
    expect(requests[0].body.error).toEqual({ category: "server", retried: true });
    c.emit("agent_start"); c.emit("auto_retry_start"); c.emit("agent_end", failure()); c.emit("auto_retry_end", { success: false }); await advance();
    expect(requests[1].body.error).toEqual({ category: "retry_exhausted" });
  });
  it("长度截断按 stopReason 分类；完成与中止不带错误类型", async () => {
    const c = client(); c.emit("agent_start"); c.emit("agent_end", failure(undefined, "length")); await advance();
    expect(requests[0].body.status).toBe("unknown"); expect(requests[0].body.error).toEqual({ category: "truncated" });
    c.emit("agent_start"); c.emit("agent_end", failure(500, "aborted")); await advance(150);
    expect(requests[1].body.status).toBe("aborted"); expect(requests[1].body).not.toHaveProperty("error");
  });
  it("子代理异常带已证明关联的主会话名称；无法关联时省略", async () => {
    const rootCtx = context(); rootCtx.sessionManager.getSessionName = () => "发布主会话";
    const root = client(rootCtx); root.emit("agent_start");
    const linked = child(root.ctx, "linked-child"); linked.emit("agent_start"); linked.emit("agent_end", failure(503)); await advance();
    const orphanCtx = context(); orphanCtx.hasUI = false;
    orphanCtx.agent = { kind: "sub", id: "orphan-child", name: "task", parentId: "missing-parent", depth: 1 } as ExtensionContext["agent"];
    const orphan = client(orphanCtx); orphan.emit("agent_start"); orphan.emit("agent_end", failure(503)); await advance();
    const bySession = requests.map(r => r.body.session);
    expect(bySession[0]).toMatchObject({ scope: "subagent", rootName: "发布主会话" });
    expect(bySession[1].scope).toBe("subagent"); expect(bySession[1]).not.toHaveProperty("rootName");
    root.emit("agent_end", end()); await advance();
    expect(requests.at(-1)!.body.session).not.toHaveProperty("rootName");
  });
  it("会话创建时间取会话头 timestamp，恢复旧会话保持原值；缺失时省略", async () => {
    const ctx = context(); ctx.sessionManager.getHeader = (() => ({ type: "session", id: SENTINEL, timestamp: "2026-10-20T08:00:00.000Z", cwd: `/private/${SENTINEL}` })) as never;
    const c = client(ctx); c.emit("agent_start"); c.emit("agent_end", end()); await advance();
    expect(requests[0].body.session.createdAt).toBe("2026-10-20T08:00:00.000Z");
    expect(JSON.stringify(requests[0].body)).not.toContain(SENTINEL);
    const plain = client(); plain.emit("agent_start"); plain.emit("agent_end", end()); await advance();
    expect(requests[1].body.session).not.toHaveProperty("createdAt");
  });
});

describe("运行健康与资源信号", () => {
  function instrumented(stats: Record<string, number>[], usage?: { tokens: number; contextWindow: number; percent: number }) {
    const ctx = context();
    let index = 0;
    ctx.sessionManager.getUsageStatistics = (() => ({ cacheWrite: 0, orchestrationInput: 0, premiumRequests: 0, cost: 9, subagentCost: 0, ...stats[Math.min(index++, stats.length - 1)] })) as never;
    (ctx as unknown as { getContextUsage: () => unknown }).getContextUsage = () => usage;
    return client(ctx);
  }
  const totals = (input: number, output: number, cacheRead: number) => ({ input, output, cacheRead, totalTokens: input + output + cacheRead });
  it("本次用量为两次累计快照之差：恢复旧会话从非零基数开始，运行中压缩不重置累计值", async () => {
    const c = instrumented([totals(493, 61, 15488), totals(2618 + 493, 478 + 61, 31872 + 15488)], { tokens: 8890, contextWindow: 1_000_000, percent: 0.889 });
    c.emit("agent_start");
    c.emit("auto_compaction_end", { action: "handoff", aborted: false, willRetry: false, result: { summary: SENTINEL } });
    c.emit("agent_end", end()); await advance();
    expect(requests[0].body.signals).toEqual({
      context: { tokens: 8890, window: 1_000_000 }, compaction: { count: 1 },
      usage: { input: 2618, output: 478, cacheRead: 31872, cacheWrite: 0, total: 34968, sessionCostUsd: 9 },
    });
    expect(JSON.stringify(requests[0].body)).not.toContain(SENTINEL);
  });
  it("取不到数据时省略，不发精确 0；用量回退时整体省略", async () => {
    const c = instrumented([totals(10, 1, 0), totals(10, 1, 0)]); c.emit("agent_start"); c.emit("agent_end", end()); await advance();
    expect(requests[0].body).not.toHaveProperty("signals");
    const back = instrumented([totals(10, 5, 0), totals(9, 6, 0)]); back.emit("agent_start"); back.emit("agent_end", end()); await advance();
    expect(requests[1].body).not.toHaveProperty("signals");
  });
  it("压缩链中前一种方法失败、后一种成功只计一次成功；整条链失败或中止计一次失败，原文不发送", async () => {
    const c = client(); c.emit("agent_start");
    c.emit("auto_compaction_end", { action: "snapcompact", aborted: false, willRetry: false, errorMessage: SENTINEL });
    c.emit("before_provider_request", { payload: SENTINEL });
    c.emit("auto_compaction_end", { action: "handoff", aborted: false, willRetry: false, result: {} });
    c.emit("turn_start");
    c.emit("auto_compaction_end", { action: "snapcompact", aborted: false, willRetry: false, errorMessage: SENTINEL });
    c.emit("turn_start");
    c.emit("auto_compaction_end", { action: "handoff", aborted: true, willRetry: false });
    c.emit("auto_compaction_end", { action: "handoff", aborted: false, willRetry: false, skipped: true });
    c.emit("agent_end", end()); await advance();
    expect(requests[0].body.signals).toEqual({ compaction: { count: 1, failed: 2 } });
    expect(JSON.stringify(requests[0].body)).not.toContain(SENTINEL);
  });
  it("模型降级记录源与备用模型及是否成功；reason 不发送；路径形态模型名舍弃", async () => {
    const c = client(); c.emit("agent_start");
    c.emit("retry_fallback_applied", { from: "cpa/deepseek-flash:low", to: "cpa/glm-5.3-flash", role: "default", reason: SENTINEL });
    c.emit("retry_fallback_succeeded", { model: "cpa/glm-5.3-flash", role: "default" });
    c.emit("agent_end", end()); await advance();
    expect(requests[0].body.signals).toEqual({ fallback: { from: "cpa/deepseek-flash:low", to: "cpa/glm-5.3-flash", succeeded: true } });
    c.emit("agent_start"); c.emit("retry_fallback_applied", { from: "cpa/x", to: `local//private/${SENTINEL}/model`, role: "default" }); c.emit("agent_end", end()); await advance();
    expect(requests[1].body).not.toHaveProperty("signals");
    expect(JSON.stringify(requests.map(r => r.body))).not.toContain(SENTINEL);
  });
  it("todo 提醒：只发未完成条目文字，清洗路径与 URL、限 8 条，详情与备注不读取", async () => {
    const c = client(); c.emit("agent_start");
    const todos = [
      { content: `修复 core/omp.py 与 /private/${SENTINEL}/x`, status: "in_progress", details: SENTINEL, notes: [SENTINEL], blocker: SENTINEL },
      { content: "已完成项", status: "completed" },
      ...Array.from({ length: 9 }, (_, i) => ({ content: `任务 ${i} https://e.invalid/${SENTINEL}`, status: "pending" })),
    ];
    c.emit("todo_reminder", { todos, attempt: 2, maxAttempts: 3 });
    c.emit("agent_end", end()); await advance();
    const todo = requests[0].body.signals?.todo;
    expect(todo).toMatchObject({ reminders: 2, maxReminders: 3, pendingCount: 10 });
    expect(todo?.pending).toHaveLength(8);
    expect(todo?.pending[0]).toBe("修复 core/omp.py 与 …");
    expect(todo?.pending[1]).toBe("任务 0 …");
    expect(JSON.stringify(requests[0].body)).not.toContain(SENTINEL);
  });
  it("Goal：进行中或本次运行更新过才附带；目标清洗后发送，预算与用时保留", async () => {
    const c = client();
    c.emit("goal_updated", { goal: { id: SENTINEL, objective: `发布 v2.2.0，见 /private/${SENTINEL}`, status: "active", tokensUsed: 0, tokenBudget: 200000, timeUsedSeconds: 0, createdAt: now, updatedAt: now } });
    c.emit("agent_start"); await advance(1000);
    c.emit("goal_updated", { goal: { id: SENTINEL, objective: `发布 v2.2.0，见 /private/${SENTINEL}`, status: "budget-limited", tokensUsed: 210000, tokenBudget: 200000, timeUsedSeconds: 61, createdAt: now, updatedAt: now } });
    c.emit("agent_end", end()); await advance();
    expect(requests[0].body.signals?.goal).toEqual({ objective: "发布 v2.2.0，见 …", status: "budget-limited", tokensUsed: 210000, tokenBudget: 200000, timeUsedSeconds: 61 });
    c.emit("goal_updated", { goal: { id: SENTINEL, objective: "旧目标", status: "complete", tokensUsed: 1, timeUsedSeconds: 1, createdAt: 0, updatedAt: now } });
    await advance(1000); c.emit("agent_start"); await advance(1000); c.emit("agent_end", end()); await advance();
    expect(requests[1].body).not.toHaveProperty("signals");
    c.emit("agent_start"); await advance(1000);
    c.emit("goal_updated", { goal: { id: SENTINEL, objective: "本轮完成的目标", status: "complete", tokensUsed: 550, timeUsedSeconds: 17, createdAt: now, updatedAt: now } });
    c.emit("agent_end", end()); await advance();
    expect(requests[2].body.signals?.goal).toEqual({ objective: "本轮完成的目标", status: "complete", tokensUsed: 550, timeUsedSeconds: 17 });
    expect(JSON.stringify(requests.map(r => r.body))).not.toContain(SENTINEL);
  });
  it("待处理提醒不带信号与错误类型", async () => {
    const c = instrumented([totals(1, 1, 0), totals(5, 5, 0)], { tokens: 10, contextWindow: 100, percent: 10 });
    c.emit("agent_start"); c.emit("tool_call", { toolName: "ask", toolCallId: "q", input: { questions: [{ question: "继续？" }] } }); await advance(150);
    expect(requests[0].body.event).toBe("omp.action_required");
    expect(requests[0].body).not.toHaveProperty("signals"); expect(requests[0].body).not.toHaveProperty("error");
  });
});

describe("本次运行估算费用与速度", () => {
  type Stats = { cost: number; subagentCost: number; input: number };
  function stats(ctx: ExtensionContext, rows: Stats[]) {
    let index = 0;
    ctx.sessionManager.getUsageStatistics = (() => {
      const row = rows[Math.min(index++, rows.length - 1)];
      return { output: 1, cacheRead: 0, cacheWrite: 0, totalTokens: row.input + 1, ...row };
    }) as never;
  }
  const reply = (ttft: number, duration: number, output: number) => ({ message: { role: "assistant", ttft, duration, usage: { output }, content: SENTINEL } });

  it("主会话直接费用加已关联子代理的费用；子代理从 session_start 起算，同步 task 的 subagentCost 不重复计入", async () => {
    const root = client(); stats(root.ctx, [{ cost: 0.5, subagentCost: 0.1, input: 10 }, { cost: 0.53, subagentCost: 0.11, input: 20 }]);
    root.emit("agent_start");
    const sub = child(root.ctx, "cost-child");
    stats(sub.ctx, [{ cost: 0, subagentCost: 0, input: 0 }, { cost: 0.0115, subagentCost: 0, input: 5 }]);
    sub.emit("session_start"); sub.emit("agent_start"); sub.emit("agent_end", end()); await advance();
    root.emit("message_end", reply(800, 2800, 100));
    root.emit("message_end", reply(1200, 2200, 50));
    root.emit("message_end", reply(3000, 3100, 5));
    root.emit("message_end", { message: { role: "user", ttft: 1 } });
    root.emit("agent_end", end()); await advance();
    const usage = requests.findLast(r => r.body.session.scope === "root")!.body.signals?.usage;
    expect(usage).toMatchObject({ input: 10, costUsd: 0.0315, ttftMs: 1200, outputTps: 50 });
    expect(usage?.sessionCostUsd).toBeCloseTo(0.42, 8);
  });
  it("恢复后以最后一次续跑的主会话快照为准，不加后台子代理费用或前一轮累计", async () => {
    const root = client();
    stats(root.ctx, [
      { cost: 2, subagentCost: 0, input: 10 }, { cost: 2.5, subagentCost: 0, input: 20 },
      { cost: 3, subagentCost: 0, input: 30 }, { cost: 3, subagentCost: 0, input: 30 },
      { cost: 4, subagentCost: 0, input: 40 },
    ]);
    root.emit("agent_start");
    root.emit("agent_end", end("stop", { willContinue: true, awaitingAsyncWork: true }));
    const sub = child(root.ctx, "background");
    stats(sub.ctx, [{ cost: 0, subagentCost: 0, input: 0 }, { cost: 0.25, subagentCost: 0, input: 5 }]);
    sub.emit("session_start"); sub.emit("agent_start"); sub.emit("agent_end", end("error")); await advance();
    expect(requests[0].body.signals?.usage).toEqual({ input: 5, output: 0, cacheRead: 0, cacheWrite: 0, total: 5 });
    root.emit("agent_start"); root.emit("agent_end", end()); await advance();
    expect(rootPayload().signals?.usage).toMatchObject({ costUsd: 1.25, sessionCostUsd: 3 });
    claims.get(root.ctx)!.pop(); // 下一轮开始前，已完成的子任务不在 running 快照中。
    root.emit("agent_start"); root.emit("agent_end", end()); await advance();
    expect(rootPayload().signals?.usage).toMatchObject({ costUsd: 1, sessionCostUsd: 4 });
  });
  it.each([
    [undefined, 0], ["0.50", 0], [true, 0], [NaN, 0], [Infinity, 0], [0, 0], [-1, 0], [100001, 0],
    [1, undefined], [1, NaN], [1, -1], [1, 2], [1, 1], [0.1, 0],
  ])("主会话费用不可用或回退时省略累计费用：%s / %s", async (cost, subagentCost) => {
    const c = client();
    stats(c.ctx, [{ cost: 0.2, subagentCost: 0, input: 1 }, { cost, subagentCost, input: 3 } as Stats]);
    c.emit("agent_start"); c.emit("agent_end", end()); await advance();
    expect(requests[0].body.signals?.usage).toMatchObject({ total: 2 });
    expect(requests[0].body.signals?.usage).not.toHaveProperty("sessionCostUsd");
  });
  it.each(["session_shutdown", "session_switch"])("计划细化中途 %s 不沿用提交计划时的累计费用", async exit => {
    const c = client();
    const review = { sessionId: c.ctx.sessionManager.getSessionId(), reviewId: "plan" };
    stats(c.ctx, [{ cost: 1, subagentCost: 0, input: 1 }, { cost: 1.25, subagentCost: 0, input: 3 }]);
    c.emit("agent_start"); c.emit("agent_end", end("aborted"));
    c.emit("plan_review_requested", review);
    c.emit("plan_review_resolved", { ...review, choice: "refine" });
    c.emit("agent_start"); c.emit("message_end", reply(100, 200, 5));
    c.emit(exit, {}, exit === "session_switch" ? context() : c.ctx); await advance();
    const payload = rootPayload();
    expect(payload.status).toBe("unknown");
    expect(payload.signals?.usage).toMatchObject({ total: 2, costUsd: 0.25 });
    expect(payload.signals?.usage).not.toHaveProperty("sessionCostUsd");
  });
  it("后台续跑中退出时不把中间快照当作最终累计", async () => {
    const c = client();
    stats(c.ctx, [{ cost: 1, subagentCost: 0, input: 1 }, { cost: 2, subagentCost: 0, input: 3 }]);
    c.emit("agent_start"); c.emit("agent_end", end("stop", { willContinue: true, awaitingAsyncWork: true }));
    c.emit("agent_start"); c.emit("session_shutdown"); await advance();
    expect(rootPayload().status).toBe("unknown");
    expect(rootPayload().signals?.usage).not.toHaveProperty("sessionCostUsd");
  });
  it("子代理尚未收束只省略本次合计，主会话累计和 token 照常发送；零费用省略", async () => {
    const root = client(); stats(root.ctx, [{ cost: 0, subagentCost: 0, input: 1 }, { cost: 0.2, subagentCost: 0, input: 9 }]);
    root.emit("agent_start");
    const running = child(root.ctx, "running-child"); stats(running.ctx, [{ cost: 0, subagentCost: 0, input: 0 }]);
    running.emit("agent_start");
    root.emit("agent_end", end()); await advance();
    expect(requests[0].body.signals?.usage).toEqual({ input: 8, output: 0, cacheRead: 0, cacheWrite: 0, total: 8, sessionCostUsd: 0.2 });
    const free = client(); stats(free.ctx, [{ cost: 0, subagentCost: 0, input: 1 }, { cost: 0, subagentCost: 0, input: 3 }]);
    free.emit("agent_start"); free.emit("agent_end", end()); await advance();
    expect(requests[1].body.signals?.usage).not.toHaveProperty("costUsd");
  });
  it("生成时长合计不足 1 秒时只报首字延迟；没有计时则都不报", async () => {
    const c = client(); stats(c.ctx, [{ cost: 0, subagentCost: 0, input: 1 }, { cost: 0, subagentCost: 0, input: 3 }]);
    c.emit("agent_start"); c.emit("message_end", reply(900, 920, 2)); c.emit("message_end", reply(800, 830, 3));
    c.emit("agent_end", end()); await advance();
    expect(requests[0].body.signals?.usage).toEqual({ input: 2, output: 0, cacheRead: 0, cacheWrite: 0, total: 2, ttftMs: 850 });
    c.emit("agent_start"); c.emit("message_end", { message: { role: "assistant", stopReason: "error", duration: 6, usage: { output: 0 } } });
    c.emit("agent_end", end()); await advance();
    expect(requests[1]?.body.signals?.usage ?? {}).not.toHaveProperty("ttftMs");
  });
});

describe("凭据停用告警", () => {
  it("独立事件只含 provider；原因、邮箱、账号、组织与凭据 ID 不进入出站或日志；同一 provider 去重", async () => {
    const c = client(); const other = client();
    const event = { provider: "anthropic-alert-test", disabledCause: SENTINEL, credentialId: 42, email: `${SENTINEL}@e.invalid`, accountId: SENTINEL, orgId: SENTINEL, orgName: SENTINEL };
    c.emit("credential_disabled", event); other.emit("credential_disabled", event); c.emit("credential_disabled", event);
    c.emit("credential_disabled", { ...event, provider: "openai-alert-test" });
    await advance();
    expect(requests.map(r => r.body.event)).toEqual(["omp.credential_disabled", "omp.credential_disabled"]);
    expect(requests.map(r => (r.body as unknown as { provider: string }).provider)).toEqual(["anthropic-alert-test", "openai-alert-test"]);
    expect(Object.keys(requests[0].body).sort()).toEqual(["emittedAt", "event", "id", "provider", "version"]);
    expect(requests[0].init.headers).toMatchObject({ "X-OMP-Event": "omp.credential_disabled" });
    expect(JSON.stringify([requests.map(r => r.body), c.logs, other.logs])).not.toContain(SENTINEL);
  });
});

describe("待处理内容模式", () => {
  const ask = { questions: [{ question: "继续发布？", header: "发布", options: [{ label: "是" }, { label: "否" }] }] };
  it.each([[undefined, true], ["summary", true], ["STRICT", false], ["full", false]])("OMP_SESSION_WEBHOOK_ACTION_CONTENT=%s → 附带内容 %s", async (mode, detailed) => {
    if (mode !== undefined) process.env.OMP_SESSION_WEBHOOK_ACTION_CONTENT = mode;
    const c = client(); c.emit("agent_start");
    c.emit("tool_call", { toolName: "ask", toolCallId: "a", input: ask });
    c.emit("plan_review_requested", { sessionId: c.ctx.sessionManager.getSessionId(), reviewId: "p", title: "发布计划" });
    await advance(150);
    const interactions = requests.map(r => r.body.interaction!);
    expect(interactions.map(i => i.kind)).toEqual(["ask", "plan_review"]);
    if (detailed) {
      expect(interactions[0].questions?.[0].text).toBe("继续发布？"); expect(interactions[1].title).toBe("发布计划");
    } else {
      for (const item of interactions) expect(Object.keys(item).sort()).toEqual(["kind", "ref"]);
    }
    expect(categories(c.logs).includes("action_content_invalid")).toBe(mode === "full");
  });
});
