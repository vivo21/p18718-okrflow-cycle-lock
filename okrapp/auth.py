"""令牌认证与请求上下文。

契约（TASK §5）：每个请求带 `Authorization: Bearer <api_token>`；
令牌在 seed 时按 SEED 确定性生成（合成凭证，非真实密钥）。
无效/缺失令牌 → 401 {"code": "unauthenticated"}。
"""
from django.http import JsonResponse

from .models import Employee


class Unauthenticated(Exception):
    pass


def resolve_employee(request):
    """从 Authorization 头解析员工；无效返回 None（不抛错，由调用方定 401）。"""
    header = request.headers.get("Authorization", "")
    if not header.startswith("Bearer "):
        return None
    token = header[7:].strip()
    if not token:
        return None
    try:
        return Employee.objects.select_related("department", "manager").get(
            api_token=token
        )
    except Employee.DoesNotExist:
        return None


class EmployeeAuthMiddleware:
    """把当前员工挂到 request.employee（可能为 None）。

    认证失败不在中间件短路：部分端点（如 404 兜底）需要统一错误体，
    由视图层决定 401。查询计数中间件在其后运行，认证查询也计入。
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.employee = resolve_employee(request)
        return self.get_response(request)


def require_employee(request):
    """视图入口守卫：无员工即 401（统一错误体）。"""
    emp = getattr(request, "employee", None)
    if emp is None:
        return None, JsonResponse(
            {"code": "unauthenticated", "detail": "缺少或无效的 Bearer 令牌"},
            status=401,
        )
    return emp, None