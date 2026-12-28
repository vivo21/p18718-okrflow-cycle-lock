"""okrflow 服务层（初始 workspace = 带缺陷的既有模块）。

缺陷清单（TASK §2，交付时逐条对应 solution 补丁）：
D1 周期状态机缺失：publish/lock/unlock 只改状态列，不校验前置、
   不写审计、锁定不落快照。
D2 权重约束缺失：KR 新增/改权不校验总和与上限并发安全（无行锁），
   建目标时不校验权重计划完整性。
D3 对齐防环缺失：自对齐与父可见性已有基础检查，但不查祖先链
   成环（需递归查询/闭包表）、不查兄弟权重和、不校验周期状态。
D4 进度乐观锁缺失：归属检查已有，但不比对版本号、不写留痕。
D5 可见性只在页面层：API 详情/列表/搜索一律返回全部，不过滤。
D6 查询 N+1：目录树/导出/进度列表逐目标发 SQL。

Decimal 口径（契约 TASK §3.2）：权重 2 位小数、进度 4 位、完成度
输出 6 位，全程 Python Decimal，量化 ROUND_HALF_UP；禁止 float 求和。
"""
from decimal import Decimal, ROUND_HALF_UP, InvalidOperation

from django.db import transaction
from django.utils import timezone

from .errors import OkrError
from .models import (
    Cycle,
    CycleAudit,
    CycleSnapshot,
    Employee,
    KeyResult,
    Objective,
    ObjectiveAlignment,
    ProgressLog,
)

Q2 = Decimal("0.01")
Q4 = Decimal("0.0001")
Q6 = Decimal("0.000001")
HUNDRED = Decimal("100")


def q2(value: Decimal) -> Decimal:
    return value.quantize(Q2, rounding=ROUND_HALF_UP)


def q4(value: Decimal) -> Decimal:
    return value.quantize(Q4, rounding=ROUND_HALF_UP)


def q6(value: Decimal) -> Decimal:
    return value.quantize(Q6, rounding=ROUND_HALF_UP)


def dec(value) -> Decimal:
    """把 JSON 数字/字符串解析为 Decimal；非法即 422。"""
    try:
        return Decimal(str(value))
    except InvalidOperation:
        raise OkrError(422, "decimal_format", "数值格式非法")


def check_weight(value: Decimal) -> Decimal:
    """KR 权重：>0、至多 2 位小数、≤100。"""
    if value <= 0:
        raise OkrError(422, "kr_weight_range", "权重必须大于 0")
    if value != q2(value):
        raise OkrError(422, "kr_weight_format", "权重至多 2 位小数")
    if value > HUNDRED:
        raise OkrError(422, "kr_weight_range", "单条权重不得超过 100")
    return value


def check_progress(value: Decimal) -> Decimal:
    """KR 进度：[0,1]、至多 4 位小数。"""
    if value < 0 or value > 1:
        raise OkrError(422, "progress_range", "进度必须在 0 到 1 之间")
    if value != q4(value):
        raise OkrError(422, "progress_format", "进度至多 4 位小数")
    return value


def kr_weight_sum(objective_id: int) -> Decimal:
    rows = KeyResult.objects.filter(objective_id=objective_id).values_list(
        "weight", flat=True
    )
    total = Decimal("0")
    for w in rows:
        total += w
    return total


def self_completion(objective_id: int) -> Decimal:
    """目标自身完成度 = Σ(weight × progress) / 100，输出 6 位。"""
    rows = KeyResult.objects.filter(objective_id=objective_id).values_list(
        "weight", "progress"
    )
    acc = Decimal("0")
    for weight, progress in rows:
        acc += weight * progress
    return q6(acc / HUNDRED)


def children_map(cycle_id: int):
    """{parent_id: [(child_id, weight), ...]}（整周期一次取全）。"""
    rows = ObjectiveAlignment.objects.filter(
        objective__cycle_id=cycle_id
    ).values_list("parent_id", "objective_id", "weight")
    out = {}
    for parent_id, child_id, weight in rows:
        out.setdefault(parent_id, []).append((child_id, weight))
    return out


def compute_rollups(cycle_id: int):
    """整周期 rollup：{objective_id: Decimal(6位)}。

    rollup(O) = 无子目标时 = self(O)；
    有子目标时 = ((100 − Σw) × self(O) + Σ rollup(C) × w) / 100，
    其中 Σw 为子目标对齐权重和（封顶 100），C 遍历直接子目标。
    自底向上单次遍历，无递归 SQL 依赖。
    """
    objs = list(
        Objective.objects.filter(cycle_id=cycle_id).values_list("id", flat=True)
    )
    kids = children_map(cycle_id)
    selfs = {oid: self_completion(oid) for oid in objs}
    rollups = {}

    def depth(oid, seen):
        if oid in rollups:
            return rollups[oid]
        if oid in seen:
            raise OkrError(500, "alignment_cycle", "数据中存在对齐环，无法汇总")
        seen = seen | {oid}
        children = kids.get(oid, [])
        if not children:
            rollups[oid] = selfs[oid]
        else:
            own_weight = HUNDRED - sum(
                (Decimal(w) for _, w in children), Decimal("0")
            )
            if own_weight < 0:
                own_weight = Decimal("0")
            acc = own_weight * selfs[oid]
            for child_id, weight in children:
                acc += depth(child_id, seen) * Decimal(weight)
            rollups[oid] = q6(acc / HUNDRED)
        return rollups[oid]

    for oid in objs:
        depth(oid, frozenset())
    return rollups


# ---------------------------------------------------------------------------
# D5：可见性判定（基线缺陷：API 层未调用，见 views 注释）
# ---------------------------------------------------------------------------


def can_readObjective(emp: Employee, objective: Objective) -> bool:
    if objective.owner_id == emp.id:
        return True
    if objective.visibility == Objective.VIS_PUBLIC:
        return True
    if objective.visibility == Objective.VIS_MANAGER:
        manager_id = objective.owner.manager_id
        return manager_id is not None and manager_id == emp.id
    if objective.visibility == Objective.VIS_DEPARTMENT:
        return objective.owner.department_id == emp.department_id
    return False


def visible_objectives_queryset(emp: Employee):
    """按四级可见性过滤的目标查询集（基线未使用）。"""
    from django.db.models import Q

    q = Q(owner_id=emp.id) | Q(visibility=Objective.VIS_PUBLIC)
    q |= Q(visibility=Objective.VIS_MANAGER, owner__manager_id=emp.id)
    q |= Q(visibility=Objective.VIS_DEPARTMENT, owner__department_id=emp.department_id)
    return Objective.objects.filter(q)


# ---------------------------------------------------------------------------
# 周期状态机（基线缺陷 D1：无前置校验、无审计、无快照）
# ---------------------------------------------------------------------------


def publish_cycle(cycle: Cycle, actor: Employee):
    # 基线：直接置状态，不校验权重计划完整性，不写审计。
    cycle.status = Cycle.STATUS_PUBLISHED
    cycle.published_at = timezone.now()
    cycle.save(update_fields=["status", "published_at"])
    return {"cycle_id": cycle.id, "status": cycle.status}


def lock_cycle(cycle: Cycle, actor: Employee):
    # 基线：只改状态列；不落快照、不写审计、不要求已发布。
    if cycle.status == Cycle.STATUS_LOCKED:
        return {
            "cycle_id": cycle.id,
            "status": cycle.status,
            "snapshot_count": 0,
            "idempotent": True,
        }
    cycle.status = Cycle.STATUS_LOCKED
    cycle.locked_at = timezone.now()
    cycle.locked_by_id = actor.id
    cycle.save(update_fields=["status", "locked_at", "locked_by"])
    return {
        "cycle_id": cycle.id,
        "status": cycle.status,
        "snapshot_count": 0,
        "idempotent": False,
    }


def unlock_cycle(cycle: Cycle, actor: Employee):
    # 基线：不校验角色、不校验前置状态、不写审计。
    cycle.status = Cycle.STATUS_PUBLISHED
    cycle.locked_at = None
    cycle.locked_by_id = None
    cycle.save(update_fields=["status", "locked_at", "locked_by"])
    return {"cycle_id": cycle.id, "status": cycle.status}