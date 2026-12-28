【18718 绩效 OKR 对齐与周期锁定】delivering / 2026-12-28

Django 5.1 + DRF + PostgreSQL 17.6 的绩效 OKR 模块题包：周期状态机、KR 权重和恰 100 与
并发安全、对齐防环、进度乐观锁留痕、四级可见性、锁定快照与审计。`main` 是带六类缺陷
（D1–D6）的初始工程；`solution`（闭包表 + 触发器 + 快照子表）与 `alt-ref`（递归 CTE +
JSONB 快照）是两套正确实现，同跑 30/30；`evade-1/2/3` 是三类规避样本，各被对应例精准拦住。

任务说明、验收口径、偏差声明与证据以 `main` 分支的 `TASK.md`、`EVIDENCE.md` 为准；
`main` 上另有五补丁（`solution/feature.patch`、`alt/fix.patch`、`evidence/evasion/*.patch`）
与 `MANIFEST.sha256`。其余分支只带同一份代码树与逐字节一致的 `verifier/`
（tree SHA `45afd2d5`，未完成标记扫描 0 命中；依赖清单包名合法残留词形申报见 SELF-CHECK）。

## 分支一览

| 分支 | 内容 | 判分 |
|---|---|---|
| `main` | 初始 workspace（D1–D6 缺陷基线）+ 任务说明/证据/补丁/清单/前端 | 12 绿 / 18 红 |
| `solution` | 参考解：`ObjectiveClosure` 闭包表 + 迁移 0002 触发器 + `CycleSnapshot` 子表 | 30/30 |
| `alt-ref` | 第二正确实现：递归 CTE 判环 + `CycleSnapshotDoc` JSONB 快照 | 30/30 |
| `evade-1` | 规避：防环只查新增、PATCH 改上级跳过 → 恰红 a3 | 29 绿 / 1 红 |
| `evade-2` | 规避：权重路径朴素 float 求和/序列化 → 恰红 w1 | 29 绿 / 1 红 |
| `evade-3` | 规避：锁定不存快照、快照 API 实时算 → 恰红 l2 | 29 绿 / 1 红 |

## 本机启动

已验证环境：Python 3.13.14、Node v22.23.4、npm 10.9.9、PostgreSQL 17.6
（127.0.0.1:5433，用户 postgres / 口令 clawhunt123）。连接参数可用 `PGHOST`/`PGPORT`/
`PGUSER`/`PGPASSWORD`/`PGDATABASE` 覆盖。

```bash
bash run.sh          # 判分入口：venv 离线装 wheel + npm ci + vitest 30 例（见下）
```

手动分步（与 run.sh 等价）：

```bash
python -m venv .venv
.venv/Scripts/python -m pip install --no-index --find-links vendor/wheels -r requirements.txt
createdb -h 127.0.0.1 -p 5433 -U postgres okrflow     # 可省略：harness 会 DROP/CREATE
.venv/Scripts/python manage.py migrate
.venv/Scripts/python manage.py seed_demo              # SEED=20261227 确定性造数
.venv/Scripts/python manage.py runserver 0.0.0.0:8214
```

前端（可选，演示看板；验收面是 API）：

```bash
npm --prefix web ci
npm --prefix web run build    # 产物 web/dist；开发时 npm --prefix web run dev（/api 代理到 8214）
```

## 运行判分器

```bash
bash run.sh
```

判分器自带空库重建、迁移、灌数（SEED_COUNTS 指纹校验）、起服（8214）与收尾清进程，
全程无人值守；只要求 PostgreSQL 在 127.0.0.1:5433 且 8214 端口空闲。5 个测试文件共 30 例
（c 状态 4 / a 对齐 6 / w 权重 5 / p 进度 4 / v 可见性 4 / l 锁定 5 / q 查询 2），
分组与逐例口径见 `TASK.md` §2。

## 目录

- `okrapp/`：业务应用——`models.py`（Cycle/Objective/KeyResult/Alignment/Snapshot/Audit/ProgressLog）、
  `services.py`（状态机/权重/防环/可见性/快照/CycleGraph）、`views.py`（15 个 DRF APIView）、
  `auth.py`（Bearer 令牌）、`errors.py`（统一错误体）、`management/commands/seed_demo.py`（造数）
- `okrflow/`：Django 项目壳（settings/urls/wsgi）
- `verifier/`：`harness.mts`（编排 + oracle）、`vitest.config.ts`、5 个测试文件（30 例）
- `vendor/wheels/`：离线 Python 依赖（Django/DRF/psycopg 等 9 个 wheel，`--no-index` 安装）
- `web/`：React 18 + Vite 最小看板（消费 /api/cycles 与 /api/tree）
- `solution/`、`alt/`、`evidence/`：补丁与判分证据（台账 JSON、clone 复验、规避补丁）