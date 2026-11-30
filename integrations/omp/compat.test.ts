import { describe, expect, it } from "bun:test";
import { cp, mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { basename, delimiter, join } from "node:path";

// 在真实 OMP 加载器中注册观察器并产生 ask 事件，通知只发送到测试进程的回环服务器。
const PROBE = `
import register from "./index.ts";

export default function () {
  const handlers = new Map();
  register({
    on: (name, handler) => handlers.set(name, handler),
    logger: { warn: () => {} },
    getThinkingLevel: () => "high",
  });
  const ctx = {
    hasUI: true, cwd: "/fixture/project", agent: { kind: "main", id: "fixture-agent", name: "main", depth: 0 },
    model: { provider: "fixture", id: "model" },
    sessionManager: { getSessionId: () => "fixture-session", getSessionName: () => "fixture", getCwd: () => "/fixture/project" },
    getAsyncJobSnapshot: () => ({ running: [], recent: [] }),
  };
  handlers.get("agent_start")({ type: "agent_start" }, ctx);
  handlers.get("tool_call")({ type: "tool_call", toolName: "ask", toolCallId: "html", input: { html: \`<form>
    <input type="hidden" name="token" value="PRIVATE_SENTINEL">
    <fieldset><legend>运行哪些检查？</legend>
      <label><input type="checkbox" name="gates" value="PRIVATE_SENTINEL" checked> Ruff</label>
      <label><input type="checkbox" name="gates" value="PRIVATE_SENTINEL"> 测试</label>
    </fieldset>
  </form>\` } }, ctx);
  handlers.get("tool_call")({ type: "tool_call", toolName: "ask", toolCallId: "legacy", input: {
    questions: [{ question: "继续发布？", options: [{ label: "是" }, { label: "否" }], recommended: 0 }],
  } }, ctx);
}
`;

// 显式指定二进制，避免普通测试启动用户实际安装的 OMP 或使用其配置。
const binaries = process.env.OMP_COMPAT_BINARIES?.split(delimiter).filter(Boolean) ?? [];

function firstQuestion(value: unknown): unknown {
  if (!value || typeof value !== "object" || !("interaction" in value)) return;
  const interaction = value.interaction;
  if (!interaction || typeof interaction !== "object" || !("questions" in interaction) || !Array.isArray(interaction.questions)) return;
  const first = interaction.questions[0];
  return first && typeof first === "object" && "text" in first ? first.text : undefined;
}

describe("OMP 原生加载兼容", () => {
  for (const binary of binaries.length ? binaries : [undefined]) {
    it.skipIf(!binary)(`${binary ? basename(binary) : "未指定 OMP 二进制"} 加载客户端并发送新旧问题卡`, async () => {
      const root = await mkdtemp(join(tmpdir(), "webhook-omp-compat-"));
      const client = join(root, "client");
      try {
        await cp(import.meta.dir, client, { recursive: true, filter: source => !source.endsWith(".test.ts") });
        await writeFile(join(client, "compat-probe.ts"), PROBE);
        const received: unknown[] = [];
        const ready = Promise.withResolvers<void>();
        const server = Bun.serve({
          hostname: "127.0.0.1", port: 0,
          async fetch(request) {
            received.push(await request.json());
            if (received.length === 2) ready.resolve();
            return Response.json({ code: 0, message: "ok", data: { delivered: true, retryable: false } });
          },
        });
        try {
          const home = join(root, "home");
          const env: Record<string, string> = {
            PATH: process.env.PATH ?? "", HOME: home, USERPROFILE: home,
            APPDATA: home, LOCALAPPDATA: home, XDG_CONFIG_HOME: home, XDG_CACHE_HOME: home, XDG_DATA_HOME: home,
            TEMP: root, TMP: root, PI_CODING_AGENT_DIR: join(home, ".omp", "agent"), TERM: "dumb",
            OPENAI_API_KEY: "fixture", OMP_SESSION_WEBHOOK_URL: `http://127.0.0.1:${server.port}/webhook`,
            OMP_SESSION_WEBHOOK_TOKEN: "fixture",
          };
          for (const key of ["SystemRoot", "SYSTEMROOT", "WINDIR", "ComSpec", "PATHEXT"]) {
            if (process.env[key]) env[key] = process.env[key]!;
          }
          const child = Bun.spawn({
            cmd: [binary!, "--mode", "rpc-ui", "--no-extensions", "--no-skills", "--no-rules", "--no-lsp", "--no-title", "-e", join(client, "compat-probe.ts")],
            cwd: root, env, stdin: "pipe", stdout: "pipe", stderr: "pipe",
          });
          try {
            const stdout = new Response(child.stdout).text();
            const stderr = new Response(child.stderr).text();
            const timeout = Promise.withResolvers<string>();
            // 真实子进程与通知定时器只能按实际时钟运行；此计时器仅用于失败时结束测试。
            const timer = setTimeout(() => timeout.resolve("timeout"), 20000);
            try {
              const outcome = await Promise.race([
                ready.promise.then(() => "received"),
                child.exited.then(code => `exit ${code}`),
                timeout.promise,
              ]);
              if (outcome !== "received") {
                if (child.exitCode === null) child.kill();
                await child.exited;
                throw new Error(`OMP ${outcome}\n${await stdout}\n${await stderr}`);
              }
              const html = received.find(item => firstQuestion(item) === "运行哪些检查？");
              const legacy = received.find(item => firstQuestion(item) === "继续发布？");
              expect(html).toMatchObject({ event: "omp.action_required", interaction: {
                kind: "ask", questionCount: 1, questions: [{ text: "运行哪些检查？", multi: true, options: [{ label: "Ruff", recommended: true }, { label: "测试" }] }],
              } });
              expect(legacy).toMatchObject({ event: "omp.action_required", interaction: {
                kind: "ask", questionCount: 1, questions: [{ text: "继续发布？", options: [{ label: "是", recommended: true }, { label: "否" }] }],
              } });
              expect(JSON.stringify(received)).not.toContain("PRIVATE_SENTINEL");
            } finally {
              clearTimeout(timer);
            }
          } finally {
            if (child.exitCode === null) child.kill();
            await child.exited;
          }
        } finally {
          server.stop(true);
        }
      } finally {
        await rm(root, { recursive: true, force: true });
      }
    }, 30000);
  }
});
