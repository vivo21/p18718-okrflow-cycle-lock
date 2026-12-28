"""okrflow API 视图（DRF APIView，JSON in/out）。

端点契约见 TASK §5。基线缺陷（D1–D6）分布在各视图的注释处；
solution 补丁逐处收口。所有错误经 okrapp.errors.okr_exception_handler
归一为 {"code", "detail", ...}。
"""
import csv
import io
import json
from decimal import Decimal

from django.db import IntegrityError, transaction
from django.http import HttpResponse, JsonResponse
from django.utils import timezone
from django.views import View
from rest_framework.views import APIView

from . import services
from .auth import require_employee
from .errors import OkrError
from .models import (
    Cycle,
    CycleAudit,
    CycleSnapshot,
    KeyResult,
    Objective,
    ObjectiveAlignment,
    ProgressLog,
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
    if not services.can_readObjective(emp, objective):
        raise OkrError(404, "objective_not_found", "目标不存在")
    if objective.owner_id != emp.id:
        raise OkrError(403, "forbidden", "只有目标所有者可以修改结构")


def _objective_brief(emp, objective, rollup=None, weight_sum=None, kr_count=None):
    return {
        "objective_id": objective.id,
        "cycle_id": objective.cycle_id,
        "owner_id": objective.owner_id,
        "title": objective.title,
        "visibility": objective.visibility,
        "weight_sum": str(services.q2(weight_sum)) if weight_sum is not None else None,
        "kr_count": kr_count,
        "self_completion": str(rollup and services.q6(rollup)) if rollup is not None else None,
        "rollup": str(services.q6(rollup)) if rollup is not None else None,
        "aligned_to": None,
        "align_weight": None,
    }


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
        # D1：无权重计划完整性校验、无审计（基线）
        return JsonResponse(services.publish_cycle(cycle, emp))


class CycleLockApi(APIView):
    def post(self, request, cid):
        emp, err = require_employee(request)
        if err:
            return err
        cycle = _get_cycle(cid)
        # D1：不校验角色/前置状态、不落快照、不写审计（基线）
        return JsonResponse(services.lock_cycle(cycle, emp))


class CycleUnlockApi(APIView):
    def post(self, request, cid):
        emp, err = require_employee(request)
        if err:
            return err
        cycle = _get_cycle(cid)
        # D1：不校验角色（基线）
        return JsonResponse(services.unlock_cycle(cycle, emp))


class CycleSnapshotApi(APIView):
    def get(self, request, cid):
        emp, err = require_employee(request)
        if err:
            return err
        cycle = _get_cycle(cid)
        # D1：基线无快照可导出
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
        qs = Objective.objects.select_related("owner").order_by("id")
        if cycle_id:
            qs = qs.filter(cycle_id=cycle_id)
        if keyword:
            qs = qs.filter(title__icontains=keyword)
        # D5：基线不按可见性过滤（solution 改 services.visible_objectives_queryset）
        items = []
        for obj in qs:
            # D6：进度页逐目标发 SQL 算完成度（N+1）；solution 改单条聚合
            krs = list(KeyResult.objects.filter(objective_id=obj.id).values_list("weight", "progress"))
            weight_sum = sum((w for w, _ in krs), Decimal("0"))
            acc = sum((w * p for w, p in krs), Decimal("0"))
            items.append(
                {
                    "objective_id": obj.id,
                    "cycle_id": obj.cycle_id,
                    "owner_id": obj.owner_id,
                    "title": obj.title,
                    "visibility": obj.visibility,
                    "weight_sum": str(services.q2(weight_sum)),
                    "kr_count": len(krs),
                    "self_completion": str(services.q6(acc / Decimal("100"))),
                }
            )
        return JsonResponse({"objectives": items, "count": len(items)})

    def post(self, request):
        emp, err = require_employee(request)
        if err:
            return err
        data = _body(request)
        cycle = _get_cycle(data.get("cycle_id"))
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
        # D2：基线不校验权重计划总和须为 100
        weights = []
        for kr in krs:
            w = services.dec(kr.get("weight"))
            services.check_weight(w)
            weights.append(w)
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
                "weight_sum": str(services.q2(sum(weights, Decimal("0")))),
            },
            status=201,
        )


class ObjectiveDetailApi(APIView):
    def get(self, request, oid):
        emp, err = require_employee(request)
        if err:
            return err
        obj = _get_objective(oid)
        # D5：基线不做可见性检查（solution 加 can_readObjective → 404）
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
        # D1：基线不校验周期状态（published/locked 仍可改）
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
        # D1：基线不校验周期状态
        obj.delete()
        return JsonResponse({"deleted": obj.id})


class KrCreateApi(APIView):
    def post(self, request, oid):
        emp, err = require_employee(request)
        if err:
            return err
        obj = _get_objective(oid)
        _require_owner(emp, obj)
        # D1/D2：基线不校验周期状态、不锁行、不校验总和
        data = _body(request)
        w = services.dec(data.get("weight"))
        services.check_weight(w)
        count = KeyResult.objects.filter(objective_id=obj.id).count()
        if count >= 8:
            raise OkrError(422, "kr_limit", "单个目标最多 8 条 KR")
        progress = services.dec(data.get("progress", 0))
        services.check_progress(progress)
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
        # D1/D2：基线不校验周期状态、不锁行、不校验总和
        data = _body(request)
        if "weight" in data:
            w = services.dec(data["weight"])
            services.check_weight(w)
            kr.weight = w
            kr.save(update_fields=["weight"])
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
        # D1：基线不校验周期状态
        kr_id = kr.id
        kr.delete()
        return JsonResponse({"deleted": kr_id})


class KrProgressApi(APIView):
    def put(self, request, krid):
        emp, err = require_employee(request)
        if err:
            return err
        kr = _get_kr(krid)
        # 基线已有归属检查（不可见 → 404）。D4 缺口：不比对版本号、
        # 不写留痕（solution：条件 UPDATE + ProgressLog）。
        if not services.can_readObjective(emp, kr.objective):
            raise OkrError(404, "key_result_not_found", "KR 不存在")
        data = _body(request)
        value = services.dec(data.get("value"))
        services.check_progress(value)
        # D4：基线不比对版本号、不写留痕
        kr.progress = value
        kr.save(update_fields=["progress"])
        return JsonResponse(
            {
                "key_result_id": kr.id,
                "progress": str(services.q4(value)),
                "version": kr.version,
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
        # 基线已有：自对齐与父可见性基础检查（照抄读路径即可得）。
        # D3 缺口：不查祖先链成环（需递归查询/闭包表，专家部分）、
        # 不查兄弟权重和、不校验周期状态。
        data = _body(request)
        parent_id = data.get("parent_id")
        try:
            parent = Objective.objects.get(pk=parent_id)
        except (Objective.DoesNotExist, ValueError, TypeError):
            raise OkrError(404, "parent_not_found", "上级目标不存在")
        if parent.id == obj.id:
            raise OkrError(422, "alignment_self", "不能对齐到自身")
        if not services.can_readObjective(emp, parent):
            raise OkrError(404, "parent_not_found", "上级目标不存在")
        weight = int(data.get("weight", 100))
        if weight <= 0:
            raise OkrError(422, "alignment_weight_range", "对齐权重必须为正整数")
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
        # D1/D3：基线改上级不查任何约束（evade-1 的规避面即在此路径）
        data = _body(request)
        try:
            parent = Objective.objects.get(pk=data.get("parent_id"))
        except (Objective.DoesNotExist, ValueError, TypeError):
            raise OkrError(404, "parent_not_found", "上级目标不存在")
        align = ObjectiveAlignment.objects.filter(objective_id=obj.id).first()
        if not align:
            raise OkrError(404, "alignment_not_found", "该目标尚无对齐")
        align.parent = parent
        if "weight" in data:
            weight = int(data["weight"])
            if weight <= 0:
                raise OkrError(422, "alignment_weight_range", "对齐权重必须为正整数")
            align.weight = weight
        align.save()
        return JsonResponse({"objective_id": obj.id, "parent_id": parent.id, "weight": align.weight})

    def delete(self, request, oid):
        emp, err = require_employee(request)
        if err:
            return err
        obj = _get_objective(oid)
        _require_owner(emp, obj)
        deleted, _ = ObjectiveAlignment.objects.filter(objective_id=obj.id).delete()
        return JsonResponse({"deleted": bool(deleted)})


class RollupApi(APIView):
    def get(self, request, oid):
        emp, err = require_employee(request)
        if err:
            return err
        obj = _get_objective(oid)
        if not services.can_readObjective(emp, obj):
            raise OkrError(404, "objective_not_found", "目标不存在")
        rollups = services.compute_rollups(obj.cycle_id)
        kids = services.children_map(obj.cycle_id).get(obj.id, [])
        return JsonResponse(
            {
                "objective_id": obj.id,
                "self_completion": str(services.q6(
                    services.self_completion(obj.id)
                )),
                "rollup": str(services.q6(rollups[obj.id])),
                "children": [
                    {
                        "objective_id": cid,
                        "rollup": str(services.q6(rollups[cid])),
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
        # D6：基线逐目标发 SQL（solution 改一次取全）
        objs = list(
            Objective.objects.filter(cycle_id=cycle_id)
            .select_related("owner")
            .order_by("id")
        )
        node = {}
        for obj in objs:
            node[obj.id] = {
                "objective_id": obj.id,
                "title": obj.title,
                "owner_code": obj.owner.emp_code,
                "visibility": obj.visibility,
                "weight_sum": str(services.q2(services.kr_weight_sum(obj.id))),
                "kr_count": KeyResult.objects.filter(objective_id=obj.id).count(),
                "self_completion": str(services.q6(services.self_completion(obj.id))),
                "rollup": None,
                "align_weight": None,
                "children": [],
            }
        aligns = ObjectiveAlignment.objects.filter(objective__cycle_id=cycle_id)
        roots = []
        for a in aligns:
            if a.objective_id in node and a.parent_id in node:
                node[a.objective_id]["align_weight"] = a.weight
                node[a.parent_id]["children"].append(node[a.objective_id])
        for obj in objs:
            if obj.id not in {a.objective_id for a in aligns}:
                roots.append(node[obj.id])
        rollups = services.compute_rollups(int(cycle_id))
        for oid, n in node.items():
            n["rollup"] = str(services.q6(rollups[oid]))

        def prune(children):
            for child in children:
                child["children"] = prune(child["children"])
            return children

        return JsonResponse({"cycle_id": int(cycle_id), "tree": [prune(r) for r in roots]})


def _csv_cell(value) -> str:
    return csv_cell(value)


def csv_cell(value) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, quoting=csv.QUOTE_MINIMAL, lineterminator="")
    writer.writerow([value])
    return buf.getvalue()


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
        # D6：基线逐目标发 SQL；CSV 列与排序是契约（TASK §5.4），
        # 基线与 solution 的字节差异只在 rollup 数值是否算对。
        objs = list(
            Objective.objects.filter(cycle_id=cycle_id)
            .select_related("owner")
            .order_by("id")
        )
        rollups = services.compute_rollups(int(cycle_id))
        aligns = {
            a.objective_id: a
            for a in ObjectiveAlignment.objects.filter(objective__cycle_id=cycle_id)
        }
        buf = io.StringIO()
        writer = csv.writer(buf, quoting=csv.QUOTE_MINIMAL, lineterminator="\n")
        writer.writerow(CSV_COLUMNS)
        for obj in objs:
            align = aligns.get(obj.id)
            writer.writerow(
                [
                    obj.id,
                    obj.cycle_id,
                    obj.owner.emp_code,
                    obj.title,
                    obj.visibility,
                    services.q2(services.kr_weight_sum(obj.id)),
                    KeyResult.objects.filter(objective_id=obj.id).count(),
                    services.q6(services.self_completion(obj.id)),
                    services.q6(rollups[obj.id]),
                    align.parent_id if align else "",
                    align.weight if align else "",
                ]
            )
        response = HttpResponse(
            buf.getvalue().encode("utf-8"), content_type="text/csv; charset=utf-8"
        )
        response["Content-Disposition"] = f'attachment; filename="okrflow-c{cycle_id}.csv"'
        return response