import os
import secrets
import subprocess
import sys


def worker_env():
    env = os.environ.copy()
    for name in ("JWT_SECRET_KEY", "SECRET_KEY", "BALLOT_DATABASE_URL", "REDIS_DISPATCHER_PASSWORD",
                 "DASHBOARD_ADMIN_TOKEN_SHA256", "REDIS_RATE_LIMIT_PASSWORD"):
        env.pop(name, None)
    env.update(EOP_RUNTIME_ROLE="worker", ENVIRONMENT="production",
               DATABASE_URL=env["TEST_POSTGRES_WORKER_ROLE_URL"],
               REDIS_WORKER_PASSWORD=secrets.token_urlsafe(32))
    return env


def run(code, env):
    return subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=30)


def test_worker_imports_without_jwt_secret():
    result = run("from app.workers.voting_worker import WorkerSettings; "
                 "from app.config.settings import settings, WorkerRuntimeSettings; "
                 "assert isinstance(settings, WorkerRuntimeSettings); "
                 "assert not hasattr(settings, 'JWT_SECRET_KEY'); "
                 "import sys; assert 'app.core.security' not in sys.modules; "
                 "assert 'app.utils.security' not in sys.modules; "
                 "assert WorkerSettings.redis_settings.username == 'eop_worker'", worker_env())
    assert result.returncode == 0, result.stderr


def test_worker_rejects_accidental_api_secret():
    env = worker_env()
    env["JWT_SECRET_KEY"] = secrets.token_urlsafe(32)
    result = run("import app.config.settings", env)
    assert result.returncode != 0
    assert "Forbidden worker environment variables" in result.stderr
    assert env["JWT_SECRET_KEY"] not in result.stderr
    env = worker_env()
    env["REDIS_RATE_LIMIT_PASSWORD"] = secrets.token_urlsafe(32)
    result = run("import app.config.settings", env)
    assert result.returncode != 0
    assert "Forbidden worker environment variables" in result.stderr
    assert "REDIS_RATE_LIMIT_PASSWORD" in result.stderr
    assert env["REDIS_RATE_LIMIT_PASSWORD"] not in result.stderr


def test_worker_cannot_initialize_api_authentication():
    result = run("import app.core.security", worker_env())
    assert result.returncode != 0
    assert "API authentication is unavailable in worker runtime" in result.stderr


def test_production_worker_startup_requires_worker_runtime():
    env = worker_env()
    env["EOP_RUNTIME_ROLE"] = "api"
    env["JWT_SECRET_KEY"] = secrets.token_urlsafe(32)
    result = run("import asyncio; from app.workers.voting_worker import startup; "
                 "asyncio.run(startup({}))", env)
    assert result.returncode != 0
    assert "Production workers require EOP_RUNTIME_ROLE=worker" in result.stderr
