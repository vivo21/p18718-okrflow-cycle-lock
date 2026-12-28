/**
 * l 组（锁定快照与审计 5 例）。沙盒周期 verify-f。
 *
 * 契约（TASK §3.6）：锁定事务把逐目标 self/rollup 写入快照（主解子表 /
 * alt 解 JSONB 均可，判分只看快照 API 与冻结语义）；快照值 = 锁定瞬间
 * 的实时计算（oracle 从库内原始行 BigInt 独立推导）；锁定后读快照不随
 * 底层数据变化；解锁仅 admin 角色且写审计行。
 *
 * 期望值双保险：手算常量 + rollupOracle 独立推导。
 *   O_f1: KR(60, 0.5) + KR(40, 0.25) → self = (30+10)/100 = 0.4
 *   O_f2: KR(100, 0.25) → self = 0.25；O_f1 对齐 O_f2 w=40
 *   rollup(O_f2) = ((100−40)×0.25 + 0.4×40)/100 = 0.31
 */
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import pg from "pg";
import {
  CAST,
  api,
  cycleIdByName,
  db,
  expectStatus,
  mkObjective,
  q6str,
  rollupOracle,
} from "./harness.mjs";

let pool: pg.Pool;
let cycF: number;
let of1: number;
let of2: number;

beforeAll(async () => {
  pool = db();
  cycF = await cycleIdByName("verify-f");
  const f1 = await mkObjective(CAST.vowner, cycF, "l-父完成度", [
    { weight: "60.00", progress: "0.5" },
    { weight: "40.00", progress: "0.25" },
  ]);
  expectStatus(f1, 201, "l 建 O_f1");
  of1 = (f1.json() as { objective_id: number }).objective_id;

  const f2 = await mkObjective(CAST.vowner, cycF, "l-子完成度", [
    { weight: "100.00", progress: "0.25" },
  ]);
  expectStatus(f2, 201, "l 建 O_f2");
  of2 = (f2.json() as { objective_id: number }).objective_id;

  const align = await api("POST", `/api/objectives/${of1}/alignment`, {
    code: CAST.vowner,
    body: { parent_id: of2, weight: 40 },
  });
  expectStatus(align, 201, "l 对齐");
});

afterAll(async () => {
  await pool.end();
});

describe("l 组：锁定快照与审计", () => {
  it("l1 快照加权完成度与锁定瞬间实时计算一致", async () => {
    // 锁定前置：发布（草稿不可直接锁）
    const published = await api("POST", `/api/cycles/${cycF}/publish`, {
      code: CAST.admin01,
    });
    expectStatus(published, 200, "l1 发布");

    const locked = await api("POST", `/api/cycles/${cycF}/lock`, {
      code: CAST.admin01,
    });
    expectStatus(locked, 200, "l1 锁定");

    // oracle：锁定后、改动前，从库内原始行独立推导（锁定事务内算的同款）
    const oracle = await rollupOracle(pool, cycF);
    expect(q6str(oracle.self.get(of1)!), "l1 oracle O_f1 self").toBe("0.400000");
    expect(q6str(oracle.rollup.get(of2)!), "l1 oracle O_f2 rollup").toBe("0.310000");

    const snap = await api("GET", `/api/cycles/${cycF}/snapshot`, { code: CAST.admin01 });
    expectStatus(snap, 200, "l1 快照导出");
    const body = snap.json() as {
      cycle_id: number;
      locked_at: string | null;
      objectives: { objective_id: number; self_completion: string; rollup: string }[];
    };
    expect(body.cycle_id, "l1 cycle_id").toBe(cycF);
    expect(body.locked_at, "l1 locked_at 非空").toBeTruthy();
    expect(body.objectives, "l1 快照覆盖周期内全部目标").toHaveLength(2);

    const byId = new Map(body.objectives.map((o) => [o.objective_id, o]));
    expect(byId.get(of1)!.self_completion, "l1 O_f1 self").toBe("0.400000");
    expect(byId.get(of1)!.rollup, "l1 O_f1 rollup").toBe("0.400000");
    expect(byId.get(of2)!.self_completion, "l1 O_f2 self").toBe("0.250000");
    expect(byId.get(of2)!.rollup, "l1 O_f2 rollup").toBe("0.310000");

    // 与 oracle 逐点比对（独立路径，防手算笔误）
    for (const [oid, snap_row] of byId) {
      expect(snap_row.self_completion, `l1 oracle self ${oid}`).toBe(q6str(oracle.self.get(oid)!));
      expect(snap_row.rollup, `l1 oracle rollup ${oid}`).toBe(q6str(oracle.rollup.get(oid)!));
    }
  });

  it("l2 锁定后读快照不变（底层数据被改也不动）", async () => {
    const s1 = await api("GET", `/api/cycles/${cycF}/snapshot`, { code: CAST.admin01 });
    expectStatus(s1, 200, "l2 第一次读快照");

    // 绕过 API 直接改底层数据（模拟锁定外的历史写入/时钟偏移）：
    // O_f1 的 KR 进度改成 0.9——实时完成度会变，快照必须冻结。
    const upd = await pool.query(
      `UPDATE okrapp_keyresult SET progress = 0.9000 WHERE objective_id = $1`,
      [of1],
    );
    expect(upd.rowCount, "l2 底层数据应被改动").toBe(2);

    const s2 = await api("GET", `/api/cycles/${cycF}/snapshot`, { code: CAST.admin01 });
    expectStatus(s2, 200, "l2 第二次读快照");
    expect(JSON.parse(s2.text), "l2 快照应逐字节稳定").toEqual(JSON.parse(s1.text));

    // 实时读接口此时应反映新数据（证明冻结的是快照而非读接口坏了）
    const detail = await api("GET", `/api/objectives/${of1}`, { code: CAST.vowner });
    expectStatus(detail, 200, "l2 实时详情");
    const krs = (detail.json() as { key_results: { progress: string }[] }).key_results;
    expect(krs.every((k) => k.progress === "0.9000"), "l2 实时进度应为 0.9").toBe(true);
  });

  it("l3 管理员解锁 200 且写审计行", async () => {
    const unlocked = await api("POST", `/api/cycles/${cycF}/unlock`, {
      code: CAST.admin01,
    });
    expectStatus(unlocked, 200, "l3 管理员解锁");

    const n = await pool.query(
      `SELECT count(*)::int AS n FROM okrapp_cycleaudit a
         JOIN okrapp_employee e ON e.id = a.actor_id
        WHERE a.cycle_id = $1 AND a.action = 'unlock' AND e.emp_code = $2`,
      [cycF, CAST.admin01],
    );
    expect(n.rows[0].n, "l3 应写解锁审计行").toBeGreaterThanOrEqual(1);
  });

  it("l4 普通角色（非 admin）解锁 403 且周期保持锁定", async () => {
    // 重新锁定（l3 已解锁）
    const relock = await api("POST", `/api/cycles/${cycF}/lock`, {
      code: CAST.admin01,
    });
    expectStatus(relock, 200, "l4 重新锁定");

    const denied = await api("POST", `/api/cycles/${cycF}/unlock`, {
      code: CAST.mrole01, // 验证二部 manager，非 admin
    });
    expect(denied.status, "l4 非 admin 解锁应 403").toBe(403);

    const cycle = await api("GET", `/api/cycles/${cycF}`, { code: CAST.vboss });
    expect((cycle.json() as { status: string }).status, "l4 周期应仍锁定").toBe("locked");
  });

  it("l5 快照可导出为合法 JSON（形状契约）", async () => {
    const snap = await api("GET", `/api/cycles/${cycF}/snapshot`, { code: CAST.admin01 });
    expectStatus(snap, 200, "l5 快照导出");
    expect(snap.headers["content-type"] ?? "", "l5 content-type").toMatch(/application\/json/);

    const body = JSON.parse(snap.text) as {
      cycle_id: number;
      locked_at: string | null;
      objectives: { objective_id: number; self_completion: string; rollup: string }[];
    };
    expect(typeof body.cycle_id, "l5 cycle_id 类型").toBe("number");
    expect(body.locked_at, "l5 locked_at 非空").toBeTruthy();
    const objCount = await pool.query(
      `SELECT count(*)::int AS n FROM okrapp_objective WHERE cycle_id = $1`,
      [cycF],
    );
    expect(body.objectives, "l5 快照行数 = 周期目标数").toHaveLength(objCount.rows[0].n);
    const q6 = /^\d+\.\d{6}$/;
    for (const o of body.objectives) {
      expect(o.self_completion, "l5 self 6 位小数").toMatch(q6);
      expect(o.rollup, "l5 rollup 6 位小数").toMatch(q6);
    }
  });
});