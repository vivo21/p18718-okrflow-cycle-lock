# trajectory · 三轮开发轨迹

> 按投标 AC1 约定的三轮组织：① 读表与既有接口 ② 实现周期/权重/对齐与锁定 ③ 并发与可见性回归。
> 每轮记录「读什么、改什么、怎么验、踩了什么坑」。所有结果回读自 `evidence/`。

## 第 1 轮 · 读表与既有接口（建立判分基线）

**读什么**
- `okrapp/models.py`：Cycle / Objective / KeyResult / ObjectiveAlignment / CycleSnapshot /
  CycleAudit / ProgressLog / Employee / Department 的字段与关系。
- `okrapp/views.py` + `urls.py`：15 个端点的既有形状（哪些已实现、哪些只改状态列）。
- `okrapp/services.py` 头注释：基线六缺陷 D1–D6 的官方描述。
- 投标提案 `description` + `acceptance_criteria` 全文（R15：先读需求再写）：验收三条、
  AC1–AC5、seed 规模、12 项交付物。

**做什么**
- 搭工程骨架：Django 5.1.15 + DRF 3.16.1 + psycopg 3.3.11，PostgreSQL 17.6@5433 建 okrflow 库，
  `manage.py migrate` + `seed_demo`（SEED=20261227）。
- 写 verifier 七文件 30 例（c4/a6/w5/p4/v4/l5/q2）+ `harness.mts`（清端口 → DROP/CREATE 库 →
  migrate+seed → SEED_COUNTS 指纹校验 → spawn runserver unref → exit 钩子回收）+ `run.sh`
  （venv 离线 wheel + npm ci + vitest）。
- 跑基线台账：`main` **12 绿 / 18 红**，18 红逐条对应 D1–D6，确认判分器对「缺功能」有区分度。

**踩坑（判分器自身缺陷，修复后才冻结）**
- `count(*)` 被 node-postgres 解析为字符串 → w2/w3 假红，断言加 `Number()`。
- w4 测试值算术笔误（41.00 应为 61.00，60→61 后总和才 101>100）；先验证基线仍红、台账归属
  不变，才改值同步 main。
- 视图基类一度误用 django `View`，`OkrError` 变 500、错误码契约全破 → 改回 DRF `APIView`
  （EXCEPTION_HANDLER 依赖）。

## 第 2 轮 · 实现周期/权重/对齐与锁定（参考解 solution）

**做什么（逐缺陷收口，对应 `solution/feature.patch`）**
- **D1 周期状态机**：`publish_cycle`（草稿→发布，校验每目标 KR 权重和恰 100 + 写审计）、
  `lock_cycle`（发布→锁定，admin 角色 + 事务内落 `CycleSnapshot` 子表 + 审计；重复锁定幂等，
  不刷新 locked_at）、`unlock_cycle`（admin + 审计，不删快照）、`assert_cycle_write`
  （locked 全拦 409、published 拦结构写 409、进度更新放行）。
- **D2 权重约束**：`lock_objective_row`（SELECT FOR UPDATE 串行化同一 O 下权重写入）、
  `assert_kr_add`（新增超和 409）/ `assert_kr_update`（改权超和 422）、建目标校验计划 ≤ 100、
  单 O 最多 8 条 KR。
- **D3 对齐防环**：`ObjectiveClosure` 闭包表 + 迁移 0002 的 4 个 PG 触发器（objective 自环行、
  alignment 增/改/删链行）；`assert_alignment_write` 查「child 是否为 parent 祖先」+ 兄弟权重和
  ≤ 100 + 父可见性；POST/PATCH 同规则。
- **D4 进度乐观锁**：`update_progress`（select_for_update + 版本比对不符 409 + 写 ProgressLog 留痕）。
- 量化口径：权重 q2 / 进度 q4 / 完成度 q6，ROUND_HALF_UP，全程 Decimal。

**怎么验**
- `solution` 跑 30 例：首跑 26/30，修 4 处（基类、TreeApi align_weight 解耦、w2/w3 计数、
  w4 值）+ 加固 KrUpdateApi 并发 → **30/30**。
- TreeApi align_weight 契约修正：子可见即设 align_weight（与 CSV 列契约一致），父子**边**才
  要求两端可见（父不可见时子以根呈现，不泄漏父身份）。

**踩坑**
- KrUpdateApi 锁外读旧权重、与锁内重读的总和不一致 → 锁内重读 `fresh` 加固。
- 闭包表触发器的笛卡尔积重挂（parent 祖先 × child 子树，深度和 +1）需与判环判据
  `ancestor=child AND descendant=parent` 配套验证。

## 第 3 轮 · 并发与可见性回归（第二实现 + 规避样本 + 等价性）

**做什么**
- **D5 四级可见性**：`can_readObjective`（private/manager/department/public）+
  `visible_objectives_queryset`；详情/列表/搜索/树/导出统一过滤，不可见 404 同码不泄漏存在性；
  树集合 = 列表集合。v1–v4 回归。
- **D6 N+1 收口**：`CycleGraph`（整周期一次聚合取全：annotate Count/Sum(weight)/Sum(weight*progress)）
  + Python 侧 rollup 自底向上；q1（列表 SQL ≤ 4）、q2（树 SQL ≤ 6 + rollup 逐点 + CSV 逐字节）回归。
- **第二正确实现 alt-ref**：递归 CTE 判环（`_alignment_would_cycle`：从 parent 沿对齐链上溯，
  WITH RECURSIVE up(id)，能到 child 即成环；只走写路径，不影响 q1/q2 预算）+ JSONB 快照
  （`CycleSnapshotDoc`：lock 时 update_or_create 整周期 self/rollup 单行文档）。跑 **30/30**。
- **三个规避样本**（各恰红 1 例，AC4 区分度）：
  - evade-1：`assert_alignment_write(check_cycle=False)` PATCH 改上级跳过防环 → 恰红 a3。
  - evade-2：权重路径朴素 float 求和 + `str(round(x,2))` 序列化 → 恰红 w1（`"100.0"≠"100.00"`）。
    完成度保持 Decimal，未波及 a6/l1/l5/q2；float/Decimal 比较阈值经实测与主解等价。
  - evade-3：`lock_cycle` 不存快照、`CycleSnapshotApi` 读时实时算 → 恰红 l2（快照随数据变）。
- **等价性**：solution 与 alt-ref 同过 30 例；q2/l1 的 oracle（BigInt 定点独立推导）对拍 →
  两实现 rollup 逐点相等；防环判据全场景推演等价。

**怎么验（最终台账 + 可复现性）**
- 六分支主树台账：main 12/18、solution 30/30、alt-ref 30/30、evade-1/2/3 各恰红 1（EVIDENCE §1）。
- 全新空目录 clone → `run.sh` 离线全链路 → solution 30/30；六分支 clone 复跑红集逐例一致
  （EVIDENCE §2）。
- verifier 七文件六分支 tree SHA 一致（`45afd2d5`）；未完成标记扫描六分支 0（依赖清单包名
  合法残留词形申报见 SELF-CHECK）；MANIFEST.sha256 覆盖全交付文件。

**踩坑**
- evade-2 浮点标定：实测 float64 对干净判分数据（33.33+33.33+33.34）求和恰好 =100.0，naive
  浮点求和一个测试都不红 → 唯一可靠失败点是两位小数量化序列化（`str(round(100.0,2))="100.0"`），
  故把浮点限定在权重路径、靠序列化契约拦 w1。
- Git Bash 下 reparent/端口残留：harness 用 cleanPort 按端口清扫兜底 + `process.once("exit")` 回收。
- 判分夹具 HTTP 客户端逐请求 `connection: close`（Node fetch 默认 keep-alive，Next/Django 服务
  超时后半关闭连接会在用例间 resetDb 空闲后偶发 ECONNRESET 假红）。

## 交付物清单（12 项，对应投标 §四）

TASK.md ✓ / trajectory.md（3 轮）✓ / okrflow 初始工程（16 .py）与参考解（+1 迁移）✓ /
migrations ✓ / solution/feature.patch ✓ / verifier 七文件 30 例 ✓ / run.sh ✓ / SOURCES.md ✓ /
EVIDENCE.md ✓ / MANIFEST.sha256 ✓ / alt/fix.patch + evidence/evasion/*.patch ✓ / web/ 前端 ✓。