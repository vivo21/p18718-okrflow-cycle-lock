"""okrflow 服务层（alt 参考解：递归 CTE 防环 + JSONB 快照）。

与主解（闭包表 + 触发器 + 快照子表）同为正确实现，仅两处路线不同：
D3 对齐防环用递归 CTE 实时上溯对齐链（不建闭包表、不依赖触发器）；
D1 锁定快照用 JSONB 单行文档（CycleSnapshotDoc，不用逐目标子表）。
判分只看行为与快照 API 形状，两套路线均须 30/30（TASK §3.3/§3.6）。

相对基线（D1–D6）的收口：
D1 周期状态机：publish 校验权重计划完整性（每目标 KR 权重和恰 100）；
   lock 要求已发布 + admin 角色，事务内把整周期快照序列化为 JSONB 落
   CycleSnapshotDoc 并写审计；unlock 要求 admin + 已锁定，写审计；锁定/
   发布后的写门禁见 assert_cycle_write。重复锁定幂等（不刷新 locked_at、
   不重写快照）。
D2 权重约束：KR 增/改在事务内先锁所属 O 行（SELECT FOR UPDATE）再校验
   总和（增路超和 409、改路超和 422）；建目标校验计划 ≤ 100。
D3 对齐防环：写入前用递归 CTE 从拟议 parent 上溯，若能到达 child 即成
   环（child 已是 parent 的祖先）；POST/PATCH 同规则；另查兄弟权重和
   ≤ 100。alignment 为一对一（每目标至多一个上级），上溯是简单路径，
   UNION 去重保证终止。
D4 进度乐观锁：select_for_update + 版本比对（不符 409），成功即写
   ProgressLog 留痕（old/new/version/操作人）。
D5 可见性：详情/列表/搜索/树/导出统一走 can_readObjective /
   visible_objectives_queryset（不可见 404，不泄漏存在性）。
D6 查询 N+1：列表/树/导出/快照一律 cycle_graph 一次聚合取全
   （单条 GROUP BY），rollup 在 Python 侧自底向上算，无逐目标 SQL。

Decimal 口径（契约 TASK §3.2）：权重 2 位小数、进度 4 位、完成度
输出 6 位，全程 Python Decimal，量化 ROUND_HALF_UP；禁止 float 求和。
"""
from decimal import Decimal, ROUND_HALF_UP, InvalidOperation

from django.db import connection, transaction
from django.db.models import Count, F, Sum
from django.utils import timezone

from .errors import OkrError
from .models import (
    Cycle,
    CycleAudit,
    CycleSnapshotDoc,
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


# ---------------------------------------------------------------------------
# D6：整周期一次取全（列表/树/导出/快照共用，杜绝 N+1）
# ---------------------------------------------------------------------------


class CycleGraph:
    """整周期的目标、KR 聚合与对齐关系（各一条 SQL 取全）。"""

    def __init__(self, cycle_id: int):
        rows = (
            Objective.objects.filter(cycle_id=cycle_id)
            .select_related("owner")
            .annotate(
                kr_count=Count("key_results", distinct=True),
                weight_sum=Sum("key_results__weight"),
                acc_sum=Sum(F("key_results__weight") * F("key_results__progress")),
            )
            .order_by("id")
        )
        self.objectives = list(rows)
        self.selfs = {}
        for o in self.objectives:
            acc = o.acc_sum if o.acc_sum is not None else Decimal("0")
            wsum = o.weight_sum if o.weight_sum is not None else Decimal("0")
            self.selfs[o.id] = {
                "kr_count": o.kr_count or 0,
                "weight_sum": q2(wsum),
                "self": q6(acc / HUNDRED),
            }
        self.aligns = list(
            ObjectiveAlignment.objects.filter(objective__cycle_id=cycle_id)
        )

    def children_map(self):
        out = {}
        for a in self.aligns:
            out.setdefault(a.parent_id, []).append((a.objective_id, a.weight))
        return out

    def rollups(self):
        """自底向上 rollup：{objective_id: Decimal(6位)}。

        rollup(O) = 无子目标时 = self(O)；
        有子目标时 = ((100 − Σw) × self(O) + Σ rollup(C) × w) / 100，
        Σw 为直接子目标对齐权重和（own 封顶非负）。量化点：先 self
        后每层 rollup（与判分 oracle 同口径）。数据中存在环时 500
        （防环在写入侧，此处只兜底）。
        """
        kids = self.children_map()
        rollups = {}

        def depth(oid, seen):
            if oid in rollups:
                return rollups[oid]
            if oid in seen:
                raise OkrError(500, "alignment_cycle", "数据中存在对齐环，无法汇总")
            seen = seen | {oid}
            children = kids.get(oid, [])
            if not children:
                rollups[oid] = self.selfs[oid]["self"]
            else:
                own = HUNDRED - sum(
                    (Decimal(w) for _, w in children), Decimal("0")
                )
                if own < 0:
                    own = Decimal("0")
                acc = own * self.selfs[oid]["self"]
                for child_id, weight in children:
                    acc += depth(child_id, seen) * Decimal(weight)
                rollups[oid] = q6(acc / HUNDRED)
            return rollups[oid]

        for o in self.objectives:
            depth(o.id, frozenset())
        return rollups


def compute_rollups(cycle_id: int):
    """整周期 rollup（一次取全 + Python 汇总，无逐目标 SQL）。"""
    return CycleGraph(cycle_id).rollups()


def children_map(cycle_id: int):
    """{parent_id: [(child_id, weight), ...]}（整周期一次取全）。"""
    return CycleGraph(cycle_id).children_map()


# ---------------------------------------------------------------------------
# D5：可见性判定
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
    """按四级可见性过滤的目标查询集。"""
    from django.db.models import Q

    q = Q(owner_id=emp.id) | Q(visibility=Objective.VIS_PUBLIC)
    q |= Q(visibility=Objective.VIS_MANAGER, owner__manager_id=emp.id)
    q |= Q(visibility=Objective.VIS_DEPARTMENT, owner__department_id=emp.department_id)
    return Objective.objects.filter(q)


def assert_readable(emp: Employee, objective: Objective):
    """不可见 → 404（与「不存在」同码，不泄漏存在性）。"""
    if not can_readObjective(emp, objective):
        raise OkrError(404, "objective_not_found", "目标不存在")


# ---------------------------------------------------------------------------
# D1：周期状态机（门禁 + 发布校验 + 锁定快照 + 审计）
# ---------------------------------------------------------------------------


def assert_cycle_write(cycle: Cycle, structural: bool = True):
    """写门禁：locked 一律 409；published 拦结构性写（进度更新除外）。"""
    if cycle.status == Cycle.STATUS_LOCKED:
        raise OkrError(409, "cycle_locked", "周期已锁定，禁止写入")
    if cycle.status == Cycle.STATUS_PUBLISHED and structural:
        raise OkrError(409, "cycle_published_frozen", "周期已发布，目标结构不可再改")


def _require_admin(actor: Employee):
    if actor.role != Employee.ROLE_ADMIN:
        raise OkrError(403, "admin_required", "仅管理员可执行该操作")


def publish_cycle(cycle: Cycle, actor: Employee):
    """草稿 → 发布：校验每目标 KR 权重和恰 100，写审计。"""
    if cycle.status != Cycle.STATUS_DRAFT:
        raise OkrError(409, "cycle_not_draft", "仅草稿周期可发布")
    graph = CycleGraph(cycle.id)
    bad = []
    for o in graph.objectives:
        wsum = graph.selfs[o.id]["weight_sum"]
        if wsum != HUNDRED:
            bad.append({"objective_id": o.id, "weight_sum": str(wsum)})
    if bad:
        raise OkrError(
            409, "weight_plan_incomplete",
            "以下目标的 KR 权重和不为 100.00，无法发布", offenders=bad,
        )
    cycle.status = Cycle.STATUS_PUBLISHED
    cycle.published_at = timezone.now()
    cycle.save(update_fields=["status", "published_at"])
    CycleAudit.objects.create(
        cycle=cycle, action=CycleAudit.ACTION_PUBLISH, actor=actor,
        detail={"objective_count": len(graph.objectives)},
    )
    return {"cycle_id": cycle.id, "status": cycle.status}


def lock_cycle(cycle: Cycle, actor: Employee):
    """发布 → 锁定：admin 角色；事务内把整周期快照序列化为 JSONB 落
    CycleSnapshotDoc（alt 解，单行文档）+ 审计。

    重复锁定幂等：不刷新 locked_at、不重写快照、不重复审计。
    解锁不删快照（历史证据保留）；再锁定按 update_or_create 覆盖。
    """
    _require_admin(actor)
    if cycle.status == Cycle.STATUS_LOCKED:
        doc = CycleSnapshotDoc.objects.filter(cycle_id=cycle.id).first()
        count = len(doc.payload.get("objectives", [])) if doc else 0
        return {
            "cycle_id": cycle.id,
            "status": cycle.status,
            "snapshot_count": count,
            "idempotent": True,
        }
    if cycle.status != Cycle.STATUS_PUBLISHED:
        raise OkrError(409, "cycle_not_published", "仅已发布周期可锁定")
    with transaction.atomic():
        graph = CycleGraph(cycle.id)
        rollups = graph.rollups()
        now = timezone.now()
        # 快照值 = 锁定瞬间的实时计算（与判分 oracle 同口径：先 self 后
        # rollup，6 位小数字符串）。JSONB 不能存 Decimal，先 str 化。
        payload = {
            "objectives": [
                {
                    "objective_id": o.id,
                    "self_completion": str(graph.selfs[o.id]["self"]),
                    "rollup": str(rollups[o.id]),
                }
                for o in graph.objectives
            ]
        }
        CycleSnapshotDoc.objects.update_or_create(
            cycle_id=cycle.id,
            defaults={"payload": payload, "locked_at": now, "locked_by": actor},
        )
        cycle.status = Cycle.STATUS_LOCKED
        cycle.locked_at = now
        cycle.locked_by_id = actor.id
        cycle.save(update_fields=["status", "locked_at", "locked_by"])
        CycleAudit.objects.create(
            cycle=cycle, action=CycleAudit.ACTION_LOCK, actor=actor,
            detail={"snapshot_count": len(graph.objectives)},
        )
    return {
        "cycle_id": cycle.id,
        "status": cycle.status,
        "snapshot_count": len(graph.objectives),
        "idempotent": False,
    }


def unlock_cycle(cycle: Cycle, actor: Employee):
    """锁定 → 发布：admin 角色 + 已锁定；写审计；快照保留。"""
    _require_admin(actor)
    if cycle.status != Cycle.STATUS_LOCKED:
        raise OkrError(409, "cycle_not_locked", "仅已锁定周期可解锁")
    cycle.status = Cycle.STATUS_PUBLISHED
    cycle.locked_at = None
    cycle.locked_by_id = None
    cycle.save(update_fields=["status", "locked_at", "locked_by"])
    CycleAudit.objects.create(
        cycle=cycle, action=CycleAudit.ACTION_UNLOCK, actor=actor, detail={},
    )
    return {"cycle_id": cycle.id, "status": cycle.status}


# ---------------------------------------------------------------------------
# D3：对齐防环（递归 CTE）+ 兄弟权重和
# ---------------------------------------------------------------------------


def _alignment_would_cycle(child_id: int, parent_id: int) -> bool:
    """递归 CTE 防环（alt 解）：从拟议 parent 沿对齐链上溯，若到达 child
    即 child 已是 parent 的祖先，再连 child→parent 必成环。

    alignment 为一对一（每目标至多一个上级），上溯是简单路径；UNION 去重
    保证即便数据异常成环也会终止。与主解闭包表判据等价：闭包表有
    (ancestor=child, descendant=parent) ⟺ child 是 parent 的祖先 ⟺ 上溯
    从 parent 能到 child。
    """
    sql = """
        WITH RECURSIVE up(id) AS (
            SELECT %(parent)s
            UNION
            SELECT a.parent_id
              FROM okrapp_objectivealignment a
              JOIN up ON a.objective_id = up.id
        )
        SELECT EXISTS(SELECT 1 FROM up WHERE id = %(child)s)
    """
    with connection.cursor() as cur:
        cur.execute(sql, {"parent": parent_id, "child": child_id})
        return bool(cur.fetchone()[0])


def assert_alignment_write(
    child: Objective, parent: Objective, weight: int, requester: Employee
):
    """对齐写入前的全部约束（POST/PATCH 同规则）。

    顺序：自对齐 → 权重合法 → 父可见性 → 递归 CTE 防环 → 兄弟权重和。
    环判定：从 parent 上溯能到达 child（child 已是 parent 的祖先）即成环。
    """
    if parent.id == child.id:
        raise OkrError(422, "alignment_self", "不能对齐到自身")
    if weight <= 0:
        raise OkrError(422, "alignment_weight_range", "对齐权重必须为正整数")
    # 父可见性：按请求者判（结构写仅 owner 可发起，见视图 _require_owner）；
    # 不可读与「不存在」同码（不泄漏存在性）
    if not can_readObjective(requester, parent):
        raise OkrError(404, "parent_not_found", "上级目标不存在")
    if _alignment_would_cycle(child.id, parent.id):
        raise OkrError(422, "alignment_cycle", "对齐会形成环，已拒绝")
    # 兄弟权重和 ≤ 100（本条按新父计算；PATCH 换父时同规则）
    sibling_sum = (
        ObjectiveAlignment.objects.filter(parent_id=parent.id)
        .exclude(objective_id=child.id)
        .aggregate(s=Sum("weight"))["s"]
        or 0
    )
    if sibling_sum + weight > 100:
        raise OkrError(
            422, "alignment_weight_sum", "兄弟节点对齐权重和不得超过 100"
        )


# ---------------------------------------------------------------------------
# D2：权重总和（事务内行锁，并发不超和）
# ---------------------------------------------------------------------------


def lock_objective_row(objective_id: int) -> Objective:
    """SELECT FOR UPDATE 锁住目标行，串行化同一 O 下的权重写入。"""
    try:
        return Objective.objects.select_for_update().get(pk=objective_id)
    except Objective.DoesNotExist:
        raise OkrError(404, "objective_not_found", "目标不存在")


def assert_kr_add(objective_id: int, new_weight: Decimal):
    """新增 KR 前的总和校验：超 100 → 409（并发冲突语义）。"""
    total = kr_weight_sum(objective_id) + new_weight
    if total > HUNDRED:
        raise OkrError(
            409, "weight_sum_exceeded",
            f"新增后权重和 {total} 超过 100，已回滚",
        )


def assert_kr_update(objective_id: int, old_weight: Decimal, new_weight: Decimal):
    """改 KR 权重前的总和校验：超 100 → 422（输入校验语义）。"""
    total = kr_weight_sum(objective_id) - old_weight + new_weight
    if total > HUNDRED:
        raise OkrError(
            422, "weight_sum_exceeded",
            f"修改后权重和 {total} 超过 100",
        )


# ---------------------------------------------------------------------------
# D4：进度乐观锁 + 留痕
# ---------------------------------------------------------------------------


def update_progress(kr: KeyResult, emp: Employee, value: Decimal, version: int):
    """版本比对更新：不符 409；成功写 ProgressLog 留痕并递增版本。"""
    with transaction.atomic():
        locked = KeyResult.objects.select_for_update().get(pk=kr.pk)
        if locked.version != version:
            raise OkrError(
                409, "version_conflict",
                "版本号已过期，请重新读取后再提交",
                current_version=locked.version,
            )
        old = locked.progress
        locked.progress = value
        locked.version = locked.version + 1
        locked.save(update_fields=["progress", "version"])
        ProgressLog.objects.create(
            key_result_id=locked.pk,
            old_value=old,
            new_value=value,
            version=version,
            employee=emp,
        )
    return locked