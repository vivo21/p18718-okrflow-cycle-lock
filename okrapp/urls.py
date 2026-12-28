"""okrflow URL 路由（契约 TASK §5.1；六分支一致）。"""
from django.urls import path

from . import views

urlpatterns = [
    path("api/cycles", views.CycleListApi.as_view()),
    path("api/cycles/<int:cid>", views.CycleDetailApi.as_view()),
    path("api/cycles/<int:cid>/publish", views.CyclePublishApi.as_view()),
    path("api/cycles/<int:cid>/lock", views.CycleLockApi.as_view()),
    path("api/cycles/<int:cid>/unlock", views.CycleUnlockApi.as_view()),
    path("api/cycles/<int:cid>/snapshot", views.CycleSnapshotApi.as_view()),
    path("api/objectives", views.ObjectiveListApi.as_view()),
    path("api/objectives/export.csv", views.ExportCsvApi.as_view()),
    path("api/objectives/<int:oid>", views.ObjectiveDetailApi.as_view()),
    path("api/objectives/<int:oid>/key-results", views.KrCreateApi.as_view()),
    path("api/objectives/<int:oid>/rollup", views.RollupApi.as_view()),
    path("api/objectives/<int:oid>/alignment", views.AlignmentApi.as_view()),
    path("api/key-results/<int:krid>", views.KrUpdateApi.as_view()),
    path("api/key-results/<int:krid>/progress", views.KrProgressApi.as_view()),
    path("api/tree", views.TreeApi.as_view()),
]