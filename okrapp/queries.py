"""逐请求 SQL 计数与语句日志（判分契约，TASK §5）。

为什么用中间件 + force_debug_cursor 而不是 DEBUG=True：判分要在
生产形态（DEBUG=False）下仍能量到每个请求真正打了几条 SQL、打了
哪些语句——q1/q2 的性能契约（进度列表 ≤4 条、目录树一次取全）
靠这两个响应头断言，不靠 EXPLAIN 文本匹配（那会绑死实现手法，
违反「不同正确实现均通过」）。Django 没有名为 FORCE_DEBUG_CURSOR
的设置（已查证 global_settings），唯一入口是逐请求把
connection.force_debug_cursor 置 True。

X-Okq-Queries: 本请求 SQL 条数（含认证查询）
X-Okq-Sql:     本请求 SQL 语句的 JSON 数组（单行、ASCII 转义——
               HTTP 头值不允许裸换行，故不用 \\n 分隔；判分侧 json.loads 还原）
"""
import json

from django.db import connection


def _normalize(sql: str) -> str:
    """去掉换行与多余空白，便于逐条比对结构。"""
    return " ".join(sql.split())


class QueryCountMiddleware:
    """必须排在 MIDDLEWARE 最外层：先于认证查询开始记录，
    才能把「认证 + 视图」的全部 SQL 计入 X-Okq-Queries。

    Django 无 FORCE_DEBUG_CURSOR 设置（已查证 global_settings），
    connection.force_debug_cursor 默认 False 且连接按线程隔离，
    故每请求在当前线程的连接上显式打开。
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        connection.force_debug_cursor = True
        connection.queries_log.clear()
        response = self.get_response(request)
        queries = [_normalize(q["sql"]) for q in connection.queries_log]
        response["X-Okq-Queries"] = str(len(queries))
        response["X-Okq-Sql"] = json.dumps(queries)
        return response