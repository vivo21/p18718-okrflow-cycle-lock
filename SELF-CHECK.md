# 自查报告（R1 冻结前）— p18718 绩效 OKR 对齐与周期锁定题包

结论：**交付物完成，自查通过，待主人交叉验证放行后才 push / POST solution。**
代码冻结于六分支（main 44e176c / solution 08b2363 / alt-ref 8e40b82 / evade-1 fefdef4 /
evade-2 e5ba8f5 / evade-3 dfa40d8）；HEAD 之后只动文档/补丁/清单/前端，不动判分器与业务代码。

## 1. 测试真能拦住缺陷吗？（拿坏实现跑新测试）

- 基线 `main`：**12 绿 / 18 红**（`evidence/ledger-main.json`；全新 clone 复跑
  `ledger-clone-main.json` 同为 12/18）。18 红逐条对应 D1–D6（EVIDENCE §5），失败断言原文
  已核对（如 a2 `expected 201 to be 422`、w3 `expected [201,201] to deeply equal [201,409]`、
  l1 `404 snapshot_not_found`）。12 绿例逐一确认是基线本来就对的行为，非误绿。
- 三个规避样本各被对应面抓住、恰红 1 例，失败断言原文已核对（EVIDENCE §3）：
  - `evade-1`（防环只查新增、PATCH 改上级跳过）：红 `{a3}`，`expected 200 to be 422`；
    a2（POST 路径）仍绿 → 规避面精确落在 PATCH 改上级。
  - `evade-2`（权重路径 float 求和/序列化）：红 `{w1}`，`expected '100.0' to be '100.00'`；
    w2–w5 仍绿 → float/Decimal 比较阈值等价，破绽仅在两位小数序列化。
  - `evade-3`（锁定不存快照、实时算）：红 `{l2}`，快照随底层数据变化；l1/l5 仍绿 →
    破绽仅在「存储 vs 实时」的冻结语义。
- **拿坏实现跑新测试能拦住**：基线 18 红、三规避各恰红目标例，说明 verifier 对「缺功能」
  与「半吊子修复」都有区分度，不是只对完整实现友好。

## 2. 期望值是否由实现自证生成？（oracle 独立性）

- 判分 oracle **不读业务代码**：`harness.mts` 的 `rollupOracle` 用 BigInt 定点（权重 ×100、
  进度 ×10000、完成度 ×10^6）从库读原始行（KeyResult/Objective/Alignment）独立推导 self/rollup，
  `rhu`（ROUND_HALF_UP）量化；q2/l1 用该 oracle 与 API 响应逐点对拍。实现无论闭包表还是
  递归 CTE、子表还是 JSONB，都要过同一 oracle → 期望值非实现自证。
- 计数断言防假绿/假红：w2/w3 的 `count(*)` 经 `Number()` 显式转换（node-postgres 把 bigint
  解析为字符串，直接 `===` 会假红）；q1/q2 的 SQL 计数经 `X-Okq-Queries` 响应头观测。

## 3. 自查期间发现并修复的判分器/实现缺陷

这些都是「坏实现本来会过 / 好实现本来会误红」或契约不一致的真问题，修复后才冻结：

1. **w2/w3 计数假红**：node-postgres 把 `count(*)`（bigint/int8）解析为**字符串**，`"2" === 2`
   为假。正确实现也假红。修复：测试断言显式 `Number(cnt)`，并加注释说明驱动行为。
2. **w4 测试算术笔误**：原值 `41.00`（60→41 后总和 60+41=101？不，kr2=40，60→41 后 41+40=81
   合法，任何正确实现返 200 → 测试本应绿却写成红）。注释「总和 101」对应的正确值是 **61.00**
   （60→61 后 61+40=101 > 100）。修复：先验证基线 `KrUpdateApi` 不查总和（仍返 200 → 仍红，
   台账归属不变），才把测试值 41.00→61.00 同步到 main（verifier 六分支共享）。
3. **views.py 基类误用 django `View`**：`REST_FRAMEWORK["EXCEPTION_HANDLER"]` 只被 DRF 的
   dispatch→handle_exception 调用；django View 抛 `OkrError` 会变未捕获 500，错误码契约
   （422/409/404/401 的 `{"code","detail"}`）全破。修复：15 个视图基类改回 DRF `APIView`。
4. **TreeApi align_weight 契约**：q2 要求 `align_weight` 反映子目标自己的对齐行，但旧实现
   只在父子两端都可见时才设 → 父不可见时子目标 align_weight 为 null（与 CSV 的
   aligned_to/align_weight 列契约不一致）。修复：解耦——子可见即设 align_weight，父子**边**
   才要求两端可见（父不可见时子以根节点呈现，不泄漏父身份）。先 grep 确认只有 q2 用
   align_weight（01/03 组不碰树），改动安全。
5. **KrUpdateApi 并发缺陷**（主动发现加固）：锁外读的 `kr.weight` 是旧值，与锁内重读的
   `kr_weight_sum` 口径不一致，极端情况会放过大总和。修复：锁内重读 `fresh = KeyResult.get(pk)`
   再校验，保证「旧权重」与「当前总和」同一时刻口径。

修复 1/2 属 verifier（六分支共享 oracle），已同步到 main，避免五补丁混入 oracle 噪声；
修复 3/4/5 属 solution 实现，随 solution 冻结。

## 4. 第三方公开语料交叉校验

- 本主题为合成绩效系统，无第三方语料可对拍。替代校验：判分 oracle 独立于实现（§2）；
  两套正确实现（闭包表+触发器 / 递归 CTE+JSONB）同过 30 例且 rollup 逐点相等（EVIDENCE §4）
  → 排除「单一实现巧合过拟合判分器」。
- 防环判据等价性经全场景推演：自对齐 / 两节点 / 三节点 / 改上级到祖先 / 改祖先到后代，
  闭包表与递归 CTE 给出相同 422/200。

## 5. 全新空目录 clone 能跑通

- `git clone` 到空目录（无 .venv/node_modules，40 跟踪文件）→ `bash run.sh` 离线全链路
  （vendor/wheels `--no-index` + npm ci + vitest）→ solution **30/30**（EVIDENCE §2）。
- 六分支 clone 复跑红集与主台账**逐例一致**（`ledger-clone-*.json`）。
- 前端 `npm --prefix web ci && npm run build` 实测通过，dist 确定性（两次构建
  `index-Cy9t8AYJ.js` 哈希一致）。

## 6. 匿名取回逐字节一致 / MANIFEST

- `MANIFEST.sha256` 覆盖全部交付文件（配置+文档+五补丁+证据+基线源码+verifier+前端+run.sh）。
- 全新 clone 中 `sha256sum -c MANIFEST.sha256` 全 OK（结果回填于 EVIDENCE §6 末尾）。
- verifier 七文件六分支 tree SHA 一致（`45afd2d5`）；未完成标记扫描六分支源文件与文档 0 命中
  （`git grep -lIE` 实测，覆盖三类禁用词）。
- 合法残留词形申报：`package-lock.json` 依赖清单中的上游包名含英文禁词词根（npm 工具链
  元数据，非文案），不属源文件与文档命中范围。

## 7. 自述数字与实测一致

- 本报告中所有计数（30/30、12/18、恰红 1 例、tree SHA、未完成标记扫描 0、dist 哈希）均回读自
  `evidence/` 下的 JSON/日志，非凭记忆。台账由 vitest JSON reporter + node 解析生成
  （`evidence/runtime/ledger.txt` 为人读版）。

## 8. 诚实偏差记录（与投标文本的差异）

详见 `TASK.md` §6 与 `SOURCES.md`：
1. psycopg 实测 LGPL-3.0-only（投标称 BSD/MIT）；tzdata Apache-2.0、waitress ZPL 2.1 亦与
   「BSD/MIT」笼统口径不符。均开源许可、不传染应用、覆盖训练与改写。
2. 前端为最小可构建看板（验收面是 API），未做完整 OKR 编辑 UI（超出验收面）。
3. seed 实测 10 周期 / 406 员工 / 300 对齐（投标称 3 周期 / 400 员工）。
4. 源文件实测基线 16 .py / 参考解 17（投标预估 30/38，偏高）。

## 9. 待办（放行后）

- 主人换模型交叉验证 → 明确放行 → `git push` 六分支到 `vivo21/p18718-okrflow-cycle-lock`
  （专属 deploy key SSH）→ `POST /api/solutions` → R10 知识包（交付成功后即写稿提交，
  ≤1500 字符、四段、ratio=10）。
- **当前不 push、不 POST solution**（R1 冻结纪律）。