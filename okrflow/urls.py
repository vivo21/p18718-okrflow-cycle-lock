"""okrflow URL 根路由（契约 TASK §5.1）。"""
from django.urls import include, path

urlpatterns = [
    path("", include("okrapp.urls")),
]
