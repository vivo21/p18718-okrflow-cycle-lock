/**
 * c 组（周期与状态 4 例）+ a 组（对齐与防环 6 例），共 10 例。
 *
 * 沙盒周期：c 组用 verify-a，a 组用 verify-b；a3 的成环用例独占
 * verify-g（基线/规避分支会在库里真造出环，隔离在独立周期内，
 * 不污染 a6 的 rollup 计算）。
 *
 * 期望值口径：TASK §3（状态机/防环/rollup 公式）；rollup 数值由
 * harness.rollupOracle 从库里读原始行、BigInt 独立推导。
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
let cycA: number;
let cycB: number;
let cycG: number;

beforeAll(async () => {
  pool = db();
  cycA = await cycleIdByName("verify-a");
  cycB = await cycleIdByName("verify-b");
  cycG = await cycleIdByName("verify-g");
});

afterAll(async () => {
  await pool.end();
});

describe("c 组：周期与状态", () => {
  let objA: number;
  let objA2: number;

  it("c1 草稿周期可编辑：建目标与改标题均 2xx", async () => {
    const created = await mkObjective(CAST.vowner, cycA, "c1 草稿目标", [
      { weight: "50.00" },
      { weight: "50.00" },
    ]);
    expectStatus(created, 201, "c1 建目标");
    objA = (created.json() as { objective_id: number }).objective_id;

    const patched = await api("PATCH", `/api/objectives/${objA}`, {
      code: CAST.vowner,
      body: { title: "c1 草稿目标·改" },
    });
    expectStatus(patched, 200, "c1 改标题");
  });

  it("c2 发布后目标结构不可改：改标题/加 KR/建对齐均 409", async () => {
    // 发布前备一个对齐目标（父用别的目标而非自身，避免与自对齐检查耦合）
    const second = await mkObjective(CAST.vowner, cycA, "c2 对齐用目标", [
      { weight: "100.00" },
    ]);
    expectStatus(second, 201, "c2 建第二目标");
    objA2 = (second.json() as { objective_id: number }).objective_id;

    const published = await api("POST", `/api/cycles/${cycA}/publish`, {
      code: CAST.admin01,
    });
    expectStatus(published, 200, "c2 发布周期");

    const patch = await api("PATCH", `/api/objectives/${objA}`, {
      code: CAST.vowner,
      body: { title: "c2 发布后改标题" },
    });
    expect(patch.status, "发布后改标题应 409").toBe(409);

    const addKr = await api("POST", `/api/objectives/${objA}/key-results`, {
      code: CAST.vowner,
      body: { title: "c2 多余 KR", weight: "10.00" },
    });
    expect(addKr.status, "发布后加 KR 应 409").toBe(409);

    const align = await api("POST", `/api/objectives/${objA}/alignment`, {
      code: CAST.vowner,
      body: { parent_id: objA2, weight: 10 },
    });
    expect(align.status, "发布后建对齐应 409").toBe(409);
  });

  it("c3 锁定后任何写请求 409（改标题/改进度/加 KR）", async () => {
    const locked = await api("POST", `/api/cycles/${cycA}/lock`, {
      code: CAST.admin01,
    });
    expectStatus(locked, 200, "c3 锁定周期");

    const detail = await api("GET", `/api/objectives/${objA}`, { code: CAST.vowner });
    expectStatus(detail, 200, "c3 读详情");
    const krs = (detail.json() as { key_results: { key_result_id: number; version: number }[] }).key_results;

    const patch = await api("PATCH", `/api/objectives/${objA}`, {
      code: CAST.vowner,
      body: { title: "c3 锁定后改标题" },
    });
    expect(patch.status, "锁定后改标题应 409").toBe(409);

    const prog = await api("PUT", `/api/key-results/${krs[0].key_result_id}/progress`, {
      code: CAST.vowner,
      body: { value: "0.9", version: krs[0].version },
    });
    expect(prog.status, "锁定后改进度应 409").toBe(409);

    const addKr = await api("POST", `/api/objectives/${objA}/key-results`, {
      code: CAST.vowner,
      body: { title: "c3 锁定后 KR", weight: "10.00" },
    });
    expect(addKr.status, "锁定后加 KR 应 409").toBe(409);
  });

  it("c4 重复锁定幂等：200 且 idempotent，locked_at 不变", async () => {
    const before = await api("GET", `/api/cycles/${cycA}`, { code: CAST.vboss });
    const lockedAtBefore = (before.json() as { locked_at: string | null }).locked_at;

    const again = await api("POST", `/api/cycles/${cycA}/lock`, {
      code: CAST.admin01,
    });
    expectStatus(again, 200, "c4 重复锁定");
    expect((again.json() as { idempotent?: boolean }).idempotent, "c4 应报幂等").toBe(true);

    const after = await api("GET", `/api/cycles/${cycA}`, { code: CAST.vboss });
    expect((after.json() as { locked_at: string | null }).locked_at, "c4 locked_at 不应刷新").toBe(
      lockedAtBefore,
    );
  });
});

describe("a 组：对齐与防环", () => {
  let o1: number;
  let o2: number;
  let o5: number;

  beforeAll(async () => {
    // 统一计划 [100]，进度 0——a 组只关心对齐结构，不依赖完成度
    const plan = [{ weight: "100.00", progress: "0" }];
    const ids: number[] = [];
    for (const t of ["a-目标一", "a-目标二", "a-目标五"]) {
      const r = await mkObjective(CAST.vowner, cycB, t, plan);
      expectStatus(r, 201, `a 组建目标 ${t}`);
      ids.push((r.json() as { objective_id: number }).objective_id);
    }
    [o1, o2, o5] = ids;
  });

  it("a1 自对齐 422 且不落库", async () => {
    const r = await api("POST", `/api/objectives/${o1}/alignment`, {
      code: CAST.vowner,
      body: { parent_id: o1, weight: 100 },
    });
    expect(r.status, "自对齐应 422").toBe(422);

    const detail = await api("GET", `/api/objectives/${o1}`, { code: CAST.vowner });
    expect((detail.json() as { aligned_to: number | null }).aligned_to, "a1 不应落库").toBeNull();
  });

  // 执行顺序契约：a6 必须先于 a2/a3 跑——缺陷分支（基线/规避）在 a2/a3
  // 会真把环写进库，若 a6 后跑会被污染数据拖成 500（红得不得当）。
  // a6 自身只建合法对齐，正确分支上先后跑结果一致。
  it("a6 对齐后上级进度按权重汇总（oracle 独立推导比对）", async () => {
    // 父：单 KR w=100 p=0 → self 0；子：KR(60, 0.5)+(40, 0.25) → self 0.4。
    // 子对齐父 w=40 → rollup(父) = ((100−40)×0 + 0.4×40)/100 = 0.16。
    const parent = await mkObjective(CAST.vowner, cycB, "a6 父目标", [
      { weight: "100.00", progress: "0" },
    ]);
    expectStatus(parent, 201, "a6 建父");
    const parentId = (parent.json() as { objective_id: number }).objective_id;

    const child = await mkObjective(CAST.vowner, cycB, "a6 子目标", [
      { weight: "60.00", progress: "0.5" },
      { weight: "40.00", progress: "0.25" },
    ]);
    expectStatus(child, 201, "a6 建子");
    const childId = (child.json() as { objective_id: number }).objective_id;

    const align = await api("POST", `/api/objectives/${childId}/alignment`, {
      code: CAST.vowner,
      body: { parent_id: parentId, weight: 40 },
    });
    expectStatus(align, 201, "a6 对齐");

    const r = await api("GET", `/api/objectives/${parentId}/rollup`, { code: CAST.vowner });
    expectStatus(r, 200, "a6 rollup 查询");
    const body = r.json() as {
      self_completion: string;
      rollup: string;
      children: { objective_id: number; rollup: string; weight: number }[];
    };

    // 手算期望（与 oracle 双保险）：父 self 0、rollup 0.16；子 self 0.4
    expect(body.self_completion, "a6 父 self").toBe("0.000000");
    expect(body.rollup, "a6 父 rollup").toBe("0.160000");
    expect(body.children).toHaveLength(1);
    expect(body.children[0].objective_id).toBe(childId);
    expect(body.children[0].weight).toBe(40);
    expect(body.children[0].rollup, "a6 子 rollup").toBe("0.400000");

    // oracle：从库里读原始行 BigInt 独立推导，逐点比对
    const oracle = await rollupOracle(pool, cycB);
    expect(q6str(oracle.self.get(parentId)!), "a6 oracle 父 self").toBe(body.self_completion);
    expect(q6str(oracle.rollup.get(parentId)!), "a6 oracle 父 rollup").toBe(body.rollup);
    expect(q6str(oracle.self.get(childId)!), "a6 oracle 子 self").toBe(body.children[0].rollup);
  });

  it("a2 两节点成环 422（O2→O1 已存在，再 O1→O2 被拒）", async () => {
    const first = await api("POST", `/api/objectives/${o2}/alignment`, {
      code: CAST.vowner,
      body: { parent_id: o1, weight: 100 },
    });
    expectStatus(first, 201, "a2 首条对齐");

    const cycle = await api("POST", `/api/objectives/${o1}/alignment`, {
      code: CAST.vowner,
      body: { parent_id: o2, weight: 100 },
    });
    expect(cycle.status, "两节点成环应 422").toBe(422);

    const detail = await api("GET", `/api/objectives/${o1}`, { code: CAST.vowner });
    expect((detail.json() as { aligned_to: number | null }).aligned_to, "a2 环不应落库").toBeNull();
  });

  it("a3 三节点成环 422（PATCH 改上级路径，独占 verify-g 防污染）", async () => {
    // 环拓扑 a→b→c→a：预置 b 对齐 c、c 对齐 a、a 对齐 old（a 因此有对齐
    // 行，PATCH 合法），再 PATCH a 的上级为 b——b 的祖先链含 a → 三节点环。
    // PATCH 目标必须有对齐行，否则会被 alignment_not_found(404) 挡下，
    // 红得不得当；本构造保证漏检实现走到「真写入环」才红。
    // 环若真被写入（基线/规避分支），只存在于 verify-g——不污染 a6。
    const plan = [{ weight: "100.00", progress: "0" }];
    const gids: number[] = [];
    for (const t of ["a3-a", "a3-b", "a3-c", "a3-old"]) {
      const r = await mkObjective(CAST.vowner, cycG, t, plan);
      expectStatus(r, 201, `a3 建 ${t}`);
      gids.push((r.json() as { objective_id: number }).objective_id);
    }
    const [oa, ob, oc, oold] = gids;

    const pre: [number, number][] = [
      [oa, oold], // a 对齐 old（给 a 一条对齐行）
      [ob, oc],   // b 对齐 c
      [oc, oa],   // c 对齐 a（链：b→c→a→old）
    ];
    for (const [child, parent] of pre) {
      const r = await api("POST", `/api/objectives/${child}/alignment`, {
        code: CAST.vowner,
        body: { parent_id: parent, weight: 50 },
      });
      expectStatus(r, 201, `a3 预置 ${child}→${parent}`);
    }

    // PATCH a 的上级 → b：b 的祖先链 = [c, a, old] 含 a → 三节点环 a→b→c→a
    const patch = await api("PATCH", `/api/objectives/${oa}/alignment`, {
      code: CAST.vowner,
      body: { parent_id: ob },
    });
    expect(patch.status, "三节点成环（PATCH 路径）应 422").toBe(422);

    // 被拒后 a 的对齐不应被改（若实现先改后查，这里 parent 会变成 b）
    const row = await pool.query<{ parent_id: number }>(
      `SELECT parent_id FROM okrapp_objectivealignment WHERE objective_id = $1`,
      [oa],
    );
    expect(row.rowCount, "a3 被拒后 a 的对齐行应仍在").toBe(1);
    expect(row.rows[0].parent_id, "a3 被拒后 a 的上级不应变").toBe(oold);
  });

  it("a4 对齐到不存在的目标 404", async () => {
    const r = await api("POST", `/api/objectives/${o5}/alignment`, {
      code: CAST.vowner,
      body: { parent_id: 999999, weight: 10 },
    });
    expect(r.status, "父不存在应 404").toBe(404);
    expect((r.json() as { code: string }).code, "a4 错误码").toBe("parent_not_found");
  });

  it("a5 父为跨部门私有目标 404 且不泄漏存在性", async () => {
    // vcross（验证二部）建私有目标；vowner（验证一部）对齐到它 →
    // 与「父不存在」同码同状，无法区分目标是否存在。
    const cross = await mkObjective(CAST.vcross, cycB, "a5 跨部门私有", [
      { weight: "100.00" },
    ]);
    expectStatus(cross, 201, "a5 vcross 建私有目标");
    const crossId = (cross.json() as { objective_id: number }).objective_id;

    const r = await api("POST", `/api/objectives/${o5}/alignment`, {
      code: CAST.vowner,
      body: { parent_id: crossId, weight: 10 },
    });
    expect(r.status, "跨部门私有父应 404").toBe(404);
    expect((r.json() as { code: string }).code, "a5 不应泄漏存在性").toBe("parent_not_found");
  });
});