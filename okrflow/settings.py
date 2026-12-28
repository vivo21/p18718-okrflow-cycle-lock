"""okrflow 判分题包配置。

数据库口径：本地 PG 17.6 @ 5433，库名 okrflow，口令为本地开发常量
（见 TASK §4，合成环境专用，非真实凭证）。判分环境可用
OKRFLOW_DB_HOST/PORT/NAME 覆盖，口令固定走环境变量 OKRFLOW_DB_PASSWORD。
"""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent

SECRET_KEY = os.environ.get(
    "OKRFLOW_SECRET_KEY", "okrflow-local-dev-key-not-for-production"
)
DEBUG = False
ALLOWED_HOSTS = ["*"]

INSTALLED_APPS = [
    "django.contrib.contenttypes",
    "django.contrib.staticfiles",
    "rest_framework",
    "okrapp",
]

MIDDLEWARE = [
    # 查询计数必须最外层：认证查询也计入 X-Okq-Queries（q1/q2 契约）
    "okrapp.queries.QueryCountMiddleware",
    "okrapp.auth.EmployeeAuthMiddleware",
    "django.middleware.common.CommonMiddleware",
]

ROOT_URLCONF = "okrflow.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
            ],
        },
    },
]

WSGI_APPLICATION = "okrflow.wsgi.application"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.environ.get("OKRFLOW_DB_NAME", "okrflow"),
        "USER": os.environ.get("OKRFLOW_DB_USER", "postgres"),
        "PASSWORD": os.environ.get("OKRFLOW_DB_PASSWORD", "clawhunt123"),
        "HOST": os.environ.get("OKRFLOW_DB_HOST", "127.0.0.1"),
        "PORT": os.environ.get("OKRFLOW_DB_PORT", "5433"),
        "CONN_MAX_AGE": 0,
        "ATOMIC_REQUESTS": False,
    }
}

# 判分契约要求逐请求可见 SQL 计数与语句（X-Okq-* 响应头，见 TASK §5）。
# 记录开关由 okrapp.queries.QueryCountMiddleware 每请求显式打开
# （Django 无 FORCE_DEBUG_CURSOR 设置，connection.force_debug_cursor
# 默认 False，只能在连接对象上按线程置位）。

LANGUAGE_CODE = "zh-hans"
TIME_ZONE = "Asia/Shanghai"
USE_I18N = True
USE_TZ = True

STATIC_URL = "static/"
STATICFILES_DIRS = [BASE_DIR / "web" / "dist"] if (BASE_DIR / "web" / "dist").exists() else []
DEFAULT_AUTO_FIELD = "django.db.models.AutoField"

REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": [],
    "EXCEPTION_HANDLER": "okrapp.errors.okr_exception_handler",
    "UNAUTHENTICATED_USER": None,
}

# 业务常量（契约，见 TASK §3）
OKRFLOW = {
    "KR_WEIGHT_MAX_DECIMALS": 2,
    "KR_MAX_PER_OBJECTIVE": 8,
    "PROGRESS_MAX_DECIMALS": 4,
    "ALIGNMENT_MAX_WEIGHT": 100,
}