import os
import secrets
from pathlib import Path

import dj_database_url
from django.core.exceptions import ImproperlyConfigured

BASE_DIR = Path(__file__).resolve().parent.parent

_env = BASE_DIR / ".env"
if _env.exists():
    for line in _env.read_text().splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            # An empty value must not hide a real one from the shell.
            if v.strip():
                os.environ.setdefault(k.strip(), v.strip())

# Playwright's sync API runs an event loop on the worker thread, which makes
# Django refuse ordinary database calls there. The worker is single-threaded.
os.environ.setdefault("DJANGO_ALLOW_ASYNC_UNSAFE", "true")

DEBUG = os.environ.get("DEBUG", "0") == "1"
ALLOWED_HOSTS = os.environ.get("ALLOWED_HOSTS", "localhost,127.0.0.1,[::1]").split(",")
# PUBLIC=1 means anyone on the internet can reach this address, so a password and HTTPS are required.
PUBLIC = os.environ.get("PUBLIC", "0") == "1"
if host := os.environ.get("RENDER_EXTERNAL_HOSTNAME"):
    ALLOWED_HOSTS.append(host)
    PUBLIC = True
INSTALLED_APPS = ["django.contrib.staticfiles", "django.contrib.humanize", "agent"]
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "agent.middleware.Health",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "agent.middleware.DashboardPassword",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
X_FRAME_OPTIONS = "SAMEORIGIN"
ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
TEMPLATES = [{
    "BACKEND": "django.template.backends.django.DjangoTemplates",
    "DIRS": [BASE_DIR / "templates"],
    "APP_DIRS": True,
    "OPTIONS": {"context_processors": [
        "django.template.context_processors.request",
        "agent.context.shell",
    ]},
}]
DATABASES = {"default": dj_database_url.parse(
    os.environ.get("DATABASE_URL", "postgres://jobagent:jobagent@localhost:5432/jobagent"))}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
STATIC_URL = "/static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"
WHITENOISE_USE_FINDERS = True
USE_TZ = True
TIME_ZONE = os.environ.get("TIME_ZONE", "UTC")

DATA_DIR = Path(os.environ.get("DATA_DIR", BASE_DIR / "data"))
SECRET_KEY = os.environ.get("SECRET_KEY", "")
if not SECRET_KEY:  # make one on first start and keep it out of the code
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    try:
        with open(os.open(DATA_DIR / "secret_key", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "w") as f:
            f.write(secrets.token_urlsafe(50))
    except FileExistsError:
        pass
    SECRET_KEY = (DATA_DIR / "secret_key").read_text()
if not os.environ.get("ANTHROPIC_API_KEY", "").strip():
    os.environ.pop("ANTHROPIC_API_KEY", None)  # left blank on the hosting page
LLM_PROVIDER = os.environ.get("LLM_PROVIDER", "claude")
FOORILLA_API_KEY = os.environ.get("FOORILLA_API_KEY", "")
DASHBOARD_PASSWORD = os.environ.get("DASHBOARD_PASSWORD", "")
AGENT_HERE = os.environ.get("RUN_AGENT", "1") == "1"  # 0 = dashboard only
SESSION_ENGINE = "django.contrib.sessions.backends.signed_cookies"
SESSION_COOKIE_AGE = 14 * 24 * 3600
SESSION_COOKIE_HTTPONLY = True
if PUBLIC:
    if len(DASHBOARD_PASSWORD) < 12:
        raise ImproperlyConfigured("Set DASHBOARD_PASSWORD to at least 12 characters before putting the dashboard online.")
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
    SECURE_SSL_REDIRECT = SESSION_COOKIE_SECURE = CSRF_COOKIE_SECURE = True
    SECURE_REDIRECT_EXEMPT = [r"^healthz$"]
    SECURE_HSTS_SECONDS = 30 * 24 * 3600
ALLOW_DEMO_SITE = os.environ.get("ALLOW_DEMO_SITE", "0") == "1"
DEMO_SITE = os.environ.get("DEMO_SITE", "http://127.0.0.1:8099")
CHROMIUM_PATH = os.environ.get("CHROMIUM_PATH") or (
    "/opt/pw-browsers/chromium" if Path("/opt/pw-browsers/chromium").exists() else None)
