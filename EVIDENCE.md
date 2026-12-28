# EVIDENCE · 判分证据

> 所有数字均为实测回读，非自称。证据文件：`evidence/ledger-<branch>.json`（六分支 vitest
> JSON 台账）、`evidence/ledger-clone-<branch>.json`（全新空目录 clone 复跑）、
> `evidence/runtime/clone-bootstrap.txt`（clone 复验日志）、`evidence/runtime/ledger.txt`
> （人读台账）。环境：Python 3.13.14 / Node v22.23.4 / npm 10.9.9 / PostgreSQL 17.6
> （127.0.0.1:5433）/ vitest 2.1.8 / vite 5.4.21。

## 1. 判分台账（六分支，主树实测）

命令：`npx vitest run --config verifier/vitest.config.ts`（harness 自动重建库/灌数/起服）。

| 分支 | HEAD | total | passed | failed | 红例 |
|---|---|---|---|---|---|
| `main` | 44e176c | 30 | 12 | 18 | c2 c3 a2 a3 w2 w3 w4 p1 p2 v1 v4 l1 l2 l3 l4 l5 q1 q2 |
| `solution` | 08b2363 | 30 | **30** | 0 | — |
| `alt-ref` | 8e40b82 | 30 | **30** | 0 | — |
| `evade-1` | fefdef4 | 30 | 29 | 1 | **a3** |
| `evade-2` | e5ba8f5 | 30 | 29 | 1 | **w1** |
| `evade-3` | dfa40d8 | 30 | 29 | 1 | **l2** |

两套正确实现（solution 闭包表+触发器+快照子表 / alt-ref 递归 CTE+JSONB 快照）**同跑 30/30**。
三个规避样本各被对应面精准拦住、恰红 1 例（见 §3）。

## 2. 全新空目录 clone 复验（可复现性）

命令：`git clone <repo> <空目录>` → `bash run.sh`（solution 分支，离线 venv + npm ci + vitest）
→ 逐分支 JSON 复跑。日志：`evidence/runtime/clone-bootstrap.txt`。

```
clone HEAD=e5ba8f5  tracked files=40  has .venv? no  has node_modules? no
[run] creating venv + installing offline wheels
[run] npm ci
[run] vitest
 Test Files  5 passed (5)
      Tests  30 passed (30)
```

六分支 clone 复跑红集与主台账**逐例一致**（`evidence/ledger-clone-*.json`）：main 12/18、
solution 30/30、alt-ref 30/30、evade-1 恰红 a3、evade-2 恰红 w1、evade-3 恰红 l2。
离线全链路（vendor/wheels `--no-index` + npm ci + vitest）在无 .venv/node_modules 的全新
clone 中跑通。

## 3. 反规避区分度（AC4）：三类规避各被对应例拦住

失败断言原文取自 `evidence/ledger-evade-*.json` 的 `failureMessages`：

### evade-1 → 恰红 a3（防环只查新增、PATCH 改上级跳过）

```
AssertionError: 三节点成环（PATCH 路径）应 422: expected 200 to be 422
```

预置 oa→oold / ob→oc / oc→oa，PATCH 把 oa 上级改到 ob 闭合三节点环。规避分支的
`assert_alignment_write(check_cycle=False)` 在 PATCH 路径跳过祖先链检查 → 环被创建（200）。
a2（POST 路径成环）仍绿，证明规避面精确落在 PATCH 改上级路径。

### evade-2 → 恰红 w1（权重路径朴素 float 求和/序列化）

```
AssertionError: w1 权重和: expected '100.0' to be '100.00'
```

权重和改 `float` 累加、响应按 `str(round(total, 2))` 序列化 → `str(round(100.0, 2)) == "100.0"`
丢失两位小数契约（应为 `"100.00"`）。w2–w5 仍绿，证明 float/Decimal 比较阈值与主解等价
（101.0>100 真、100.0>100 假），规避面精确落在权重两位小数序列化。完成度路径保持 Decimal，
未波及 a6/l1/l5/q2。

### evade-3 → 恰红 l2（锁定不存快照、快照 API 读时实时算）

```
AssertionError: l2 快照应逐字节稳定: expected { cycle_id: 9, …(2) } to deeply equal { cycle_id: 9, …(2) }
```

`lock_cycle` 不写快照、`CycleSnapshotApi` 读时经 CycleGraph 实时算。锁定后底层 progress 被改
（0.4→0.9、0.31→0.51），「快照」随之变化，冻结语义被破坏。l1（锁定瞬间值==oracle）、l5
（JSON 形状）仍绿，证明规避面精确落在「存储 vs 实时」。

## 4. 两套正确实现等价性

- solution 与 alt-ref 同跑 30/30（§1）。
- **rollup 逐点一致**：q2 对两实现都断言「目录树 rollup 与库内 oracle 逐点一致」（oracle 用
  BigInt 定点从库读原始行独立推导 self/rollup，与实现解耦）；l1 断言「快照加权完成度 == 锁定
  瞬间实时计算」。两实现在同一组 seed 数据上通过相同的 oracle 对拍 → 加权完成度逐点相等。
- 判环判据等价：闭包表 `ancestor=child AND descendant=parent` 与递归 CTE「从 parent 上溯能到
  child」对 a1–a6 全场景（自对齐/两节点/三节点/改上级到祖先/改祖先到后代）给出相同 422/200。

## 5. 基线缺陷逐条对应（main 18 红 ↔ D1–D6）

失败断言原文取自 `evidence/ledger-main.json`：

| 例 | 断言原文（首行） | 对应缺陷 |
|---|---|---|
| c2 | 发布后改标题应 409: expected 200 to be 409 | D1 无写门禁 |
| c3 | 锁定后改标题应 409: expected 200 to be 409 | D1 无写门禁 |
| a2 | 两节点成环应 422: expected 201 to be 422 | D3 不查祖先链 |
| a3 | 三节点成环（PATCH 路径）应 422: expected 200 to be 422 | D3 不查祖先链 |
| w2 | 超和新增应 409: expected 201 to be 409 | D2 无总和校验 |
| w3 | w3 应恰一 201 一 409: expected [201,201] to deeply equal [201,409] | D2 无行锁（并发都成功） |
| w4 | w4 总和超限应 422: expected 200 to be 422 | D2 无总和校验 |
| p1 | p1 版本应递增: expected 1 to be 2 | D4 无版本递增 |
| p2 | p2 留痕行数: expected +0 to be 2 | D4 不写 ProgressLog |
| v1 | v1 同级读私有应 404: expected 200 to be 404 | D5 不过滤可见性 |
| v4 | v4 列表不得含私有: expected [...] to not include 1221 | D5 不过滤可见性 |
| l1 | l1 快照导出: 期望 200，实际 404 snapshot_not_found | D1 锁定不落快照 |
| l2 | l2 第一次读快照: 期望 200，实际 404 snapshot_not_found | D1 锁定不落快照 |
| l3 | l3 应写解锁审计行: expected 0 to be >= 1 | D1 不写审计 |
| l4 | l4 非 admin 解锁应 403: expected 200 to be 403 | D1 不校验角色 |
| l5 | l5 快照导出: 期望 200，实际 404 snapshot_not_found | D1 锁定不落快照 |
| q1 | Parse Error: Header overflow | D6 N+1（基线响应异常） |
| q2 | Parse Error: Header overflow | D6 N+1（基线响应异常） |

12 绿例（c1 c4 a1 a4 a5 a6 w1 w5 p3 p4 v2 v3）是基线本来就对的行为（如 c1 草稿可编辑、
a1 自对齐已有基础检查、p3 完成度范围校验、v2/v3 上级/部门可见在页面层已有部分实现），
与投标预估的基线分布一致。

## 6. MANIFEST 自检

清单覆盖：配置 + 文档（TASK/README/SOURCES/EVIDENCE/SELF-CHECK/trajectory）+ 五补丁 +
证据（12 台账 JSON + runtime）+ 基线源码（okrapp/okrflow）+ verifier 七文件 + 前端源码
（web/）+ run.sh/requirements/package* + vendor 离线 wheel。共 **72 项**（不含 MANIFEST 自身、
.git、node_modules、dist）。

**自检结论（fresh clone 实测）**：全新空目录 `git clone` 本仓库交付 main 分支后执行
`sha256sum -c MANIFEST.sha256`，结果 **72 项全部 `OK`、0 项 FAILED**（对应提交见 `git log`）。

**自检中发现并修复的一处问题（诚实记录）**：首轮 MANIFEST 校验有 1 项 FAILED——
`okrapp/migrations/0001_initial.py`。根因是该文件工作区残留 CRLF（Django 在 Windows 上重生成
迁移时按 `os.linesep` 写入了 `\r\n`），而 `.gitattributes` 声明 `* text=auto eol=lf`，提交时
git 已把 blob 规范化为 LF，故 fresh clone 出来是 LF（6943 字节），与我按工作区物理字节（CRLF，
7061 字节）算出的哈希不符。`git diff HEAD` 为空可证 blob 本身已是 LF、仅工作区伪差异。处理：
将该文件物理规范化为 LF 后重算 MANIFEST，复验 72/72 全 OK。此差异只影响 MANIFEST 字节比对，
不影响任何分支的判分结果（各分支 blob 始终是 LF）。

## 7. 投标预估偏离（诚实记录）

- **源文件数**：投标预估「初始 30 / 参考解 38 源文件」，实测基线 16 个 .py（okrapp 12 +
  okrflow 4），参考解增 1 迁移为 17。预估偏高，按实际计（见 TASK.md §6.4）。
- **seed 规模**：投标「3 周期 / 400 员工」，实测 10 周期（3 生产 + 7 沙盒）/ 406 员工 /
  300 对齐（见 TASK.md §6.3）。
- **psycopg 许可证**：投标「BSD 与 MIT」，实测 LGPL-3.0-only（见 SOURCES.md / TASK.md §6.1）。
- **前端**：投标 AC1/AC2 提及 React+Vite 与 web 构建；交付最小可构建看板，验收面是 API
  （见 TASK.md §6.2）。web `npm ci && npm run build` 实测通过、dist 确定性（两次构建
  `index-Cy9t8AYJ.js` 哈希一致）。