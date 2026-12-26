import json
import os
from pathlib import Path
import subprocess
import sys
import tomllib

import pytest
from packaging.requirements import Requirement


ROOT = Path(__file__).resolve().parents[1]


def test_dependency_manifests_match_and_require_pydantic_v2():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    declared = {Requirement(value) for value in project["dependencies"]}
    for manifest in ("requirements.txt", "requirements-termux.txt"):
        lines = (ROOT / manifest).read_text(encoding="utf-8").splitlines()
        packages = {Requirement(line) for line in lines if line.strip() and not line.startswith("#")}
        if manifest == "requirements.txt":
            assert packages == declared
        pydantic = [package for package in packages if package.name.lower() == "pydantic"]
        assert len(pydantic) == 1
        assert "2.12" in pydantic[0].specifier and "1.10" not in pydantic[0].specifier


def test_coverage_collects_api_workers_and_web():
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert not config["tool"]["coverage"]["run"].get("omit")


def test_historical_coverage_threshold_remains_enforced():
    from configparser import ConfigParser
    config = ConfigParser()
    config.read(ROOT / "coverage-core.ini", encoding="utf-8")
    assert config.getfloat("report", "fail_under") >= 75


def test_termux_cli_handles_windows_console():
    env = {**os.environ, "PYTHONIOENCODING": "cp1252:strict", "FORCE_TERMUX_CHECK": "0"}
    env.pop("TERMUX_VERSION", None)
    env.pop("PREFIX", None)
    result = subprocess.run(
        [sys.executable, "scripts/check_termux_requirements.py"], cwd=ROOT, capture_output=True,
        env=env,
    )
    assert result.returncode == 0, result.stderr


def run_check(env, *args):
    base = {key: value for key, value in os.environ.items() if key in {"PATH", "SYSTEMROOT", "TEMP", "TMP", "WINDIR"}}
    result = subprocess.run(
        [sys.executable, "-m", "scripts.check_deployment", *args],
        cwd=ROOT, env={**base, **env}, capture_output=True, text=True, timeout=15,
    )
    assert result.stderr == ""
    assert "private-value" not in result.stdout
    return result.returncode, json.loads(result.stdout)


def test_deployment_check_rejects_unsafe_server_profile_without_writing(tmp_path):
    status, report = run_check({
        "FAB_DATA_DIR": str(tmp_path), "FASTAPI_ENV": "development", "SESSION_COOKIE_SECURE": "0",
        "DATABASE_URL": "not-a-url-private-value", "DEFAULT_ADMIN_PASSWORD": "private-value",
    })
    assert status == 1
    assert {"SECRET_KEY", "DATABASE_URL", "FASTAPI_ENV", "SESSION_COOKIE_SECURE"} <= set(report["errors"])
    assert list(tmp_path.iterdir()) == []


@pytest.mark.integration
def test_deployment_check_compares_database_to_alembic_head():
    from app.core.config import settings
    status, report = run_check({
        "FASTAPI_ENV": "production", "SESSION_COOKIE_SECURE": "1", "FAB_PASSWORD_MODE": "password",
        "DATABASE_URL": settings.database_url, "SECRET_KEY": "private-value" * 4,
    }, "--database")
    assert status == 0, report
    assert report["database"] == "current"
    assert report["errors"] == []
