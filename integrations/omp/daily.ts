/** 独立 Bun 命令；不注册 OMP 事件，也不从单次通知累计用量。 */
import { Database } from "bun:sqlite";
import { homedir } from "node:os";
import { join } from "node:path";

// transport.ts 会加载 OMP 的表单解析器；独立命令不能触发 Bun 自动安装宿主依赖。
function configuration() {
  const env = process.env;
  const raw = env.OMP_SESSION_WEBHOOK_URL?.trim() || env.ONEBOT_WEBHOOK_URL?.trim();
  const token = env.OMP_SESSION_WEBHOOK_TOKEN?.trim() || env.ONEBOT_WEBHOOK_TOKEN?.trim();
  if (!raw || !token || /[\r\n]/.test(token) || token.length > 4096) return;
  const url = URL.parse(raw);
  if (!url || !["http:", "https:"].includes(url.protocol) || url.username || url.password || url.search || url.hash) return;
  const timeout = [env.OMP_SESSION_WEBHOOK_TIMEOUT_MS, env.ONEBOT_WEBHOOK_TIMEOUT_MS]
    .map(Number).find(n => Number.isInteger(n) && n >= 100 && n <= 30000) ?? 30000;
  return { url, token, timeout };
}

type Totals = { requests: number; totalTokens: number; costUsd: number | null; latest: number };

function snapshot(device: string, timezone: string) {
  // 只改变独立采集进程的时区。按日历推算午夜，夏令时切换日不一定是 24 小时。
  process.env.TZ = timezone;
  const db = new Database(join(homedir(), ".omp", "stats.db"), { readonly: true });
  try {
    const totals = db.query<Totals, [number, number]>(`
      SELECT COUNT(*) AS requests, SUM(total_tokens) AS totalTokens,
             CASE WHEN MAX(cost_unpriced != 0) = 0 AND COUNT(cost_total) = COUNT(*) THEN SUM(cost_total) END AS costUsd,
             MAX(timestamp) AS latest
        FROM messages WHERE timestamp >= ? AND timestamp < ?`);
    return db.transaction(() => {
      const now = new Date();
      const days = [];
      let latestAt: string | null = null;
      for (let offset = 7; offset >= 0; offset--) {
        const start = new Date(now.getFullYear(), now.getMonth(), now.getDate() - offset);
        const end = new Date(start.getFullYear(), start.getMonth(), start.getDate() + 1);
        const { requests, totalTokens, costUsd, latest } = totals.get(+start, Math.min(+end, +now + 1))!;
        if (!requests) continue;
        if (!Number.isSafeInteger(totalTokens) || totalTokens < 0 || (costUsd !== null && (!Number.isFinite(costUsd) || costUsd < 0))) {
          throw new Error("invalid_totals");
        }
        const day = [start.getFullYear(), start.getMonth() + 1, start.getDate()].map(n => String(n).padStart(2, "0")).join("-");
        days.push({ day, requests, totalTokens, costUsd });
        latestAt = new Date(latest).toISOString();
      }
      return { event: "omp.daily_usage", version: 1, device, timezone, observedAt: now.toISOString(), latestAt, days };
    })();
  } finally { db.close(); }
}

function refresh(): boolean {
  const env = { ...process.env };
  for (const key of Object.keys(env)) {
    if (/^(OMP_SESSION|ONEBOT)_WEBHOOK_/.test(key)) delete env[key];
  }
  const result = Bun.spawnSync(["omp", "stats", "--json"], {
    env, stdin: "ignore", stdout: "ignore", stderr: "ignore", timeout: 120_000,
  });
  return result.success;
}

function fail(reason: string): void {
  console.error(`omp.daily_usage: ${reason}`);
  process.exitCode = 1;
}

async function main(args: string[]): Promise<void> {
  if (args.some(arg => arg !== "--dry-run" && arg !== "--refresh")) return fail("usage: bun daily.ts [--dry-run] [--refresh]");
  if (process.env.OMP_SESSION_WEBHOOK_DAILY?.trim() !== "1") return fail("daily_disabled");
  const device = process.env.OMP_SESSION_WEBHOOK_INSTANCE?.trim();
  if (!device || !/^[a-zA-Z0-9._\-\u4e00-\u9fff]{1,32}$/.test(device)) return fail("device_invalid");
  const timezone = process.env.OMP_SESSION_WEBHOOK_DAILY_TIMEZONE?.trim() || "Asia/Shanghai";
  try { new Intl.DateTimeFormat("en", { timeZone: timezone }); } catch { return fail("timezone_invalid"); }
  const dryRun = args.includes("--dry-run");
  const config = dryRun ? undefined : configuration();
  if (!dryRun && !config) return fail("configuration_invalid");
  if (args.includes("--refresh")) {
    try { if (!refresh()) return fail("refresh_failed"); } catch { return fail("refresh_failed"); }
  }
  let payload;
  try { payload = snapshot(device, timezone); } catch { return fail("stats_unavailable"); }
  if (!payload.days.length) return fail("no_indexed_data");
  if (!config) { console.log(JSON.stringify(payload)); return; }
  try {
    const response = await fetch(config.url, {
      method: "POST", redirect: "error", signal: AbortSignal.timeout(config.timeout),
      headers: { "Content-Type": "application/json", Authorization: `Bearer ${config.token}`, "X-OMP-Event": payload.event },
      body: JSON.stringify(payload),
    });
    if (response.status !== 200) return fail(`http_${response.status}`);
    const receipt = await response.json();
    if (receipt?.code !== 0 || receipt.message !== "stored" || receipt.data?.event !== payload.event) return fail("not_stored");
    console.log("omp.daily_usage: stored");
  } catch { fail("transport_unknown"); }
}

if (import.meta.main) await main(Bun.argv.slice(2));
