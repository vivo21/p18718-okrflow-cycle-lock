"""统一错误体（契约 TASK §5）。

所有非 2xx 响应均为 {"code": <机器可读>, "detail": <人话>}，可带附加键
（如 offenders / current_version）。DRF 异常与视图抛出的 OkrError 都
经本处理器归一，保证六分支错误体形状一致。
"""
from rest_framework.views import exception_handler as drf_exception_handler
from django.http import JsonResponse


class OkrError(Exception):
    """业务错误：code + detail + 可选附加字段 + HTTP 状态。"""

    def __init__(self, status: int, code: str, detail: str, **extra):
        super().__init__(detail)
        self.status = status
        self.code = code
        self.detail = detail
        self.extra = extra


def okr_exception_handler(exc, context):
    if isinstance(exc, OkrError):
        body = {"code": exc.code, "detail": exc.detail}
        body.update(exc.extra)
        return JsonResponse(body, status=exc.status)
    response = drf_exception_handler(exc, context)
    if response is not None:
        # DRF 校验/解析错误归一为同一形状
        if hasattr(exc, "detail"):
            first = exc.detail
            if isinstance(first, (list, tuple)) and first:
                first = first[0]
            if isinstance(first, dict):
                code = first.get("code", "invalid")
                detail = first.get("detail", first.get("message", str(first)))
            else:
                code = "invalid"
                detail = str(first)
            return JsonResponse(
                {"code": code, "detail": detail}, status=response.status_code
            )
    return JsonResponse(
        {"code": "server_error", "detail": "服务器内部错误"}, status=500
    )