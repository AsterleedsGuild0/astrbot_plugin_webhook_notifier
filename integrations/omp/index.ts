/**
 * OMP 公开事件观察器和可选的主动提醒工具。只发 V2；不读取会话正文或凭据文件。
 * 本文件负责事件订阅与运行收束判定；配置／传输、状态、时间线和清洗分别在同目录模块中。
 */
import { spawn } from "node:child_process";
import { homedir } from "node:os";
import { basename } from "node:path";
import { fileURLToPath } from "node:url";
import type { ExtensionAPI, ExtensionContext, ExtensionEvent } from "@oh-my-pi/pi-coding-agent/extensibility/extensions";
import { anonymous, askDetail, attentionDetail, ref, text, validAttention } from "./sanitize.ts";
import { MAX_COST_USD, assistant, context, costDelta, directCost, errorCategory, goal, lastAssistant, recordSpeed, speedFields, todo, usage, usageDelta, type Goal } from "./signals.ts";
import { MAX_INTERACTIONS, MAX_SESSIONS, TTL, alertedProviders, bindings, linkRuns, snapshotJobs, type Binding, type Interaction, type Run, type Span } from "./state.ts";
import { timelines } from "./timeline.ts";
import { configuration, enqueue, schedulePump, type Config, type Log } from "./transport.ts";
import type { Cycle, Envelope, InteractionDetail, Kind, Reason, Resolution, Signals, Status } from "./wire.ts";

export type { Envelope } from "./wire.ts";

const MAX_ALERTED_PROVIDERS = 64;
// 会话可能长时间持续运行；容量用尽时保留已有键的去重语义，不驱逐旧事项。
const MAX_ATTENTION_KEYS = 8192;

// 采集器在独立进程刷新索引和切换时区，不能改变宿主 TZ 或阻塞普通通知。
function dailyReporter(config: Config, log: Log) {
  const device = process.env.OMP_SESSION_WEBHOOK_INSTANCE?.trim();
  const zone = process.env.OMP_SESSION_WEBHOOK_DAILY_TIMEZONE;
  if (!device || !/^[a-zA-Z0-9._\-\u4e00-\u9fff]{1,32}$/.test(device)) {
    log("daily_device_invalid");
    return;
  }
  let running = false;
  let pending = false;
  function report(): void {
    if (running) { pending = true; return; }
    try {
      const script = fileURLToPath(new URL("./daily.ts", import.meta.url));
      const job = spawn("bun", [script, "--refresh"], {
        cwd: homedir(), windowsHide: true, stdio: "ignore",
        env: {
          ...process.env, OMP_SESSION_WEBHOOK_DAILY: "1", OMP_SESSION_WEBHOOK_INSTANCE: device,
          OMP_SESSION_WEBHOOK_DAILY_TIMEZONE: zone, OMP_SESSION_WEBHOOK_URL: config.url,
          OMP_SESSION_WEBHOOK_TOKEN: config.token, OMP_SESSION_WEBHOOK_TIMEOUT_MS: String(config.timeout),
        },
      });
      running = true;
      job.once("error", () => log("daily_start_failed"));
      job.once("close", code => {
        running = false;
        if (code !== 0 && job.pid) log("daily_report_failed");
        if (pending) { pending = false; report(); }
      });
    } catch { log("daily_start_failed"); }
  }
  return report;
}

/** 只读查询可能在会话收尾时抛错；失败按取不到处理。 */
function read<T>(query: () => T): T | undefined {
  try { return query(); } catch { return undefined; }
}
/** 会话创建时间取会话头的 timestamp；恢复旧会话时会话头不变。 */
function createdAt(ctx: ExtensionContext): string | undefined {
  const value = read(() => ctx.sessionManager.getHeader()?.timestamp);
  const time = typeof value === "string" ? Date.parse(value) : Number.NaN;
  return Number.isFinite(time) ? new Date(time).toISOString() : undefined;
}

export default (pi: ExtensionAPI): void => {
  const owner = Symbol();
  let active: Binding | undefined;
  const log: Log = (category, id, status, attempt) => {
    try { pi.logger.warn("OMP webhook", { category, ...(id ? { ref: id } : {}), ...(status === undefined ? {} : { status }), ...(attempt ? { attempt } : {}) }); } catch { /* 日志故障不能传入 OMP。 */ }
  };
  const config = configuration(log);
  const reportDaily = config && process.env.OMP_SESSION_WEBHOOK_DAILY?.trim() === "1"
    ? dailyReporter(config, log) : undefined;
  function observe<K extends ExtensionEvent["type"]>(name: K, handler: (event: Extract<ExtensionEvent, { type: K }>, ctx: ExtensionContext) => void): void {
    // ExtensionAPI.on 是逐事件 overload；包装器不返回任何控制值。
    pi.on(name as never, ((event: Extract<ExtensionEvent, { type: K }>, ctx: ExtensionContext) => {
      try { handler(event, ctx); } catch { log("observation_failed"); }
    }) as never);
  }
  function metadata(run: Run, ctx: ExtensionContext): void {
    const model = ctx.model ? text(`${ctx.model.provider}/${ctx.model.id}`, 128, true) : undefined;
    const thinking = text(pi.getThinkingLevel?.(), 32);
    if (run.model !== model || run.thinking !== thinking) run.metadataChanged = true;
    if (!model || !thinking) run.metadataMissing = true;
    run.session.name = sessionName(ctx);
    const created = createdAt(ctx);
    if (created) run.session.createdAt = created;
  }
  /** 子代理会话通常没有标题；用 OMP 展示的任务名（agent.id，如 ReleaseManagementSmoke）兜底。 */
  function sessionName(ctx: ExtensionContext): string | undefined {
    return text(ctx.sessionManager.getSessionName()) ?? (ctx.agent?.kind === "sub" ? text(ctx.agent.id) : undefined);
  }
  function cycle(run: Run, now: number, monoNow: number, terminal: boolean): Cycle {
    const reasons = new Set(run.reasons);
    if (run.metadataMissing) reasons.add("incomplete_metadata");
    const elapsed = run.monoStart === undefined ? undefined : monoNow - run.monoStart;
    if (elapsed !== undefined && (elapsed < 0 || elapsed > TTL || Math.abs(now - run.start! - elapsed) > 10)) reasons.add("clock_changed");
    return {
      ref: run.ref, timeBasis: "receipt_monotonic", partial: reasons.size > 0, reasons: [...reasons],
      ...(run.start === undefined ? {} : { startedAt: new Date(run.start).toISOString() }),
      ...(terminal ? { endedAt: new Date(now).toISOString() } : {}),
      ...(elapsed === undefined || elapsed < 0 || elapsed > TTL ? {} : { durationMs: elapsed }),
      ...(!run.metadataChanged ? { model: run.model, thinking: run.thinking } : {}),
      ...(run.metadataChanged ? { metadataChanged: true } : {}),
    };
  }
  /** 一次压缩可能依次尝试多个方法（失败后换下一种）；链条以成功或非压缩事件结束，只在整条链失败时计一次失败。 */
  function settleCompaction(run: Run): void {
    if (run.compactionPending) { run.compactionFailures = Math.min(999, run.compactionFailures + 1); run.compactionPending = false; }
  }
  /**
   * 本次运行估算费用：仅主会话附带，合计主会话与已关联子代理各自的直接费用差。
   * 子代理关联不完整（加载缺口、截断、父子图无效）或任一会话缺少快照、尚未收束时整体省略，不发部分合计。
   */
  function runCost(run: Run): number | undefined {
    if (run.root !== run || run.timelineReasons.has("loading_gap") || run.timelineReasons.has("truncated") || run.timelineReasons.has("invalid_parent_graph")) return;
    let total = costDelta(run.costStart, run.costEnd);
    for (const child of run.children ?? []) {
      if (total === undefined) return;
      const own = child.closed ? costDelta(child.costStart, child.costEnd) : undefined;
      total = own === undefined ? undefined : total + own;
    }
    if (total === undefined || !Number.isFinite(total)) return;
    const rounded = Math.round(total * 1e6) / 1e6;
    return rounded > 0 && rounded <= MAX_COST_USD ? rounded : undefined;
  }
  function signals(run: Run, current: Goal | undefined): Signals | undefined {
    settleCompaction(run);
    const delta = usageDelta(run.usageStart, run.usageEnd);
    const cost = delta ? runCost(run) : undefined;
    if (delta && run.usageEnd?.sessionCostUsd) delta.sessionCostUsd = run.usageEnd.sessionCostUsd;
    // goal 在本次运行中更新过，或仍处于进行中／暂停／预算耗尽时附带。
    const relevant = current && (current.status === "active" || current.status === "paused" || current.status === "budget-limited" || (run.start !== undefined && current.updatedAt >= run.start));
    const value: Signals = {
      ...(run.context ? { context: run.context } : {}),
      ...(run.compactions || run.compactionFailures ? { compaction: { count: run.compactions, ...(run.compactionFailures ? { failed: run.compactionFailures } : {}) } } : {}),
      ...(run.fallback ? { fallback: { ...run.fallback } } : {}),
      ...(delta ? { usage: { ...delta, ...(cost ? { costUsd: cost } : {}), ...speedFields(run.speed) } } : {}),
      ...(relevant ? { goal: { objective: current.objective, status: current.status, tokensUsed: current.tokensUsed, ...(current.tokenBudget ? { tokenBudget: current.tokenBudget } : {}), timeUsedSeconds: current.timeUsedSeconds } } : {}),
      ...(run.todo ? { todo: { ...run.todo, pending: [...run.todo.pending] } } : {}),
    };
    return Object.keys(value).length ? value : undefined;
  }
  function notify(run: Run, status: Status, interaction?: Interaction, current?: Goal): void {
    if (!config || interaction?.kind === "background_wait") return;
    // 暂缓发送的中止按 agent_end 时刻计时，不把等待窗口算进耗时。
    const at = interaction ? undefined : run.abortAt;
    const now = at?.now ?? Date.now();
    const monoNow = at?.mono ?? Math.floor(performance.now());
    // 只在父子关联已由公开身份与快照证明时附带主会话名称，不猜测。
    const rootName = run.root && run.root !== run ? run.root.session.name : undefined;
    const error = interaction ? undefined : errorCategory(status, run.last, run.retryFailed);
    const extra = interaction ? undefined : signals(run, current);
    const payload: Envelope = {
      event: interaction ? "omp.action_required" : "omp.run_finished", version: 2, id: ref(), emittedAt: new Date(now).toISOString(),
      session: { ...run.session, ...(rootName ? { rootName } : {}) }, cycle: cycle(run, now, monoNow, !interaction), status,
      ...(!interaction && run.session.scope === "root" ? timelines(run, monoNow) : {}),
      ...(config.instance ? { instance: config.instance } : {}),
      ...(interaction ? { interaction: { ref: interaction.ref, kind: interaction.kind as Kind, ...(config.actionContent === "summary" ? interaction.detail : {}) } } : {}),
      ...(error ? { error } : {}),
      ...(extra ? { signals: extra } : {}),
    };
    enqueue({ payload, config, live: interaction ? () => interaction.open && !run.closed : () => true, log });
  }
  function attention(ctx: ExtensionContext, input: unknown): "queued" | "deduplicated" | "rate_limited" | "unavailable" | "unsupported" {
    if (ctx.agent?.kind !== "main") return "unsupported";
    if (!config?.attention || !validAttention(input)) return "unavailable";
    const binding = get(ctx);
    const run = binding?.run;
    if (!binding || !run || run.closed || run.session.scope !== "root") return "unavailable";
    const history: NonNullable<Binding["attention"]> = binding.attention ??= { latest: new Map(), sent: [] };
    const key = anonymous(input.key);
    const previous = history.latest.get(key);
    if (previous === undefined && history.latest.size >= MAX_ATTENTION_KEYS) return "unavailable";
    const fingerprint = anonymous(JSON.stringify([input.summary, input.decisions, input.urgency, input.blocksProgress]));
    if (previous === fingerprint) return "deduplicated";
    const monoNow = Math.floor(performance.now());
    while (history.sent.length && monoNow - history.sent[0] >= 60000) history.sent.shift();
    if (history.sent.length >= 5) return "rate_limited";
    const now = Date.now();
    const accepted = enqueue({
      payload: {
        event: "omp.attention_required", version: 2, id: ref(), emittedAt: new Date(now).toISOString(),
        session: { ...run.session, scope: "root", name: sessionName(ctx) }, cycle: cycle(run, now, monoNow, false),
        status: "action_required", attention: attentionDetail(input, config.actionContent),
        ...(config.instance ? { instance: config.instance } : {}),
      },
      config, live: () => true, log,
    });
    if (!accepted) return "unavailable";
    history.latest.set(key, fingerprint);
    history.sent.push(monoNow);
    return "queued";
  }
  if (config?.attention) pi.registerTool({
    name: "request_attention",
    label: "需要你决定",
    description: "仅根会话遇到真实待决事项时调用，通知用户后继续其他工作；不等待回答，不授予权限。子代理应将问题交给根会话。queued 仅代表已入队，不保证送达。勿含敏感信息。",
    parameters: {
      type: "object", additionalProperties: false, required: ["key", "summary", "decisions", "urgency", "blocksProgress"],
      properties: {
        key: { type: "string", minLength: 1, maxLength: 64, description: "本会话内同一事项复用同一键，仅本地去重" },
        summary: { type: "string", minLength: 1, maxLength: 200, description: "待决事项摘要" },
        decisions: { type: "array", minItems: 1, maxItems: 8, items: { type: "string", minLength: 1, maxLength: 200 }, description: "逐项写明需要用户决定什么" },
        urgency: { type: "string", enum: ["normal", "urgent"] },
        blocksProgress: { type: "boolean", description: "依赖这些决定的后续工作是否在等待；不暂停任务" },
      },
    },
    async execute(_id, input, _signal, _update, ctx) {
      const result = read(() => attention(ctx, input)) ?? "unavailable";
      return { content: [{ type: "text", text: result }], details: { status: result } };
    },
  });
  function finish(binding: Binding, status: Status, reason?: Reason, silent = false): void {
    const run = binding.run;
    if (!run || run.closed) return;
    if (run.abortTimer) {
      // 暂缓中的中止被其他收束抢先：仍按观察到的 aborted 报告，不追加切换／退出原因。
      clearTimeout(run.abortTimer); run.abortTimer = undefined; status = "aborted"; reason = undefined;
    }
    if (reason) run.reasons.add(reason);
    linkRuns();
    if (run.root === run) {
      const agents = new Set(run.children?.map(child => child.agentKey));
      if (snapshotJobs(binding).some(job => !run.initialJobs.has(anonymous(job.id)) && job.agentId && !agents.has(anonymous(job.agentId)))) run.timelineReasons.add("loading_gap");
    }
    if (run.span) run.span.status = status;
    for (const interaction of run.interactions.values()) {
      if (interaction.open) run.reasons.add("unpaired_interaction");
      interaction.open = false;
      clearTimeout(interaction.timer);
    }
    run.closed = true;
    // 常规子代理收束由主通知汇总；异常仍独立提醒，便于在 root 缺失时发现问题。
    if (!silent && (run.session.scope !== "subagent" || status !== "completed")) notify(run, status, undefined, binding.goal);
    if (!silent && !reason && run.session.scope === "root") reportDaily?.();
  }
  function get(ctx: ExtensionContext): Binding | undefined {
    const now = Math.floor(performance.now());
    for (const [key, binding] of bindings) {
      const idle = now - binding.touched > TTL;
      if (idle || (binding.run && now - binding.run.created > TTL)) {
        // 过期仅在本 owner 终结；其他 owner 的未发提醒由 closed 标志撤销。
        if (binding.owner === owner) finish(binding, "unknown", "expired");
        else if (binding.run && !binding.run.closed) { binding.run.closed = true; for (const item of binding.run.interactions.values()) clearTimeout(item.timer); }
        // 运行到期不等于会话释放。保留活跃会话的去重、限流和已关闭标记，下一次 agent_start 仍会新建周期。
        if (idle || !binding.attention) bindings.delete(key);
      }
    }
    const id = ctx.sessionManager.getSessionId();
    if (!id) { log("session_unavailable"); return; }
    const key = anonymous(`${id}\0${ctx.agent?.id ?? ""}`);
    if (active && active.key !== key) finish(active, "unknown", "session_changed");
    let binding = bindings.get(key);
    if (binding && binding.owner !== owner) { log("duplicate_binding"); return; }
    if (!binding) {
      if (bindings.size >= MAX_SESSIONS) {
        for (const [oldKey, old] of bindings) {
          if (!old.run || old.run.closed) { bindings.delete(oldKey); break; }
        }
      }
      if (bindings.size >= MAX_SESSIONS) { log("state_capacity"); return; }
      binding = { key, owner, touched: now, run: active?.key === key && active.run?.closed ? active.run : undefined };
      bindings.set(key, binding);
    }
    binding.touched = now;
    binding.snapshot = ctx.getAsyncJobSnapshot?.bind(ctx);
    active = binding;
    return binding;
  }
  function begin(binding: Binding, ctx: ExtensionContext, observed: boolean): Run {
    if (binding.run && !binding.run.closed) return binding.run;
    const model = ctx.model ? text(`${ctx.model.provider}/${ctx.model.id}`, 128, true) : undefined;
    const thinking = text(pi.getThinkingLevel?.(), 32);
    const monoNow = Math.floor(performance.now());
    const runRef = ref();
    const span: Span = { ref: runRef, started: observed ? monoNow : undefined, status: "running" };
    // 子代理会话的首个请求早于 agent_start，起点取 session_start 快照；其余取当前累计值。
    const stats = observed ? (binding.baseline ?? read(() => ctx.sessionManager.getUsageStatistics())) : undefined;
    if (observed) binding.baseline = undefined;
    const run: Run = {
      ref: runRef, start: observed ? Date.now() : undefined, monoStart: observed ? monoNow : undefined, created: monoNow, closed: false,
      session: { ref: binding.key, scope: ctx.agent?.kind === "main" ? "root" : ctx.agent?.kind === "sub" ? "subagent" : "unknown", name: sessionName(ctx), cwdName: text(basename(ctx.cwd || ctx.sessionManager.getCwd())), agent: text(ctx.agent?.name) },
      reasons: new Set(observed ? [] : ["missing_start"]), interactions: new Map(), retrying: false, retryFailed: false,
      model, thinking, metadataChanged: false, metadataMissing: !model || !thinking,
      agentKey: ctx.agent?.id ? anonymous(ctx.agent.id) : undefined, parentKey: ctx.agent?.parentId ? anonymous(ctx.agent.parentId) : undefined,
      depth: ctx.agent?.depth ?? 0, spans: [span], span, spanCount: 1, initialJobs: new Set(), observedSegments: 0, timelineReasons: new Set(),
      compactions: 0, compactionFailures: 0, compactionPending: false, speed: { ttfts: [], output: 0, generationMs: 0 },
      ...(observed ? { usageStart: usage(stats), costStart: directCost(stats) } : {}),
    };
    const created = createdAt(ctx);
    if (created) run.session.createdAt = created;
    binding.run = run;
    if (run.session.scope === "root") { run.root = run; run.children = []; }
    run.initialJobs = new Set(snapshotJobs(binding, true).map(job => anonymous(job.id)));
    linkRuns();
    return run;
  }
  function request(ctx: ExtensionContext, rawId: string, kind: Kind, detail?: InteractionDetail): void {
    const binding = get(ctx);
    if (!binding || !rawId) return;
    const run = begin(binding, ctx, false);
    const key = anonymous(`${kind}\0${rawId}`);
    if (run.interactions.has(key)) return;
    if (run.interactions.size >= MAX_INTERACTIONS) { run.reasons.add("capacity"); log("interaction_capacity"); return; }
    const interaction: Interaction = { ref: ref(), kind, open: true, started: Math.floor(performance.now()), ...(detail ? { detail } : {}) };
    run.interactions.set(key, interaction);
    // requested 不证明 UI 呈现。无 UI 仅配对记录，不发待处理提醒。
    if (ctx.hasUI) interaction.timer = setTimeout(() => {
      try { if (interaction.open && !run.closed) notify(run, "action_required", interaction); } catch { log("observation_failed"); }
    }, 150);
  }
  function resolve(ctx: ExtensionContext, rawId: string, kind: Kind, result: Resolution): void {
    const binding = get(ctx);
    if (!binding || !rawId || binding.run?.closed) return;
    const run = begin(binding, ctx, false);
    const key = anonymous(`${kind}\0${rawId}`);
    let interaction = run.interactions.get(key);
    if (!interaction) {
      run.reasons.add("unpaired_interaction");
      if (run.interactions.size >= MAX_INTERACTIONS) { run.reasons.add("capacity"); return; }
      interaction = { ref: ref(), kind, open: false };
      run.interactions.set(key, interaction);
    }
    if (interaction.ended !== undefined) return;
    interaction.ended = Math.floor(performance.now());
    interaction.result = result;
    interaction.open = false;
    clearTimeout(interaction.timer);
  }
  observe("agent_start", (_, ctx) => {
    const binding = get(ctx);
    if (binding) {
      // 暂缓窗口内开始新一轮（没有计划评审）：先按中止收束上一轮。
      if (binding.run?.abortTimer) finish(binding, "aborted");
      const run = begin(binding, ctx, true);
      run.planHandoff = undefined;
      // 计划细化等续跑使上一段的累计值失效；本次运行用量仍沿用原有快照。
      delete run.usageEnd?.sessionCostUsd;
      const now = Math.floor(performance.now());
      if (run.background?.open) { run.background.open = false; run.background.ended = now; run.background.result = "resolved"; run.background = undefined; }
      if (run.span?.ended !== undefined) {
        run.span = { ref: ref(), started: now, status: "running" };
        run.spanCount = Math.min(4096, run.spanCount + 1);
        if (run.spans.length < 64) run.spans.push(run.span); else run.timelineReasons.add("truncated");
        if (run.root && run.root !== run) run.root.observedSegments = Math.min(4096, run.root.observedSegments + 1);
      }
      run.stop = undefined;
      run.yielded = undefined;
      run.pendingEnd = undefined;
      settleCompaction(run);
      metadata(run, ctx);
    }
  });
  for (const name of ["turn_start", "before_provider_request"] as const) observe(name, (_, ctx) => {
    const binding = get(ctx);
    if (!binding?.run || binding.run.closed) return;
    // 压缩链中的后续方法（如 handoff）自身会发起模型请求；只有新回合开始才说明这条链已结束。
    if (name === "turn_start") settleCompaction(binding.run);
    metadata(binding.run, ctx);
  });
  observe("session_stop", (event, ctx) => {
    const binding = get(ctx);
    if (binding && !binding.run?.closed) begin(binding, ctx, false).stop = assistant(event.last_assistant_message)?.status;
  });
  observe("auto_retry_start", (_, ctx) => {
    const binding = get(ctx);
    if (binding) { const run = begin(binding, ctx, false); run.retrying = true; run.retryFailed = false; }
  });
  observe("auto_retry_end", (event, ctx) => {
    const binding = get(ctx);
    if (!binding || binding.run?.closed) return;
    const run = begin(binding, ctx, false);
    run.retrying = false;
    run.retryFailed = event.success === false;
    if (run.pendingEnd) finish(binding, run.pendingEnd === "aborted" ? "aborted" : run.retryFailed ? "failed" : run.pendingEnd);
  });
  observe("agent_end", (event, ctx) => {
    const binding = get(ctx);
    if (!binding || binding.run?.closed) return;
    const run = begin(binding, ctx, false);
    metadata(run, ctx);
    // 收束时的上下文占用与会话累计用量；续跑时下一次 agent_end 覆盖。
    run.context = context(read(() => ctx.getContextUsage()));
    const stats = read(() => ctx.sessionManager.getUsageStatistics());
    run.usageEnd = usage(stats);
    run.costEnd = directCost(stats);
    run.last = lastAssistant(event.messages);
    if (run.span && run.span.ended === undefined) run.span.ended = Math.floor(performance.now());
    if (event.awaitingAsyncWork === true && !run.background) {
      if (run.interactions.size < MAX_INTERACTIONS) {
        run.background = { ref: ref(), kind: "background_wait", open: true, started: Math.floor(performance.now()) };
        run.interactions.set(run.background.ref, run.background);
      } else run.reasons.add("capacity");
    }
    if (event.willContinue === true || event.awaitingAsyncWork === true) {
      if (run.span) run.span.status = "continued";
      return;
    }
    // 只在最终 agent_end 附带主会话自身累计值，避免续跑中途退出时展示过期快照。
    // 恢复前的费用已在其中，不另加本次运行或子代理。
    if (run.root === run && run.usageEnd && run.costEnd && run.costEnd <= MAX_COST_USD
        && (run.costStart === undefined || run.costEnd >= run.costStart)) {
      run.usageEnd.sessionCostUsd = run.costEnd;
    }
    // eval agent() 子代理以 yield 提交后结束，最终 stopReason 为 toolUse；workpool worker 提交全部条目后 OMP 中止其后续回合（aborted）。
    // 两者在成功 yield 之后都属于正常完成；yield 失败或未 yield 时保持原映射。
    const last = run.last?.status;
    const observedStatus = run.stop ?? (run.yielded && (last === "unknown" || last === "aborted") ? "completed" : last) ?? "unknown";
    const status = run.start === undefined && observedStatus === "completed" ? "unknown" : observedStatus;
    if (run.retrying) { run.pendingEnd = status; return; }
    const final = status === "aborted" ? "aborted" : run.retryFailed ? "failed" : status;
    if (final === "aborted" && run.session.scope === "root" && ctx.hasUI) {
      // OMP 计划模式提交计划时先 agent_end(aborted)，随后同步打开评审；暂缓同一提醒窗口，评审打开则不发“已中止”。
      run.abortAt = { now: Date.now(), mono: Math.floor(performance.now()) };
      run.abortTimer = setTimeout(() => {
        try { if (run.abortTimer) finish(binding, "aborted"); } catch { log("observation_failed"); }
      }, 150);
      return;
    }
    finish(binding, final);
  });
  observe("tool_approval_requested", (event, ctx) => {
    if (event.sessionId !== ctx.sessionManager.getSessionId()) return;
    const tool = text(event.toolName, 64);
    request(ctx, event.toolCallId, "approval", tool ? { title: tool } : undefined);
  });
  observe("tool_approval_resolved", (event, ctx) => { if (event.sessionId === ctx.sessionManager.getSessionId()) resolve(ctx, event.toolCallId, "approval", event.approved ? "resolved" : "cancelled"); });
  observe("plan_review_requested", (event, ctx) => {
    if (event.sessionId !== ctx.sessionManager.getSessionId()) return;
    const run = get(ctx)?.run;
    if (run?.abortTimer && !run.closed) { clearTimeout(run.abortTimer); run.abortTimer = undefined; run.abortAt = undefined; }
    const title = text(event.title, 180);
    request(ctx, event.reviewId, "plan_review", title ? { title } : undefined);
  });
  observe("plan_review_resolved", (event, ctx) => {
    if (event.sessionId !== ctx.sessionManager.getSessionId()) return;
    resolve(ctx, event.reviewId, "plan_review", event.choice === undefined ? "cancelled" : "resolved");
    const binding = get(ctx);
    if (!binding?.run || binding.run.closed) return;
    // 取消评审即本轮计划结束，按中止报告；选择后若随即切到新会话执行，交由新会话通知，旧周期静默收束。
    if (event.choice === undefined) finish(binding, "aborted");
    else binding.run.planHandoff = true;
  });
  observe("tool_call", (event, ctx) => { if (event.toolName === "ask") request(ctx, event.toolCallId, "ask", askDetail(event.input)); });
  observe("tool_result", (event, ctx) => {
    if (event.toolName === "ask") resolve(ctx, event.toolCallId, "ask", event.isError ? "unknown" : "resolved");
    else if (event.toolName === "yield" && !event.isError && ctx.agent?.kind === "sub") {
      const binding = get(ctx);
      if (binding?.run && !binding.run.closed) binding.run.yielded = true;
    }
  });
  /** 以下信号只附着在已开始的运行上；运行外的事件（如空闲压缩）不单独开启周期。 */
  function open(ctx: ExtensionContext): Run | undefined {
    const run = get(ctx)?.run;
    return run && !run.closed ? run : undefined;
  }
  observe("session_start", (_, ctx) => {
    if (ctx.agent?.kind !== "sub") return;
    const binding = get(ctx);
    if (binding && (!binding.run || binding.run.closed)) binding.baseline = read(() => ctx.sessionManager.getUsageStatistics());
  });
  observe("message_end", (event, ctx) => {
    const run = open(ctx);
    if (run) recordSpeed(run.speed, event.message);
  });
  observe("auto_compaction_end", (event, ctx) => {
    const run = open(ctx);
    if (!run || event.skipped) return;
    if (event.result) { run.compactions = Math.min(999, run.compactions + 1); run.compactionPending = false; }
    else run.compactionPending = true;
  });
  observe("retry_fallback_applied", (event, ctx) => {
    const run = open(ctx);
    const from = text(event.from, 128, true), to = text(event.to, 128, true);
    if (run && from && to) run.fallback = { from, to, succeeded: false };
  });
  observe("retry_fallback_succeeded", (_, ctx) => {
    const run = open(ctx);
    if (run?.fallback) run.fallback.succeeded = true;
  });
  observe("todo_reminder", (event, ctx) => {
    const run = open(ctx);
    if (run) run.todo = todo(event) ?? run.todo;
  });
  observe("goal_updated", (event, ctx) => {
    const binding = get(ctx);
    if (binding) binding.goal = event.goal ? goal(event.goal) : undefined;
  });
  observe("credential_disabled", event => {
    // 只发 provider 与固定类别；原因、邮箱、账号、组织与凭据行 ID 不读取。同一进程内同一 provider 只告警一次。
    const provider = text(event.provider, 64);
    if (!config || !provider || alertedProviders.has(provider) || alertedProviders.size >= MAX_ALERTED_PROVIDERS) return;
    alertedProviders.add(provider);
    enqueue({ payload: { event: "omp.credential_disabled", version: 2, id: ref(), emittedAt: new Date().toISOString(), provider, ...(config.instance ? { instance: config.instance } : {}) }, config, live: () => true, log });
  });
  for (const name of ["session_switch", "session_branch", "session_tree"] as const) observe(name, (_, ctx) => {
    if (active) finish(active, "unknown", "session_changed", active.run?.planHandoff === true);
    active = undefined;
    get(ctx);
  });
  observe("session_shutdown", () => {
    for (const [key, binding] of bindings) if (binding.owner === owner) { finish(binding, "unknown", "shutdown"); bindings.delete(key); }
    active = undefined;
    schedulePump();
  });
};
