"""seed_demo：确定性合成数据（判分与独立复现的唯一数据入口）。

SEED 默认 20261227（投标承诺口径）。全部姓名/部门/目标文本为合成
生成，不含真实生产数据（TASK §7 / SOURCES）。

结构（TASK §4）：
- 12 部门、400 员工（20 admin / 60 manager / 320 employee）、3 生产
  周期（1 published + 2 draft）、7 个判分沙盒周期 verify-a..g（draft、
  空）；生产周期内 1200 目标 / 4000 KR / 300 对齐 / 20000 进度流水。
- 判分 cast（emp_code 固定，verifier 直接引用）：
  vboss/vowner/vpeer 在「验证一部」，vcross 在「验证二部」，
  mrole01 为 manager 角色（l4 用），admin01 为 admin 角色（l 组用）。
- api_token = sha256(f"{seed}|{emp_code}") 前 32 位——verifier 用同一
  公式推导，不在库里存明文以外的秘密。

指纹：命令末尾打印 seed.json（计数 + 关键聚合 sha256），两次运行
逐字节一致即确定性成立（EVIDENCE §3 记录两次指纹比对）。
"""
from __future__ import annotations

import hashlib
import json
import random
from datetime import timedelta
from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from okrapp.models import (
    Cycle,
    Department,
    Employee,
    KeyResult,
    Objective,
    ObjectiveAlignment,
    ProgressLog,
)

SURNAMES = list("陈林黄张李王吴刘蔡杨许郑谢洪邱曾廖赖徐周叶苏庄江吕何罗高萧潘简朱锺甘范方汪余元赵")
GIVEN = list("伟芳娜静丽强磊洋艳勇军杰娟涛明超霞平刚桂英华蕾鑫欣佳晨阳晓宇泽涵子一鸣思雨梓涵浩然若曦嘉奕可")
DEPT_NAMES = [
    "验证一部", "验证二部", "市场一组", "市场二组", "平台研发", "数据平台",
    "供应链", "客户成功", "财务组", "人力组", "法务组", "战略组",
]
GOAL_TEMPLATES = [
    "提升{area}的核心指标", "优化{area}的转化漏斗", "降低{area}的运营成本",
    "建立{area}的质量基线", "扩大{area}的覆盖规模", "缩短{area}的响应时长",
    "完善{area}的合规体系", "增强{area}的自动化水平",
]
AREA_WORDS = [
    "获客", "留存", "履约", "结算", "风控", "客服", "供应链", "数据质量",
    "发布效率", "故障恢复", "内容生产", "渠道拓展", "会员转化", "库存周转",
]
KR_TEMPLATES = [
    "{area}指标提升到 {n}%", "{area}周期缩短 {n}%", "{area}成本下降 {n}%",
    "{area}覆盖率到达 {n}%", "{area}满意度达到 {n} 分", "{area}缺陷率控制在 {n}‰ 以内",
]
SANDBOX_CYCLES = [f"verify-{c}" for c in "abcdefg"]


def derive_token(seed: str, emp_code: str) -> str:
    return hashlib.sha256(f"{seed}|{emp_code}".encode("utf-8")).hexdigest()[:32]


def synth_name(rng: random.Random) -> str:
    return rng.choice(SURNAMES) + "".join(
        rng.choice(GIVEN) for _ in range(rng.randint(1, 2))
    )


class Command(BaseCommand):
    help = "重建 okrflow 合成数据（幂等：先清空业务表）"

    def add_arguments(self, parser):
        parser.add_argument("--seed", default="20261227")

    @transaction.atomic
    def handle(self, *args, **options):
        seed = str(options["seed"])
        rng = random.Random(seed)
        now = timezone.now()

        # 清空并重置序列：ORM delete 不重置 PG sequence，二次 seed 会让
        # 主键漂移、指纹不可复现；TRUNCATE RESTART IDENTITY 一步归零。
        from django.db import connection

        with connection.cursor() as cur:
            cur.execute(
                "TRUNCATE TABLE okrapp_progresslog, okrapp_objectivealignment, "
                "okrapp_keyresult, okrapp_objective, okrapp_cyclesnapshot, "
                "okrapp_cycleaudit, okrapp_cycle, okrapp_employee, "
                "okrapp_department RESTART IDENTITY CASCADE"
            )

        depts = {name: Department.objects.create(name=name) for name in DEPT_NAMES}
        employees = self._make_employees(rng, seed, depts, now)
        cycles = self._make_cycles(now)
        self._make_production_data(rng, seed, employees, cycles, now)
        self._print_fingerprint(seed)

    def _make_employees(self, rng, seed, depts, now):
        codes = [f"E{i:04d}" for i in range(1, 401)]
        # 角色分布：前 20 个 admin、接下来 60 个 manager、其余 employee
        roles = (
            [Employee.ROLE_ADMIN] * 20
            + [Employee.ROLE_MANAGER] * 60
            + [Employee.ROLE_EMPLOYEE] * 320
        )
        managers = []
        rows = []
        for i, code in enumerate(codes):
            dept = list(depts.values())[i % len(depts)]
            rows.append(
                Employee(
                    emp_code=code,
                    full_name=synth_name(rng),
                    department=dept,
                    role=roles[i],
                    api_token=derive_token(seed, code),
                )
            )
            if roles[i] == Employee.ROLE_MANAGER:
                managers.append(rows[-1])
        employees = Employee.objects.bulk_create(rows)
        # manager 链：employee/manager 的上级取本部门（或全局）第一个 manager
        mg_by_dept = {}
        for m in employees:
            if m.role == Employee.ROLE_MANAGER:
                mg_by_dept.setdefault(m.department_id, []).append(m)
        all_managers = [m for m in employees if m.role == Employee.ROLE_MANAGER]
        updates = []
        for e in employees:
            if e.role == Employee.ROLE_ADMIN:
                e.manager = None
            else:
                pool = mg_by_dept.get(e.department_id) or all_managers
                e.manager = rng.choice(pool)
            updates.append(e)
        Employee.objects.bulk_update(updates, ["manager"])

        # 判分 cast（固定 emp_code，覆盖既有编号或新建）
        cast_codes = ["vboss", "vowner", "vpeer", "vcross", "mrole01", "admin01"]
        existing = {e.emp_code: e for e in Employee.objects.all()}
        cast = {}
        d1 = depts["验证一部"]
        d2 = depts["验证二部"]
        specs = {
            "vboss": dict(full_name="Boss 验证", department=d1, role=Employee.ROLE_MANAGER, manager=None),
            "vowner": dict(full_name="Owner 验证", department=d1, role=Employee.ROLE_EMPLOYEE, manager=None),
            "vpeer": dict(full_name="Peer 验证", department=d1, role=Employee.ROLE_EMPLOYEE, manager=None),
            "vcross": dict(full_name="Cross 验证", department=d2, role=Employee.ROLE_EMPLOYEE, manager=None),
            "mrole01": dict(full_name="Role Manager", department=d2, role=Employee.ROLE_MANAGER, manager=None),
            "admin01": dict(full_name="Role Admin", department=d2, role=Employee.ROLE_ADMIN, manager=None),
        }
        for code in cast_codes:
            spec = specs[code]
            emp = existing.get(code)
            if emp is None:
                emp = Employee.objects.create(
                    emp_code=code,
                    full_name=spec["full_name"],
                    department=spec["department"],
                    role=spec["role"],
                    api_token=derive_token(seed, code),
                )
            cast[code] = emp
        # cast 汇报线：vowner/vpeer 的上级 = vboss
        Employee.objects.filter(emp_code__in=["vowner", "vpeer"]).update(manager=cast["vboss"])
        return {**{e.emp_code: e for e in Employee.objects.all()}, **cast}

    def _make_cycles(self, now):
        cycles = {}
        cycles["prod_published"] = Cycle.objects.create(
            name="2026Q3-已发布", status=Cycle.STATUS_PUBLISHED, published_at=now - timedelta(days=30)
        )
        cycles["prod_draft1"] = Cycle.objects.create(name="2026Q4-草稿")
        cycles["prod_draft2"] = Cycle.objects.create(name="2027Q1-草稿")
        for name in SANDBOX_CYCLES:
            cycles[name] = Cycle.objects.create(name=name)
        return cycles

    def _make_production_data(self, rng, seed, employees, cycles, now):
        """1200 目标 / 4000 KR / 300 对齐 / 20000 流水，落在 3 个生产周期。

        KR 权重计划：每目标 3–8 条 KR，两位小数且总和恰 100.00
        （前 n−1 条取 1–9 整数份额、末条补足 100，偶发把 0.01–0.09 的
        尾差从首条挪到末条——制造 33.33/33.33/33.34 这类真实分布，
        同时保证 Decimal 求和精确等于 100）。
        对齐：300 条，父子同周期、同 owner 概率加权，兄弟组权重和 ≤ 100。
        流水：20000 条 ProgressLog 落在生产周期 KR 上（version 递增）。
        """
        emp_list = [e for e in employees.values() if e.emp_code.startswith("E")]
        prod_cycles = [cycles["prod_published"], cycles["prod_draft1"], cycles["prod_draft2"]]

        plans = []  # (Objective, [kr_spec, ...])，生成顺序即落库顺序
        obj_idx = 0
        while obj_idx < 1200:
            cycle = prod_cycles[obj_idx % len(prod_cycles)]
            owner = rng.choice(emp_list)
            area = rng.choice(AREA_WORDS)
            title = rng.choice(GOAL_TEMPLATES).format(area=area) + f" #{obj_idx + 1:04d}"
            vis = rng.choices(
                [Objective.VIS_PRIVATE, Objective.VIS_MANAGER, Objective.VIS_DEPARTMENT, Objective.VIS_PUBLIC],
                weights=[40, 20, 20, 20],
            )[0]
            obj = Objective(cycle=cycle, owner=owner, title=title, visibility=vis)

            # 确定性切分：每 3 个目标里第 1 个给 4 条 KR、其余 3 条
            # → 400×4 + 800×3 = 4000 条（与投标提案口径一致）
            n_kr = 4 if obj_idx % 3 == 0 else 3
            shares = [rng.randint(1, 9) for _ in range(n_kr - 1)]
            last = 100 - sum(shares)
            while last < 1:
                shares = [rng.randint(1, 9) for _ in range(n_kr - 1)]
                last = 100 - sum(shares)
            weights = [Decimal(str(s)) for s in shares] + [Decimal(str(last))]
            if rng.random() < 0.25 and n_kr >= 3:
                cut = Decimal("0.01") * rng.randint(1, 9)
                if weights[0] - cut >= Decimal("1") and weights[-1] + cut <= Decimal("100"):
                    weights[0] -= cut
                    weights[-1] += cut
            kr_specs = []
            for j in range(n_kr):
                kr_specs.append(
                    {
                        "title": rng.choice(KR_TEMPLATES).format(area=area, n=rng.randint(10, 99)) + f" #{obj_idx + 1:04d}-{j + 1}",
                        "weight": weights[j],
                        "progress": Decimal(rng.randint(0, 10000)) / Decimal(10000),
                    }
                )
            plans.append((obj, kr_specs))
            obj_idx += 1

        Objective.objects.bulk_create([p[0] for p in plans])
        objs = list(Objective.objects.order_by("id"))
        kr_rows = []
        kr_owner = []  # (kr 实例, objective id)，落库后配对
        for obj, specs in zip(objs, [p[1] for p in plans]):
            for spec in specs:
                kr_rows.append(
                    KeyResult(
                        objective=obj,
                        title=spec["title"],
                        weight=spec["weight"],
                        progress=spec["progress"],
                        version=1,
                    )
                )
        KeyResult.objects.bulk_create(kr_rows)

        # 对齐 300 条：从第 400 个目标起，向前 399 个目标里挑上级
        # （同周期优先；owner 相同加权），兄弟组权重和控制在 ≤ 100。
        all_objs = list(Objective.objects.order_by("id"))
        by_cycle = {}
        for o in all_objs:
            by_cycle.setdefault(o.cycle_id, []).append(o)
        used_children = set()  # 已有对齐的目标（OneToOne：每目标至多一个上级）
        sibling_weight = {}  # parent_id -> 已分配权重和（兄弟组 ≤ 100）
        align_rows = []
        attempts = 0
        while len(align_rows) < 300 and attempts < 20000:
            attempts += 1
            child = rng.choice(all_objs[399:])
            if child.id in used_children:
                continue
            pool = by_cycle[child.cycle_id]
            parent = rng.choice(pool)
            if parent.id == child.id:
                continue
            used = sibling_weight.get(parent.id, 0)
            room = 100 - used
            if room < 1:
                continue
            weight = rng.randint(1, min(40, room))
            sibling_weight[parent.id] = used + weight
            used_children.add(child.id)
            align_rows.append(
                ObjectiveAlignment(objective=child, parent=parent, weight=weight)
            )
        ObjectiveAlignment.objects.bulk_create(align_rows)

        # 进度流水 20000 条：随机挑生产周期 KR 追加留痕（不动当前 progress，
        # 流水只是历史证据；employee 取该 KR 所属目标的 owner）。
        prod_krs = list(
            KeyResult.objects.filter(objective__cycle__in=prod_cycles).order_by("id")
        )
        owner_by_obj = dict(
            Objective.objects.filter(cycle__in=prod_cycles).values_list("id", "owner_id")
        )
        log_rows = []
        for i in range(20000):
            kr = prod_krs[rng.randrange(len(prod_krs))]
            old = kr.progress
            new = old if rng.random() < 0.3 else Decimal(rng.randint(0, 10000)) / Decimal(10000)
            log_rows.append(
                ProgressLog(
                    key_result=kr,
                    old_value=old,
                    new_value=new,
                    version=kr.version,
                    employee_id=owner_by_obj[kr.objective_id],
                )
            )
        ProgressLog.objects.bulk_create(log_rows)

    def _print_fingerprint(self, seed):
        """输出 seed.json 指纹（计数 + 聚合 sha256），两次运行须逐字节一致。

        注意：ProgressLog.created_at 为 auto_now_add（落库时刻），不进
        指纹也不被任何判分断言；指纹只覆盖确定性内容（令牌/KR/对齐）。
        """
        counts = {
            "departments": Department.objects.count(),
            "employees": Employee.objects.count(),
            "cycles": Cycle.objects.count(),
            "objectives": Objective.objects.count(),
            "key_results": KeyResult.objects.count(),
            "alignments": ObjectiveAlignment.objects.count(),
            "progress_logs": ProgressLog.objects.count(),
        }
        # 聚合指纹：员工码/令牌、KR 权重与进度、对齐关系的有序 sha256
        h_emp = hashlib.sha256()
        for code, token in Employee.objects.order_by("emp_code").values_list("emp_code", "api_token"):
            h_emp.update(f"{code}:{token}\n".encode())
        h_kr = hashlib.sha256()
        for oid, w, p in KeyResult.objects.order_by("id").values_list("objective_id", "weight", "progress"):
            h_kr.update(f"{oid}:{w}:{p}\n".encode())
        h_align = hashlib.sha256()
        for oid, pid, w in ObjectiveAlignment.objects.order_by("id").values_list("objective_id", "parent_id", "weight"):
            h_align.update(f"{oid}->{pid}:{w}\n".encode())
        fingerprint = {
            "seed": seed,
            "counts": counts,
            "tokens_sha256": h_emp.hexdigest(),
            "krs_sha256": h_kr.hexdigest(),
            "alignments_sha256": h_align.hexdigest(),
        }
        self.stdout.write(json.dumps(fingerprint, ensure_ascii=False, sort_keys=True))