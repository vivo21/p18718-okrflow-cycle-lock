/**
 * q 组（查询与导出 2 例）。用生产周期「2026Q4-草稿」（400 目标、
 * 约 1300 KR、含对齐）压 N+1：
 *
 * q1 进度列表：单请求 SQL ≤ 4（认证 1 条 + 视图聚合；逐目标发 SQL
 *    的实现在 400 目标下必然爆表）。
 * q2 目录树：单请求 SQL ≤ 6（一次取全 + 一次 rollup 汇总的上界），
 *    树与列表的目标集合一致（可见性同规则）、每目标恰出现一次、
 *    rollup 与 oracle 逐点相等、align_weight 与库内对齐一致；
 *    CSV 导出两次逐字节一致 + 表头/行数/排序契约。
 *
 * 查询计数读 X-Okq-Queries 响应头（中间件最外层计数，含认证查询，
 * TASK §5.5）；数值期望由 rollupOracle 从库内原始行 BigInt 推导。
 */
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import pg from "pg";
import {
  CAST,
  api,
  cycleIdByName,
  db,
  expectStatus,
  q6str,
  rollupOracle,
} from "./harness.mjs";

let pool: pg.Pool;
let cycProd: number;

beforeAll(async () => {
  pool = db();
  cycProd = await cycleIdByName("2026Q4-草稿");
});

afterAll(async () => {
  await pool.end();
});

interface TreeNode {
  objective_id: number;
  title: string;
  owner_code: string;
  visibility: string;
  weight_sum: string;
  kr_count: number;
  self_completion: string;
  rollup: string;
  align_weight: number | null;
  children: TreeNode[];
}

function flatten(nodes: TreeNode[], out: TreeNode[] = []): TreeNode[] {
  for (const n of nodes) {
    out.push(n);
    flatten(n.children ?? [], out);
  }
  return out;
}

describe("q 组：查询与导出", () => {
  it("q1 进度列表单请求 SQL ≤ 4（400 目标无 N+1）", async () => {
    const r = await api("GET", `/api/objectives?cycle_id=${cycProd}`, { code: CAST.vowner });
    expectStatus(r, 200, "q1 进度列表");
    const body = r.json() as { objectives: unknown[]; count: number };
    expect(body.count, "q1 行数 = count").toBe(body.objectives.length);
    expect(body.objectives.length, "q1 生产草稿周期应有目标").toBeGreaterThan(0);

    const queries = Number(r.headers["x-okq-queries"]);
    expect(Number.isFinite(queries), "q1 缺 X-Okq-Queries 头").toBe(true);
    expect(queries, `q1 查询数 ${queries} 超预算 4（疑似 N+1）`).toBeLessThanOrEqual(4);
  });

  it("q2 目录树一次取全 + rollup/oracle 逐点一致 + CSV 导出逐字节稳定", async () => {
    // ---- 目录树：查询预算 ----
    const tree = await api("GET", `/api/tree?cycle_id=${cycProd}`, { code: CAST.vowner });
    expectStatus(tree, 200, "q2 目录树");
    const treeQueries = Number(tree.headers["x-okq-queries"]);
    expect(treeQueries, `q2 树查询数 ${treeQueries} 超预算 6（疑似逐目标 N+1）`).toBeLessThanOrEqual(6);

    const treeBody = tree.json() as { cycle_id: number; tree: TreeNode[] };
    expect(treeBody.cycle_id, "q2 cycle_id").toBe(cycProd);
    const nodes = flatten(treeBody.tree);
    expect(nodes.length, "q2 树节点数 > 0").toBeGreaterThan(0);

    // ---- 树与列表目标集合一致（可见性同规则）----
    const list = await api("GET", `/api/objectives?cycle_id=${cycProd}`, { code: CAST.vowner });
    expectStatus(list, 200, "q2 列表对照");
    const listIds = new Set(
      (list.json() as { objectives: { objective_id: number }[] }).objectives.map((o) => o.objective_id),
    );
    const treeIds = nodes.map((n) => n.objective_id);
    expect(new Set(treeIds).size, "q2 树内目标不重复").toBe(treeIds.length);
    expect(new Set(treeIds), "q2 树集合 = 列表集合").toEqual(listIds);

    // ---- rollup 与 oracle 逐点一致 ----
    const oracle = await rollupOracle(pool, cycProd);
    let mismatch = 0;
    for (const n of nodes) {
      const exp = oracle.rollup.get(n.objective_id);
      if (exp === undefined || q6str(exp) !== n.rollup) mismatch++;
    }
    expect(mismatch, "q2 rollup 与 oracle 不一致的目标数").toBe(0);

    // ---- align_weight 与库内对齐一致 ----
    const alignRows = await pool.query<{ objective_id: number; weight: number }>(
      `SELECT a.objective_id, a.weight
         FROM okrapp_objectivealignment a
         JOIN okrapp_objective o ON o.id = a.objective_id
        WHERE o.cycle_id = $1`,
      [cycProd],
    );
    const alignByChild = new Map(alignRows.rows.map((r) => [r.objective_id, r.weight]));
    for (const n of nodes) {
      const expected = alignByChild.get(n.objective_id) ?? null;
      expect(n.align_weight, `q2 align_weight ${n.objective_id}`).toBe(expected);
    }

    // ---- CSV：逐字节稳定 + 表头/行数/排序 ----
    const csv1 = await api("GET", `/api/objectives/export.csv?cycle_id=${cycProd}`, {
      code: CAST.vowner,
    });
    expectStatus(csv1, 200, "q2 CSV 第一次");
    const csv2 = await api("GET", `/api/objectives/export.csv?cycle_id=${cycProd}`, {
      code: CAST.vowner,
    });
    expectStatus(csv2, 200, "q2 CSV 第二次");
    expect(csv2.body.equals(csv1.body), "q2 CSV 两次导出应逐字节一致").toBe(true);

    const lines = csv1.text.split("\n");
    expect(lines[lines.length - 1], "q2 CSV 末行空（\\n 结尾）").toBe("");
    const header = lines[0];
    expect(header, "q2 CSV 表头").toBe(
      "objective_id,cycle_id,owner_code,title,visibility,weight_sum,kr_count,self_completion,rollup,aligned_to,align_weight",
    );
    const dataLines = lines.slice(1, -1);
    expect(dataLines.length, "q2 CSV 行数 = 列表行数").toBe(listIds.size);
    let prev = -1;
    for (const line of dataLines) {
      const id = Number(line.split(",")[0]);
      expect(id, "q2 CSV objective_id 升序").toBeGreaterThan(prev);
      prev = id;
    }
  });
});