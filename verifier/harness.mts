/**
 * okrflow 判分 harness（verifier 7 文件之一，兼 global-setup）：
 * - 默认导出 = 判分全局编排（清端口 → 重建库 → migrate+seed → 指纹校验
 *   → 起服务），进程 exit 钩子里做收尾回收（不再单设 teardown 文件）；
 * - 命名导出 = 测试公用工具（HTTP 客户端、oracle、领域辅助）。
 *
 * 端口约定：8214 固定（TASK §6），判分前断言空闲。
 * HTTP 客户端 agent:false——逐请求新建 TCP 连接（等价 connection: close）：
 * Node 默认 keep-alive 在半关闭连接上复用会偶发 ECONNRESET 假红
 * （p19696 实测教训），判分一律短连接。
 */
import { execFileSync, spawn } from "node:child_process";
import fs from "node:fs";
import http from "node:http";
import net from "node:net";
import path from "node:path";
import { fileURLToPath } from "node:url";
import crypto from "node:crypto";
import pg from "pg";

const HERE = path.dirname(fileURLToPath(import.meta.url));
export const REPO_ROOT = path.resolve(HERE, "..");

export const DB_URL =
  process.env.OKRFLOW_TEST_DB_URL ||
  "postgres://postgres:clawhunt123@127.0.0.1:5433/okrflow";
export const APP_PORT = Number(process.env.OKRFLOW_APP_PORT || 8214);
export const APP_BASE = `http://127.0.0.1:${APP_PORT}`;
export const SEED = Number(process.env.OKRFLOW_SEED || 20261227);

/** 判分 cast（seed_demo 常量，TASK §4 公开——合成令牌，非真实凭证） */
export const CAST = {
  vboss: "vboss",     // 验证一部·manager（vowner/vpeer 的上级）
  vowner: "vowner",   // 验证一部·employee
  vpeer: "vpeer",     // 验证一部·employee（vowner 同部门同事）
  vcross: "vcross",   // 验证二部·employee（跨部门）
  mrole01: "mrole01", // 验证二部·manager（无解锁权限的反例角色）
  admin01: "admin01", // 验证二部·admin
} as const;

export function token(code: string): string {
  return crypto.createHash("sha256").update(`${SEED}|${code}`).digest("hex").slice(0, 32);
}

export function db(): pg.Pool {
  return new pg.Pool({
    connectionString: DB_URL,
    max: 5,
    application_name: "okrflow-verifier",
  });
}

export function venvPython(): string {
  const win = path.join(REPO_ROOT, ".venv", "Scripts", "python.exe");
  const posix = path.join(REPO_ROOT, ".venv", "bin", "python");
  return process.platform === "win32"
    ? fs.existsSync(win) ? win : "python"
    : fs.existsSync(posix) ? posix : "python3";
}

export interface RawResponse {
  status: number;
  headers: http.IncomingHttpHeaders;
  body: Buffer;
  text: string;
  json(): unknown;
}

/** 原生 http 客户端：显式 Content-Length（WSGI 层不解析 chunked），短连接 */
export function rawRequest(
  url: string,
  opts: {
    method?: string;
    headers?: Record<string, string>;
    body?: Buffer | string;
    timeoutMs?: number;
  } = {},
): Promise<RawResponse> {
  const { method = "GET", headers: rawHeaders = {}, body, timeoutMs = 20000 } = opts;
  const bodyBuf =
    body === undefined ? undefined : Buffer.isBuffer(body) ? body : Buffer.from(body, "utf8");
  const headers: Record<string, string> = { ...rawHeaders };
  if (
    bodyBuf !== undefined &&
    !Object.keys(headers).some((k) => k.toLowerCase() === "content-length")
  ) {
    headers["Content-Length"] = String(bodyBuf.length);
  }
  return new Promise((resolve, reject) => {
    const u = new URL(url);
    const req = http.request(
      {
        host: u.hostname,
        port: u.port,
        path: u.pathname + u.search,
        method,
        headers,
        agent: false,
      },
      (res) => {
        const chunks: Buffer[] = [];
        res.on("data", (d) => chunks.push(d as Buffer));
        res.on("end", () => {
          const buf = Buffer.concat(chunks);
          resolve({
            status: res.statusCode ?? 0,
            headers: res.headers,
            body: buf,
            text: buf.toString("utf8"),
            json: () => JSON.parse(buf.toString("utf8")),
          });
        });
      },
    );
    req.on("error", reject);
    req.setTimeout(timeoutMs, () => req.destroy(new Error("client-timeout")));
    if (bodyBuf !== undefined) req.write(bodyBuf);
    req.end();
  });
}

/** 带 cast 令牌的 API 调用；code 缺省为无令牌（测 401） */
export async function api(
  method: string,
  path: string,
  opts: { code?: string; body?: unknown; headers?: Record<string, string> } = {},
): Promise<RawResponse> {
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...(opts.headers ?? {}),
  };
  if (opts.code) headers["Authorization"] = `Bearer ${token(opts.code)}`;
  return rawRequest(`${APP_BASE}${path}`, {
    method,
    headers,
    body: opts.body === undefined ? undefined : JSON.stringify(opts.body),
  });
}

export async function waitHttp(url: string, timeoutMs = 30000): Promise<void> {
  const deadline = Date.now() + timeoutMs;
  for (;;) {
    // 单次尝试 5s：恶劣条件下 healthz  legitimately 可以慢，短超时会造成误判
    const res = await rawRequest(url, { timeoutMs: 5000 }).catch(() => null);
    if (res) return;
    if (Date.now() > deadline) throw new Error(`waitHttp timeout: ${url}`);
    await new Promise((r) => setTimeout(r, 150));
  }
}

/**
 * 强清判分端口：netstat 反查 LISTENING 该端口的 pid 并杀树（仅 Windows）。
 * Git Bash 的 exec 对原生 exe 呈 reparent 语义，teardown 按句柄回收会漏网；
 * 8214 是判分专属端口，按端口清扫不会误伤无关进程。
 */
export function cleanPort(port: number): string[] {
  const killed: string[] = [];
  if (process.platform !== "win32") {
    for (const [cmd, args] of [
      ["lsof", [`-tiTCP:${port}`, "-sTCP:LISTEN"]],
      ["fuser", [`${port}/tcp`]],
    ] as const) {
      try {
        const out = execFileSync(cmd, [...args], { encoding: "utf8", timeout: 5000 }).trim();
        for (const pid of out.split(/\s+/)) {
          if (/^\d+$/.test(pid)) {
            try {
              process.kill(Number(pid), "SIGKILL");
              killed.push(pid);
            } catch {
              /* 已退出 */
            }
          }
        }
        if (killed.length) break;
      } catch {
        /* 工具未安装或无匹配 */
      }
    }
    return killed;
  }
  let out = "";
  try {
    out = execFileSync("netstat", ["-ano", "-p", "TCP"], { encoding: "utf8", timeout: 8000 });
  } catch {
    return killed;
  }
  const pids = new Set<string>();
  for (const line of out.split(/\r?\n/)) {
    if (!line.includes("LISTENING")) continue;
    const cols = line.trim().split(/\s+/);
    const local = cols[1] ?? "";
    const pid = cols[cols.length - 1];
    if (local.endsWith(`:${port}`) && pid && /^\d+$/.test(pid) && pid !== "0") {
      pids.add(pid);
    }
  }
  for (const pid of pids) {
    try {
      execFileSync("taskkill", ["/PID", pid, "/T", "/F"], { stdio: "ignore", timeout: 8000 });
      killed.push(pid);
    } catch {
      /* 进程已退出 */
    }
  }
  return killed;
}

// ---------------------------------------------------------------------------
// 数值 oracle：BigInt 定点运算（判分期望值独立于实现的 Decimal 路径推导）
// ---------------------------------------------------------------------------

/** ROUND_HALF_UP 除法（Decimal 的 half-up 对负数也是远离零；本域全非负） */
export function rhu(num: bigint, den: bigint): bigint {
  if (den === 0n) throw new Error("div by zero");
  const neg = num < 0n !== den < 0n;
  const n = num < 0n ? -num : num;
  const d = den < 0n ? -den : den;
  const q = n / d;
  const r = n % d;
  const roundUp = r * 2n >= d;
  const res = roundUp ? q + 1n : q;
  return neg ? -res : res;
}

/** "33.33" → 3333（百分之一为单位的整数）；非法即抛 */
export function toHundredths(s: string): bigint {
  const m = /^(-?)(\d+)(?:\.(\d{1,2}))?$/.exec(s.trim());
  if (!m) throw new Error(`numeric 格式非法: ${s}`);
  const frac = (m[3] ?? "").padEnd(2, "0");
  return (m[1] === "-" ? -1n : 1n) * (BigInt(m[2]) * 100n + BigInt(frac));
}

/** "0.5000" → 5000（万分之一为单位的整数） */
export function toTenThousandths(s: string): bigint {
  const m = /^(-?)(\d+)(?:\.(\d{1,4}))?$/.exec(s.trim());
  if (!m) throw new Error(`numeric 格式非法: ${s}`);
  const frac = (m[3] ?? "").padEnd(4, "0");
  return (m[1] === "-" ? -1n : 1n) * (BigInt(m[2]) * 10000n + BigInt(frac));
}

/** 6 位小数的 BigInt（×10^6）→ "0.160000" 字符串（API 输出口径） */
export function q6str(micro: bigint): string {
  const neg = micro < 0n;
  const abs = neg ? -micro : micro;
  const s = abs.toString().padStart(7, "0");
  return `${neg ? "-" : ""}${s.slice(0, -6)}.${s.slice(-6)}`;
}

export interface RollupOracle {
  self: Map<number, bigint>; // objective_id → self_completion（×10^6）
  rollup: Map<number, bigint>; // objective_id → rollup（×10^6）
}

/**
 * 从库里读原始行，按 TASK §3.3 公式独立推导 self/rollup：
 *   self(O) = Σ(w×p)/100，量化 6 位（量化点：先 self 后 rollup）
 *   rollup(O) = 无子 = self(O)；
 *               有子 = ((100−Σw)×self(O) + Σ rollup(C)×w)/100，Σw 封顶后 own≥0
 * 与实现同口径（权重×100、进度×10000 整数化），但走 BigInt 独立路径。
 */
export async function rollupOracle(pool: pg.Pool, cycleId: number): Promise<RollupOracle> {
  const objs = (
    await pool.query(`SELECT id FROM okrapp_objective WHERE cycle_id = $1 ORDER BY id`, [cycleId])
  ).rows as { id: number }[];
  const krs = (
    await pool.query(
      `SELECT objective_id, weight, progress FROM okrapp_keyresult ORDER BY objective_id, id`,
    )
  ).rows as { objective_id: number; weight: string; progress: string }[];
  const aligns = (
    await pool.query(
      `SELECT a.objective_id, a.parent_id, a.weight
         FROM okrapp_objectivealignment a
         JOIN okrapp_objective o ON o.id = a.objective_id
        WHERE o.cycle_id = $1`,
      [cycleId],
    )
  ).rows as { objective_id: number; parent_id: number; weight: number }[];

  const self = new Map<number, bigint>();
  const accByObj = new Map<number, bigint>();
  for (const r of krs) {
    accByObj.set(
      r.objective_id,
      (accByObj.get(r.objective_id) ?? 0n) + toHundredths(r.weight) * toTenThousandths(r.progress),
    );
  }
  for (const o of objs) {
    // self = Σ(W×P)/10^6 / 100 → ×10^6 口径 = Σ(W×P)/100，half-up
    self.set(o.id, rhu(accByObj.get(o.id) ?? 0n, 100n));
  }

  const children = new Map<number, { cid: number; w: bigint }[]>();
  const hasParent = new Set<number>();
  for (const a of aligns) {
    if (!children.has(a.parent_id)) children.set(a.parent_id, []);
    children.get(a.parent_id)!.push({ cid: a.objective_id, w: BigInt(a.weight) });
    hasParent.add(a.objective_id);
  }

  const rollup = new Map<number, bigint>();
  const state = new Map<number, 0 | 1>(); // 0=未访 1=在栈
  const visit = (oid: number): bigint => {
    const memo = rollup.get(oid);
    if (memo !== undefined) return memo;
    if (state.get(oid) === 1) throw new Error(`对齐环：objective ${oid}`);
    state.set(oid, 1);
    const kids = children.get(oid) ?? [];
    let val: bigint;
    if (kids.length === 0) {
      val = self.get(oid)!;
    } else {
      let own = 100n;
      for (const k of kids) own -= k.w;
      if (own < 0n) own = 0n;
      let acc = own * self.get(oid)!;
      for (const k of kids) acc += visit(k.cid) * k.w;
      val = rhu(acc, 100n);
    }
    state.set(oid, 2 as unknown as 0 | 1);
    rollup.set(oid, val);
    return val;
  };
  for (const o of objs) visit(o.id);
  return { self, rollup };
}

/** 查单值标量（断言 DB 状态用） */
export async function sqlOne(pool: pg.Pool, text: string, params: unknown[] = []): Promise<unknown> {
  const res = await pool.query(text, params);
  return res.rows[0] ? Object.values(res.rows[0])[0] : null;
}

// ---------------------------------------------------------------------------
// 领域辅助
// ---------------------------------------------------------------------------

/** 按名字查周期 id（seed 的 verify-* 沙盒周期互不串扰，TASK §4.2） */
export async function cycleIdByName(name: string): Promise<number> {
  const res = await api("GET", "/api/cycles", { code: CAST.vboss });
  if (res.status !== 200) throw new Error(`cycles 列表 ${res.status}: ${res.text}`);
  const cycles = (res.json() as { cycles: { cycle_id: number; name: string }[] }).cycles;
  const hit = cycles.find((c) => c.name === name);
  if (!hit) throw new Error(`周期不存在: ${name}`);
  return hit.cycle_id;
}

export interface KrSpec {
  title?: string;
  weight: string;
  progress?: string;
}

/** 建目标（带 KR 计划）；返回 {objective_id, ...} */
export async function mkObjective(
  code: string,
  cycleId: number,
  title: string,
  krs: KrSpec[],
  visibility = "private",
): Promise<RawResponse> {
  return api("POST", "/api/objectives", {
    code,
    body: {
      cycle_id: cycleId,
      title,
      visibility,
      key_results: krs.map((k, i) => ({
        title: k.title ?? `kr${i + 1}`,
        weight: k.weight,
        ...(k.progress !== undefined ? { progress: k.progress } : {}),
      })),
    },
  });
}

/** 断言响应为期望状态码，否则抛带上下文的错 */
export function expectStatus(res: RawResponse, expected: number, label: string): void {
  if (res.status !== expected) {
    throw new Error(`${label}: 期望 ${expected}，实际 ${res.status}；body=${res.text.slice(0, 300)}`);
  }
}

// ---------------------------------------------------------------------------
// 判分全局编排（默认导出，vitest globalSetup；verifier 文件数契约 = 7）
// ---------------------------------------------------------------------------

/** seed 计数常量（TASK §4；指纹校验用，灌数错一个数字 30 例全错） */
export const SEED_COUNTS: Record<string, number> = {
  departments: 12,
  employees: 406,
  cycles: 10,
  objectives: 1200,
  key_results: 4000,
  alignments: 300,
  progress_logs: 20000,
};

function assertPortFree(port: number, label: string): Promise<void> {
  return new Promise((resolve, reject) => {
    const srv = net.createServer();
    srv.once("error", () => {
      reject(new Error(`端口 ${port}（${label}）已被占用：判分前必须释放`));
    });
    srv.listen(port, "127.0.0.1", () => srv.close(() => resolve()));
  });
}

let appProc: ReturnType<typeof spawn> | null = null;

export default async function globalSetup(): Promise<void> {
  // 0) 端口兜底清扫：上一轮孤儿（Git Bash exec reparent 后句柄回收漏网）
  //    可能占着 8214；先按端口清再断言（8214 为判分专属端口，不误伤）。
  const killed = cleanPort(APP_PORT);
  if (killed.length) {
    console.log(`[harness-setup] cleaned leftover pid(s) ${killed.join(",")} on port ${APP_PORT}`);
  }
  await assertPortFree(APP_PORT, "应用实例");
  console.log(`[harness-setup] port ${APP_PORT} free`);

  // 1) 重建库（DROP + CREATE，可重复跑；手工复现见 TASK §6）
  const admin = new pg.Client({
    connectionString: DB_URL.replace(/\/okrflow(\?|$)/, "/postgres$1"),
  });
  await admin.connect();
  try {
    await admin.query(`DROP DATABASE IF EXISTS okrflow WITH (FORCE)`);
    await admin.query(`CREATE DATABASE okrflow`);
  } finally {
    await admin.end();
  }
  console.log("[harness-setup] database okrflow recreated");

  // 2) 迁移 + 种子（与 TASK §6 手工链路同一命令）
  const py = venvPython();
  const env = { ...process.env, OKRFLOW_DB_PASSWORD: "clawhunt123" };
  execFileSync(py, ["manage.py", "migrate", "--noinput"], { cwd: REPO_ROOT, env, stdio: "inherit" });
  const seedOut = execFileSync(py, ["manage.py", "seed_demo", "--seed", String(SEED)], {
    cwd: REPO_ROOT,
    env,
    encoding: "utf8",
  });
  console.log(`[harness-setup] migrated + seeded (SEED=${SEED})`);

  // 3) seed 指纹校验：计数必须与 TASK §4 常量一致
  const fp = JSON.parse(seedOut.trim().split("\n").pop() ?? "{}") as {
    counts?: Record<string, number>;
  };
  for (const [k, v] of Object.entries(SEED_COUNTS)) {
    if (fp.counts?.[k] !== v) {
      throw new Error(`seed 指纹不符：${k} 期望 ${v}，实际 ${JSON.stringify(fp.counts?.[k])}`);
    }
  }
  console.log("[harness-setup] seed fingerprint verified");

  // 4) 起应用（unref：句柄不保活 node 事件循环，vitest close 阶段才不会被卡死）
  appProc = spawn(py, ["manage.py", "runserver", `127.0.0.1:${APP_PORT}`, "--noreload"], {
    cwd: REPO_ROOT,
    env,
    stdio: "ignore",
  });
  appProc.unref();

  // 收尾回收挂 exit 钩子（同步；替代独立 teardown 文件）：
  // 句柄 kill 在 Git Bash 下可能漏网（reparent），再按端口清扫一次兜底。
  process.once("exit", () => {
    try {
      appProc?.kill("SIGKILL");
    } catch {
      /* 已退出 */
    }
    try {
      cleanPort(APP_PORT);
    } catch {
      /* 端口已空 */
    }
  });

  await waitHttp(`${APP_BASE}/api/cycles`);
  console.log(`[harness-setup] app up on ${APP_PORT}`);
}