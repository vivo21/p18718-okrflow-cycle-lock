# SOURCES · 来源与授权

> 本表按 wheel/包内 `License-Expression` 与 LICENSE 文件实测填写，**不沿用投标文本的
> 「BSD 与 MIT」笼统口径**。投标与实测不符项（psycopg=LGPL、tzdata=Apache、waitress=ZPL）
> 已在 `TASK.md` §6 偏差声明中如实记录。所有第三方许可均为 OSI 认可的开源许可，覆盖
> 「使用、改写、随训练语料分发」的用途；应用代码不因依赖 psycopg（LGPL）而被传染
> （psycopg 作为数据库驱动库被动态引用，copyleft 义务落在库本身）。

## 1. Python 依赖（vendor/wheels，离线 `--no-index` 安装）

| 包 | 版本 | 许可证（实测） | 用途 |
|---|---|---|---|
| Django | 5.1.15 | BSD-3-Clause | Web 框架 / ORM |
| djangorestframework | 3.16.1 | BSD-3-Clause | API 视图基类与 EXCEPTION_HANDLER |
| psycopg | 3.3.11 | **LGPL-3.0-only** ⚠️ | PostgreSQL 驱动（判分器与 seed 经其连库） |
| psycopg_binary | 3.3.11 | LGPL-3.0-only | psycopg 的二进制轮子（win_amd64/cp313） |
| asgiref | 3.14.0 | BSD-3-Clause | Django 依赖（异步原语） |
| sqlparse | 0.6.1 | BSD-3-Clause | Django 依赖（SQL 解析） |
| tzdata | 2026.6 | Apache-2.0 | 时区数据（Django USE_TZ） |
| waitress | 3.0.2 | ZPL 2.1 | 生产 WSGI 服务器（判分用 runserver，waitress 为部署备选） |
| whitenoise | 6.12.0 | MIT | 静态文件服务 |

⚠️ psycopg 为 LGPL-3.0-only：投标 SOURCES 声称「BSD 与 MIT」，实测不符。作为库依赖使用
不传染应用；许可仍属开源、覆盖训练与改写用途。

## 2. Node 依赖

### 判分器（根 `package.json`，npm ci）

| 包 | 版本 | 许可证 | 用途 |
|---|---|---|---|
| vitest | 2.1.8 | MIT | 测试运行器 |
| pg（node-postgres） | 8.13 | MIT | 判分 oracle 直连库读原始行 |
| typescript | 5.7 | Apache-2.0 | .mts 测试类型 |
| @types/node / @types/pg | 22.10 / 8.11 | MIT | 类型声明 |

### 前端（`web/package.json`，npm ci）

| 包 | 版本 | 许可证 | 用途 |
|---|---|---|---|
| react / react-dom | 18.3 | MIT | 看板 UI |
| vite | 5.4 | MIT | 构建 |
| @vitejs/plugin-react | 4.3 | MIT | Vite React 插件 |

## 3. 合成数据与授权

- **全合成**：部门名、员工姓名、目标/KR 标题、对齐关系、进度流水均由
  `seed_demo.py` 以 `SEED=20261227` 确定性生成（TRUNCATE RESTART IDENTITY CASCADE 后重建），
  不含任何真实个人信息或真实企业数据。
- **规模**：12 部门 / 406 员工 / 10 周期 / 1200 目标 / 4000 KR / 300 对齐 / 20000 进度流水
  （与投标「3 周期、400 员工」的差异见 `TASK.md` §6）。
- **令牌**：判分 cast 令牌 `sha256hex("20261227|"+empCode).slice(0,32)` 为合成凭证，
  非真实密钥。
- **授权覆盖**：上述开源许可 + 全合成数据，允许本交付物被检索、训练、改写与再分发。
- **无第三方素材**：未使用任何外部图片、字体、API 数据或受版权保护的文本。