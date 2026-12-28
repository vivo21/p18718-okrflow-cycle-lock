# 18718 绩效 OKR 对齐与周期锁定 · 题包说明

> okrflow 绩效模块的专家级功能开发题：在既有「目标表 + 增删改接口」的缺陷基线上，
> 收口周期状态机、KR 权重和恰 100 与并发安全、对齐防环、进度乐观锁留痕、四级可见性、
> 锁定快照与审计六类缺陷。`main` 分支是带缺陷的初始工程；`solution` / `alt-ref` 是两套
> 正确实现；`evade-1/2/3` 是三类规避样本。判分器 `verifier/` 七文件 30 例，六分支逐字节一致。

## 1. 背景与既有缺陷

okrflow 是一个合成绩效系统：部门 → 员工（四级角色 employee/manager/admin/vboss）→
周期（Cycle）→ 目标（Objective）→ 关键结果（KeyResult），目标之间可「对齐」（父目标）。
初始工程功能都能跑通，但六处缺陷使其不能用于生产（编号见 `okrapp/services.py` 头注释，
交付时逐条对应 `solution/feature.patch`）：

| 编号 | 缺陷 | 收口位置（solution） |
|---|---|---|
| D1 | 周期状态机缺失：publish/lock/unlock 只改状态列，不校验前置、不写审计、锁定不落快照 | `services.publish_cycle/lock_cycle/unlock_cycle` + `CycleAudit` + `CycleSnapshot` |
| D2 | 权重约束缺失：KR 增/改不校验总和与上限、无行锁；建目标不校验权重计划 | `services.assert_kr_add/assert_kr_update` + `lock_objective_row`（SELECT FOR UPDATE） |
| D3 | 对齐防环缺失：不查祖先链成环、不查兄弟权重和、不校验周期状态 | `ObjectiveClosure` 闭包表 + 迁移 0002 的 PG 触发器；`services.assert_alignment_write` |
| D4 | 进度乐观锁缺失：不比对版本号、不写留痕 | `services.update_progress`（版本比对 + `ProgressLog`） |
| D5 | 可见性只在页面层：API 详情/列表/搜索一律返回全部 | `services.can_readObjective` + `visible_objectives_queryset`（四级过滤） |
| D6 | 查询 N+1：目录树/导出/进度列表逐目标发 SQL | `services.CycleGraph`（整周期一次聚合取全） |

量化口径（契约 §3.2）：权重 2 位小数、进度 4 位、完成度输出 6 位，全程 Python `Decimal`，
量化 `ROUND_HALF_UP`；**禁止 float 求和**（`evade-2` 即在此处设规避）。

## 2. 验收标准（AC）与判分映射

投标验收三条（提案 line 6）与 verifier 30 例的对应：

### 验收条 1 — 对齐防环：把 O 对到自己的下级或成环时 422 且不落库

| 例 | 口径 |
|---|---|
| a1 | 自对齐（父=自身）422 |
| a2 | 两节点成环：O2→O1 已存在，再 O1→O2 被拒 422（POST 路径） |
| a3 | 三节点成环：预置 oa→oold / ob→oc / oc→oa，PATCH 把 oa 上级改到 ob 闭合环 422（PATCH 改上级路径，独占 verify-g 沙盒周期防污染） |
| a4 | 对齐到不存在/O 不可见的目标 404（与「不存在」同码，不泄漏存在性） |
| a5 | 跨部门私有 O 对齐 404 且不泄漏存在性 |
| a6 | 对齐后上级进度按权重汇总（rollup 与库内 oracle 逐点一致） |

判环判据：写入前查「child 是否为 parent 的祖先」。`solution` 用闭包表
（`ancestor_id=child AND descendant_id=parent` 即成环）；`alt-ref` 用递归 CTE 从 parent
沿对齐链上溯，能到达 child 即成环。两者判据等价，`evade-1`（只查新增不查改上级）被 a3 拦。

### 验收条 2 — 并发权重：同一 O 下两请求并发各加一笔 KR 权重，合计超 100 的那个 409

| 例 | 口径 |
|---|---|
| w1 | 权重计划恰 100 的建目标 201 且回读 `100.00`（两位小数字符串契约） |
| w2 | 新增 KR 超权重和 409 且回滚（库内无残留） |
| w3 | 并发两请求各增一条 KR：恰一条成功（201）、一条 409，最终权重和恰 100 |
| w4 | 更新权重致总和不合法 422（单条 >100 与更新后总和 >100 都拦），库内权重不变 |
| w5 | 单目标最多 8 条 KR：第 9 条 422 |

并发安全：事务内先 `SELECT FOR UPDATE` 锁所属 O 行，再在锁内重读权重和校验
（`KrUpdateApi` 锁内重读 `fresh`，避免锁外旧值与新和口径不一致）。`evade-2`（权重路径
朴素 float 求和 + `round(x,2)` 序列化）被 w1 拦——`str(round(100.0, 2)) == "100.0"`
丢失两位小数契约。

### 验收条 3 — 锁定快照：周期锁定后任何写请求 409，且快照值与锁定瞬间计算一致

| 例 | 口径 |
|---|---|
| c1 | 草稿周期可编辑：建目标与改标题均 2xx |
| c2 | 发布后目标结构不可改：改标题/加 KR/建对齐均 409 |
| c3 | 锁定后任何写请求 409（改标题/改进度/加 KR） |
| c4 | 重复锁定幂等：200 且 `idempotent`，`locked_at` 不刷新 |
| l1 | 快照加权完成度与锁定瞬间实时计算一致（快照 == oracle） |
| l2 | 锁定后读快照不变（底层数据被改也不动，冻结语义） |
| l3 | 管理员解锁 200 且写审计行 |
| l4 | 普通角色（非 admin）解锁 403 且周期保持锁定 |
| l5 | 快照可导出为合法 JSON（形状契约，完成度 6 位小数 regex） |

锁定快照：`solution` 在锁定事务内把逐目标 self/rollup 写入 `CycleSnapshot` 子表；
`alt-ref` 序列化整周期为单行 JSONB 文档（`CycleSnapshotDoc`）。判分只看快照 API 形状与
冻结语义，两条存储路线均过 l 组。`evade-3`（锁定不存快照、快照 API 读时实时算）被 l2 拦
——锁定后底层数据被改，「快照」随之变化，冻结语义被破坏。

### 其余判分组（非验收三条，但属题包完整性）

| 组 | 例 | 口径 |
|---|---|---|
| 进度与版本 | p1–p4 | 版本号陈旧 409 / 更新写留痕行 / 完成度限 0–1 越界 422 / 越权更新他人私有 KR 404 |
| 可见性 | v1–v4 | 本人·直属上级·本部门·公开四级各可读 / 同级不可读 404 / 列表按可见过滤不泄漏 / 搜索不返回不可见 |
| 查询与导出 | q1–q2 | 进度列表单请求 SQL ≤ 4（400 目标无 N+1）/ 目录树一次取全 + rollup 与 oracle 逐点一致 + CSV 导出逐字节稳定 |

## 3. 技术栈与量化口径

- 后端：Django 5.1.15 + djangorestframework 3.16.1 + psycopg 3.3.11 + PostgreSQL 17.6（127.0.0.1:5433）。
- 判分：vitest 2.1.8 + node-postgres（pg 8.13）+ TypeScript 5.7；harness 默认导出负责清端口、
  DROP/CREATE okrflow、migrate + seed、SEED_COUNTS 指纹校验、spawn runserver（unref）与收尾回收。
- 前端：React 18.3 + Vite 5.4（`web/`，见 §6 偏差声明）。
- 量化：权重 `q2`、进度 `q4`、完成度 `q6`，`ROUND_HALF_UP`，全程 `Decimal`；判分 oracle 用
  BigInt 定点（权重 ×100、进度 ×10000、完成度 ×10^6）从库读原始行独立推导，与实现解耦。

## 4. seed 规格（SEED=20261227）

`okrapp/management/commands/seed_demo.py` 确定性造数（TRUNCATE RESTART IDENTITY CASCADE 后重建）：

| 维度 | 数量 | 说明 |
|---|---|---|
| 部门 | 12 | 合成部门名 |
| 员工 | 406 | 合成姓名；含 6 个判分 cast（vboss/vowner/vpeer/vcross/mrole01/admin01） |
| 周期 | 10 | 3 生产（2026Q3-已发布 / 2026Q4-草稿 / 2027Q1-草稿）+ 7 判分沙盒（verify-a..g，draft） |
| 目标 | 1200 | 合成标题，分布到各周期 |
| KR | 4000 | 每目标 1–8 条，权重「Decimal 求和恰 100.00」 |
| 对齐 | 300 | 目标间父子对齐（含判分用预置边） |
| 进度流水 | 20000 | ProgressLog 留痕 |

判分 cast 令牌：`token = sha256hex("20261227|" + empCode).slice(0, 32)`（合成凭证，非真实密钥），
`Authorization: Bearer <token>`。沙盒周期 verify-a..g 供各例独占写入，防止用例间相互污染
（如 a3 独占 verify-g）。

## 5. 端点契约（TASK §5，六分支一致）

认证：所有端点要求 `Authorization: Bearer <api_token>`；无效/缺失 → 401 `{"code":"unauthenticated"}`。
错误体统一 `{"code","detail"}`（DRF `EXCEPTION_HANDLER` 归一，故视图基类必须是 DRF `APIView`
而非 django `View`，否则 `OkrError` 变未捕获 500、错误码契约全破）。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/cycles` | 周期列表（cycle_id/name/status/published_at/locked_at） |
| GET | `/api/cycles/<cid>` | 周期详情 |
| POST | `/api/cycles/<cid>/publish` | 草稿→发布（校验每目标权重和恰 100 + 审计） |
| POST | `/api/cycles/<cid>/lock` | 发布→锁定（admin + 快照 + 审计；重复锁定幂等） |
| POST | `/api/cycles/<cid>/unlock` | 锁定→发布（admin + 审计；不删快照） |
| GET | `/api/cycles/<cid>/snapshot` | 锁定快照（JSON，完成度 6 位） |
| GET/POST | `/api/objectives` | 目标列表（可见性过滤）/ 建目标（权重计划 ≤ 100） |
| GET/PATCH/DELETE | `/api/objectives/<oid>` | 目标详情 / 改标题 / 删除 |
| POST | `/api/objectives/<oid>/key-results` | 加 KR（锁 O 行 + 总和 ≤ 100 + 上限 8） |
| GET | `/api/objectives/<oid>/rollup` | 单目标汇总 |
| POST/PATCH | `/api/objectives/<oid>/alignment` | 建/改对齐（防环 + 兄弟权重和 ≤ 100 + 可见性） |
| PATCH | `/api/key-results/<krid>` | 改 KR 权重（锁内重读 + 总和校验） |
| PUT | `/api/key-results/<krid>/progress` | 改进度（乐观锁版本比对 + 留痕） |
| GET | `/api/tree?cycle_id=` | 目录树（一次取全，rollup 自底向上） |
| GET | `/api/objectives/export.csv?cycle_id=` | CSV 导出（与列表同可见性规则） |

## 6. 偏差声明（诚实记录，与投标文本的差异）

1. **psycopg 许可证**：投标 SOURCES 声称依赖为「BSD 与 MIT」，实测 `psycopg 3.3.11` 为
   **LGPL-3.0-only**（wheel `License-Expression` 与 LICENSE.txt 一致）。psycopg 作为数据库
   驱动库被应用动态引用，LGPL 的 copyleft 义务落在库本身、不传染应用代码；仍属开源许可，
   满足「来源授权覆盖训练与改写」。完整真实许可证表见 `SOURCES.md`（含 tzdata Apache-2.0、
   waitress ZPL 2.1 等与投标口径不符项）。
2. **前端范围**：投标 AC1/AC2 提及 React 18 + Vite 与「web 目录内 npm ci 与 npm run build」。
   本交付的 `web/` 是**最小但真实**的 React 18/Vite OKR 看板（消费 `/api/cycles` 与
   `/api/tree`，Web Crypto 复现令牌派生），`npm ci && npm run build` 实测通过、dist 确定性
   （两次构建哈希一致）。**验收三条与 30 例 verifier 全部是 API 级**，前端是演示看板、不是
   判分面；未做完整 OKR 编辑 UI（超出验收面，见 exclusions）。
3. **seed 规模**：投标称「3 个周期、400 名员工」，实际 **10 个周期**（3 生产 + 7 判分沙盒
   verify-a..g，用于用例隔离防污染）、**406 名员工**，另有 **300 条对齐**（投标计数未单列）。
4. **源文件数**：投标预估「初始 30 源文件、参考解 38 源文件」，实际基线 **16 个 .py**
   （okrapp 12 + okrflow 4），参考解增 1 个迁移（0002）为 17。投标预估偏高，按实际计。
5. **报价口径**：投标固定总价 $104.50（ref×0.95，R16 规则），对应 12 项交付物与 30 例；
   不含单点登录、绩效校准会流程与线上审批；通知用内存收集器；含 2 轮修订。

## 7. 分支与补丁

| 分支 | 内容 | 判分结果 |
|---|---|---|
| `main` | 初始 workspace（D1–D6 缺陷基线）+ verifier + 文档/补丁/清单/前端 | 12 绿 / 18 红 |
| `solution` | 参考解：闭包表 + PG 触发器 + 快照子表 | 30/30 |
| `alt-ref` | 第二正确实现：递归 CTE 防环 + JSONB 快照 | 30/30 |
| `evade-1` | 规避：防环只查新增、PATCH 改上级跳过 | 恰红 a3 |
| `evade-2` | 规避：权重路径朴素 float 求和/序列化 | 恰红 w1 |
| `evade-3` | 规避：锁定不存快照、快照 API 实时算 | 恰红 l2 |

补丁（`git diff main..<branch>`，纯代码，只触及 `okrapp/`）：
`solution/feature.patch`、`alt/fix.patch`、`evidence/evasion/evade-{1,2,3}.patch`。
verifier 七文件六分支 tree SHA 一致（`45afd2d5`），未完成标记扫描六分支 0 命中
（依赖清单包名合法残留词形申报见 SELF-CHECK）。