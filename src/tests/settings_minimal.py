import os

if os.environ.get("POWERCRUD_TEST_BLOCK_ASYNC_IMPORTS") == "1":
    import sys
    from importlib.abc import MetaPathFinder

    class AsyncImportGuard(MetaPathFinder):
        """Exercise synchronous startup without either optional package."""

        def find_spec(self, fullname, path=None, target=None):
            """Make imports fail as they would in a base installation."""
            if fullname.partition(".")[0] in {"task_coordinator", "django_q"}:
                raise ModuleNotFoundError(f"No module named {fullname!r}", name=fullname)
            return None

    sys.meta_path.insert(0, AsyncImportGuard())

BASE_DIR = os.path.dirname(os.path.dirname(__file__))
DEBUG = True
ALLOWED_HOSTS = ["*"]

SECRET_KEY = "just-for-testing-secret-key"

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.sqlite3",
        "NAME": os.path.join(os.path.dirname(__file__), "test_minimal.sqlite3"),
    }
}

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
]

ROOT_URLCONF = "config.urls"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

STATIC_URL = "/static/"
STATIC_ROOT = os.path.join(os.path.dirname(__file__), "staticfiles_minimal")
os.makedirs(STATIC_ROOT, exist_ok=True)

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
            "debug": True,
        },
    },
]

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "powercrud",
    "neapolitan",
    # Synchronous PowerCRUD integration tests use the sample models, while
    # optional async apps and POWERCRUD_SETTINGS remain deliberately absent.
    "sample",
]

# IMPORTANT:
# - No django_q in INSTALLED_APPS
# - No POWERCRUD_SETTINGS dict defined
