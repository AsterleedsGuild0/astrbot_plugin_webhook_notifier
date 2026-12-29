import { expect, it } from "bun:test";
import { Database } from "bun:sqlite";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { delimiter, dirname, join } from "node:path";

function fixture() {
  const home = mkdtempSync(join(tmpdir(), "omp-daily-"));
  mkdirSync(join(home, ".omp"));
  const db = new Database(join(home, ".omp", "stats.db"));
  db.run("CREATE TABLE messages(timestamp INTEGER, total_tokens INTEGER, cost_total REAL, cost_unpriced INTEGER, session TEXT)");
  const env: Record<string, string> = {
    HOME: home, USERPROFILE: home, PATH: home, TZ: "UTC", OMP_SESSION_WEBHOOK_DAILY: "1", OMP_SESSION_WEBHOOK_INSTANCE: "Mac_家",
  };
  return {
    db, env, home,
    async run(...args: string[]) {
      const child = Bun.spawn([process.execPath, join(import.meta.dir, "daily.ts"), ...args], {
        cwd: home, env, stdout: "pipe", stderr: "pipe",
      });
      const [code, out, err] = await Promise.all([child.exited, new Response(child.stdout).text(), new Response(child.stderr).text()]);
      return { code, out, err };
    },
    [Symbol.dispose]() { db.close(); rmSync(home, { recursive: true, force: true }); },
  };
}

it.skipIf(process.platform === "win32")("主会话最终结束才在后台刷新并上报，保留普通通知和宿主时区", async () => {
  using f = fixture();
  const events: string[] = [];
  const server = Bun.serve({ hostname: "127.0.0.1", port: 0, async fetch(req) {
    const { event, days } = await req.json();
    events.push(event);
    if (event === "omp.daily_usage") expect(days[0].totalTokens).toBe(25);
    return Response.json({ code: 0, message: event === "omp.daily_usage" ? "stored" : "ok", data: { event, delivered: true } });
  } });
  try {
    f.db.run("INSERT INTO messages VALUES(?, 25, 0.5, 0, 'PRIVATE')", [Date.now()]);
    writeFileSync(join(f.home, "omp"), '#!/bin/sh\n[ "$1 $2" = "stats --json" ] && [ -z "$OMP_SESSION_WEBHOOK_TOKEN" ]\n', { mode: 0o700 });
    const driver = join(f.home, "probe.ts");
    writeFileSync(driver, `
      import { mock } from "bun:test";
      import { spawn } from "node:child_process";
      import { once } from "node:events";
      const jobs = [];
      const start = spawn;
      mock.module("node:child_process", () => ({spawn(...args) {
        const job = start(...args);
        jobs.push(once(job, "close"));
        return job;
      }}));
      // Load the extension only after installing the child-process observer.
      const {default: register} = await import(${JSON.stringify(join(import.meta.dir, "index.ts"))});
      function session(kind) {
        const handlers = new Map();
        register({on:(name, handler)=>handlers.set(name,handler), logger:{warn(){}}, getThinkingLevel:()=>"high"});
        const ctx = {agent:{kind,id:kind,depth:kind==="sub"?1:0},cwd:"/tmp",model:{provider:"test",id:"test"},
          sessionManager:{getSessionId:()=>kind,getSessionName:()=>kind,getCwd:()=>"/tmp"},getAsyncJobSnapshot:()=>({running:[],recent:[]})};
        return (type,extra={})=>handlers.get(type)({type,messages:[{role:"assistant",stopReason:"stop"}],...extra},ctx);
      }
      const main=session("main"), child=session("sub");
      main("agent_start"); child("agent_start"); child("agent_end");
      main("agent_end",{willContinue:true});
      if (jobs.length) throw Error("premature report");
      main("agent_start"); main("agent_end"); main("agent_end");
      if (jobs.length !== 1) throw Error("expected one report");
      if ((await jobs[0])[0] !== 0) throw Error("report failed");
      console.log(process.env.TZ);
    `);
    // The isolated probe has no OMP host modules; never resolve optional imports over the network.
    const child = Bun.spawn([process.execPath, "--no-install", driver], { cwd:f.home, stdin:"ignore", stdout:"pipe", stderr:"pipe",
      env:{ ...f.env, PATH:[f.home,dirname(process.execPath)].join(delimiter), OMP_SESSION_WEBHOOK_URL:`http://127.0.0.1:${server.port}/`, OMP_SESSION_WEBHOOK_TOKEN:"PRIVATE" } });
    expect(await child.exited, await new Response(child.stderr).text()).toBe(0);
    expect((await new Response(child.stdout).text()).trim()).toBe("UTC");
    expect(events.sort()).toEqual(["omp.daily_usage", "omp.run_finished"]);
  } finally { server.stop(true); }
});

it("上海午夜分日，含子代理，缺日报空缺、部分未定价整日未知，试跑不需要凭据", async () => {
  using f = fixture();
  const now = Date.now();
  const dayMs = 86_400_000;
  const day = (offset: number) => new Date(now + 8 * 3600000 - offset * dayMs).toISOString().slice(0, 10);
  const midnight = Date.parse(`${day(1)}T00:00:00+08:00`);
  const add = f.db.query("INSERT INTO messages VALUES(?, ?, ?, ?, ?)");
  add.run(midnight - 6 * dayMs - 1, 99, 1, 0, "excluded");
  add.run(midnight - 6 * dayMs, 3, 0, 0, "root");
  add.run(midnight - 1, 5, 0.125, 0, "root");
  add.run(midnight, 7, 0.25, 0, "root");
  add.run(midnight + 1, 11, 0, 1, "child");
  const { code, out } = await f.run("--dry-run");
  expect(code).toBe(0);
  expect(JSON.parse(out)).toEqual({
    event: "omp.daily_usage", version: 1, device: "Mac_家", timezone: "Asia/Shanghai",
    observedAt: expect.stringMatching(/Z$/), latestAt: new Date(midnight + 1).toISOString(),
    days: [
      { day: day(7), requests: 1, totalTokens: 3, costUsd: 0 },
      { day: day(2), requests: 1, totalTokens: 5, costUsd: 0.125 },
      { day: day(1), requests: 2, totalTokens: 18, costUsd: null },
    ],
  });
});

it("未启用不刷新，空索引和刷新失败不输出零用量或子进程内容", async () => {
  using f = fixture();
  delete f.env.OMP_SESSION_WEBHOOK_DAILY;
  expect((await f.run("--refresh", "--dry-run")).err).toContain("daily_disabled");
  f.env.OMP_SESSION_WEBHOOK_DAILY = "1";
  expect(await f.run("--dry-run")).toMatchObject({ code: 1, out: "", err: expect.stringContaining("no_indexed_data") });
  f.db.run("INSERT INTO messages VALUES(?, 1, 1, 0, 'private')", [Date.now()]);
  writeFileSync(join(f.home, "omp"), "#!/bin/sh\necho PRIVATE\necho PRIVATE >&2\nexit 1\n", { mode: 0o700 });
  expect(await f.run("--dry-run", "--refresh")).toEqual({ code: 1, out: "", err: "omp.daily_usage: refresh_failed\n" });
});

it("只提交汇总，识别 HTTP 成功但未入库，不记录响应或凭据", async () => {
  using f = fixture();
  const received: unknown[] = [];
  const server = Bun.serve({ hostname: "127.0.0.1", port: 0, async fetch(req) {
    if (req.headers.get("Authorization") !== "Bearer PRIVATE") return new Response(null, { status: 401 });
    received.push(await req.json());
    return Response.json({ code: 0, message: received.length === 1 ? "stored" : "PRIVATE", data: { request_id: "fixture", event: "omp.daily_usage" } });
  } });
  try {
    f.env.OMP_SESSION_WEBHOOK_URL = `http://127.0.0.1:${server.port}/PRIVATE`;
    f.env.OMP_SESSION_WEBHOOK_TOKEN = "PRIVATE";
    f.env.OMP_SESSION_WEBHOOK_DAILY_TIMEZONE = "UTC";
    const now = Date.now();
    f.db.run("INSERT INTO messages VALUES(?, 25, 0.5, 0, 'PRIVATE')", [now]);
    f.db.run("INSERT INTO messages VALUES(?, 20, 0.75, 0, 'PRIVATE')", [now]);
    expect(await f.run()).toEqual({ code: 0, out: "omp.daily_usage: stored\n", err: "" });
    expect(received[0]).toMatchObject({ timezone: "UTC", days: [{ day: new Date(now).toISOString().slice(0, 10), requests: 2, totalTokens: 45, costUsd: 1.25 }] });
    expect(JSON.stringify(received)).not.toContain("PRIVATE");
    expect(await f.run()).toEqual({ code: 1, out: "", err: "omp.daily_usage: not_stored\n" });
  } finally { server.stop(true); }
});
