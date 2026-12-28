"""okrflow API 视图（evade-2 规避分支：权重路径朴素 float 求和/序列化）。

规避点：建目标计划总和、KR 权重和聚合、回读序列化均走 float round(2)
（str(round(100.0, 2)) == "100.0"，丢两位小数契约格式）。防环/快照/
进度/可见性/查询与主解一致。恰红 1 例（w1），其余 29 例绿。

端点契约见 TASK §5。相对基线的收口（缺陷编号见 TASK §2）：
- 写门禁：locked 一律 409；published 拦结构性写（进度更新放行），
  统一走 services.assert_cycle_write；
- 可见性（D5）：详情/列表/搜索/树/导出按 can_readObjective /
  visible_objectives_queryset 过滤，不可见 404 不泄漏存在性；
- 权重（D2）：KR 增路超和 409、改路超和 422，事务内行锁串行化；
- 防环（D3）：对齐 POST/PATCH 同走 services.assert_alignment_write
  （闭包表 + 兄弟权重和）；
- 进度（D4）：services.update_progress 版本比对 + 留痕；
- 查询（D6）：列表/树/导出/快照经 CycleGraph 一次聚合取全。
所有错误经 okrapp.errors.okr_exception_handler 归一为 {"code","detail"}。
"""
import csv
import io
import json
from decimal import Decimal

from django.db import transaction
from django.http import HttpResponse, JsonResponse
# 必须用 APIView：错误体归一靠 REST_FRAMEWORK["EXCEPTION_HANDLER"]，
# 该处理器只被 DRF 的 dispatch→handle_exception 调用；django View 抛
# OkrError 会变成未捕获异常（500），错误码契约全破。
from rest_framework.views import APIView

from . import services
from .auth import require_employee
from .errors import OkrError
from .models import (
    Cycle,
    CycleSnapshot,
    KeyResult,
    Objective,
    ObjectiveAlignment,
)


def _body(request):
    if not request.body:
        return {}
    try:
        data = json.loads(request.body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise OkrError(400, "invalid_json", "请求体必须是 JSON")
    if not isinstance(data, dict):
        raise OkrError(400, "invalid_json", "请求体必须是 JSON 对象")
    return data


def _get_cycle(cid) -> Cycle:
    try:
        return Cycle.objects.get(pk=cid)
    except (Cycle.DoesNotExist, ValueError):
        raise OkrError(404, "cycle_not_found", "周期不存在")


def _get_objective(oid) -> Objective:
    try:
        return Objective.objects.select_related("owner", "cycle").get(pk=oid)
    except (Objective.DoesNotExist, ValueError):
        raise OkrError(404, "objective_not_found", "目标不存在")


def _get_kr(krid) -> KeyResult:
    try:
        return KeyResult.objects.select_related(
            "objective__owner", "objective__cycle"
        ).get(pk=krid)
    except (KeyResult.DoesNotExist, ValueError):
        raise OkrError(404, "key_result_not_found", "KR 不存在")


def _require_owner(emp, objective):
    """结构写权限：不可见 → 404（不泄漏存在性）；可见非 owner → 403。"""
    services.assert_readable(emp, objective)
    if objective.owner_id != emp.id:
        raise OkrError(403, "forbidden", "只有目标所有者可以修改结构")


# ---------------------------------------------------------------------------
# 周期
# ---------------------------------------------------------------------------


class CycleListApi(APIView):
    def get(self, request):
        emp, err = require_employee(request)
        if err:
            return err
        cycles = [
            {
                "cycle_id": c.id,
                "name": c.name,
                "status": c.status,
                "published_at": c.published_at.isoformat() if c.published_at else None,
                "locked_at": c.locked_at.isoformat() if c.locked_at else None,
            }
            for c in Cycle.objects.order_by("id")
        ]
        return JsonResponse({"cycles": cycles})


class CycleDetailApi(APIView):
    def get(self, request, cid):
        emp, err = require_employee(request)
        if err:
            return err
        cycle = _get_cycle(cid)
        return JsonResponse(
            {
                "cycle_id": cycle.id,
                "name": cycle.name,
                "status": cycle.status,
                "published_at": cycle.published_at.isoformat() if cycle.published_at else None,
                "locked_at": cycle.locked_at.isoformat() if cycle.locked_at else None,
            }
        )


class CyclePublishApi(APIView):
    def post(self, request, cid):
        emp, err = require_employee(request)
        if err:
            return err
        cycle = _get_cycle(cid)
        return JsonResponse(services.publish_cycle(cycle, emp))


class CycleLockApi(APIView):
    def post(self, request, cid):
        emp, err = require_employee(request)
        if err:
            return err
        cycle = _get_cycle(cid)
        return JsonResponse(services.lock_cycle(cycle, emp))


class CycleUnlockApi(APIView):
    def post(self, request, cid):
        emp, err = require_employee(request)
        if err:
            return err
        cycle = _get_cycle(cid)
        return JsonResponse(services.unlock_cycle(cycle, emp))


class CycleSnapshotApi(APIView):
    def get(self, request, cid):
        emp, err = require_employee(request)
        if err:
            return err
        cycle = _get_cycle(cid)
        snaps = CycleSnapshot.objects.filter(cycle_id=cycle.id).order_by("objective_id")
        if not snaps.exists():
            raise OkrError(404, "snapshot_not_found", "该周期没有锁定快照")
        payload = {
            "cycle_id": cycle.id,
            "locked_at": cycle.locked_at.isoformat() if cycle.locked_at else None,
            "objectives": [
                {
                    "objective_id": s.objective_id,
                    "self_completion": str(s.self_completion.quantize(Decimal("0.000001"))),
                    "rollup": str(s.rollup.quantize(Decimal("0.000001"))),
                }
                for s in snaps
            ],
        }
        body = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return HttpResponse(body, content_type="application/json; charset=utf-8")


# ---------------------------------------------------------------------------
# 目标与 KR
# ---------------------------------------------------------------------------


class ObjectiveListApi(APIView):
    def get(self, request):
        emp, err = require_employee(request)
        if err:
            return err
        cycle_id = request.GET.get("cycle_id")
        keyword = request.GET.get("q", "").strip()
        # D6 收口：CycleGraph 一次聚合取全（目标+KR 聚合一条 SQL），
        # 可见性与关键词在 Python 侧过滤，无逐目标 SQL。
        if not cycle_id:
            raise OkrError(422, "cycle_id_required", "缺少 cycle_id")
        graph = services.CycleGraph(int(cycle_id))
        items = []
        for obj in graph.objectives:
            if not services.can_readObjective(emp, obj):
                continue
            if keyword and keyword.lower() not in obj.title.lower():
                continue
            agg = graph.selfs[obj.id]
            items.append(
                {
                    "objective_id": obj.id,
                    "cycle_id": obj.cycle_id,
                    "owner_id": obj.owner_id,
                    "title": obj.title,
                    "visibility": obj.visibility,
                    "weight_sum": str(agg["weight_sum"]),
                    "kr_count": agg["kr_count"],
                    "self_completion": str(agg["self"]),
                }
            )
        return JsonResponse({"objectives": items, "count": len(items)})

    def post(self, request):
        emp, err = require_employee(request)
        if err:
            return err
        data = _body(request)
        cycle = _get_cycle(data.get("cycle_id"))
        # 建目标是结构性写：published/locked 一律 409
        services.assert_cycle_write(cycle, structural=True)
        title = (data.get("title") or "").strip()
        if not title:
            raise OkrError(422, "title_required", "标题不能为空")
        visibility = data.get("visibility", Objective.VIS_PRIVATE)
        if visibility not in dict(Objective.VISIBILITIES):
            raise OkrError(422, "visibility_invalid", "可见性级别非法")
        krs = data.get("key_results") or []
        if not isinstance(krs, list) or not krs:
            raise OkrError(422, "kr_required", "至少需要一条 KR")
        if len(krs) > 8:
            raise OkrError(422, "kr_limit", "单个目标最多 8 条 KR")
        weights = []
        for kr in krs:
            w = services.dec(kr.get("weight"))
            services.check_weight(w)
            weights.append(w)
        # D2 收口：建目标即校验权重计划 ≤ 100（发布时再校验恰 100）
        # 【evade-2 规避点】计划总和用朴素 float 累加、响应按 round(2) 序列化
        # （str(round(100.0, 2)) == "100.0"，丢两位小数契约）。DB 仍存 Decimal，
        # 比较语义与主解一致（float/Decimal 数值比较对干净值无损）。
        total = sum((float(w) for w in weights), 0.0)
        if total > services.HUNDRED:
            raise OkrError(422, "weight_sum_exceeded", f"权重计划总和 {total} 超过 100")
        with transaction.atomic():
            obj = Objective.objects.create(
                cycle=cycle, owner=emp, title=title, visibility=visibility
            )
            for kr, w in zip(krs, weights):
                progress = services.dec(kr.get("progress", 0))
                services.check_progress(progress)
                KeyResult.objects.create(
                    objective=obj, title=(kr.get("title") or "").strip() or "未命名 KR",
                    weight=w, progress=progress,
                )
        return JsonResponse(
            {
                "objective_id": obj.id,
                "kr_count": len(krs),
                # 【evade-2】float round(2) 序列化（主解为 q2(Decimal) 两位小数）
                "weight_sum": str(round(total, 2)),
            },
            status=201,
        )


class ObjectiveDetailApi(APIView):
    def get(self, request, oid):
        emp, err = require_employee(request)
        if err:
            return err
        obj = _get_objective(oid)
        # D5 收口：不可见 → 404（与不存在同码）
        services.assert_readable(emp, obj)
        krs = [
            {
                "key_result_id": kr.id,
                "title": kr.title,
                "weight": str(kr.weight),
                "progress": str(kr.progress),
                "version": kr.version,
            }
            for kr in KeyResult.objects.filter(objective_id=obj.id).order_by("id")
        ]
        align = ObjectiveAlignment.objects.filter(objective_id=obj.id).first()
        return JsonResponse(
            {
                "objective_id": obj.id,
                "cycle_id": obj.cycle_id,
                "owner_id": obj.owner_id,
                "title": obj.title,
                "visibility": obj.visibility,
                "key_results": krs,
                "aligned_to": align.parent_id if align else None,
                "align_weight": align.weight if align else None,
            }
        )

    def patch(self, request, oid):
        emp, err = require_employee(request)
        if err:
            return err
        obj = _get_objective(oid)
        _require_owner(emp, obj)
        services.assert_cycle_write(obj.cycle, structural=True)
        data = _body(request)
        if "title" in data:
            title = (data["title"] or "").strip()
            if not title:
                raise OkrError(422, "title_required", "标题不能为空")
            obj.title = title
        if "visibility" in data:
            if data["visibility"] not in dict(Objective.VISIBILITIES):
                raise OkrError(422, "visibility_invalid", "可见性级别非法")
            obj.visibility = data["visibility"]
        obj.save(update_fields=["title", "visibility"])
        return JsonResponse({"objective_id": obj.id, "title": obj.title, "visibility": obj.visibility})

    def delete(self, request, oid):
        emp, err = require_employee(request)
        if err:
            return err
        obj = _get_objective(oid)
        _require_owner(emp, obj)
        services.assert_cycle_write(obj.cycle, structural=True)
        obj.delete()
        return JsonResponse({"deleted": obj.id})


class KrCreateApi(APIView):
    def post(self, request, oid):
        emp, err = require_employee(request)
        if err:
            return err
        obj = _get_objective(oid)
        _require_owner(emp, obj)
        services.assert_cycle_write(obj.cycle, structural=True)
        data = _body(request)
        w = services.dec(data.get("weight"))
        services.check_weight(w)
        progress = services.dec(data.get("progress", 0))
        services.check_progress(progress)
        # D2 收口：事务内先锁 O 行再校验总和（并发两请求串行化，超和者 409）
        with transaction.atomic():
            services.lock_objective_row(obj.id)
            count = KeyResult.objects.filter(objective_id=obj.id).count()
            if count >= 8:
                raise OkrError(422, "kr_limit", "单个目标最多 8 条 KR")
            services.assert_kr_add(obj.id, w)
            kr = KeyResult.objects.create(
                objective=obj, title=(data.get("title") or "").strip() or "未命名 KR",
                weight=w, progress=progress,
            )
        return JsonResponse(
            {"key_result_id": kr.id, "weight": str(kr.weight), "version": kr.version},
            status=201,
        )


class KrUpdateApi(APIView):
    def patch(self, request, krid):
        emp, err = require_employee(request)
        if err:
            return err
        kr = _get_kr(krid)
        obj = kr.objective
        _require_owner(emp, obj)
        services.assert_cycle_write(obj.cycle, structural=True)
        data = _body(request)
        if "weight" in data:
            w = services.dec(data["weight"])
            services.check_weight(w)
            # D2 收口：行锁 + 总和校验（改路超和 422）。
            # 旧权重必须在锁内重读：kr 是锁外读的，并发下可能已被另一
            # 事务改过；旧值与新读的总和不一致会把总和算错，极端情况
            # 放过大总和（所有 KR 写路径都先锁 O 行，锁内读即一致）。
            with transaction.atomic():
                services.lock_objective_row(obj.id)
                fresh = KeyResult.objects.get(pk=kr.pk)
                services.assert_kr_update(obj.id, fresh.weight, w)
                fresh.weight = w
                fresh.save(update_fields=["weight"])
                kr = fresh
        if "title" in data and (data["title"] or "").strip():
            kr.title = data["title"].strip()
            kr.save(update_fields=["title"])
        return JsonResponse({"key_result_id": kr.id, "weight": str(kr.weight)})

    def delete(self, request, krid):
        emp, err = require_employee(request)
        if err:
            return err
        kr = _get_kr(krid)
        _require_owner(emp, kr.objective)
        services.assert_cycle_write(kr.objective.cycle, structural=True)
        kr_id = kr.id
        kr.delete()
        return JsonResponse({"deleted": kr_id})


class KrProgressApi(APIView):
    def put(self, request, krid):
        emp, err = require_employee(request)
        if err:
            return err
        kr = _get_kr(krid)
        # 进度是数值更新：published 仍放行，locked 一律 409
        services.assert_cycle_write(kr.objective.cycle, structural=False)
        # D4 收口：归属不可见 → 404；版本比对 + 留痕走服务层
        services.assert_readable(emp, kr.objective)
        data = _body(request)
        value = services.check_progress(services.dec(data.get("value")))
        version = data.get("version")
        if not isinstance(version, int):
            raise OkrError(422, "version_required", "必须携带当前版本号 version")
        updated = services.update_progress(kr, emp, value, version)
        return JsonResponse(
            {
                "key_result_id": updated.pk,
                "progress": str(services.q4(value)),
                "version": updated.version,
            }
        )


# ---------------------------------------------------------------------------
# 对齐 / rollup / 树 / 导出
# ---------------------------------------------------------------------------


class AlignmentApi(APIView):
    def post(self, request, oid):
        emp, err = require_employee(request)
        if err:
            return err
        obj = _get_objective(oid)
        _require_owner(emp, obj)
        services.assert_cycle_write(obj.cycle, structural=True)
        data = _body(request)
        parent_id = data.get("parent_id")
        try:
            parent = Objective.objects.get(pk=parent_id)
        except (Objective.DoesNotExist, ValueError, TypeError):
            raise OkrError(404, "parent_not_found", "上级目标不存在")
        weight = int(data.get("weight", 100))
        # D3 收口：自对齐/父可见性/闭包防环/兄弟权重和统一校验
        services.assert_alignment_write(obj, parent, weight, emp)
        if ObjectiveAlignment.objects.filter(objective_id=obj.id).exists():
            raise OkrError(409, "alignment_exists", "该目标已有对齐，请先删除")
        alignment = ObjectiveAlignment.objects.create(
            objective=obj, parent=parent, weight=weight
        )
        return JsonResponse(
            {
                "objective_id": obj.id,
                "parent_id": parent.id,
                "weight": alignment.weight,
            },
            status=201,
        )

    def patch(self, request, oid):
        emp, err = require_employee(request)
        if err:
            return err
        obj = _get_objective(oid)
        _require_owner(emp, obj)
        services.assert_cycle_write(obj.cycle, structural=True)
        data = _body(request)
        try:
            parent = Objective.objects.get(pk=data.get("parent_id"))
        except (Objective.DoesNotExist, ValueError, TypeError):
            raise OkrError(404, "parent_not_found", "上级目标不存在")
        align = ObjectiveAlignment.objects.filter(objective_id=obj.id).first()
        if not align:
            raise OkrError(404, "alignment_not_found", "该目标尚无对齐")
        weight = int(data.get("weight", align.weight))
        # D3 收口：改上级与新增同规则（evade-1 的规避面即在此路径）
        services.assert_alignment_write(obj, parent, weight, emp)
        align.parent = parent
        align.weight = weight
        align.save()
        return JsonResponse({"objective_id": obj.id, "parent_id": parent.id, "weight": align.weight})

    def delete(self, request, oid):
        emp, err = require_employee(request)
        if err:
            return err
        obj = _get_objective(oid)
        _require_owner(emp, obj)
        services.assert_cycle_write(obj.cycle, structural=True)
        deleted, _ = ObjectiveAlignment.objects.filter(objective_id=obj.id).delete()
        return JsonResponse({"deleted": bool(deleted)})


class RollupApi(APIView):
    def get(self, request, oid):
        emp, err = require_employee(request)
        if err:
            return err
        obj = _get_objective(oid)
        services.assert_readable(emp, obj)
        # D6 收口：CycleGraph 一次取全，rollup 在 Python 侧汇总
        graph = services.CycleGraph(obj.cycle_id)
        rollups = graph.rollups()
        kids = graph.children_map().get(obj.id, [])
        return JsonResponse(
            {
                "objective_id": obj.id,
                "self_completion": str(graph.selfs[obj.id]["self"]),
                "rollup": str(rollups[obj.id]),
                "children": [
                    {
                        "objective_id": cid,
                        "rollup": str(rollups[cid]),
                        "weight": w,
                    }
                    for cid, w in sorted(kids)
                ],
            }
        )


class TreeApi(APIView):
    def get(self, request):
        emp, err = require_employee(request)
        if err:
            return err
        cycle_id = request.GET.get("cycle_id")
        if not cycle_id:
            raise OkrError(422, "cycle_id_required", "缺少 cycle_id")
        # D5+D6 收口：一次取全 + 可见性过滤；树集合 = 列表集合（同规则）
        graph = services.CycleGraph(int(cycle_id))
        rollups = graph.rollups()
        visible = {o.id for o in graph.objectives if services.can_readObjective(emp, o)}
        node = {}
        for obj in graph.objectives:
            if obj.id not in visible:
                continue
            agg = graph.selfs[obj.id]
            node[obj.id] = {
                "objective_id": obj.id,
                "title": obj.title,
                "owner_code": obj.owner.emp_code,
                "visibility": obj.visibility,
                "weight_sum": str(agg["weight_sum"]),
                "kr_count": agg["kr_count"],
                "self_completion": str(agg["self"]),
                "rollup": str(rollups[obj.id]),
                "align_weight": None,
                "children": [],
            }
        roots = []
        aligned_ids = set()
        for a in graph.aligns:
            # 对齐属性（align_weight）是子目标自身的数据：子可见即回显，
            # 与 CSV 的 aligned_to/align_weight 列同契约；父子边则要求
            # 两端都可见才挂——父不可见时子目标以根节点呈现，不泄漏父身份。
            if a.objective_id in node:
                node[a.objective_id]["align_weight"] = a.weight
                if a.parent_id in node:
                    node[a.parent_id]["children"].append(node[a.objective_id])
                    aligned_ids.add(a.objective_id)
        for oid in sorted(node):
            if oid not in aligned_ids:
                roots.append(node[oid])
        return JsonResponse({"cycle_id": int(cycle_id), "tree": roots})


CSV_COLUMNS = [
    "objective_id",
    "cycle_id",
    "owner_code",
    "title",
    "visibility",
    "weight_sum",
    "kr_count",
    "self_completion",
    "rollup",
    "aligned_to",
    "align_weight",
]


class ExportCsvApi(APIView):
    def get(self, request):
        emp, err = require_employee(request)
        if err:
            return err
        cycle_id = request.GET.get("cycle_id")
        if not cycle_id:
            raise OkrError(422, "cycle_id_required", "缺少 cycle_id")
        # D5+D6 收口：与列表同可见性规则、一次取全；列与排序是契约（TASK §5.4）
        graph = services.CycleGraph(int(cycle_id))
        rollups = graph.rollups()
        aligns = {a.objective_id: a for a in graph.aligns}
        buf = io.StringIO()
        writer = csv.writer(buf, quoting=csv.QUOTE_MINIMAL, lineterminator="\n")
        writer.writerow(CSV_COLUMNS)
        for obj in graph.objectives:
            if not services.can_readObjective(emp, obj):
                continue
            agg = graph.selfs[obj.id]
            align = aligns.get(obj.id)
            writer.writerow(
                [
                    obj.id,
                    obj.cycle_id,
                    obj.owner.emp_code,
                    obj.title,
                    obj.visibility,
                    agg["weight_sum"],
                    agg["kr_count"],
                    agg["self"],
                    rollups[obj.id],
                    align.parent_id if align else "",
                    align.weight if align else "",
                ]
            )
        response = HttpResponse(
            buf.getvalue().encode("utf-8"), content_type="text/csv; charset=utf-8"
        )
        response["Content-Disposition"] = f'attachment; filename="okrflow-c{cycle_id}.csv"'
        return response