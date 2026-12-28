/**
 * w 组（权重与并发 5 例）+ p 组（进度与版本 4 例），共 9 例。
 *
 * 沙盒周期：w 组 verify-c，p 组 verify-d（互不串扰，TASK §4.2）。
 * 并发例（w3）用 Promise.all 同时发两请求；无论服务端线程模型如何，
 * 契约都是「最终恰一条成功、权重和恰 100」——漏行锁的实现两条都过。
 * DB 断言直读 postgres（pg 驱动），与 API 响应互为印证。
 */
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import pg from "pg";
import { CAST, api, cycleIdByName, db, expectStatus, mkObjective, sqlOne } from "./harness.mjs";

let pool: pg.Pool;
let cycC: number;
let cycD: number;

beforeAll(async () => {
  pool = db();
  cycC = await cycleIdByName("verify-c");
  cycD = await cycleIdByName("verify-d");
});

afterAll(async () => {
  await pool.end();
});

describe("w 组：权重与并发", () => {
  it("w1 权重计划恰 100 的建目标 201 且回读 100.00", async () => {
    const r = await mkObjective(CAST.vowner, cycC, "w1 恰满计划", [
      { weight: "33.33" },
      { weight: "33.33" },
      { weight: "33.34" },
    ]);
    expectStatus(r, 201, "w1 建目标");
    const body = r.json() as { objective_id: number; weight_sum: string; kr_count: number };
    expect(body.weight_sum, "w1 权重和").toBe("100.00");
    expect(body.kr_count, "w1 KR 数").toBe(3);

    // 列表回读一致
    const list = await api("GET", `/api/objectives?cycle_id=${cycC}`, { code: CAST.vowner });
    expectStatus(list, 200, "w1 列表");
    const row = (list.json() as { objectives: { objective_id: number; weight_sum: string }[] })
      .objectives.find((o) => o.objective_id === body.objective_id);
    expect(row?.weight_sum, "w1 列表回读权重和").toBe("100.00");
  });

  it("w2 新增 KR 超权重和 409 且回滚（库内无残留）", async () => {
    const created = await mkObjective(CAST.vowner, cycC, "w2 满额单 KR", [
      { weight: "100.00" },
    ]);
    expectStatus(created, 201, "w2 建目标");
    const oid = (created.json() as { objective_id: number }).objective_id;

    const add = await api("POST", `/api/objectives/${oid}/key-results`, {
      code: CAST.vowner,
      body: { title: "w2 超额 KR", weight: "1.00" },
    });
    expect(add.status, "超和新增应 409").toBe(409);

    const cnt = await sqlOne(
      pool,
      `SELECT count(*) FROM okrapp_keyresult WHERE objective_id = $1`,
      [oid],
    );
    // pg 驱动把 count(*)（bigint）解析为字符串，计数断言显式转数字
    expect(Number(cnt), "w2 回滚后 KR 数").toBe(1);
  });

  it("w3 并发两请求各增一条 KR：恰一条成功，权重和恰 100", async () => {
    const created = await mkObjective(CAST.vowner, cycC, "w3 并发目标", [
      { weight: "50.00" },
    ]);
    expectStatus(created, 201, "w3 建目标");
    const oid = (created.json() as { objective_id: number }).objective_id;

    const [r1, r2] = await Promise.all([
      api("POST", `/api/objectives/${oid}/key-results`, {
        code: CAST.vowner,
        body: { title: "w3 并发 A", weight: "50.00" },
      }),
      api("POST", `/api/objectives/${oid}/key-results`, {
        code: CAST.vowner,
        body: { title: "w3 并发 B", weight: "50.00" },
      }),
    ]);
    const codes = [r1.status, r2.status].sort();
    expect(codes, "w3 应恰一 201 一 409").toEqual([201, 409]);

    const sum = await sqlOne(
      pool,
      `SELECT coalesce(sum(weight), 0) FROM okrapp_keyresult WHERE objective_id = $1`,
      [oid],
    );
    expect(String(sum), "w3 最终权重和").toBe("100.00");
    const cnt = await sqlOne(
      pool,
      `SELECT count(*) FROM okrapp_keyresult WHERE objective_id = $1`,
      [oid],
    );
    expect(Number(cnt), "w3 最终 KR 数").toBe(2);
  });

  it("w4 更新权重致总和不合法 422（单条超限与总和超限都拦）", async () => {
    const created = await mkObjective(CAST.vowner, cycC, "w4 双 KR", [
      { weight: "60.00" },
      { weight: "40.00" },
    ]);
    expectStatus(created, 201, "w4 建目标");
    const oid = (created.json() as { objective_id: number }).objective_id;
    const detail = await api("GET", `/api/objectives/${oid}`, { code: CAST.vowner });
    const krs = (detail.json() as { key_results: { key_result_id: number }[] }).key_results;
    const [kr1, kr2] = krs;

    // 单条 >100：422
    const over = await api("PATCH", `/api/key-results/${kr1.key_result_id}`, {
      code: CAST.vowner,
      body: { weight: "150.00" },
    });
    expect(over.status, "w4 单条超限应 422").toBe(422);

    // 单条合法但总和 101：422（更新路径同样受总和约束）
    // kr1=60.00、kr2=40.00；60→61 后总和 61+40=101 > 100
    const sumBad = await api("PATCH", `/api/key-results/${kr1.key_result_id}`, {
      code: CAST.vowner,
      body: { weight: "61.00" },
    });
    expect(sumBad.status, "w4 总和超限应 422").toBe(422);

    // 库内权重未变（60/40）
    const rows = await pool.query<{ weight: string }>(
      `SELECT weight FROM okrapp_keyresult WHERE objective_id = $1 ORDER BY id`,
      [oid],
    );
    expect(rows.rows.map((r) => r.weight), "w4 权重未被改动").toEqual(["60.00", "40.00"]);
    void kr2;
  });

  it("w5 单目标最多 8 条 KR：第 9 条 422", async () => {
    const krs = Array.from({ length: 8 }, () => ({ weight: "12.50" }));
    const created = await mkObjective(CAST.vowner, cycC, "w5 八 KR", krs);
    expectStatus(created, 201, "w5 建 8 KR 目标");
    const oid = (created.json() as { objective_id: number }).objective_id;

    const ninth = await api("POST", `/api/objectives/${oid}/key-results`, {
      code: CAST.vowner,
      body: { title: "w5 第 9 条", weight: "0.01" },
    });
    expect(ninth.status, "w5 第 9 条应 422").toBe(422);
  });
});

describe("p 组：进度与版本", () => {
  let krId: number;

  beforeAll(async () => {
    const created = await mkObjective(CAST.vowner, cycD, "p-进度目标", [
      { weight: "100.00", progress: "0" },
    ]);
    expectStatus(created, 201, "p 组建目标");
    const oid = (created.json() as { objective_id: number }).objective_id;
    const detail = await api("GET", `/api/objectives/${oid}`, { code: CAST.vowner });
    krId = (detail.json() as { key_results: { key_result_id: number }[] }).key_results[0]
      .key_result_id;
  });

  it("p1 版本号陈旧 409；携带当前版本成功且版本递增", async () => {
    const ok = await api("PUT", `/api/key-results/${krId}/progress`, {
      code: CAST.vowner,
      body: { value: "0.5", version: 1 },
    });
    expectStatus(ok, 200, "p1 首次更新");
    expect((ok.json() as { version: number }).version, "p1 版本应递增").toBe(2);

    const stale = await api("PUT", `/api/key-results/${krId}/progress`, {
      code: CAST.vowner,
      body: { value: "0.6", version: 1 },
    });
    expect(stale.status, "p1 陈旧版本应 409").toBe(409);

    const fresh = await api("PUT", `/api/key-results/${krId}/progress`, {
      code: CAST.vowner,
      body: { value: "0.6", version: 2 },
    });
    expectStatus(fresh, 200, "p1 当前版本更新");
    expect((fresh.json() as { version: number }).version, "p1 版本再递增").toBe(3);
  });

  it("p2 每次成功更新写留痕行（old/new/version/操作人）", async () => {
    const logs = await pool.query<{
      old_value: string;
      new_value: string;
      version: number;
      employee_code: string;
    }>(
      `SELECT l.old_value, l.new_value, l.version, e.emp_code AS employee_code
         FROM okrapp_progresslog l
         JOIN okrapp_employee e ON e.id = l.employee_id
        WHERE l.key_result_id = $1
        ORDER BY l.id`,
      [krId],
    );
    // p1 成功两次（0→0.5 与 0.5→0.6）；被 409 挡下的陈旧请求不得留痕
    expect(logs.rowCount, "p2 留痕行数").toBe(2);
    expect(logs.rows[0].old_value, "p2 首条 old").toBe("0.0000");
    expect(logs.rows[0].new_value, "p2 首条 new").toBe("0.5000");
    expect(logs.rows[1].old_value, "p2 次条 old").toBe("0.5000");
    expect(logs.rows[1].new_value, "p2 次条 new").toBe("0.6000");
    for (const row of logs.rows) {
      expect(row.employee_code, "p2 操作人").toBe(CAST.vowner);
    }
  });

  it("p3 完成度限 0 到 1：越界与超精度 422 且不改进度", async () => {
    // 不依赖 p1 终值（缺陷分支 p1 中途断言失败时进度停在中间态）：
    // 先读当前版本与进度，非法请求携带当前版本，断言「不变」。
    const detail = await api("GET", `/api/objectives/${
      (await sqlOne(pool, `SELECT objective_id FROM okrapp_keyresult WHERE id = $1`, [krId]))
    }`, { code: CAST.vowner });
    expectStatus(detail, 200, "p3 读详情");
    const curVersion = (detail.json() as { key_results: { key_result_id: number; version: number }[] })
      .key_results.find((k) => k.key_result_id === krId)!.version;
    const before = await sqlOne(pool, `SELECT progress FROM okrapp_keyresult WHERE id = $1`, [krId]);

    for (const bad of ["1.5", "-0.1", "0.12345"]) {
      const r = await api("PUT", `/api/key-results/${krId}/progress`, {
        code: CAST.vowner,
        body: { value: bad, version: curVersion },
      });
      expect(r.status, `p3 非法值 ${bad} 应 422`).toBe(422);
    }
    const after = await sqlOne(pool, `SELECT progress FROM okrapp_keyresult WHERE id = $1`, [krId]);
    expect(String(after), "p3 非法请求不应改进度").toBe(String(before));
  });

  it("p4 越权更新他人私有 KR 404", async () => {
    const r = await api("PUT", `/api/key-results/${krId}/progress`, {
      code: CAST.vpeer,
      body: { value: "0.9", version: 3 },
    });
    expect(r.status, "p4 越权应 404").toBe(404);
  });
});