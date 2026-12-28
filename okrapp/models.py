"""okrflow 数据模型（初始 workspace 即含全部表；缺陷在服务层，见 TASK §2）。"""
from django.db import models


class Department(models.Model):
    name = models.CharField(max_length=64, unique=True)

    def __str__(self):
        return self.name


class Employee(models.Model):
    ROLE_EMPLOYEE = "employee"
    ROLE_MANAGER = "manager"
    ROLE_ADMIN = "admin"
    ROLES = [
        (ROLE_EMPLOYEE, "employee"),
        (ROLE_MANAGER, "manager"),
        (ROLE_ADMIN, "admin"),
    ]

    emp_code = models.CharField(max_length=16, unique=True)
    full_name = models.CharField(max_length=64)
    department = models.ForeignKey(
        Department, on_delete=models.PROTECT, related_name="employees"
    )
    role = models.CharField(max_length=16, choices=ROLES, default=ROLE_EMPLOYEE)
    manager = models.ForeignKey(
        "self", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="reports",
    )
    api_token = models.CharField(max_length=32, unique=True)

    def __str__(self):
        return self.emp_code


class Cycle(models.Model):
    STATUS_DRAFT = "draft"
    STATUS_PUBLISHED = "published"
    STATUS_LOCKED = "locked"
    STATUSES = [
        (STATUS_DRAFT, "draft"),
        (STATUS_PUBLISHED, "published"),
        (STATUS_LOCKED, "locked"),
    ]

    name = models.CharField(max_length=64, unique=True)
    status = models.CharField(max_length=16, choices=STATUSES, default=STATUS_DRAFT)
    published_at = models.DateTimeField(null=True, blank=True)
    locked_at = models.DateTimeField(null=True, blank=True)
    locked_by = models.ForeignKey(
        Employee, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="locked_cycles",
    )

    def __str__(self):
        return self.name


class Objective(models.Model):
    VIS_PRIVATE = "private"
    VIS_MANAGER = "manager"
    VIS_DEPARTMENT = "department"
    VIS_PUBLIC = "public"
    VISIBILITIES = [
        (VIS_PRIVATE, "private"),
        (VIS_MANAGER, "manager"),
        (VIS_DEPARTMENT, "department"),
        (VIS_PUBLIC, "public"),
    ]

    cycle = models.ForeignKey(Cycle, on_delete=models.CASCADE, related_name="objectives")
    owner = models.ForeignKey(
        Employee, on_delete=models.PROTECT, related_name="objectives"
    )
    title = models.CharField(max_length=200)
    visibility = models.CharField(
        max_length=16, choices=VISIBILITIES, default=VIS_PRIVATE
    )
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.title


class KeyResult(models.Model):
    objective = models.ForeignKey(
        Objective, on_delete=models.CASCADE, related_name="key_results"
    )
    title = models.CharField(max_length=200)
    # 权重：两位小数（33.33/33.33/33.34 是合法计划，浮点求和会判错）
    weight = models.DecimalField(max_digits=5, decimal_places=2)
    progress = models.DecimalField(max_digits=5, decimal_places=4, default=0)
    version = models.IntegerField(default=1)

    def __str__(self):
        return self.title


class ObjectiveAlignment(models.Model):
    """目标对齐：每个目标至多对齐一个上级目标（一对一），带汇总权重。"""

    objective = models.OneToOneField(
        Objective, on_delete=models.CASCADE, related_name="alignment"
    )
    parent = models.ForeignKey(
        Objective, on_delete=models.CASCADE, related_name="aligned_children"
    )
    weight = models.IntegerField(default=100)

    def __str__(self):
        return f"{self.objective_id}->{self.parent_id}"


class ProgressLog(models.Model):
    """进度变更留痕（乐观锁版本号随行走）。"""

    key_result = models.ForeignKey(
        KeyResult, on_delete=models.CASCADE, related_name="logs"
    )
    old_value = models.DecimalField(max_digits=5, decimal_places=4)
    new_value = models.DecimalField(max_digits=5, decimal_places=4)
    version = models.IntegerField()
    employee = models.ForeignKey(
        Employee, on_delete=models.PROTECT, related_name="progress_logs"
    )
    created_at = models.DateTimeField(auto_now_add=True)


class CycleSnapshot(models.Model):
    """锁定瞬间的逐目标完成度快照（主解实现；alt 解用 JSONB 列，见 TASK §3.6）。"""

    cycle = models.ForeignKey(Cycle, on_delete=models.CASCADE, related_name="snapshots")
    objective = models.ForeignKey(
        Objective, on_delete=models.CASCADE, related_name="snapshots"
    )
    self_completion = models.DecimalField(max_digits=8, decimal_places=6)
    rollup = models.DecimalField(max_digits=8, decimal_places=6)
    locked_at = models.DateTimeField()
    locked_by = models.ForeignKey(
        Employee, on_delete=models.PROTECT, related_name="snapshots"
    )

    class Meta:
        unique_together = [("cycle", "objective")]


class ObjectiveClosure(models.Model):
    """对齐关系的传递闭包（主解实现；alt 解用递归 CTE，见 TASK §3.3）。

    (ancestor_id, descendant_id, depth)：descendant 沿对齐链向上 depth
    步到达 ancestor。自环行 (o, o, 0) 标记目标自身。表由迁移 0002 的
    PG 触发器维护：objective 插入补自环行；alignment 增/改/删同步链行。
    防环判定 = 查 (ancestor=child, descendant=parent) 是否已存在。
    """

    ancestor = models.ForeignKey(
        Objective, on_delete=models.CASCADE, related_name="closure_ancestor"
    )
    descendant = models.ForeignKey(
        Objective, on_delete=models.CASCADE, related_name="closure_descendant"
    )
    depth = models.PositiveIntegerField(default=0)

    class Meta:
        unique_together = [("ancestor", "descendant")]
        indexes = [
            models.Index(fields=["ancestor", "descendant"]),
            models.Index(fields=["descendant"]),
        ]

    def __str__(self):
        return f"{self.ancestor_id}->{self.descendant_id}:{self.depth}"


class CycleAudit(models.Model):
    """周期状态变更审计（publish/lock/unlock）。"""

    ACTION_PUBLISH = "publish"
    ACTION_LOCK = "lock"
    ACTION_UNLOCK = "unlock"
    ACTIONS = [
        (ACTION_PUBLISH, "publish"),
        (ACTION_LOCK, "lock"),
        (ACTION_UNLOCK, "unlock"),
    ]

    cycle = models.ForeignKey(Cycle, on_delete=models.CASCADE, related_name="audits")
    action = models.CharField(max_length=16, choices=ACTIONS)
    actor = models.ForeignKey(
        Employee, on_delete=models.PROTECT, related_name="cycle_audits"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    detail = models.JSONField(default=dict)