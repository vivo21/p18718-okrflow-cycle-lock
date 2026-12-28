/**
 * v 组（可见性 4 例）。沙盒周期 verify-e。
 *
 * 四级可见性（TASK §3.5）：private 仅 owner；manager 仅 owner 的直属
 * 上级；department 仅同部门；public 全员。不可读一律 404（不泄漏存在
 * 性），列表与搜索同样过滤。
 *
 * cast 汇报线（seed 常量）：vowner/vpeer 在验证一部、上级 vboss；
 * vcross 在验证二部。四个目标全由 vowner 建，仅可见性不同。
 */
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import pg from "pg";
import { CAST, api, cycleIdByName, db, expectStatus, mkObjective } from "./harness.mjs";

let pool: pg.Pool;
let cycE: number;
let privId: number;
let mgrId: number;
let deptId: number;
let pubId: number;

beforeAll(async () => {
  pool = db();
  cycE = await cycleIdByName("verify-e");
  const plan = [{ weight: "100.00" }];
  const mk = async (title: string, visibility: string) => {
    const r = await mkObjective(CAST.vowner, cycE, title, plan, visibility);
    expectStatus(r, 201, `v 组建 ${title}`);
    return (r.json() as { objective_id: number }).objective_id;
  };
  privId = await mk("vis-priv-私有", "private");
  mgrId = await mk("vis-mgr-上级", "manager");
  deptId = await mk("vis-dept-部门", "department");
  pubId = await mk("vis-pub-公开", "public");
});

afterAll(async () => {
  await pool.end();
});

describe("v 组：可见性", () => {
  it("v1 本人可读私有目标；同级同事读 404", async () => {
    const owner = await api("GET", `/api/objectives/${privId}`, { code: CAST.vowner });
    expectStatus(owner, 200, "v1 本人读");

    const peer = await api("GET", `/api/objectives/${privId}`, { code: CAST.vpeer });
    expect(peer.status, "v1 同级读私有应 404").toBe(404);
  });

  it("v2 直属上级可读 manager 级目标", async () => {
    const r = await api("GET", `/api/objectives/${mgrId}`, { code: CAST.vboss });
    expectStatus(r, 200, "v2 上级读 manager 级");
  });

  it("v3 同部门可读 department 级；公开目标全员可读", async () => {
    const dept = await api("GET", `/api/objectives/${deptId}`, { code: CAST.vpeer });
    expectStatus(dept, 200, "v3 同部门读");

    const pub = await api("GET", `/api/objectives/${pubId}`, { code: CAST.vcross });
    expectStatus(pub, 200, "v3 跨部门读公开");
  });

  it("v4 列表与搜索按可见性过滤，不泄漏不可见目标", async () => {
    // vpeer 视角：可见 dept + public；priv（私有）与 mgr（上级级）不可见
    const list = await api("GET", `/api/objectives?cycle_id=${cycE}`, { code: CAST.vpeer });
    expectStatus(list, 200, "v4 列表");
    const ids = (list.json() as { objectives: { objective_id: number }[] }).objectives.map(
      (o) => o.objective_id,
    );
    expect(ids, "v4 列表含部门级").toContain(deptId);
    expect(ids, "v4 列表含公开").toContain(pubId);
    expect(ids, "v4 列表不得含私有").not.toContain(privId);
    expect(ids, "v4 列表不得含上级级").not.toContain(mgrId);

    // 搜索同样过滤：关键词命中私有目标标题时，vpeer 搜索不返回它；
    // owner 自己搜则返回（证明关键词本身有效，不是搜索坏了）。
    const peerSearch = await api(
      "GET",
      `/api/objectives?cycle_id=${cycE}&q=vis-priv`,
      { code: CAST.vpeer },
    );
    expectStatus(peerSearch, 200, "v4 搜索");
    const peerIds = (peerSearch.json() as { objectives: { objective_id: number }[] }).objectives.map(
      (o) => o.objective_id,
    );
    expect(peerIds, "v4 搜索不得命中不可见").not.toContain(privId);

    const ownerSearch = await api(
      "GET",
      `/api/objectives?cycle_id=${cycE}&q=vis-priv`,
      { code: CAST.vowner },
    );
    expectStatus(ownerSearch, 200, "v4 owner 搜索");
    const ownerIds = (ownerSearch.json() as { objectives: { objective_id: number }[] }).objectives.map(
      (o) => o.objective_id,
    );
    expect(ownerIds, "v4 owner 搜索应命中").toContain(privId);
  });
});