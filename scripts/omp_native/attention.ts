/** bun scripts/omp_native/attention.ts — 原生 OMP，临时 HOME；模型与 Webhook 都只使用本机脚本化 HTTP，不加载 harness。 */
import assert from "node:assert/strict";
import { mkdirSync, mkdtempSync, rmSync } from "node:fs";
import { resolve } from "node:path";
import { createServer } from "node:http";
import { once } from "node:events";
import type { Outbound } from "../../integrations/omp/wire.ts";

const repo = resolve(import.meta.dir, "../..");
mkdirSync(`${repo}/tmp`, { recursive: true });
const home = mkdtempSync(`${repo}/tmp/omp-attention-`);
const agent = `${home}/.omp/agent`;
const cwd = `${home}/project`;
const started = Promise.withResolvers<void>();
const queued = Promise.withResolvers<void>();
const failed = Promise.withResolvers<void>();
const releaseChild = Promise.withResolvers<void>();
const finished = Promise.withResolvers<void>();
const evidence: string[] = [];
const events: Outbound[] = [];
let root = 0, child = 0, sequence = 0;
const args = { key: "local-only", summary: "选择测试方案", decisions: ["使用哪个测试样例？"], urgency: "urgent", blocksProgress: false };
const call = (name: string, input: unknown) => ({ name, arguments: JSON.stringify(input) });

// OMP 会向同一模型发辅助请求；只对带内置工具的真实会话下发工具调用。
type Completion = { tools?: { function?: { name: string } }[]; messages: { content: unknown }[] };
async function step({ tools, messages }: Completion) {
  if (!tools?.some(tool => tool.function?.name === "bash")) return;
  const last = messages.at(-1)?.content;
  if (!JSON.stringify(messages).includes("root-probe")) {
    if (++child === 1) {
      evidence.push("child running");
      started.resolve();
      return call("request_attention", { ...args, key: "sub-only" });
    }
    if (last === "unsupported") evidence.push("child: unsupported");
    // 根工具、HTTP 和网络故障三者都已发生才允许子代理结束。
    await releaseChild.promise;
    evidence.push("child released");
    return;
  }
  switch (++root) {
    case 1:
      // 19.8.4 将扩展工具列在系统提示的 Tool Commands，亦支持直接 tool_call。
      if (JSON.stringify([tools, messages[0]]).includes("request_attention")) evidence.push("registered");
      return call("task", { context: "local", tasks: [{ name: "Child", task: "child-probe", solutionSpace: "scripted" }] });
    case 2:
      await started.promise;
      return call("bash", { i: "Reading tool help", command: "request_attention --help" });
    case 3:
      if (typeof last === "string" && last.includes("--blocksProgress")) evidence.push("command help");
      return call("bash", { i: "Requesting local attention", command: `request_attention -j '${JSON.stringify(args)}'` });
    case 4:
      if (typeof last === "string" && last.trim() === "queued") evidence.push("root: queued");
      queued.resolve();
      await failed.promise;
      return call("request_attention", args);
    case 5:
      if (last === "deduplicated") evidence.push("after failure: deduplicated");
      releaseChild.resolve();
      return call("wait", { i: "Joining child" });
  }
}

const webhook = createServer(async (req, res) => {
  let raw = "";
  for await (const chunk of req) raw += chunk;
  const body: Outbound = JSON.parse(raw);
  events.push(body);
  evidence.push(body.event);
  if (body.event === "omp.attention_required" && events.length === 1) {
    // HTTP 响应取决于模型下一轮已收到 queued；若工具等待 HTTP 就无法通过。
    await queued.promise;
    res.destroy();
    evidence.push("connection dropped");
    failed.resolve();
    return;
  }
  res.end(JSON.stringify({ code: 0, message: "ok", data: { delivered: true, retryable: false } }));
  if (body.event === "omp.run_finished") finished.resolve();
});
webhook.listen(0, "127.0.0.1");
await once(webhook, "listening");
const address = webhook.address();
assert.ok(address && typeof address === "object");
const server = Bun.serve({ hostname: "127.0.0.1", port: 0, async fetch(req) {
  const path = new URL(req.url).pathname;
  if (path !== "/v1/chat/completions") return new Response(null, { status: 404 });
  const tool = await step(await req.json());
  const id = ++sequence;
  const chunk = { role: "assistant", ...(tool ? {
    tool_calls: [{ index: 0, id: `call_${id}`, type: "function", function: tool }],
  } : { content: "done" }) };
  const frames = [chunk, {}].map((delta, index) => `data: ${JSON.stringify({
    id: `msg-${id}`, object: "chat.completion.chunk", model: "script", created: Math.floor(Date.now() / 1000),
    choices: [{ index: 0, delta, finish_reason: index ? (tool ? "tool_calls" : "stop") : null }],
  })}\n\n`);
  return new Response(frames.join("") + "data: [DONE]\n\n", { headers: { "content-type": "text/event-stream" } });
} });

try {
  mkdirSync(agent, { recursive: true });
  mkdirSync(cwd);
  await Bun.write(`${agent}/models.yml`, JSON.stringify({ providers: { loopback: {
    baseUrl: `${server.url}v1`, api: "openai-completions", apiKey: "unused-local-fixture",
    models: [{ id: "script", name: "script", contextWindow: 128000, maxTokens: 4096 }],
  } } }));
  await Bun.write(`${agent}/config.yml`, "async:\n  enabled: true\n");
  const proc = Bun.spawn(["omp", "--offline", "--no-extensions", "-e", `${repo}/integrations/omp`,
    "--no-rules", "--no-context-files", "--no-skills", "--no-lsp", "--no-title", "--no-session", "--auto-approve",
    "--mode", "rpc", "--no-ui", "--model", "loopback/script", "--smol", "loopback/script", "--thinking", "off"], {
    env: { HOME: home, PATH: process.env.PATH, PI_CODING_AGENT_DIR: agent, TMPDIR: home,
      OMP_SESSION_WEBHOOK_URL: `http://127.0.0.1:${address.port}/omp`, OMP_SESSION_WEBHOOK_TOKEN: "local", OMP_SESSION_WEBHOOK_ATTENTION: "1" },
    cwd, stdout: "ignore", stderr: "inherit", stdin: "pipe", timeout: 12000,
  });
  proc.stdin.write(JSON.stringify({ type: "prompt", id: "probe", message: "root-probe" }) + "\n");
  await proc.stdin.flush();
  // RPC 宿主常驻；仅在收到收束事件后结束进程，不用固定等待猜测队列何时发出。
  await Promise.race([finished.promise, proc.exited]);
  proc.stdin.end();
  const code = await proc.exited;
  console.log(evidence);
  assert.equal(code, 0);
  for (const item of ["registered", "command help", "child: unsupported", "root: queued", "after failure: deduplicated"]) assert.ok(evidence.includes(item), item);
  const order = ["child running", "omp.attention_required", "connection dropped", "child released", "omp.run_finished"];
  for (const [i, item] of order.entries()) assert.ok(evidence.indexOf(item) > (i ? evidence.indexOf(order[i - 1]) : -1), item);
  const alerts = events.filter(e => e.event === "omp.attention_required");
  assert.equal(new Set(alerts.map(e => e.id)).size, 1);
  assert.deepEqual(alerts[0].attention, { urgency: "urgent", blocksProgress: false, decisionCount: 1, summary: args.summary, decisions: args.decisions });
  assert.equal(alerts[0].session.scope, "root");
  assert.equal(alerts[0].cycle.endedAt, undefined);
  assert.ok(!JSON.stringify(alerts).includes(args.key));
  const ends = events.filter(e => e.event === "omp.run_finished");
  assert.equal(ends.length, 1);
  const [end] = ends;
  assert.ok(end.event === "omp.run_finished");
  assert.equal(end.cycle.ref, alerts[0].cycle.ref);
  assert.equal(end.status, "completed");
} finally {
  server.stop(true);
  webhook.closeAllConnections();
  webhook.close();
  rmSync(home, { recursive: true, force: true });
}
